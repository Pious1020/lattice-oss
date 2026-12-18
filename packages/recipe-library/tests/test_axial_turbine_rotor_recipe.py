from __future__ import annotations

import hashlib
import math
from collections import Counter
from pathlib import Path

import cadquery as cq
import pytest
from cad_runner import run_generated_part_source, verify_generated_step_artifact
from cad_runner.source_policy import validate_source
from pydantic import ValidationError

from recipe_library.recipes.aero.axial_turbine_rotor import (
    axial_turbine_rotor_recipe_record,
    parameterize_axial_turbine_rotor,
)


TURBINE_ROTOR_VALUES = {
    "airfoil_camber_position_ratio": 0.4,
    "airfoil_camber_ratio": 0.09,
    "blade_count": 20,
    "blade_root_overlap_mm": 2.0,
    "blade_span_mm": 30.0,
    "casing_bore_diameter_mm": 142.0,
    "disk_thickness_mm": 14.0,
    "hub_axial_length_mm": 22.0,
    "hub_outer_diameter_mm": 80.0,
    "minimum_bore_wall_mm": 6.0,
    "root_chord_mm": 24.0,
    "root_stagger_deg": -45.0,
    "root_thickness_ratio": 0.22,
    "shaft_bore_diameter_mm": 30.0,
    "stage_axial_envelope_mm": 32.0,
    "stage_outer_envelope_mm": 140.0,
    "tip_chord_mm": 16.0,
    "tip_clearance_mm": 1.0,
    "tip_thickness_ratio": 0.16,
    "tip_twist_deg": 10.0,
}


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def test_axial_turbine_rotor_record_is_policy_valid_and_quarantined() -> None:
    first = axial_turbine_rotor_recipe_record()
    second = axial_turbine_rotor_recipe_record()

    validate_source(first.source.text, policy="untrusted_recipe")
    assert first == second
    assert first.source.sha256 == second.source.sha256
    assert first.admission_status == "quarantined"
    assert first.validation_history == ()
    assert first.declared_output_structure is None
    assert first.execution_policy.allow_trusted_fallback is False
    assert first.execution_policy.requires_split_build_import_measure is True
    assert "makeBox" not in first.source.text
    assert "loft" in first.source.text
    assert "chordwise_samples = 4" in first.source.text
    assert "camber_sign = -1.0" in first.source.text


@pytest.mark.parametrize(
    "mutation",
    (
        {"shaft_bore_diameter_mm": 76.0, "minimum_bore_wall_mm": 3.0},
        {"tip_chord_mm": 30.0},
        {"tip_thickness_ratio": 0.24},
        {"blade_span_mm": 20.0},
        {"stage_axial_envelope_mm": 20.0},
        {"root_stagger_deg": -20.0, "tip_twist_deg": 25.0},
        {"blade_count": 20, "root_chord_mm": 55.0, "root_thickness_ratio": 0.26},
    ),
)
def test_axial_turbine_rotor_relational_failures_reject_before_execution(
    mutation: dict[str, float | int],
) -> None:
    with pytest.raises(ValidationError):
        parameterize_axial_turbine_rotor({**TURBINE_ROTOR_VALUES, **mutation})


def test_axial_turbine_rotor_requires_every_nondefaultable_interface() -> None:
    for key in ("casing_bore_diameter_mm", "shaft_bore_diameter_mm", "tip_clearance_mm"):
        incomplete = dict(TURBINE_ROTOR_VALUES)
        incomplete.pop(key)
        with pytest.raises(ValueError, match="missing required recipe parameter"):
            parameterize_axial_turbine_rotor(incomplete)


def test_axial_turbine_rotor_passes_contained_artifact_and_brep_metrology(
    tmp_path: Path,
) -> None:
    selected = parameterize_axial_turbine_rotor(TURBINE_ROTOR_VALUES)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="axial-turbine-rotor",
        timeout_s=180,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "axial-turbine-rotor.step"
    step_sha256, step_size = _identity(step_path)
    artifact = verify_generated_step_artifact(
        step_path,
        expected_sha256=step_sha256,
        expected_size_bytes=step_size,
        canonical_stl_path=tmp_path / "canonical-from-step.stl",
    )

    assert artifact.ok, (artifact.status, artifact.error_type, artifact.error)
    assert artifact.facts["solid_count"] == 1
    assert artifact.facts["is_valid"] is True
    assert (tmp_path / "canonical-from-step.stl").is_file()
    shape = cq.importers.importStep(str(step_path)).val()
    assert shape.isValid()
    assert len(shape.Solids()) == 1

    bore_faces = [
        face
        for face in shape.Faces()
        if face.geomType() == "CYLINDER"
        and 2.0 * face._geomAdaptor().Radius()
        == pytest.approx(TURBINE_ROTOR_VALUES["shaft_bore_diameter_mm"], abs=0.001)
        and face.BoundingBox().zmin
        <= -TURBINE_ROTOR_VALUES["hub_axial_length_mm"] / 2.0 + 0.001
        and face.BoundingBox().zmax
        >= TURBINE_ROTOR_VALUES["hub_axial_length_mm"] / 2.0 - 0.001
    ]
    assert bore_faces

    expected_tip_radius = (
        TURBINE_ROTOR_VALUES["hub_outer_diameter_mm"] / 2.0
        + TURBINE_ROTOR_VALUES["blade_span_mm"]
    )
    maximum_vertex_radius = max(
        math.hypot(vertex.Center().x, vertex.Center().y) for vertex in shape.Vertices()
    )
    assert maximum_vertex_radius == pytest.approx(expected_tip_radius, abs=0.02)
    assert (
        TURBINE_ROTOR_VALUES["casing_bore_diameter_mm"] / 2.0 - maximum_vertex_radius
        == pytest.approx(TURBINE_ROTOR_VALUES["tip_clearance_mm"], abs=0.02)
    )

    bounding_box = shape.BoundingBox()
    assert bounding_box.xlen <= 2.0 * expected_tip_radius + 0.04
    assert bounding_box.ylen <= 2.0 * expected_tip_radius + 0.04
    assert bounding_box.zlen <= TURBINE_ROTOR_VALUES["stage_axial_envelope_mm"] + 0.02
    face_types = Counter(face.geomType() for face in shape.Faces())
    assert face_types["BSPLINE"] >= TURBINE_ROTOR_VALUES["blade_count"] * 8
    bore_radius = TURBINE_ROTOR_VALUES["shaft_bore_diameter_mm"] / 2.0
    hub_radius = TURBINE_ROTOR_VALUES["hub_outer_diameter_mm"] / 2.0
    boss_radius = bore_radius + TURBINE_ROTOR_VALUES["minimum_bore_wall_mm"]
    base_volume = (
        math.pi
        * (hub_radius**2 - bore_radius**2)
        * TURBINE_ROTOR_VALUES["disk_thickness_mm"]
    )
    base_volume += (
        math.pi
        * (boss_radius**2 - bore_radius**2)
        * (
            TURBINE_ROTOR_VALUES["hub_axial_length_mm"]
            - TURBINE_ROTOR_VALUES["disk_thickness_mm"]
        )
    )
    assert shape.Volume() > base_volume
