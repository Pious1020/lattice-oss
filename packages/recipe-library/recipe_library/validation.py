"""CadQuery execution gate for externally sourced recipe candidates."""

from __future__ import annotations

import math
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from cad_runner.runner import CadResult, run_part_script


MAX_BUILD_SECONDS = 2.0
CALIBRATION_TIMEOUT_SECONDS = 10
CALIBRATION_BUILD_RESERVE_SECONDS = 0.05
# Keep the fallback credit below one second so a three-second observed run
# remains strictly beyond the two-second build boundary.
MAX_CALIBRATED_OVERHEAD_SECONDS = 0.95
RUNNER_JITTER_SECONDS = 0.25
# The known contained runner has a substantial process startup/export floor.
# Its allowance is still fixed and finite: calibration can measure less than
# this value, but one noisy sample can never increase the admission credit.
MAX_CONTAINED_RUNNER_OVERHEAD_SECONDS = MAX_BUILD_SECONDS + RUNNER_JITTER_SECONDS
_BUILD_SECONDS_FACT_KEYS = ("build_seconds", "build_time_seconds")
_CALIBRATION_SOURCE = """\
import cadquery as cq

def build(params):
    return cq.Workplane("XY").box(1, 1, 1)
"""


class Runner(Protocol):
    def __call__(
        self,
        script: str | Path,
        params: dict[str, Any],
        out_dir: str | Path,
        name: str = "part",
        hole_probes: list[dict[str, Any]] | None = None,
        timeout_s: int = 120,
        *,
        trust_mode: str = "untrusted_recipe",
    ) -> CadResult: ...


class _RunnerFactsError(ValueError):
    """Raised when cad-runner returns facts that are unsafe to interpret."""


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Stable ingestion decision derived from one cad-runner execution."""

    accepted: bool
    status: str
    elapsed_seconds: float
    estimated_build_seconds: float = 0.0
    error_type: str | None = None
    error: str | None = None
    facts: Mapping[str, Any] = field(default_factory=dict)


class CadQueryValidator:
    """Screen candidate scripts without ever claiming semantic acceptance."""

    def __init__(
        self,
        *,
        timeout_seconds: float = MAX_BUILD_SECONDS,
        runner: Runner = run_part_script,
        clock: Callable[[], float] = time.monotonic,
        calibrate_runner_overhead: bool | None = None,
    ) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(float(timeout_seconds))
            or not 0 < float(timeout_seconds) <= MAX_BUILD_SECONDS
        ):
            raise ValueError(f"timeout_seconds must be in (0, {MAX_BUILD_SECONDS}]")
        self._timeout_seconds = float(timeout_seconds)
        self._runner = runner
        self._uses_production_runner = runner is run_part_script
        self._clock = clock
        self._max_runner_overhead_seconds = (
            MAX_CONTAINED_RUNNER_OVERHEAD_SECONDS
            if runner is run_part_script
            else MAX_CALIBRATED_OVERHEAD_SECONDS
        )
        if calibrate_runner_overhead is not None and not isinstance(
            calibrate_runner_overhead, bool
        ):
            raise TypeError("calibrate_runner_overhead must be boolean or None")
        should_calibrate = (
            runner is run_part_script
            if calibrate_runner_overhead is None
            else calibrate_runner_overhead
        )
        self._runner_overhead_seconds: float | None = None if should_calibrate else 0.0
        self._calibration_failure: ValidationResult | None = None

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    @property
    def uses_production_runner(self) -> bool:
        """Whether validation calls the exact production ``run_part_script`` adapter."""

        return self._uses_production_runner

    @property
    def runner_overhead_seconds(self) -> float | None:
        """Measured contained-runner baseline, or ``None`` before first use."""

        return self._runner_overhead_seconds

    def validate(
        self,
        source_code: str,
        parameters: Mapping[str, Any] | None = None,
        candidate_id: str | None = None,
    ) -> ValidationResult:
        """Return a screening result; semantic acceptance is never inferred here."""

        if not isinstance(source_code, str) or not source_code.strip():
            return ValidationResult(
                accepted=False,
                status="syntax_error",
                elapsed_seconds=0.0,
                error_type="EmptySource",
                error="candidate source must be a non-empty string",
            )
        try:
            compile(source_code, "<text-to-cadquery-candidate>", "exec", dont_inherit=True)
        except (SyntaxError, ValueError, TypeError) as exc:
            return ValidationResult(
                accepted=False,
                status="syntax_error",
                elapsed_seconds=0.0,
                error_type=type(exc).__name__,
                error=str(exc),
            )

        try:
            runner_parameters = dict(parameters or {})
        except (TypeError, ValueError) as exc:
            return ValidationResult(
                accepted=False,
                status="invalid_parameters",
                elapsed_seconds=0.0,
                error_type=type(exc).__name__,
                error=str(exc),
            )

        overhead = self._ensure_runner_overhead()
        if isinstance(overhead, ValidationResult):
            return overhead
        runner_timeout = max(
            1,
            math.ceil(
                self._timeout_seconds
                + overhead
                + (RUNNER_JITTER_SECONDS if overhead > 0 else 0.0)
            ),
        )
        result, elapsed, runner_error = self._run_once(
            source_code,
            runner_parameters,
            _safe_output_name(candidate_id),
            timeout_s=runner_timeout,
        )
        estimated_build = max(0.0, elapsed - overhead)
        if runner_error is not None:
            return ValidationResult(
                accepted=False,
                status="runner_error",
                elapsed_seconds=elapsed,
                estimated_build_seconds=estimated_build,
                error_type=type(runner_error).__name__,
                error=str(runner_error),
            )

        if not isinstance(result, CadResult):
            return ValidationResult(
                accepted=False,
                status="invalid_runner_result",
                elapsed_seconds=elapsed,
                estimated_build_seconds=estimated_build,
                error_type="InvalidRunnerResult",
                error="cad-runner did not return a CadResult",
            )
        try:
            facts = _normalize_runner_facts(result.facts)
            reported_build = _reported_build_seconds(
                facts,
                # Child-side timing is an admission fact for successful
                # production executions. A failed runner can legitimately
                # stop before the build phase emits facts; preserve that
                # runner failure instead of masking it as a protocol error.
                require_build_seconds=self._uses_production_runner and result.ok,
            )
        except _RunnerFactsError as exc:
            return ValidationResult(
                accepted=False,
                status="invalid_runner_result",
                elapsed_seconds=elapsed,
                estimated_build_seconds=estimated_build,
                error_type="InvalidRunnerFacts",
                error=str(exc),
            )
        if "build_seconds" not in facts:
            # Injected runners without an authoritative child-side build
            # measurement receive no calibration credit. Their raw wall-clock
            # duration is the only safe bound available for admission. Keep a
            # validated legacy timing fact as an additional lower bound only.
            estimated_build = max(elapsed, reported_build or 0.0)
        elif self._uses_production_runner:
            # The exact contained driver measures only ``build(params)`` in the
            # child. Sandbox startup, export, and host probe latency are not CAD
            # build time and can vary by seconds on a loaded machine.
            assert reported_build is not None
            estimated_build = reported_build
        else:
            # A runner-side measurement excludes parent-process startup/export
            # overhead, but injected runners are not an authoritative protocol.
            estimated_build = max(estimated_build, reported_build)
        if estimated_build > self._timeout_seconds or result.status == "timeout":
            return ValidationResult(
                accepted=False,
                status="timeout",
                elapsed_seconds=elapsed,
                estimated_build_seconds=estimated_build,
                error_type=result.error_type or "BuildTimeout",
                error=result.error or (
                    f"candidate exceeded the {self._timeout_seconds:.1f}s build limit"
                ),
                facts=facts,
            )
        if not result.ok:
            return ValidationResult(
                accepted=False,
                status=result.status,
                elapsed_seconds=elapsed,
                estimated_build_seconds=estimated_build,
                error_type=result.error_type,
                error=result.error,
                facts=facts,
            )
        solid_count = facts.get("solid_count")
        volume = facts.get("volume_mm3")
        if (
            type(solid_count) is not int
            or solid_count < 1
            or facts.get("is_valid") is not True
            or not _is_positive_finite_number(volume)
        ):
            return ValidationResult(
                accepted=False,
                status="invalid_shape",
                elapsed_seconds=elapsed,
                estimated_build_seconds=estimated_build,
                error_type="InvalidShapeFacts",
                error="cad-runner did not return a positive valid CadQuery solid",
                facts=facts,
            )
        return ValidationResult(
            accepted=False,
            status="semantic_verification_required",
            elapsed_seconds=elapsed,
            estimated_build_seconds=estimated_build,
            error_type="CompleteVerificationRequired",
            error=(
                "compilation and positive solid facts are screening evidence only; "
                "recipe admission requires a proof-bound lattice.cad-verification/2 report"
            ),
            facts=facts,
        )

    def _ensure_runner_overhead(self) -> float | ValidationResult:
        if self._runner_overhead_seconds is not None:
            return self._runner_overhead_seconds
        if self._calibration_failure is not None:
            return self._calibration_failure
        result, elapsed, runner_error = self._run_once(
            _CALIBRATION_SOURCE,
            {},
            "calibration-cube",
            timeout_s=CALIBRATION_TIMEOUT_SECONDS,
        )
        if runner_error is not None:
            self._calibration_failure = ValidationResult(
                accepted=False,
                status="calibration_error",
                elapsed_seconds=elapsed,
                error_type=type(runner_error).__name__,
                error=str(runner_error),
            )
            return self._calibration_failure
        if not isinstance(result, CadResult):
            self._calibration_failure = ValidationResult(
                accepted=False,
                status="calibration_error",
                elapsed_seconds=elapsed,
                error_type="InvalidRunnerResult",
                error="cad-runner calibration did not return a CadResult",
            )
            return self._calibration_failure
        try:
            facts = _normalize_runner_facts(result.facts)
            calibration_build = _reported_build_seconds(
                facts,
                require_build_seconds=self._uses_production_runner,
            )
        except _RunnerFactsError as exc:
            self._calibration_failure = ValidationResult(
                accepted=False,
                status="calibration_error",
                elapsed_seconds=elapsed,
                error_type="InvalidRunnerFacts",
                error=str(exc),
            )
            return self._calibration_failure
        if not result.ok:
            self._calibration_failure = ValidationResult(
                accepted=False,
                status="calibration_error",
                elapsed_seconds=elapsed,
                error_type=result.error_type or "RunnerCalibrationFailed",
                error=result.error or "cad-runner baseline calibration failed",
                facts=facts,
            )
            return self._calibration_failure
        if calibration_build is None:
            calibration_build = CALIBRATION_BUILD_RESERVE_SECONDS
        # Calibration includes contained-runner startup/export work, but one
        # noisy sample must never create an unbounded timing credit for every
        # later candidate. The cap still tolerates the runner's known fixed
        # overhead while keeping the two-second build gate conservative.
        self._runner_overhead_seconds = min(
            self._max_runner_overhead_seconds,
            max(0.0, elapsed - calibration_build),
        )
        return self._runner_overhead_seconds

    def _run_once(
        self,
        source_code: str,
        parameters: dict[str, Any],
        safe_name: str,
        *,
        timeout_s: int,
    ) -> tuple[CadResult | None, float, Exception | None]:
        started = self._clock()
        try:
            with tempfile.TemporaryDirectory(prefix="lattice-recipe-validate-") as temporary:
                root = Path(temporary)
                script_path = root / "candidate.py"
                output_path = root / "output"
                script_path.write_text(source_code, encoding="utf-8")
                result = self._runner(
                    script_path,
                    parameters,
                    output_path,
                    name=safe_name,
                    timeout_s=timeout_s,
                    trust_mode="untrusted_recipe",
                )
        except Exception as exc:  # runner adapters must fail closed
            return None, max(0.0, self._clock() - started), exc
        return result, max(0.0, self._clock() - started), None


def _safe_output_name(candidate_id: str | None) -> str:
    if not candidate_id:
        return "candidate"
    compact = "".join(
        character if character.isascii() and character.isalnum() else "-"
        for character in str(candidate_id)
    ).strip("-")
    return (compact[:64] or "candidate")


def _reported_build_seconds(
    facts: Mapping[str, Any],
    *,
    require_build_seconds: bool = False,
) -> float | None:
    """Return validated runner-side build duration when available."""

    durations: list[float] = []
    for key in _BUILD_SECONDS_FACT_KEYS:
        if key not in facts:
            continue
        value = facts[key]
        if type(value) not in (int, float):
            raise _RunnerFactsError(f"cad-runner fact {key!r} must be a number")
        try:
            seconds = float(value)
        except (OverflowError, TypeError, ValueError) as exc:
            raise _RunnerFactsError(
                f"cad-runner fact {key!r} must be a finite non-negative number"
            ) from exc
        if not math.isfinite(seconds) or seconds < 0:
            raise _RunnerFactsError(
                f"cad-runner fact {key!r} must be a finite non-negative number"
            )
        durations.append(seconds)
    if require_build_seconds and "build_seconds" not in facts:
        raise _RunnerFactsError(
            "cad-runner facts must include a finite non-negative 'build_seconds'"
        )
    return max(durations) if durations else None


def _normalize_runner_facts(value: object) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise _RunnerFactsError("cad-runner facts must be a mapping")
    try:
        facts = dict(value)
    except Exception as exc:
        raise _RunnerFactsError("cad-runner facts mapping could not be copied") from exc
    if any(type(key) is not str for key in facts):
        raise _RunnerFactsError("cad-runner fact keys must be strings")
    return facts


def _is_positive_finite_number(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0


def validate_source(
    source_code: str,
    parameters: Mapping[str, Any] | None = None,
    *,
    candidate_id: str | None = None,
    validator: CadQueryValidator | None = None,
) -> ValidationResult:
    """Convenience entry point for one-off validation."""

    return (validator or CadQueryValidator()).validate(
        source_code,
        parameters,
        candidate_id,
    )


__all__ = [
    "CALIBRATION_BUILD_RESERVE_SECONDS",
    "CALIBRATION_TIMEOUT_SECONDS",
    "MAX_CALIBRATED_OVERHEAD_SECONDS",
    "MAX_BUILD_SECONDS",
    "MAX_CONTAINED_RUNNER_OVERHEAD_SECONDS",
    "CadQueryValidator",
    "ValidationResult",
    "validate_source",
]
