"""Generated-CAD fallback adapter for unrecipe'd assembly components."""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from agent_orchestrator.generated_cad import (
    GeneratedCadExecutionError,
    GeneratedCadExecutor,
    GeneratedCadRequest,
)
from agent_orchestrator.verification_adapters import (
    ArtifactMeasurementRunner,
    ArtifactViewportCapture,
    build_vision_inspector,
)
from engineering_workspaces.artifacts import (
    ArtifactRef,
    ContentAddressedArtifactStore,
)
from generation_loop import PartBrief, PartResult, Verdict
from model_router.router import Ledger, Router

_GENERATED_CAD_ATTEMPTS = 5
_DEFAULT_TIMEOUT_SECONDS = 280.0
_MAX_FEEDBACK_CHARS = 1_900


class _Executor(Protocol):
    def execute(
        self,
        payload: Mapping[str, Any],
        *,
        generation: str,
        execution_id: str,
        prior_failure: str,
        deadline: float,
    ) -> dict[str, Any]: ...


ExecutorFactory = Callable[
    [PartBrief, Path],
    tuple[_Executor, ContentAddressedArtifactStore],
]


def _timeout_seconds() -> float:
    raw = os.environ.get("LATTICE_ASSEMBLY_GENERATED_CAD_TIMEOUT_SECONDS")
    if raw is None:
        return _DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("generated-CAD timeout must be numeric") from exc
    if not math.isfinite(value) or not 1.0 <= value <= 1_800.0:
        raise ValueError("generated-CAD timeout must be between 1 and 1800 seconds")
    return value


def _default_executor_factory(
    brief: PartBrief,
    root: Path,
) -> tuple[_Executor, ContentAddressedArtifactStore]:
    artifact_store = ContentAddressedArtifactStore(root / "published")
    router = Router(ledger=Ledger(path=root / "model-budget.json"))
    adapters: dict[str, Any] = {}
    if os.environ.get("ZAI_API_KEY"):
        adapters = {
            "verification_capture": ArtifactViewportCapture(),
            "verification_inspector": build_vision_inspector(),
            "verification_measurements": ArtifactMeasurementRunner(),
        }
    executor = GeneratedCadExecutor(
        root / "executor",
        artifact_store=artifact_store,
        router=router,
        **adapters,
    )
    return executor, artifact_store


def _request_text(brief: PartBrief) -> str:
    text = brief.description.strip()
    bbox: list[float] = []
    for axis in "xyz":
        assertion = next(
            (
                item
                for item in brief.assertions
                if item.fact == f"bbox_size_{axis}_mm"
                and item.operator == "within"
            ),
            None,
        )
        if assertion is None:
            bbox = []
            break
        bbox.append(float(assertion.expected))
    parsed = GeneratedCadRequest.from_text(text)
    if parsed.overall_size_mm is None and len(bbox) == 3:
        text = (
            f"{text.rstrip('.')} — overall {bbox[0]:g} x {bbox[1]:g} x "
            f"{bbox[2]:g} mm."
        )
    return text


def _artifact_ref(value: Mapping[str, Any]) -> ArtifactRef:
    return ArtifactRef(
        id=str(value["id"]),
        kind=str(value["kind"]),
        media_type=str(value["media_type"]),
        sha256=str(value["sha256"]),
        size_bytes=int(value["size_bytes"]),
        generation=str(value["generation"]),
    )


def _method_classes(value: object) -> tuple[str, ...]:
    found: set[str] = set()

    def visit(item: object) -> None:
        if isinstance(item, Mapping):
            method = item.get("method_class")
            if isinstance(method, str) and method:
                found.add(method)
            for child in item.values():
                visit(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                visit(child)

    visit(value)
    return tuple(sorted(found))


def _model_id(output: Mapping[str, Any]) -> str:
    provenance = output.get("execution_provenance")
    if not isinstance(provenance, Mapping):
        return "generated-cad"
    usage = provenance.get("model_usage")
    if isinstance(usage, list):
        for item in reversed(usage):
            if isinstance(item, Mapping) and isinstance(item.get("model_id"), str):
                return str(item["model_id"])
    return "generated-cad"


def _failure_result(
    brief: PartBrief,
    *,
    root: Path,
    attempt_count: int,
    reasons: list[str],
    reports: list[dict[str, Any]],
    model_usage: list[dict[str, Any]],
) -> PartResult:
    return PartResult(
        brief_id=brief.brief_id,
        brief_hash=brief.brief_hash,
        model_id="generated-cad",
        source=None,
        stl_path=None,
        step_path=None,
        measured_facts={},
        verdict=Verdict.FAIL,
        evidence={
            "generation_method": "generated_cad_authoring",
            "method_class": "generated_cad_authoring",
            "generated_cad": {
                "attempt_reports": reports,
                "model_usage": model_usage,
            },
        },
        attempt_count=attempt_count,
        failure_reasons=tuple(reasons),
        run_dir=root,
    )


def _convert_result(
    brief: PartBrief,
    *,
    root: Path,
    output: Mapping[str, Any],
    references: list[Any],
    artifact_store: ContentAddressedArtifactStore,
    attempt_count: int,
    reasons: list[str],
) -> PartResult:
    retained: dict[str, dict[str, Any]] = {}
    refs: list[dict[str, Any]] = []
    for raw in references:
        if not isinstance(raw, Mapping):
            continue
        ref = _artifact_ref(raw)
        resolved = artifact_store.resolve(
            ref.id,
            expected_sha256=ref.sha256,
            generation=ref.generation,
        )
        mapping = ref.to_mapping()
        refs.append(dict(mapping))
        if ref.kind in retained:
            raise ValueError(f"generated-CAD returned duplicate {ref.kind} artifacts")
        retained[ref.kind] = {**mapping, "path": str(resolved.path)}
    required = {"construction_record", "part_ir", "script", "step", "stl"}
    if not required.issubset(retained):
        missing = sorted(required - set(retained))
        raise ValueError(f"generated-CAD omitted required artifacts: {missing}")

    part_ir_ref = _artifact_ref(retained["part_ir"])
    script_ref = _artifact_ref(retained["script"])
    manifest = json.loads(artifact_store.read_bytes(part_ir_ref))
    source = artifact_store.read_bytes(script_ref).decode("utf-8")
    if not isinstance(manifest, Mapping) or not isinstance(
        manifest.get("measured_facts"), Mapping
    ):
        raise ValueError("generated-CAD part manifest has no measured facts")
    verification_report = output.get("verification_report")
    method_classes = _method_classes(verification_report)
    verdict = Verdict(str(manifest.get("verdict", "FAIL")))
    return PartResult(
        brief_id=brief.brief_id,
        brief_hash=brief.brief_hash,
        model_id=_model_id(output),
        source=source,
        stl_path=Path(str(retained["stl"]["path"])),
        step_path=Path(str(retained["step"]["path"])),
        measured_facts=dict(manifest["measured_facts"]),
        verdict=verdict,
        evidence={
            "generation_method": "generated_cad_authoring",
            "method_class": "generated_cad_authoring",
            "verification_method_classes": list(method_classes),
            "generated_cad": {
                "artifact_refs": refs,
                "manifest": dict(manifest),
                "output": dict(output),
                "retained_artifacts": retained,
            },
        },
        attempt_count=attempt_count,
        failure_reasons=tuple(reasons),
        run_dir=root,
    )


def generate_part_with_generated_cad(
    brief: PartBrief,
    *,
    executor_factory: ExecutorFactory = _default_executor_factory,
    monotonic: Callable[[], float] = time.monotonic,
    max_attempts: int = _GENERATED_CAD_ATTEMPTS,
) -> PartResult:
    """Author and independently verify one unrecipe'd component, or fail closed."""

    if not isinstance(brief, PartBrief):
        raise TypeError("generated-CAD fallback requires a PartBrief")
    if isinstance(max_attempts, bool) or not 1 <= max_attempts <= 10:
        raise ValueError("generated-CAD attempts must be between 1 and 10")
    root = (brief.output_root / "generated-cad" / brief.brief_id).resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        request = GeneratedCadRequest.from_text(_request_text(brief))
        executor, artifact_store = executor_factory(brief, root)
        timeout = _timeout_seconds()
    except Exception as exc:
        return _failure_result(
            brief,
            root=root,
            attempt_count=0,
            reasons=[
                "generated-CAD fallback could not be initialized: "
                f"{type(exc).__name__}: {exc}"
            ],
            reports=[],
            model_usage=[],
        )

    deadline = monotonic() + timeout
    prior_failure = ""
    reasons: list[str] = []
    reports: list[dict[str, Any]] = []
    failed_usage: list[dict[str, Any]] = []
    result: dict[str, Any] | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            result = executor.execute(
                request.to_payload(),
                generation=f"{brief.brief_id}-a{attempt}",
                execution_id=f"composer-{brief.brief_id}-a{attempt}",
                prior_failure=prior_failure,
                deadline=deadline,
            )
            break
        except GeneratedCadExecutionError as exc:
            reason = str(exc).replace("\x00", "")[:_MAX_FEEDBACK_CHARS]
            reasons.append(reason or type(exc).__name__)
            prior_failure = reason
            failed_usage.extend(item.to_dict() for item in exc.model_usage)
            if exc.verification_report is not None:
                reports.append(dict(exc.verification_report))
        except Exception as exc:
            reasons.append(f"{type(exc).__name__}: {str(exc)[:_MAX_FEEDBACK_CHARS]}")
            break

    if result is None:
        return _failure_result(
            brief,
            root=root,
            attempt_count=min(max_attempts, max(1, len(reasons))),
            reasons=reasons or ["generated-CAD fallback returned no result"],
            reports=reports,
            model_usage=failed_usage,
        )

    output = result.get("output")
    references = result.get("artifacts")
    if not isinstance(output, Mapping) or not isinstance(references, list):
        return _failure_result(
            brief,
            root=root,
            attempt_count=max(1, len(reasons) + 1),
            reasons=["generated-CAD fallback returned an invalid result envelope"],
            reports=reports,
            model_usage=failed_usage,
        )

    attempt_count = max(1, len(reasons) + 1)
    try:
        return _convert_result(
            brief,
            root=root,
            output=output,
            references=references,
            artifact_store=artifact_store,
            attempt_count=attempt_count,
            reasons=reasons,
        )
    except Exception as exc:
        return _failure_result(
            brief,
            root=root,
            attempt_count=attempt_count,
            reasons=[
                "generated-CAD retained evidence failed closed: "
                f"{type(exc).__name__}: {str(exc)[:_MAX_FEEDBACK_CHARS]}"
            ],
            reports=reports,
            model_usage=failed_usage,
        )


__all__ = ["generate_part_with_generated_cad"]
