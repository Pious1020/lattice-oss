from __future__ import annotations

from typing import Any

import pytest

import agent_orchestrator.calculation_services as services
from agent_orchestrator.calculation_services import default_calculation_registry


def _input(
    value: float,
    units: str,
    *,
    source_id: str,
    original_text: str,
) -> dict[str, Any]:
    return {
        "value": value,
        "units": units,
        "source_id": source_id,
        "original_text": original_text,
    }


def test_generated_torsion_requirement_dispatch_retains_auditable_labels() -> None:
    dispatch = default_calculation_registry().dispatch_requirement(
        "REQ-shaft-twist",
        "Calculate torsion and angle of twist for a solid round shaft.",
        {
            "diameter": _input(
                50,
                "mm",
                source_id="parameter-shaft-diameter",
                original_text="50 mm solid shaft diameter",
            ),
            "length": _input(
                1,
                "m",
                source_id="parameter-shaft-length",
                original_text="1 m shaft length",
            ),
            "torque": _input(
                100,
                "N*m",
                source_id="parameter-shaft-torque",
                original_text="100 N*m applied torque",
            ),
            "shear_modulus": _input(
                80_000,
                "MPa",
                source_id="material-shear-modulus",
                original_text="80 GPa shear modulus",
            ),
        },
    )

    assert dispatch.status == "verified_correct"
    assert dispatch.service_id == "mechanics.solid_round_shaft_torsion"
    assert dispatch.evidence_type == "unit_bound_calculation_receipt"
    assert dispatch.receipt is not None
    assert dispatch.receipt.result_state == "passed_deterministic"
    assert dispatch.receipt.assumptions[0] == "requirement_id=REQ-shaft-twist"
    assert {label["input_id"] for label in dispatch.input_labels} == {
        "diameter",
        "length",
        "shear_modulus",
        "torque",
    }
    assert {label["source_id"] for label in dispatch.input_labels} == {
        "parameter-shaft-diameter",
        "parameter-shaft-length",
        "parameter-shaft-torque",
        "material-shear-modulus",
    }
    assert {label["output_id"] for label in dispatch.output_labels} == {
        "angle_of_twist",
        "maximum_shear_stress",
        "polar_moment",
    }
    assert dispatch.receipt.receipt_hash


def test_beam_dispatch_invokes_engineering_math_api(monkeypatch: pytest.MonkeyPatch) -> None:
    original = services.simply_supported_center_point_load
    calls: list[dict[str, object]] = []

    def observed(**kwargs: object):
        calls.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(services, "simply_supported_center_point_load", observed)
    dispatch = default_calculation_registry().dispatch_requirement(
        "REQ-beam-deflection",
        "Calculate the simply-supported center point load beam deflection.",
        {
            "span": _input(1, "m", source_id="span", original_text="1 m span"),
            "load": _input(100, "N", source_id="load", original_text="100 N load"),
            "elastic_modulus": _input(
                200_000,
                "MPa",
                source_id="material-E",
                original_text="200 GPa elastic modulus",
            ),
            "second_moment": _input(
                1e-6,
                "m^4",
                source_id="section-I",
                original_text="1e-6 m^4 second moment",
            ),
        },
    )

    assert dispatch.status == "verified_correct"
    assert dispatch.service_id == "mechanics.beam_simply_supported_center_point"
    assert calls
    assert dispatch.method is not None and "engineering_math" in dispatch.method


def test_dispatch_does_not_guess_missing_or_mismatched_units() -> None:
    registry = default_calculation_registry()
    missing_units = registry.dispatch_requirement(
        "REQ-torsion-units",
        "Calculate torsion and angle of twist for a solid round shaft.",
        {
            "diameter": {"value": 50, "source_id": "diameter"},
            "length": _input(1, "m", source_id="length", original_text="1 m"),
            "torque": _input(100, "N*m", source_id="torque", original_text="100 N*m"),
            "shear_modulus": _input(
                80_000,
                "MPa",
                source_id="modulus",
                original_text="80 GPa",
            ),
        },
    )
    wrong_dimensions = registry.dispatch_requirement(
        "REQ-torsion-dimensions",
        "Calculate torsion and angle of twist for a solid round shaft.",
        {
            "diameter": _input(50, "N", source_id="diameter", original_text="50 N"),
            "length": _input(1, "m", source_id="length", original_text="1 m"),
            "torque": _input(100, "N*m", source_id="torque", original_text="100 N*m"),
            "shear_modulus": _input(
                80_000,
                "MPa",
                source_id="modulus",
                original_text="80 GPa",
            ),
        },
    )

    for dispatch in (missing_units, wrong_dimensions):
        assert dispatch.status == "not_attempted"
        assert dispatch.receipt is None
        assert dispatch.evidence_type is None
        assert dispatch.limitation is not None


def test_unserved_or_incompletely_labelled_analysis_remains_fail_closed() -> None:
    registry = default_calculation_registry()
    unavailable = registry.dispatch_requirement(
        "REQ-modal",
        "Perform a nonlinear modal vibration analysis of the assembly.",
        {},
    )
    incomplete = registry.dispatch_requirement(
        "REQ-beam-incomplete",
        "Calculate the simply-supported center point load beam deflection.",
        {
            "span": _input(1, "m", source_id="span", original_text="1 m span"),
            "load": _input(100, "N", source_id="load", original_text="100 N load"),
        },
    )

    assert unavailable.status == "not_verifiable"
    assert unavailable.receipt is None
    assert incomplete.status == "not_attempted"
    assert incomplete.receipt is None
