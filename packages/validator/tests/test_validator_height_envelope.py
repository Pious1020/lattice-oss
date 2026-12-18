from types import SimpleNamespace

import pytest
from design_state import ValidationResult

from validator.checks_envelope import (
    chk_component_height_envelope,
    chk_height_envelope,
)


INTERFACE_ID = "ifc-pcb-height-envelope"
COMPONENT_ID = "cmp-pcb"
LID_REFERENCE_ID = "cmp-enc-base"


def _height_evidence(*, provenance="user", height_mm=10.0):
    return SimpleNamespace(
        height_mm=height_mm,
        provenance=provenance,
        source={"kind": "brief_parameter", "parameter": "component_height_mm"},
        datum="pcb_top",
    )


def _components(*, evidence=...):
    component_fields = {"id": COMPONENT_ID}
    if evidence is ...:
        component_fields["height_evidence"] = _height_evidence()
    elif evidence is not None:
        component_fields["height_evidence"] = evidence
    return [
        SimpleNamespace(**component_fields),
        SimpleNamespace(id=LID_REFERENCE_ID),
    ]


def _interface(*, minimum_clearance_mm=2.0, mounting_datum_z_mm=1.0):
    return SimpleNamespace(
        id=INTERFACE_ID,
        kind="clearance_envelope",
        component=COMPONENT_ID,
        spec={
            "minimum_clearance_mm": minimum_clearance_mm,
            "height_datum": "pcb_top",
            "mounting_datum_z_mm": mounting_datum_z_mm,
            "lid_reference": {"component": LID_REFERENCE_ID},
            "evidence_component": COMPONENT_ID,
            "requirement": "req-component-height",
        },
    )


def _facts(lid_plane_z_mm=15.0):
    return {
        LID_REFERENCE_ID: {
            "bbox_mm": {
                "min": [0.0, 0.0, 0.0],
                "max": [80.0, 50.0, lid_plane_z_mm],
            }
        }
    }


def test_height_envelope_legacy_contract():
    # 12mm component + 2mm clearance fails at 13mm stack
    res_fail = chk_height_envelope(
        internal_stack_mm=13.0,
        component_height_mm=12.0,
        clearance_mm=2.0,
    )
    assert res_fail["status"] == "fail"
    assert res_fail["check"] == "chk-height-envelope"
    assert res_fail["severity"] == "hard"
    assert isinstance(res_fail["message"], str)
    assert res_fail["measured"]["internal_stack_mm"] == 13.0
    assert res_fail["measured"]["component_height_mm"] == 12.0
    assert res_fail["measured"]["clearance_mm"] == 2.0

    # 12mm component + 2mm clearance passes at 15mm stack
    res_pass = chk_height_envelope(
        internal_stack_mm=15.0,
        component_height_mm=12.0,
        clearance_mm=2.0,
    )
    assert res_pass["status"] == "pass"
    assert res_pass["check"] == "chk-height-envelope"
    assert res_pass["severity"] == "hard"
    assert isinstance(res_pass["message"], str)
    assert res_pass["measured"]["internal_stack_mm"] == 15.0
    assert res_pass["measured"]["component_height_mm"] == 12.0
    assert res_pass["measured"]["clearance_mm"] == 2.0


def test_component_height_envelope_passes_with_executed_lid_plane():
    results = chk_component_height_envelope(
        _components(),
        [_interface(), SimpleNamespace(id="ifc-other", kind="mount")],
        _facts(),
        run_id="run-height-pass",
    )

    assert len(results) == 1
    result = results[0]
    assert isinstance(result, ValidationResult)
    assert result.id == "vr-pending"
    assert result.status == "pass"
    assert result.severity == "hard"
    assert result.target == {
        "interface": INTERFACE_ID,
        "component": COMPONENT_ID,
        "lid_reference_component": LID_REFERENCE_ID,
        "height_evidence_component": COMPONENT_ID,
        "requirement": "req-component-height",
    }
    assert result.run == "run-height-pass"
    assert result.measured == {
        "kind": "component_height_clearance",
        "producer": "validator.chk_component_height_envelope",
        "basis": "executed_lid_bbox_and_component_height_evidence",
        "component_height_mm": 10.0,
        "height_provenance": "user",
        "height_source": {"kind": "brief_parameter", "parameter": "component_height_mm"},
        "height_datum": "pcb_top",
        "mounting_datum_z_mm": 1.0,
        "component_top_z_mm": 11.0,
        "measured_lid_plane_z_mm": 15.0,
        "actual_clearance_mm": 4.0,
        "required_clearance_mm": 2.0,
        "tolerance_mm": 0.0,
    }
    assert result.model_dump()["status"] == "pass"
    assert "executed lid plane 15 mm" in result.message


def test_component_height_envelope_fails_for_insufficient_clearance():
    result = chk_component_height_envelope(
        _components(),
        [_interface()],
        _facts(lid_plane_z_mm=12.0),
    )[0]

    assert result.status == "fail"
    assert result.measured["component_top_z_mm"] == 11.0
    assert result.measured["actual_clearance_mm"] == 1.0
    assert result.measured["required_clearance_mm"] == 2.0
    assert result.measured["tolerance_mm"] == 0.0
    assert "below the required 2 mm by 1 mm" in result.message
    assert "Increase the enclosure height" in result.message


def test_component_height_envelope_rejects_mismatched_datum_and_zero_clearance():
    mismatch = chk_component_height_envelope(
        _components(evidence=SimpleNamespace(
            height_mm=10.0,
            provenance="user",
            source={"kind": "datasheet"},
            datum="board_bottom",
        )),
        [_interface()],
        _facts(),
    )[0]
    assert mismatch.status == "fail"
    assert "does not match clearance contract datum 'pcb_top'" in mismatch.message

    zero = chk_component_height_envelope(
        _components(),
        [_interface(minimum_clearance_mm=0.0)],
        _facts(),
    )[0]
    assert zero.status == "fail"
    assert "finite value greater than zero" in zero.message


def test_component_height_envelope_fails_closed_without_height_evidence():
    result = chk_component_height_envelope(
        _components(evidence=None),
        [_interface()],
        _facts(),
    )[0]

    assert result.status == "fail"
    assert result.measured["kind"] == "component_height_clearance"
    assert result.measured["producer"] == "validator.chk_component_height_envelope"
    assert "no structured height evidence" in result.message
    assert "provide height_mm, provenance, source, and datum" in result.message


@pytest.mark.parametrize(
    ("facts", "expected_message"),
    [
        ({}, "no finite executed bbox.max[2] facts"),
        (
            {LID_REFERENCE_ID: {"bbox_mm": {"max": [80.0, 50.0, float("nan")]}}},
            "no finite executed bbox.max[2] facts",
        ),
    ],
)
def test_component_height_envelope_fails_closed_without_executed_facts(
    facts,
    expected_message,
):
    result = chk_component_height_envelope(
        _components(),
        [_interface()],
        facts,
    )[0]

    assert result.status == "fail"
    assert expected_message in result.message
    assert "Declared enclosure height is not accepted as proof" in result.message


@pytest.mark.parametrize("provenance", ["user", "derived", "assumed"])
def test_component_height_envelope_preserves_valid_provenance(provenance):
    result = chk_component_height_envelope(
        _components(evidence=_height_evidence(provenance=provenance)),
        [_interface()],
        _facts(),
    )[0]

    assert result.status == "pass"
    assert result.measured["height_provenance"] == provenance
    assert result.measured["height_source"] == {
        "kind": "brief_parameter",
        "parameter": "component_height_mm",
    }


@pytest.mark.parametrize("provenance", ["missing", "model_guess", "", None])
def test_component_height_envelope_rejects_missing_or_invalid_provenance(provenance):
    result = chk_component_height_envelope(
        _components(evidence=_height_evidence(provenance=provenance)),
        [_interface()],
        _facts(),
    )[0]

    assert result.status == "fail"
    assert "missing or invalid height provenance" in result.message
    assert "cannot satisfy the check" in result.message
