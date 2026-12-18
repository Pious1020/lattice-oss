from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from assembly_graph import (
    AssemblyPart,
    CylindricalFitRequirement,
    DiameterLimits,
    FitClass,
    HostOwnedSizeFact,
    MeasuredCylindricalFeature,
    PlanarFeatureSelector,
    PlaneSelection,
    VerdictStatus,
    classify_fit,
    iso_286_h7_g6,
    measure_planar_feature,
    verify_cylindrical_fit,
)


def _evidence(component: str, feature: str, role: str, diameter: float, digest: str):
    return MeasuredCylindricalFeature(
        component_id=component,
        feature_id=feature,
        role=role,
        diameter_mm=diameter,
        artifact_sha256=digest,
        axis=(0.0, 0.0, 1.0),
        axis_offset_mm=(0.0, 0.0, 0.0),
        axial_intervals_mm=((0.0, 10.0),),
    )


def _requirement() -> CylindricalFitRequirement:
    fact = HostOwnedSizeFact(
        "wrist-pin-basic-diameter",
        22.0,
        "pin",
        "outer_diameter_mm",
    )
    return CylindricalFitRequirement(
        id="pin-to-bore",
        host_fact_id=fact.id,
        hole_component_id="piston",
        hole_feature_id="wrist_pin_bore",
        shaft_component_id=fact.shaft_component_id,
        shaft_feature_id="outer_diameter",
        fit=iso_286_h7_g6(fact.basic_size_mm),
    )


def test_iso_286_h7_g6_at_22_mm_has_standard_clearance_limits() -> None:
    fit = iso_286_h7_g6(22.0)

    assert fit.designation == "H7/g6"
    assert fit.fit_class is FitClass.CLEARANCE
    assert fit.hole_limits == DiameterLimits(22.0, 22.021)
    assert fit.shaft_limits == DiameterLimits(21.98, 21.993)
    assert fit.clearance_limits_mm == pytest.approx((0.007, 0.041))
    assert "ISO 286-1:2010" in fit.standard_basis


def test_fit_classification_models_clearance_transition_and_interference() -> None:
    assert classify_fit(DiameterLimits(10.02, 10.04), DiameterLimits(9.98, 10.0)) is FitClass.CLEARANCE
    assert classify_fit(DiameterLimits(10.0, 10.02), DiameterLimits(10.0, 10.01)) is FitClass.TRANSITION
    assert classify_fit(DiameterLimits(9.98, 9.99), DiameterLimits(10.0, 10.01)) is FitClass.INTERFERENCE


def test_matching_declarations_without_both_solid_measurements_are_not_verifiable() -> None:
    requirement = _requirement()
    pin = _evidence("pin", "outer_diameter", "shaft", 21.9865, "1" * 64)

    neither = verify_cylindrical_fit(
        requirement,
        None,
        None,
        expected_artifact_sha256={"piston": "2" * 64, "pin": "1" * 64},
    )
    only_pin = verify_cylindrical_fit(
        requirement,
        None,
        pin,
        expected_artifact_sha256={"piston": "2" * 64, "pin": "1" * 64},
    )

    assert neither.status is VerdictStatus.NOT_VERIFIABLE
    assert only_pin.status is VerdictStatus.NOT_VERIFIABLE
    assert "declared interface dimensions cannot substitute" in neither.reason


def test_nominal_equal_measured_pair_is_not_a_running_fit() -> None:
    requirement = _requirement()
    digests = {"piston": "2" * 64, "pin": "1" * 64}
    piston = _evidence("piston", "wrist_pin_bore", "bore", 22.0, digests["piston"])
    pin = _evidence("pin", "outer_diameter", "shaft", 22.0, digests["pin"])

    verdict = verify_cylindrical_fit(
        requirement,
        piston,
        pin,
        expected_artifact_sha256=digests,
    )

    assert verdict.status is VerdictStatus.VERIFIED_WRONG
    assert verdict.observed["measured_clearance_mm"] == 0.0
    assert "nominal equality seizes" in verdict.reason


def test_planar_metrology_selects_extreme_produced_step_plane(tmp_path: Path) -> None:
    cq = pytest.importorskip("cadquery")
    step_path = (tmp_path / "box.step").resolve()
    cq.exporters.export(
        cq.Workplane("XY").box(20.0, 30.0, 40.0, centered=(True, True, False)),
        str(step_path),
    )
    digest = hashlib.sha256(step_path.read_bytes()).hexdigest()
    part = AssemblyPart("box", digest, artifact_path=str(step_path))

    measured = measure_planar_feature(
        part,
        PlanarFeatureSelector(
            "top_datum",
            (0.0, 0.0, 1.0),
            PlaneSelection.FARTHEST_ALONG_DIRECTION,
            (0.0, 0.0, 1.0),
        ),
    )

    assert measured.artifact_sha256 == digest
    assert measured.normal == pytest.approx((0.0, 0.0, 1.0))
    assert measured.point_mm == pytest.approx((0.0, 0.0, 40.0))
    assert measured.area_mm2 == pytest.approx(600.0)
