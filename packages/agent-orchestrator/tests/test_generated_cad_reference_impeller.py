from __future__ import annotations

import hashlib
import runpy
from pathlib import Path

import cadquery as cq
import pytest
from cad_runner import verify_generated_step_artifact
from cad_runner.source_policy import validate_source
from cad_runner.step_measurements import measure_step_file

from agent_orchestrator.cad_verification import (
    _evaluate_check,
    derive_artifact_verification_requirements,
)
from agent_orchestrator.verification_adapters import (
    ARTIFACT_VERIFICATION_CONTRACT_VERSION,
    ArtifactMeasurementRunner,
)


BRIEF = (
    "Create a 40 mm diameter radial impeller as one continuous solid with 12 blades "
    "swept back 25 degrees for clockwise rotation when viewed from +Z, a 5 mm "
    "through bore, 6 mm blade height, and a 3 mm thick backplate."
)
FIXTURE = Path(__file__).with_name("reference_impeller_fixture.py")


def _identity(path: Path) -> tuple[str, int]:
    content = path.read_bytes()
    return hashlib.sha256(content).hexdigest(), len(content)


def test_reference_impeller_passes_full_radial_measurement_path(tmp_path: Path) -> None:
    source = FIXTURE.read_text()
    validate_source(source, policy="untrusted_recipe")
    build = runpy.run_path(FIXTURE)["build"]
    shape = build({})
    assert len(shape.solids().vals()) == 1

    step_path = tmp_path / "reference-impeller.step"
    stl_path = tmp_path / "reference-impeller.stl"
    cq.exporters.export(shape, str(step_path))
    step_sha256, step_size = _identity(step_path)
    canonical = verify_generated_step_artifact(
        step_path,
        expected_sha256=step_sha256,
        expected_size_bytes=step_size,
        canonical_stl_path=stl_path,
    )
    assert canonical.ok, canonical
    assert canonical.facts["solid_count"] == 1
    bounding_box = canonical.facts["bounding_box_mm"]
    assert [bounding_box[f"{axis}_size"] for axis in "xyz"] == pytest.approx(
        [40.0, 40.0, 9.0],
        abs=1.0e-6,
    )

    stl_sha256, stl_size = _identity(stl_path)
    requirements = derive_artifact_verification_requirements(BRIEF)
    assert [item.check_id for item in requirements.required_checks] == [
        "radial_blade_pattern"
    ]
    requirement = requirements.required_checks[0]
    construction_record_path = tmp_path / "construction-record.json"
    construction_record_path.write_bytes(b"{}\n")
    construction_record_sha256, _ = _identity(construction_record_path)
    model = {
        "construction_record_path": str(construction_record_path),
        "construction_record_sha256": construction_record_sha256,
        "construction_witness_path": None,
        "construction_witness_sha256": None,
        "contract_version": ARTIFACT_VERIFICATION_CONTRACT_VERSION,
        "original_brief": BRIEF,
        "step_path": str(step_path),
        "step_sha256": step_sha256,
        "step_size_bytes": step_size,
        "stl_path": str(stl_path),
        "stl_sha256": stl_sha256,
        "stl_size_bytes": stl_size,
        "verification_checks": [
            {
                "check_id": requirement.check_id,
                "expected": dict(requirement.expected),
                "kind": requirement.kind,
                "parameters": {},
            }
        ],
    }
    measured = _evaluate_check(
        requirement,
        ArtifactMeasurementRunner().run(model, requirement.check_id),
    )

    assert measured.status == "verified_correct"
    assert measured.expected == {
        "blade_count": 12,
        "sweep_deg": 25.0,
        "sweep_tolerance_deg": 2.0,
        "rotation_sense": "backward",
        "rotation_direction": "clockwise",
    }
    assert measured.actual["blade_count"] == 12
    assert measured.actual["median_sweep_deg"] == pytest.approx(25.22851, abs=0.05)
    assert measured.actual["per_blade_sweep_deg"] == pytest.approx(
        [25.22851] * 12,
        abs=0.05,
    )
    assert measured.actual["axis"]["bore_diameter_mm"] == pytest.approx(
        5.0,
        abs=1.0e-6,
    )
    assert measured.actual["axial_extent_mm"] == {
        "minimum": 3.0,
        "maximum": 9.0,
        "section": 6.0,
    }

    assertions = measured.actual["assertions"]
    assert assertions["blade_count"]["measured"] == 12
    assert assertions["sweep_magnitude"]["measured_deg"] == pytest.approx(
        25.22851,
        abs=0.05,
    )
    assert assertions["rotation_sense"]["rotation_direction"] == "clockwise"
    status_counts = {
        status: sum(
            assertion["status"] == status for assertion in assertions.values()
        )
        for status in (
            "verified_correct",
            "verified_wrong",
            "not_verifiable",
            "not_attempted",
        )
    }
    assert status_counts == {
        "verified_correct": 3,
        "verified_wrong": 0,
        "not_verifiable": 0,
        "not_attempted": 0,
    }

    step_facts = measure_step_file(step_path)["facts"]
    matching_bores = [
        hole
        for hole in step_facts["holes"]
        if hole["diameter_mm"] == pytest.approx(5.0, abs=1.0e-6)
    ]
    assert len(matching_bores) == 1
    bore = matching_bores[0]
    assert bore["feature_kind"] == "through_hole"
    assert bore["through"] is True
    assert bore["blind"] is False
    assert bore["depth_mm"] == pytest.approx(3.0, abs=1.0e-6)
    assert bore["openness"]["negative_axis_end"] == "open"
    assert bore["openness"]["positive_axis_end"] == "open"
