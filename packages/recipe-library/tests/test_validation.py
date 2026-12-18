from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from cad_runner.runner import CadResult
from recipe_library.validation import (
    MAX_CALIBRATED_OVERHEAD_SECONDS,
    CadQueryValidator,
    ValidationResult,
)


VALID_SOURCE = """\
import cadquery as cq

def build(params):
    return cq.Workplane("XY").box(1, 1, 1)
"""


def _successful_result() -> CadResult:
    return CadResult(
        status="ok",
        facts={"solid_count": 1, "volume_mm3": 1.0, "is_valid": True},
    )


class _ExplodingFacts(Mapping[str, Any]):
    def __getitem__(self, key: str) -> Any:
        raise RuntimeError("hostile facts lookup")

    def __iter__(self) -> Iterator[str]:
        raise RuntimeError("hostile facts iteration")

    def __len__(self) -> int:
        return 1


def _validate_cad_result(result: CadResult) -> ValidationResult:
    def runner(*args: object, **kwargs: object) -> CadResult:
        return result

    return CadQueryValidator(runner=runner).validate(VALID_SOURCE)


def test_validator_uses_untrusted_recipe_and_never_semantically_accepts_shape_facts() -> None:
    calls: list[dict[str, Any]] = []

    def runner(
        script: str | Path,
        params: dict[str, Any],
        out_dir: str | Path,
        name: str = "part",
        hole_probes: list[dict[str, Any]] | None = None,
        timeout_s: int = 120,
        *,
        trust_mode: str = "trusted_codegen",
    ) -> CadResult:
        calls.append(
            {
                "source": Path(script).read_text(encoding="utf-8"),
                "params": params,
                "out_dir": Path(out_dir),
                "name": name,
                "timeout_s": timeout_s,
                "trust_mode": trust_mode,
            }
        )
        return _successful_result()

    result = CadQueryValidator(runner=runner).validate(
        VALID_SOURCE,
        {"width": 4},
        "abc/123",
    )

    assert result.accepted is False
    assert result.status == "semantic_verification_required"
    assert result.error_type == "CompleteVerificationRequired"
    assert calls == [
        {
            "source": VALID_SOURCE,
            "params": {"width": 4},
            "out_dir": calls[0]["out_dir"],
            "name": "abc-123",
            "timeout_s": 2,
            "trust_mode": "untrusted_recipe",
        }
    ]


def test_validator_reports_exact_production_runner_identity() -> None:
    def injected_runner(*args: object, **kwargs: object) -> CadResult:
        raise AssertionError("identity inspection must not execute the runner")

    production = CadQueryValidator()
    injected = CadQueryValidator(runner=injected_runner)

    assert production.uses_production_runner is True
    assert injected.uses_production_runner is False


def test_real_cad_runner_never_promotes_shape_screening_to_semantic_acceptance() -> None:
    result = CadQueryValidator().validate(VALID_SOURCE, candidate_id="real-cube")

    assert result.accepted is False
    assert result.status in {
        "semantic_verification_required",
        "calibration_error",
        "containment_error",
        "policy_error",
        "timeout",
    }
    if result.status == "semantic_verification_required":
        assert result.facts["solid_count"] == 1
        assert result.facts["is_valid"] is True
        assert result.facts["volume_mm3"] == pytest.approx(1.0)
        assert result.facts["build_seconds"] >= 0.0
        assert result.estimated_build_seconds >= result.facts["build_seconds"]


def test_syntax_error_is_rejected_without_calling_runner() -> None:
    def runner(*args: object, **kwargs: object) -> CadResult:
        raise AssertionError("syntax failures must not invoke cad-runner")

    result = CadQueryValidator(runner=runner).validate("def build(:\n  pass")

    assert result.accepted is False
    assert result.status == "syntax_error"
    assert result.error_type == "SyntaxError"


def test_runner_failure_is_rejected() -> None:
    def runner(*args: object, **kwargs: object) -> CadResult:
        return CadResult(
            status="no_solid",
            error_type="NoSolid",
            error="script produced no solid material",
        )

    result = CadQueryValidator(runner=runner).validate(VALID_SOURCE)

    assert result.accepted is False
    assert result.status == "no_solid"
    assert result.error_type == "NoSolid"


def test_runner_calibration_failure_is_cached_across_candidates() -> None:
    calls = 0
    ticks = iter((1.0, 1.1))

    def runner(*args: object, **kwargs: object) -> CadResult:
        nonlocal calls
        calls += 1
        return CadResult(
            status="containment_error",
            error_type="ContainmentUnavailable",
            error="no supported containment backend",
        )

    validator = CadQueryValidator(
        runner=runner,
        clock=lambda: next(ticks),
        calibrate_runner_overhead=True,
    )

    first = validator.validate(VALID_SOURCE, candidate_id="first")
    second = validator.validate(VALID_SOURCE, candidate_id="second")

    assert first is second
    assert first.status == "calibration_error"
    assert calls == 1


def test_elapsed_time_over_limit_is_rejected_even_after_success() -> None:
    ticks = iter((10.0, 12.01))

    def runner(*args: object, **kwargs: object) -> CadResult:
        return _successful_result()

    result = CadQueryValidator(runner=runner, clock=lambda: next(ticks)).validate(
        VALID_SOURCE
    )

    assert result.accepted is False
    assert result.status == "timeout"
    assert result.elapsed_seconds == pytest.approx(2.01)


def test_slow_calibration_cannot_mask_slow_candidate() -> None:
    ticks = iter((0.0, 3.0, 10.0, 13.0))

    def runner(*args: object, **kwargs: object) -> CadResult:
        return _successful_result()

    validator = CadQueryValidator(
        runner=runner,
        clock=lambda: next(ticks),
        calibrate_runner_overhead=True,
    )

    result = validator.validate(VALID_SOURCE)

    assert validator.runner_overhead_seconds == MAX_CALIBRATED_OVERHEAD_SECONDS
    assert result.accepted is False
    assert result.status == "timeout"
    assert result.elapsed_seconds == pytest.approx(3.0)
    assert result.estimated_build_seconds == pytest.approx(3.0)


@pytest.mark.parametrize(
    "legacy_build_time",
    [None, 0.05],
    ids=("no-timing", "legacy-timing-only"),
)
def test_missing_build_timing_gets_no_calibration_credit(
    legacy_build_time: float | None,
) -> None:
    ticks = iter((0.0, 1.0, 10.0, 12.1))

    def runner(*args: object, **kwargs: object) -> CadResult:
        result = _successful_result()
        if legacy_build_time is not None:
            result.facts["build_time_seconds"] = legacy_build_time
        return result

    validator = CadQueryValidator(
        runner=runner,
        clock=lambda: next(ticks),
        calibrate_runner_overhead=True,
    )

    result = validator.validate(VALID_SOURCE)

    assert validator.runner_overhead_seconds == MAX_CALIBRATED_OVERHEAD_SECONDS
    assert result.accepted is False
    assert result.status == "timeout"
    assert result.elapsed_seconds == pytest.approx(2.1)
    assert result.estimated_build_seconds == pytest.approx(2.1)


def test_bounded_calibration_preserves_two_second_boundary() -> None:
    boundary_elapsed = 2.0 + MAX_CALIBRATED_OVERHEAD_SECONDS
    ticks = iter(
        (
            0.0,
            3.0,
            10.0,
            10.0 + boundary_elapsed,
            20.0,
            20.0 + boundary_elapsed + 0.001,
        )
    )

    def runner(*args: object, **kwargs: object) -> CadResult:
        result = _successful_result()
        result.facts["build_seconds"] = 0.05
        return result

    validator = CadQueryValidator(
        runner=runner,
        clock=lambda: next(ticks),
        calibrate_runner_overhead=True,
    )

    at_limit = validator.validate(VALID_SOURCE, candidate_id="at-limit")
    over_limit = validator.validate(VALID_SOURCE, candidate_id="over-limit")

    assert at_limit.accepted is False
    assert at_limit.status == "semantic_verification_required"
    assert at_limit.estimated_build_seconds == pytest.approx(2.0)
    assert over_limit.accepted is False
    assert over_limit.status == "timeout"
    assert over_limit.estimated_build_seconds == pytest.approx(2.001)


def test_production_runner_requires_build_timing_during_calibration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticks = iter((0.0, 0.1))

    def runner(*args: object, **kwargs: object) -> CadResult:
        return _successful_result()

    monkeypatch.setattr("recipe_library.validation.run_part_script", runner)
    validator = CadQueryValidator(runner=runner, clock=lambda: next(ticks))

    result = validator.validate(VALID_SOURCE)

    assert validator.uses_production_runner is True
    assert result.accepted is False
    assert result.status == "calibration_error"
    assert result.error_type == "InvalidRunnerFacts"
    assert "build_seconds" in (result.error or "")


def test_production_runner_requires_build_timing_for_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    ticks = iter((0.0, 0.1, 10.0, 10.1))

    def runner(*args: object, **kwargs: object) -> CadResult:
        nonlocal calls
        calls += 1
        result = _successful_result()
        if calls == 1:
            result.facts["build_seconds"] = 0.01
        return result

    monkeypatch.setattr("recipe_library.validation.run_part_script", runner)
    validator = CadQueryValidator(runner=runner, clock=lambda: next(ticks))

    result = validator.validate(VALID_SOURCE)

    assert validator.uses_production_runner is True
    assert result.accepted is False
    assert result.status == "invalid_runner_result"
    assert result.error_type == "InvalidRunnerFacts"
    assert "build_seconds" in (result.error or "")


def test_production_runner_failure_without_build_timing_preserves_runner_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    ticks = iter((0.0, 0.1, 10.0, 10.1))

    def runner(*args: object, **kwargs: object) -> CadResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            result = _successful_result()
            result.facts["build_seconds"] = 0.01
            return result
        return CadResult(
            status="containment_error",
            error_type="ContainmentUnavailable",
            error="sandbox probe failed before the build started",
        )

    monkeypatch.setattr("recipe_library.validation.run_part_script", runner)
    validator = CadQueryValidator(runner=runner, clock=lambda: next(ticks))

    result = validator.validate(VALID_SOURCE)

    assert validator.uses_production_runner is True
    assert result.accepted is False
    assert result.status == "containment_error"
    assert result.error_type == "ContainmentUnavailable"
    assert result.error == "sandbox probe failed before the build started"
    assert result.facts == {}


def test_production_build_fact_excludes_variable_containment_overhead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0
    ticks = iter((0.0, 4.0, 10.0, 15.0))

    def runner(*args: object, **kwargs: object) -> CadResult:
        nonlocal calls
        calls += 1
        result = _successful_result()
        result.facts["build_seconds"] = 0.01 if calls == 1 else 0.05
        return result

    monkeypatch.setattr("recipe_library.validation.run_part_script", runner)
    validator = CadQueryValidator(runner=runner, clock=lambda: next(ticks))

    result = validator.validate(VALID_SOURCE)

    assert validator.uses_production_runner is True
    assert result.accepted is False
    assert result.status == "semantic_verification_required"
    assert result.elapsed_seconds == pytest.approx(5.0)
    assert result.estimated_build_seconds == pytest.approx(0.05)


def test_runner_build_fact_is_a_lower_bound_for_admission_timing() -> None:
    calls = 0
    ticks = iter((0.0, 0.2, 10.0, 10.1, 20.0, 20.1))

    def runner(*args: object, **kwargs: object) -> CadResult:
        nonlocal calls
        calls += 1
        result = _successful_result()
        result.facts["build_seconds"] = (
            0.05 if calls == 1 else (2.0 if calls == 2 else 2.001)
        )
        return result

    validator = CadQueryValidator(
        runner=runner,
        clock=lambda: next(ticks),
        calibrate_runner_overhead=True,
    )

    at_limit = validator.validate(VALID_SOURCE, candidate_id="reported-at-limit")
    over_limit = validator.validate(VALID_SOURCE, candidate_id="reported-over-limit")

    assert at_limit.accepted is False
    assert at_limit.status == "semantic_verification_required"
    assert at_limit.estimated_build_seconds == pytest.approx(2.0)
    assert over_limit.accepted is False
    assert over_limit.status == "timeout"
    assert over_limit.estimated_build_seconds == pytest.approx(2.001)


@pytest.mark.parametrize(
    "facts",
    [
        None,
        [],
        [("solid_count", 1)],
        "not-a-mapping",
        {1: "non-string-key"},
        _ExplodingFacts(),
    ],
    ids=(
        "none",
        "list",
        "pair-list",
        "string",
        "non-string-key",
        "hostile-mapping",
    ),
)
def test_malformed_runner_facts_are_stable_rejections(facts: object) -> None:
    cad_result = CadResult(status="ok", facts=facts)  # type: ignore[arg-type]

    result = _validate_cad_result(cad_result)

    assert result.accepted is False
    assert result.status == "invalid_runner_result"
    assert result.error_type == "InvalidRunnerFacts"


@pytest.mark.parametrize(
    "timing",
    [
        True,
        float("nan"),
        float("inf"),
        float("-inf"),
        -0.001,
        "1.0",
        None,
        object(),
        10**10_000,
    ],
    ids=(
        "bool",
        "nan",
        "positive-inf",
        "negative-inf",
        "negative",
        "string",
        "none",
        "object",
        "overflowing-int",
    ),
)
def test_invalid_runner_timing_facts_fail_closed(timing: object) -> None:
    facts = dict(_successful_result().facts)
    facts["build_seconds"] = timing

    result = _validate_cad_result(CadResult(status="ok", facts=facts))

    assert result.accepted is False
    assert result.status == "invalid_runner_result"
    assert result.error_type == "InvalidRunnerFacts"


@pytest.mark.parametrize(
    ("fact", "value"),
    [
        ("solid_count", 0),
        ("solid_count", -1),
        ("solid_count", True),
        ("solid_count", 1.0),
        ("solid_count", "1"),
        ("is_valid", False),
        ("is_valid", 1),
        ("is_valid", "true"),
        ("volume_mm3", 0),
        ("volume_mm3", -0.001),
        ("volume_mm3", float("nan")),
        ("volume_mm3", float("inf")),
        ("volume_mm3", float("-inf")),
        ("volume_mm3", True),
        ("volume_mm3", "1.0"),
        ("volume_mm3", 10**10_000),
    ],
    ids=(
        "zero-solids",
        "negative-solids",
        "bool-solids",
        "float-solids",
        "string-solids",
        "false-validity",
        "integer-validity",
        "string-validity",
        "zero-volume",
        "negative-volume",
        "nan-volume",
        "positive-inf-volume",
        "negative-inf-volume",
        "bool-volume",
        "string-volume",
        "overflowing-int-volume",
    ),
)
def test_invalid_shape_fact_values_fail_closed(fact: str, value: object) -> None:
    facts = dict(_successful_result().facts)
    facts[fact] = value

    result = _validate_cad_result(CadResult(status="ok", facts=facts))

    assert result.accepted is False
    assert result.status == "invalid_shape"
    assert result.error_type == "InvalidShapeFacts"


def test_runner_timeout_status_wins_over_otherwise_successful_facts() -> None:
    result = _validate_cad_result(
        CadResult(status="timeout", facts=dict(_successful_result().facts))
    )

    assert result.accepted is False
    assert result.status == "timeout"
    assert result.error_type == "BuildTimeout"


def test_malformed_calibration_facts_are_cached_rejections() -> None:
    calls = 0

    def runner(*args: object, **kwargs: object) -> CadResult:
        nonlocal calls
        calls += 1
        return CadResult(status="ok", facts=_ExplodingFacts())

    validator = CadQueryValidator(runner=runner, calibrate_runner_overhead=True)

    first = validator.validate(VALID_SOURCE, candidate_id="first")
    second = validator.validate(VALID_SOURCE, candidate_id="second")

    assert first is second
    assert first.accepted is False
    assert first.status == "calibration_error"
    assert first.error_type == "InvalidRunnerFacts"
    assert calls == 1


def test_non_cad_result_from_runner_is_rejected_without_assertion() -> None:
    def runner(*args: object, **kwargs: object) -> CadResult:
        return None  # type: ignore[return-value]

    result = CadQueryValidator(runner=runner).validate(VALID_SOURCE)

    assert result.accepted is False
    assert result.status == "invalid_runner_result"
    assert result.error_type == "InvalidRunnerResult"


@pytest.mark.parametrize("timeout", [0, -1, 2.01, float("inf"), True])
def test_timeout_must_be_finite_and_at_most_two_seconds(timeout: object) -> None:
    with pytest.raises(ValueError, match="timeout_seconds"):
        CadQueryValidator(timeout_seconds=timeout)  # type: ignore[arg-type]
