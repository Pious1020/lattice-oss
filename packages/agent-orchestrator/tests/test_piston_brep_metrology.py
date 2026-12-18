from __future__ import annotations

from pathlib import Path

import cadquery as cq
import pytest

from agent_orchestrator import cad_verification as verification


PISTON_EXPECTED = {
    "piston_bore_diameter_mm": 86.0,
    "piston_ring_groove_count": 3,
    "piston_wrist_pin_bore_diameter_mm": 22.0,
    "piston_domed_crown": True,
}


def _piston(*, groove_count: int, domed_crown: bool) -> cq.Workplane:
    outer_radius = 43.0
    interior = [
        (0.0, 60.0),
        (3.0, 60.0),
        (12.0, 59.0),
        (22.0, 57.0),
        (30.0, 54.0),
        (34.0, 52.0),
        (34.0, 0.0),
        (outer_radius, 0.0),
    ]
    if domed_crown:
        crown = [
            (outer_radius, 62.0),
            (42.47, 63.24),
            (40.89, 64.47),
            (38.31, 65.63),
            (34.78, 66.70),
            (30.41, 67.66),
            (25.27, 68.47),
            (19.52, 69.13),
            (13.29, 69.61),
            (6.73, 69.90),
            (1.0, 70.0),
            (0.0, 70.0),
        ]
    else:
        crown = [(outer_radius, 70.0), (0.0, 70.0)]
    piston = (
        cq.Workplane("XZ")
        .polyline([*interior, *crown])
        .close()
        .revolve(360.0, (0.0, 0.0), (0.0, 1.0))
    )
    for groove_bottom in (48.0, 53.0, 58.0)[:groove_count]:
        groove = (
            cq.Workplane("XY")
            .workplane(offset=groove_bottom)
            .circle(44.0)
            .circle(39.0)
            .extrude(2.0)
        )
        piston = piston.cut(groove)
    wrist_pin = (
        cq.Workplane("YZ")
        .center(0.0, 24.0)
        .circle(11.0)
        .extrude(90.0, both=True)
    )
    return piston.cut(wrist_pin)


def _export(tmp_path: Path, name: str, piston: cq.Workplane) -> Path:
    path = tmp_path / f"{name}.step"
    cq.exporters.export(piston, str(path))
    return path


def _evaluate(actual: dict[str, object]) -> verification.MeasuredCheck:
    requirement = verification.CheckRequirement(
        verification.ACKNOWLEDGED_GAP_CHECK_ID,
        PISTON_EXPECTED,
        verification.ACKNOWLEDGED_GAP_CHECK_ID,
    )
    return verification._evaluate_check(
        requirement,
        {
            "implementation_status": "implemented",
            "tool_id": verification.ACKNOWLEDGED_GAP_CHECK_ID,
            "actual": actual,
            "method": "opencascade_piston_feature_metrology",
        },
    )


def test_correct_piston_features_are_measured_from_brep(tmp_path: Path) -> None:
    step_path = _export(tmp_path, "correct-piston", _piston(groove_count=3, domed_crown=True))

    actual = verification._piston_brep_observation({"step_path": str(step_path)})
    measured = _evaluate(actual)

    assert actual["piston_bore_diameter_mm"] == pytest.approx(86.0)
    assert actual["piston_wrist_pin_bore_diameter_mm"] == pytest.approx(22.0)
    assert actual["piston_ring_groove_count"] == 3
    assert actual["piston_domed_crown"] is True
    assert measured.status == "verified_correct"
    assert {
        item["method"] for item in measured.actual["assertions"].values()
    } == set(verification._PISTON_BREP_METHODS.values())


def test_wrong_piston_is_verified_wrong_not_unverifiable(tmp_path: Path) -> None:
    step_path = _export(tmp_path, "wrong-piston", _piston(groove_count=2, domed_crown=False))

    actual = verification._piston_brep_observation({"step_path": str(step_path)})
    measured = _evaluate(actual)

    assert actual["piston_ring_groove_count"] == 2
    assert actual["piston_domed_crown"] is False
    assert measured.status == "verified_wrong"
    assert measured.actual["assertions"]["piston_ring_groove_count"]["status"] == (
        "verified_wrong"
    )
    assert measured.actual["assertions"]["piston_domed_crown"]["status"] == "verified_wrong"
    assert all(
        item["status"] != "not_verifiable"
        for item in measured.actual["assertions"].values()
    )


def test_acknowledged_gap_runner_is_augmented_with_contained_brep(tmp_path: Path) -> None:
    step_path = _export(tmp_path, "wired-piston", _piston(groove_count=3, domed_crown=True))

    class LedgerRunner:
        def run(self, _model: object, check_id: str) -> dict[str, object]:
            return {
                "implementation_status": "implemented",
                "tool_id": check_id,
                "actual": {"one_piece_construction": True},
                "method": "verifier_owned_acknowledged_requirement_ledger",
            }

    result = verification._safe_measurement_result(
        LedgerRunner(),
        {"step_path": str(step_path)},
        verification.ACKNOWLEDGED_GAP_CHECK_ID,
    )

    assert result["method"] == "opencascade_piston_feature_metrology"
    assert result["actual"]["piston_wrist_pin_bore_diameter_mm"] == pytest.approx(22.0)
