from __future__ import annotations

from design_state import ValidationResult
from validator.lifecycle import LIFECYCLE_STAGES, derive_lifecycle


def _result(
    identifier: str,
    check: str,
    status: str = "pass",
    *,
    measured: bool = False,
) -> ValidationResult:
    return ValidationResult(
        id=identifier,
        check=check,
        severity="hard",
        target={},
        status=status,
        requires_geometry_evidence=measured,
    )


def _passing_results() -> list[ValidationResult]:
    return [
        _result("vr-exec", "chk-cad-exec"),
        _result("vr-solid", "chk-solid", measured=True),
        _result("vr-wall", "chk-wall-thickness", measured=True),
        _result("vr-hole", "chk-hole-dia", measured=True),
        _result("vr-interference", "chk-interference", measured=True),
        _result("vr-screw", "chk-screw-length"),
    ]


def test_lifecycle_keeps_every_meaning_separate() -> None:
    lifecycle = derive_lifecycle(_passing_results())

    assert tuple(lifecycle["stages"]) == LIFECYCLE_STAGES
    assert lifecycle["stages"]["executable"]["status"] == "pass"
    assert lifecycle["stages"]["measured"]["status"] == "pass"
    assert lifecycle["stages"]["mechanically_passing"]["status"] == "pass"
    assert lifecycle["stages"]["assembly_passing"]["status"] == "pass"
    assert lifecycle["stages"]["packaged"]["status"] == "not_evaluated"
    assert lifecycle["stages"]["physically_validated"]["status"] == "not_evaluated"
    assert lifecycle["stages"]["released"]["status"] == "not_evaluated"


def test_packaging_never_promotes_physical_or_release() -> None:
    lifecycle = derive_lifecycle(
        _passing_results(),
        package_manifest={
            "lifecycle": {
                "packaged": {"status": "verified", "evidence": ["package-sha256"]},
                "physically_validated": {"status": "not_evaluated", "evidence": []},
                "released": {"status": "not_evaluated", "evidence": []},
            }
        },
    )

    assert lifecycle["stages"]["packaged"] == {
        "status": "pass",
        "evidence": ["package-sha256"],
    }
    assert lifecycle["stages"]["physically_validated"]["status"] == "not_evaluated"
    assert lifecycle["stages"]["released"]["status"] == "not_evaluated"


def test_release_claim_conflicting_with_missing_physical_proof_is_error() -> None:
    lifecycle = derive_lifecycle(
        _passing_results(),
        package_manifest={
            "lifecycle": {
                "packaged": {"status": "verified", "evidence": ["package"]}
            }
        },
        release_evidence={"status": "pass", "evidence": ["release-record"]},
    )

    assert lifecycle["stages"]["released"]["status"] == "error"
    assert "prerequisite" in lifecycle["stages"]["released"]["error"]


def test_missing_measurement_is_not_evaluated_and_mechanical_failure_stays_fail() -> None:
    results = _passing_results()
    results[1] = _result("vr-solid", "chk-solid", "not_evaluated", measured=True)
    results[2] = _result("vr-wall", "chk-wall-thickness", "fail", measured=True)

    lifecycle = derive_lifecycle(results)

    assert lifecycle["stages"]["measured"]["status"] == "fail"
    assert lifecycle["stages"]["mechanically_passing"]["status"] == "fail"
