"""Reusable contained generate-measure-prove engine."""

from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import stat
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from cad_runner import CadResult, run_part_script, run_reference_step_facts
from cad_runner.runtime_diagnostics import (
    CADQUERY_EMPTY_BOOLEAN_OPERAND_ERROR_TYPE,
    diagnose_cadquery_exception,
)
from cad_runner.source_policy import SourcePolicyError, validate_source
from cad_runner.stl_verifier import StlVerificationError, verify_stl_mesh
from design_intent import evaluate_rules
from model_router.clients.zai_client import ZAIModel
from model_router.router import MockModel, RoutedModel, Router, normalize_completion
from recipe_library import RecipeAdmissionGate

from .admission import admit_survivor
from .models import AssertionResult, PartBrief, PartResult, Verdict
from .prompting import (
    GENERATED_CAD_GUIDANCE,
    generated_cad_guidance,
    build_generation_prompt,
    select_few_shot_recipes,
    normalize_model_output,
    validated_prior_failure,
)


BASE_POLICY_ATTEMPTS = 3
# Source-policy repair gets two additional turns only while the last three
# attempts show concrete progress: a new source and a new diagnostic each time.
# This lets a model walk through multiple prohibited constructs without turning
# a repeated or oscillating failure into an unbounded token sink.
MAX_POLICY_ATTEMPTS = 5
_NON_CONVERGENCE_POLICY_CODES = frozenset({"syntax_error", "top_level_statement"})
MAX_BBOX_EXTENT_MM = 1_000_000.0
# The deterministic recipe path yields one solid; the generated engineering
# path may return a bounded collection of separate parts as distinct solids.
MAX_GENERATED_CAD_BODIES = 64
ExecutionTrustMode = Literal["untrusted_recipe", "generated_cad"]
_EXECUTION_TRUST_MODES = frozenset({"untrusted_recipe", "generated_cad"})
MAX_CONTAINMENT_BACKEND_CHARS = 128
MAX_RETAINED_CAD_ARTIFACT_BYTES = 64 * 1024 * 1024
# Completion budget for one CAD authoring call.  The authoring model reasons
# before emitting source, and those reasoning tokens are billed against this
# same budget.  At 4,096 the reasoning routinely consumed the whole allowance
# and the provider returned a message carrying no ``content`` at all, which the
# client could only report as a malformed response.  This is a ceiling, not
# expected usage; settled calls are observed around 4k total tokens.
CAD_AUTHORING_MAX_TOKENS = 16_384
_AUTHORING_MAX_TOKENS_ENV = "LATTICE_AUTHORING_MAX_TOKENS"


def cad_authoring_max_tokens() -> int:
    """The authoring ceiling, from the environment, defaulting to the constant above.

    ONE FACT, NOT TWO. `generated_cad.py:293-296` already reads
    `LATTICE_AUTHORING_MAX_TOKENS` and says why: the ceiling stays configurable "so a model
    whose need is genuinely larger can be given room ... without editing code". This module
    held the same number frozen, and it is the copy the authoring call actually uses, so
    raising the variable changed nothing where it mattered.

    Measured 2026-08-05 on an unseen threaded-standoff brief: five attempts, every one
    stopped at 16380 of 16384 output tokens having emitted about 1,500 characters, reasoning
    having consumed the budget before any source was written. The provider's own error names
    the remedy -- raise max_tokens or lower thinking_level -- and this path could not take it.

    Read at CALL time, not import time, so a run that has already started can be given room.

    The default is unchanged and is still a ceiling rather than an expectation: settled
    authoring calls are observed around 4k total tokens, and headroom costs nothing unused.
    An unusable value falls back rather than failing a run that would otherwise have worked.
    """

    raw = os.environ.get(_AUTHORING_MAX_TOKENS_ENV)
    if raw is None:
        return CAD_AUTHORING_MAX_TOKENS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return CAD_AUTHORING_MAX_TOKENS
    return value if value > 0 else CAD_AUTHORING_MAX_TOKENS


class CompletionModel(Protocol):
    def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]: ...


Runner = Callable[..., CadResult]
ReferenceRunner = Callable[..., CadResult]
StlVerifier = Callable[..., Any]
RuleEvaluator = Callable[[Mapping[str, Any]], Sequence[Any]]
ZAITransport = Callable[[dict[str, Any]], dict[str, Any]]


def _without_zai_thinking(transport: ZAITransport) -> ZAITransport:
    """Disable hidden reasoning so the token budget is available for source."""

    def complete(request: dict[str, Any]) -> dict[str, Any]:
        body = json.loads(request["body"])
        body["thinking"] = {"type": "disabled"}
        return transport(
            {
                **request,
                "body": json.dumps(body, separators=(",", ":")).encode(),
            }
        )

    return complete


def _json_default(value: object) -> object:
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(
            value,
            sort_keys=True,
            indent=2,
            allow_nan=False,
            default=_json_default,
        )
        + "\n",
        encoding="utf-8",
    )


def _policy_repair_is_converging(
    failures: Sequence[tuple[str, str, str]],
) -> bool:
    """Return whether the recent bounded policy repairs advanced monotonically.

    Each tuple binds the authored source hash to the exact policy diagnostic
    hash and stable code. Repeated source, repeated diagnostic, A/B/A
    oscillation, and parse/framing errors all receive no budget extension.
    """

    if len(failures) < BASE_POLICY_ATTEMPTS:
        return False
    recent = failures[-BASE_POLICY_ATTEMPTS:]
    return (
        all(code not in _NON_CONVERGENCE_POLICY_CODES for _, _, code in recent)
        and len({source_sha256 for source_sha256, _, _ in recent})
        == BASE_POLICY_ATTEMPTS
        and len({diagnostic_sha256 for _, diagnostic_sha256, _ in recent})
        == BASE_POLICY_ATTEMPTS
    )


def _bounded_regular_file_sha256(path: Path) -> tuple[str, int]:
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    digest = hashlib.sha256()
    size = 0
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or not 0 < before.st_size <= MAX_RETAINED_CAD_ARTIFACT_BYTES
        ):
            raise OSError("CAD artifact is not a bounded regular file")
        while chunk := os.read(descriptor, 1024 * 1024):
            size += len(chunk)
            if size > MAX_RETAINED_CAD_ARTIFACT_BYTES:
                raise OSError("CAD artifact exceeds its retention byte bound")
            digest.update(chunk)
        after = os.fstat(descriptor)
        at_path = os.stat(path, follow_symlinks=False)
    finally:
        os.close(descriptor)
    if (
        not stat.S_ISREG(at_path.st_mode)
        or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        or (before.st_dev, before.st_ino, before.st_size)
        != (at_path.st_dev, at_path.st_ino, at_path.st_size)
        or size != before.st_size
    ):
        raise OSError("CAD artifact changed while it was hashed")
    return digest.hexdigest(), size


def _copy_bounded_regular_file(source: Path, destination: Path) -> None:
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(source, flags)
    copied = 0
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or not 0 < before.st_size <= MAX_RETAINED_CAD_ARTIFACT_BYTES
        ):
            raise OSError("contained CAD export is outside its byte bound")
        with destination.open("xb") as retained:
            while chunk := os.read(descriptor, 1024 * 1024):
                copied += len(chunk)
                if copied > MAX_RETAINED_CAD_ARTIFACT_BYTES:
                    raise OSError("contained CAD export exceeds its byte bound")
                retained.write(chunk)
            retained.flush()
            os.fsync(retained.fileno())
        after = os.fstat(descriptor)
        at_path = os.stat(source, follow_symlinks=False)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    finally:
        os.close(descriptor)
    if (
        not stat.S_ISREG(at_path.st_mode)
        or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
        != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        or (before.st_dev, before.st_ino, before.st_size)
        != (at_path.st_dev, at_path.st_ino, at_path.st_size)
        or copied != before.st_size
    ):
        destination.unlink(missing_ok=True)
        raise OSError("contained CAD export changed while it was retained")


def _model_id(model: CompletionModel) -> str:
    explicit = getattr(model, "model_id", None)
    if isinstance(explicit, str) and explicit:
        return explicit
    return "mock" if isinstance(model, MockModel) else type(model).__name__


def _new_run_dir(brief: PartBrief) -> Path:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    run_dir = brief.output_root / brief.brief_id / f"{timestamp}-{secrets.token_hex(4)}"
    run_dir.mkdir(parents=True, exist_ok=False)
    return run_dir.resolve()


def _cad_result_dict(result: CadResult) -> dict[str, Any]:
    return {
        "containment_backend": result.containment_backend,
        "error": result.error,
        "error_type": result.error_type,
        "facts": result.facts,
        "status": result.status,
        "traceback": result.traceback,
    }


def _public_containment_backend(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if (
        not normalized
        or "\x00" in normalized
        or len(normalized) > MAX_CONTAINMENT_BACKEND_CHARS
    ):
        return None
    return normalized


def _run_build_and_retain(
    *,
    runner: Runner,
    script_path: Path,
    brief: PartBrief,
    artifact_dir: Path,
    trust_mode: ExecutionTrustMode,
) -> CadResult:
    """Run in an external writable root, then retain verified export copies."""

    artifact_dir.mkdir()
    with tempfile.TemporaryDirectory(prefix="lattice-generation-build-") as temporary:
        staging_dir = Path(temporary).resolve()
        result = runner(
            script_path,
            dict(brief.parameters),
            staging_dir,
            name="part",
            hole_probes=[item.to_probe() for item in brief.fasteners],
            trust_mode=trust_mode,
        )
        if not result.ok:
            return result
        try:
            exports = result.facts["exports"]
            retained_exports = {}
            for kind, suffix in (("step", ".step"), ("stl", ".stl")):
                staged_path = Path(exports[kind])
                resolved = staged_path.resolve(strict=True)
                if (
                    staged_path.is_symlink()
                    or not resolved.is_file()
                    or resolved != staging_dir / f"part{suffix}"
                ):
                    raise OSError(f"invalid contained {kind} export path")
                retained_path = artifact_dir / f"part{suffix}"
                _copy_bounded_regular_file(resolved, retained_path)
                retained_exports[kind] = str(retained_path)
        except (KeyError, OSError, TypeError) as exc:
            return CadResult(
                status="protocol_error",
                error_type="ArtifactRetentionError",
                error=f"could not retain contained CAD exports: {exc}",
                containment_backend=result.containment_backend,
            )
        retained_facts = dict(result.facts)
        retained_facts["exports"] = retained_exports
        return CadResult(
            status=result.status,
            facts=retained_facts,
            error_type=result.error_type,
            error=result.error,
            traceback=result.traceback,
            containment_backend=result.containment_backend,
        )


def _finding_dict(finding: Any) -> dict[str, Any]:
    if hasattr(finding, "model_dump"):
        return finding.model_dump(mode="json")
    if isinstance(finding, Mapping):
        return dict(finding)
    raise TypeError("design-intent findings must be mappings or Pydantic models")


def _minimum_wall_fact(facts: Mapping[str, Any]) -> float | None:
    """Return the minimum wall the hard process rule should be judged against.

    A cad-result carries two facts that both mean "minimum wall", produced differently:

        `min_wall_mm_est` is a SAMPLE. `_estimate_min_wall` (driver.py:54) sweeps thin
        probe boxes on a 12x12 axis-aligned grid and reports the shortest connected solid
        run. Whatever falls between grid lines is not seen.

        `measured_geometry.facts.scalar_measurements.minimum_wall_thickness_mm` is a
        MEASUREMENT. `measure_wall_thickness_summary` (step_measurements.py:2630) probes
        face pairs and reports `wall_thickness_evidence_complete` to say whether it
        covered its scope.

    This fact feeds `design-intent-<process>-min-wall`, which is a hard rule: whichever
    number arrives here decides whether a part is refused for a thin wall. Measured
    2026-08-03 over the 544 retained cad-results, 416 carry a measurement whose evidence
    is complete, and the sample was used on every one of them. Against those 416 the
    recorded sample read materially low on 98 and materially high on 64 -- false refusals
    on one side, accepted thin walls on the other.

    So a completed measurement wins. An incomplete one does not: a minimum over a scope
    that was not covered has the same defect as the sample, and claiming otherwise would
    be the more confident of two guesses. Where no measurement completed -- 119 of the
    retained records, scope `incomplete_automatic_face_centers` -- the sample is the only
    fact available and is still better than going blind, because the rule skips itself
    entirely when the fact is missing (checker.py:130).
    """

    measured = facts.get("measured_geometry")
    if isinstance(measured, Mapping):
        measured_facts = measured.get("facts")
        if isinstance(measured_facts, Mapping):
            complete = measured_facts.get("wall_thickness_evidence_complete") is True
            scalars = measured_facts.get("scalar_measurements")
            if complete and isinstance(scalars, Mapping):
                thickness = scalars.get("minimum_wall_thickness_mm")
                if isinstance(thickness, (int, float)) and not isinstance(thickness, bool):
                    return float(thickness)

    estimate = facts.get("min_wall_mm_est")
    if isinstance(estimate, (int, float)) and not isinstance(estimate, bool):
        return float(estimate)
    return None


# A pattern of 64 bolt holes must not put 64 entries in every part record. Content
# addressing makes stored artifacts sensitive to size, and the placer needs the
# principal features rather than an inventory of every drilled hole.
_MAX_MATING_FEATURES = 8


def _mating_features_fact(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The measured axes a part can mate on: axis, centre and diameter per feature.

    WHY THIS EXISTS. Measured 2026-08-06 on V8 run 7: after interference feedback removed
    98.7% of overlaps, all four survivors were a wrist pin driven through a connecting
    rod. The executor had measured both parts and knew exactly why --

        connecting rod   hole axis [0,1,0]  centre [0,0,140]  dia 25.0
        wrist pin        cylinder axis [0,0,1]

    -- the bore runs along Y and the pin along Z, so a pose that does not rotate the pin
    crosses the rod at ninety degrees. Interference feedback cannot correct that: the fix
    is "align these two axes", a constraint rather than a nudge, and the retry loop
    converged with all four still overlapping.

    `measured_facts` is built from `reference_result.facts`, and that call returns bbox,
    obb, volume, solids and pose -- no holes. So the axes were measured on every part,
    written to disk, and dropped one boundary before the placer, which is this
    repository's named second bug class arriving at the placement problem.

    NOTHING IS RE-MEASURED HERE. The full measurement already ran; `minimum_wall_mm` and
    `hole_probes` are pulled from the same `cad_result.facts` a few lines below. Timing
    the alternative made the point: re-measuring a rod through `run_reference_step_facts`
    costs 7.21 s, which is 22 minutes across a 182-part engine, and it does not return
    holes anyway.

    Malformed entries are skipped rather than raised. This runs inside authoring, where a
    part IR that cannot be built is a part that cannot publish, and an enrichment must
    never refuse the record it decorates.
    """

    if not isinstance(facts, Mapping):
        return []
    measured = facts.get("measured_geometry")
    inner = measured.get("facts") if isinstance(measured, Mapping) else None
    if not isinstance(inner, Mapping):
        return []

    candidates: list[dict[str, Any]] = []
    for kind, key in (("bore", "holes"), ("cylinder", "cylindrical_surfaces")):
        entries = inner.get(key)
        if not isinstance(entries, (list, tuple)):
            continue
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            axis = entry.get("axis")
            if not isinstance(axis, (list, tuple)) or len(axis) != 3:
                continue
            try:
                direction = [float(value) for value in axis]
                diameter = float(entry.get("diameter_mm"))
            except (TypeError, ValueError):
                continue
            if not all(math.isfinite(value) for value in (*direction, diameter)):
                continue
            feature: dict[str, Any] = {
                "axis": direction,
                "diameter_mm": diameter,
                "kind": kind,
            }
            centre = entry.get("center_mm")
            if isinstance(centre, (list, tuple)) and len(centre) == 3:
                try:
                    point = [float(value) for value in centre]
                except (TypeError, ValueError):
                    point = []
                if point and all(math.isfinite(value) for value in point):
                    feature["center_mm"] = point
            candidates.append(feature)

    # Largest first when trimming. A 6 mm bolt hole is not what a part mates on, and
    # dropping a rod's 55 mm big end while keeping a bolt hole would make the bound
    # actively harmful rather than merely lossy.
    candidates.sort(key=lambda item: item["diameter_mm"], reverse=True)
    return candidates[:_MAX_MATING_FEATURES]


def _bbox_facts(facts: Mapping[str, Any]) -> tuple[dict[str, float], list[str]]:
    failures: list[str] = []
    bbox = facts.get("bbox_mm")
    if not isinstance(bbox, Mapping):
        return {}, ["bounding box is missing"]
    minimum = bbox.get("min")
    maximum = bbox.get("max")
    if (
        not isinstance(minimum, (list, tuple))
        or not isinstance(maximum, (list, tuple))
        or len(minimum) != 3
        or len(maximum) != 3
    ):
        return {}, ["bounding box must contain three min and max coordinates"]
    extents: list[float] = []
    for axis, low, high in zip("xyz", minimum, maximum, strict=True):
        if (
            isinstance(low, bool)
            or isinstance(high, bool)
            or not isinstance(low, (int, float))
            or not isinstance(high, (int, float))
            or not math.isfinite(float(low))
            or not math.isfinite(float(high))
        ):
            failures.append(f"bounding box {axis} coordinates are not finite")
            continue
        extent = float(high) - float(low)
        if not 0.0 < extent <= MAX_BBOX_EXTENT_MM:
            failures.append(f"bounding box {axis} extent {extent} mm is outside sanity bounds")
        extents.append(extent)
    if failures or len(extents) != 3:
        return {}, failures
    return {
        "bbox_size_x_mm": extents[0],
        "bbox_size_y_mm": extents[1],
        "bbox_size_z_mm": extents[2],
    }, []


def evaluate_dimensional_assertions(
    brief: PartBrief, measured_facts: Mapping[str, Any]
) -> tuple[AssertionResult, ...]:
    results = []
    for assertion in brief.assertions:
        raw_actual = measured_facts.get(assertion.fact)
        actual = (
            float(raw_actual)
            if isinstance(raw_actual, (int, float))
            and not isinstance(raw_actual, bool)
            and math.isfinite(float(raw_actual))
            else None
        )
        if actual is None:
            passed = False
        elif assertion.operator == "within":
            passed = abs(actual - assertion.expected) <= assertion.tolerance
        elif assertion.operator == "minimum":
            passed = actual >= assertion.expected
        else:
            passed = actual <= assertion.expected
        message = (
            f"{assertion.fact} measured {actual!r}; expected {assertion.operator} "
            f"{assertion.expected} with tolerance {assertion.tolerance}"
        )
        results.append(
            AssertionResult(
                fact=assertion.fact,
                operator=assertion.operator,
                expected=assertion.expected,
                actual=actual,
                tolerance=assertion.tolerance,
                passed=passed,
                message=message,
            )
        )
    return tuple(results)


class GenerationLoop:
    """Dependency-injectable engine safe for repeated calls in one process."""

    def __init__(
        self,
        *,
        model: CompletionModel,
        runner: Runner = run_part_script,
        reference_runner: ReferenceRunner = run_reference_step_facts,
        stl_verifier: StlVerifier = verify_stl_mesh,
        rule_evaluator: RuleEvaluator = evaluate_rules,
        admission_gate: RecipeAdmissionGate | None = None,
        few_shots: tuple[tuple[str, str], ...] | None = None,
        trust_mode: ExecutionTrustMode = "untrusted_recipe",
        admit_survivors: bool = True,
    ) -> None:
        if trust_mode not in _EXECUTION_TRUST_MODES:
            raise ValueError(f"unsupported generation-loop trust mode {trust_mode!r}")
        if not isinstance(admit_survivors, bool):
            raise TypeError("admit_survivors must be a boolean")
        if (
            trust_mode == "generated_cad"
            and getattr(model, "governed_generated_authoring_version", None) != 1
        ):
            raise TypeError(
                "generated-CAD mode requires governed authoring protocol v1"
            )
        if (
            trust_mode == "generated_cad"
            and getattr(model, "exact_source_output", None) is not True
        ):
            raise TypeError(
                "generated-CAD mode requires exact source output identity"
            )
        self._model = model
        self._runner = runner
        self._reference_runner = reference_runner
        self._stl_verifier = stl_verifier
        self._rule_evaluator = rule_evaluator
        self._admission_gate = admission_gate or RecipeAdmissionGate()
        self._trust_mode = trust_mode
        self._admit_survivors = admit_survivors
        # None means "pick examples per brief" (see generate_part). An explicit
        # override is still honoured verbatim so tests and callers can pin a set.
        if few_shots is not None and len(few_shots) != 3:
            raise ValueError("generation requires exactly three few-shot recipes")
        self._few_shots_override = few_shots

    @classmethod
    def from_environment(cls, *, model_id: str | None = None) -> GenerationLoop:
        selected_model = model_id or os.environ.get("LATTICE_GENERATION_MODEL", "glm-5.2")
        provider: CompletionModel
        if os.environ.get("ZAI_API_KEY"):
            provider = ZAIModel(
                model_id=selected_model,
                transport=_without_zai_thinking(ZAIModel._http_transport),
            )
        else:
            provider = MockModel()
        # All production completions cross Router.call_with_usage(), which is
        # the mandatory secret, durable-budget, and append-only-audit boundary.
        # Supplying a model directly to __init__ remains available for hermetic
        # dependency injection.
        router = Router(models={tier: provider for tier in ("cheap", "mid", "strong")})
        model = RoutedModel(
            router,
            task="cad_generation",
            model_id=_model_id(provider),
        )
        return cls(model=model)

    def _finish(
        self,
        *,
        brief: PartBrief,
        run_dir: Path,
        source: str | None,
        step_path: Path | None,
        stl_path: Path | None,
        measured_facts: dict[str, Any],
        verdict: Verdict,
        evidence: dict[str, Any],
        attempt_count: int,
        failure_reasons: list[str],
        recipe_id: str | None = None,
    ) -> PartResult:
        result = PartResult(
            brief_id=brief.brief_id,
            brief_hash=brief.brief_hash,
            model_id=_model_id(self._model),
            source=source,
            stl_path=stl_path,
            step_path=step_path,
            measured_facts=measured_facts,
            verdict=verdict,
            evidence=evidence,
            attempt_count=attempt_count,
            failure_reasons=tuple(failure_reasons),
            run_dir=run_dir,
            recipe_id=recipe_id,
        )
        _write_json(run_dir / "result.json", result.to_dict())
        return result

    def generate_part(
        self,
        part_brief: PartBrief,
        *,
        prior_failure: str = "",
    ) -> PartResult:
        """Generate, contain, measure, judge, retain, and optionally admit one part."""

        if not isinstance(part_brief, PartBrief):
            raise TypeError("part_brief must be a PartBrief")
        prior_failure = validated_prior_failure(prior_failure)
        brief = part_brief
        # Resolved once per brief, not per attempt: every attempt on one brief must
        # see the same examples, or a retry would be answering a different prompt
        # than the one that failed.
        few_shots = (
            self._few_shots_override
            if self._few_shots_override is not None
            else select_few_shot_recipes(brief)
        )
        if len(few_shots) != 3:
            raise ValueError("generation requires exactly three few-shot recipes")
        run_dir = _new_run_dir(brief)
        attempts_dir = run_dir / "attempts"
        attempts_dir.mkdir()
        _write_json(run_dir / "brief.json", brief.spec_dict())
        evidence: dict[str, Any] = {
            "attempts": [],
            "brief_path": str(run_dir / "brief.json"),
            "model_usage": [],
        }
        if prior_failure:
            evidence["prior_failure"] = {
                "characters": len(prior_failure),
                "sha256": hashlib.sha256(prior_failure.encode("utf-8")).hexdigest(),
            }
        source: str | None = None
        policy_feedback: str | None = None
        policy_failures: list[tuple[str, str, str]] = []
        failure_reasons: list[str] = []
        attempt_count = 0

        for attempt in range(1, MAX_POLICY_ATTEMPTS + 1):
            attempt_count = attempt
            attempt_dir = attempts_dir / f"attempt-{attempt:02d}"
            attempt_dir.mkdir()
            prompt = build_generation_prompt(
                brief,
                few_shots,
                policy_feedback=policy_feedback,
                prior_failure=prior_failure,
                extra_guidance=(
                    generated_cad_guidance()
                    if self._trust_mode == "generated_cad"
                    else ""
                ),
            )
            prompt_path = attempt_dir / "prompt.txt"
            response_path = attempt_dir / "response.txt"
            source_path = attempt_dir / "recipe.py"
            prompt_path.write_text(prompt, encoding="utf-8")
            attempt_evidence: dict[str, Any] = {
                "attempt": attempt,
                "prompt_path": str(prompt_path),
                "response_path": str(response_path),
                "source_path": str(source_path),
            }
            try:
                if isinstance(self._model, RoutedModel):
                    response, input_tokens, output_tokens, _cache_read_tokens = (
                        normalize_completion(
                            self._model.complete_at_attempt(
                                prompt,
                                max_tokens=cad_authoring_max_tokens(),
                                attempt=attempt - 1,
                            )
                        )
                    )
                else:
                    response, input_tokens, output_tokens, _cache_read_tokens = (
                        normalize_completion(
                            self._model.complete(
                                prompt, max_tokens=cad_authoring_max_tokens()
                            )
                        )
                    )
            except Exception as exc:
                failed_output = getattr(exc, "model_output", None)
                retained_output = ""
                retained_output_bytes = b""
                if isinstance(failed_output, str):
                    try:
                        candidate_bytes = failed_output.encode("utf-8")
                    except UnicodeEncodeError:
                        candidate_bytes = b""
                    if candidate_bytes and len(candidate_bytes) <= 4 * 1024 * 1024:
                        retained_output = failed_output
                        retained_output_bytes = candidate_bytes
                response_path.write_text(retained_output, encoding="utf-8")
                failure = f"model call failed: {type(exc).__name__}: {exc}"
                attempt_evidence.update(
                    {
                        "model_error": failure,
                        "model_output_retained": bool(retained_output),
                        "model_output_sha256": (
                            hashlib.sha256(retained_output_bytes).hexdigest()
                            if retained_output_bytes
                            else None
                        ),
                        "policy_passed": False,
                    }
                )
                evidence["attempts"].append(attempt_evidence)
                failure_reasons.append(failure)
                return self._finish(
                    brief=brief,
                    run_dir=run_dir,
                    source=None,
                    step_path=None,
                    stl_path=None,
                    measured_facts={},
                    verdict=Verdict.FAIL,
                    evidence=evidence,
                    attempt_count=attempt_count,
                    failure_reasons=failure_reasons,
                )
            response_path.write_text(response, encoding="utf-8")
            # Governed workspace adapters already return the exact source bytes
            # produced by a validated PatchBundle. Running the legacy fence/JSON
            # extractor again would create a second, unbound representation.
            normalized = (
                response
                if getattr(self._model, "exact_source_output", False)
                else normalize_model_output(response)
            )
            source_path.write_text(normalized, encoding="utf-8")
            source_sha256 = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
            attempt_evidence.update(
                {
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "source_sha256": source_sha256,
                }
            )
            if (
                isinstance(input_tokens, bool)
                or not isinstance(input_tokens, int)
                or input_tokens < 0
                or isinstance(output_tokens, bool)
                or not isinstance(output_tokens, int)
                or output_tokens < 0
            ):
                failure = "model call returned invalid token usage"
                attempt_evidence.update(
                    {"model_error": failure, "policy_passed": False}
                )
                evidence["attempts"].append(attempt_evidence)
                failure_reasons.append(failure)
                return self._finish(
                    brief=brief,
                    run_dir=run_dir,
                    source=None,
                    step_path=None,
                    stl_path=None,
                    measured_facts={},
                    verdict=Verdict.FAIL,
                    evidence=evidence,
                    attempt_count=attempt_count,
                    failure_reasons=failure_reasons,
                )
            evidence["model_usage"].append(
                {
                    "attempt": attempt,
                    "input_tokens": input_tokens,
                    "model_id": _model_id(self._model),
                    "output_tokens": output_tokens,
                    "purpose": "cad_generation",
                }
            )
            try:
                validate_source(normalized, policy="untrusted_recipe")
            except SourcePolicyError as exc:
                policy_feedback = str(exc)
                diagnostic_sha256 = hashlib.sha256(
                    policy_feedback.encode("utf-8")
                ).hexdigest()
                policy_failures.append(
                    (source_sha256, diagnostic_sha256, exc.code)
                )
                attempt_evidence.update(
                    {
                        "policy_diagnostic_sha256": diagnostic_sha256,
                        "policy_error": policy_feedback,
                        "policy_error_code": exc.code,
                        "policy_passed": False,
                    }
                )
                evidence["attempts"].append(attempt_evidence)
                if attempt < BASE_POLICY_ATTEMPTS:
                    continue
                if attempt < MAX_POLICY_ATTEMPTS and _policy_repair_is_converging(
                    policy_failures
                ):
                    evidence.setdefault("policy_budget_extensions", []).append(
                        {
                            "after_attempt": attempt,
                            "reason": (
                                "three consecutive attempts changed source and advanced "
                                "to distinct policy diagnostics"
                            ),
                        }
                    )
                    continue
                evidence["policy_stop_reason"] = (
                    "maximum_attempts_reached"
                    if attempt == MAX_POLICY_ATTEMPTS
                    else "repair_stalled_or_oscillating"
                )
                break
            source = normalized
            attempt_evidence["policy_passed"] = True
            evidence["attempts"].append(attempt_evidence)
            break

        if source is None:
            failure_reasons.append(
                f"source policy rejected all {attempt_count} model attempts"
            )
            evidence["policy_attempt_budget"] = {
                "base_attempts": BASE_POLICY_ATTEMPTS,
                "maximum_attempts": MAX_POLICY_ATTEMPTS,
            }
            evidence["policy_exhausted"] = True
            return self._finish(
                brief=brief,
                run_dir=run_dir,
                source=None,
                step_path=None,
                stl_path=None,
                measured_facts={},
                verdict=Verdict.FAIL,
                evidence=evidence,
                attempt_count=attempt_count,
                failure_reasons=failure_reasons,
            )

        script_path = attempts_dir / f"attempt-{attempt_count:02d}" / "recipe.py"
        cad_result = _run_build_and_retain(
            runner=self._runner,
            script_path=script_path,
            brief=brief,
            artifact_dir=run_dir / "artifacts",
            trust_mode=self._trust_mode,
        )
        evidence["containment_backend"] = _public_containment_backend(
            cad_result.containment_backend
        )
        _write_json(run_dir / "cad-result.json", _cad_result_dict(cad_result))
        evidence["cad_result_path"] = str(run_dir / "cad-result.json")
        if not cad_result.ok:
            failure_reasons.append(
                f"contained CAD execution failed ({cad_result.status}/{cad_result.error_type}): "
                f"{cad_result.error}"
            )
            # The contained child still rejects the recipe and returns no artifact.
            # This exact runtime-proven construction failure is author-fixable, so
            # route its diagnostic through the bounded deterministic repair loop.
            verdict = (
                Verdict.REPAIRABLE
                if cad_result.error_type
                == CADQUERY_EMPTY_BOOLEAN_OPERAND_ERROR_TYPE
                else Verdict.FAIL
            )
            return self._finish(
                brief=brief,
                run_dir=run_dir,
                source=source,
                step_path=None,
                stl_path=None,
                measured_facts={},
                verdict=verdict,
                evidence=evidence,
                attempt_count=attempt_count,
                failure_reasons=failure_reasons,
            )

        exports = cad_result.facts.get("exports", {})
        step_path = Path(exports.get("step", ""))
        stl_path = Path(exports.get("stl", ""))
        if not step_path.is_file() or not stl_path.is_file():
            failure_reasons.append("contained CAD result omitted retained STEP or STL artifacts")
            return self._finish(
                brief=brief,
                run_dir=run_dir,
                source=source,
                step_path=step_path if step_path.is_file() else None,
                stl_path=stl_path if stl_path.is_file() else None,
                measured_facts={},
                verdict=Verdict.FAIL,
                evidence=evidence,
                attempt_count=attempt_count,
                failure_reasons=failure_reasons,
            )

        try:
            step_sha256, step_size = _bounded_regular_file_sha256(step_path)
        except OSError as exc:
            failure_reasons.append(f"retained STEP artifact is invalid: {exc}")
            return self._finish(
                brief=brief,
                run_dir=run_dir,
                source=source,
                step_path=step_path,
                stl_path=stl_path,
                measured_facts={},
                verdict=Verdict.FAIL,
                evidence=evidence,
                attempt_count=attempt_count,
                failure_reasons=failure_reasons,
            )
        reference_result = self._reference_runner(
            step_path,
            artifact_id=f"inp-{brief.brief_hash[:16]}",
            expected_sha256=step_sha256,
            expected_size_bytes=step_size,
            source_datum_id="frm-generated-part",
            target_frame_id="frm-measurement",
            transform_id="xf-generated-to-measurement",
            translation_mm=(0.0, 0.0, 0.0),
            rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
        )
        _write_json(run_dir / "reference-measurement.json", _cad_result_dict(reference_result))
        evidence["reference_measurement_path"] = str(
            run_dir / "reference-measurement.json"
        )
        if not reference_result.ok:
            failure_reasons.append(
                "contained import-only STEP measurement failed "
                f"({reference_result.status}/{reference_result.error_type}): "
                f"{reference_result.error}"
            )
            return self._finish(
                brief=brief,
                run_dir=run_dir,
                source=source,
                step_path=step_path,
                stl_path=stl_path,
                measured_facts={},
                verdict=Verdict.FAIL,
                evidence=evidence,
                attempt_count=attempt_count,
                failure_reasons=failure_reasons,
            )

        measured_facts = dict(reference_result.facts)
        bbox_scalars, structural_failures = _bbox_facts(measured_facts)
        measured_facts.update(bbox_scalars)
        measured_facts["minimum_wall_mm"] = _minimum_wall_fact(cad_result.facts)
        measured_facts["process"] = brief.process
        measured_facts["process_source"] = brief.process_source
        measured_facts["process_evidence"] = list(brief.process_evidence)
        measured_facts["fastener_clearance_holes"] = [
            {
                "diameter_mm": item.diameter_mm,
                "fit": item.fit,
                "id": item.id,
                "size": item.size,
            }
            for item in brief.fasteners
        ]
        measured_facts["hole_probes"] = cad_result.facts.get("hole_probes", [])
        # Read from `cad_result.facts` for the same reason `minimum_wall_mm` above is:
        # `reference_result.facts` carries bbox, obb, volume and pose, and the mating
        # axes are only in the full measurement. Without this they are measured on every
        # part and dropped one boundary before the placer, which cannot orient a part
        # from three box dimensions.
        measured_facts["mating_features"] = _mating_features_fact(cad_result.facts)

        solid_count = measured_facts.get("solid_count")
        volume = measured_facts.get("volume_mm3")
        max_bodies = (
            MAX_GENERATED_CAD_BODIES
            if self._trust_mode == "generated_cad"
            else 1
        )
        if (
            measured_facts.get("is_valid") is not True
            or isinstance(solid_count, bool)
            or not isinstance(solid_count, int)
            or not 1 <= solid_count <= max_bodies
        ):
            structural_failures.append(
                "geometry is not one valid watertight CAD solid"
                if max_bodies == 1
                else "geometry is not a bounded set of valid watertight CAD solids"
            )
        if (
            isinstance(volume, bool)
            or not isinstance(volume, (int, float))
            or not math.isfinite(float(volume))
            or float(volume) <= 0.0
        ):
            structural_failures.append("geometry volume is not finite and positive")

        repairable_mesh_failure = False
        try:
            stl_measurement = self._stl_verifier(
                stl_path,
                expected_volume_mm3=volume,
            )
        except (StlVerificationError, ValueError, OSError) as exc:
            diagnostic = diagnose_cadquery_exception(exc, None)
            if diagnostic is None:
                structural_failures.append(
                    f"STL watertight verification failed: {exc}"
                )
            else:
                error_type, error = diagnostic
                structural_failures.append(
                    f"STL watertight verification failed ({error_type}): {error}"
                )
                # This is measured invalid geometry, but it is also a precise,
                # source-author-fixable Boolean construction defect. Keep the
                # check strict while admitting it to the bounded repair loop.
                repairable_mesh_failure = True
        else:
            stl_metadata = (
                stl_measurement.as_metadata()
                if hasattr(stl_measurement, "as_metadata")
                else dict(stl_measurement)
            )
            measured_facts["stl_mesh"] = stl_metadata

        assertion_results = evaluate_dimensional_assertions(brief, measured_facts)
        assertion_payload = [item.to_dict() for item in assertion_results]
        _write_json(run_dir / "dimensional-assertions.json", assertion_payload)
        evidence["dimensional_assertions_path"] = str(
            run_dir / "dimensional-assertions.json"
        )

        specification_failures = [
            item.message for item in assertion_results if not item.passed
        ]
        probes = measured_facts["hole_probes"]
        if not isinstance(probes, list) or len(probes) != len(brief.fasteners):
            specification_failures.append("fastener probe results do not match the brief")
        else:
            for probe in probes:
                if (
                    not isinstance(probe, Mapping)
                    or probe.get("clear") is not True
                    or probe.get("has_wall") is not True
                    or probe.get("error") is not None
                ):
                    probe_id = probe.get("id") if isinstance(probe, Mapping) else "unknown"
                    specification_failures.append(
                        f"fastener hole probe {probe_id!r} did not prove a clear supported bore"
                    )

        findings = [_finding_dict(item) for item in self._rule_evaluator(measured_facts)]
        _write_json(run_dir / "design-intent.json", findings)
        evidence["design_intent_path"] = str(run_dir / "design-intent.json")
        for finding in findings:
            if finding.get("severity") == "hard" and finding.get("status") == "fail":
                # CARRY THE RULE'S OWN REMEDY, NOT ONLY ITS COMPLAINT.
                #
                # Every failing rule computes a `suggested_fix` -- all 12 shipped
                # rules define one -- and it was dropped here. Measured 2026-07-31: a
                # part failed `design-intent-cnc-min-wall` three times with a
                # byte-identical wall, because the author was told what was wrong and
                # never what would satisfy the rule, while the remedy sat one field
                # away.
                #
                # Appended AFTER the check id so the id stays the leading token:
                # failure classification anchors on the "design intent
                # design-intent-" prefix precisely because rule prose is unreliable,
                # and remedy prose is prose too ("...provide 50 mm of handling
                # clearance" would otherwise read as an interference failure).
                remedy = str(finding.get("suggested_fix") or "").strip()
                specification_failures.append(
                    f"design intent {finding.get('check')}: {finding.get('message')}"
                    + (f"; suggested fix: {remedy}" if remedy else "")
                )

        _write_json(run_dir / "measured-facts.json", measured_facts)
        evidence["measured_facts_path"] = str(run_dir / "measured-facts.json")
        evidence["step_sha256"] = step_sha256
        try:
            evidence["stl_sha256"], _stl_size = _bounded_regular_file_sha256(stl_path)
        except OSError as exc:
            structural_failures.append(f"retained STL artifact is invalid: {exc}")

        if structural_failures:
            failure_reasons.extend(structural_failures)
            verdict = (
                Verdict.REPAIRABLE
                if repairable_mesh_failure and len(structural_failures) == 1
                else Verdict.FAIL
            )
        elif specification_failures:
            failure_reasons.extend(specification_failures)
            verdict = Verdict.REPAIRABLE
        else:
            verdict = Verdict.PASS

        recipe_id: str | None = None
        if verdict is Verdict.PASS and self._admit_survivors:
            database_path = brief.recipe_db_path or (brief.output_root / "recipes.db")
            try:
                recipe_id, admission_evidence = admit_survivor(
                    brief=brief,
                    source=source,
                    model_id=_model_id(self._model),
                    measured_facts=measured_facts,
                    step_path=step_path,
                    gate=self._admission_gate,
                    database_path=database_path,
                    evidence_dir=run_dir / "proof",
                )
            except Exception as exc:
                admission_evidence = {
                    "admitted": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
                failure_reasons.append(
                    f"survivor admission failed: {type(exc).__name__}: {exc}"
                )
                verdict = Verdict.FAIL
            else:
                if not admission_evidence.get("admitted"):
                    failure_reasons.append(
                        "survivor admission gate rejected: "
                        + ", ".join(admission_evidence.get("reasons", []))
                    )
                    verdict = Verdict.FAIL
            _write_json(run_dir / "admission.json", admission_evidence)
            evidence["admission_path"] = str(run_dir / "admission.json")
        elif verdict is Verdict.PASS:
            admission_evidence = {
                "admitted": False,
                "reason": "automatic survivor admission disabled by caller",
                "skipped": True,
            }
            _write_json(run_dir / "admission.json", admission_evidence)
            evidence["admission_path"] = str(run_dir / "admission.json")

        return self._finish(
            brief=brief,
            run_dir=run_dir,
            source=source,
            step_path=step_path,
            stl_path=stl_path,
            measured_facts=measured_facts,
            verdict=verdict,
            evidence=evidence,
            attempt_count=attempt_count,
            failure_reasons=failure_reasons,
            recipe_id=recipe_id,
        )


def generate_part(part_brief: PartBrief) -> PartResult:
    """Public one-shot API; no process-global model, ledger, or run state."""

    return GenerationLoop.from_environment().generate_part(part_brief)
