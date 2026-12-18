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

from recipe_library.recipes.aero.axial_compressor_stator import (
    axial_compressor_stator_recipe_record,
    parameterize_axial_compressor_stator,
)


STATOR_VALUES = {
    "airfoil_camber_position_ratio": 0.4,
    "airfoil_camber_ratio": 0.04,
    "casing_bore_diameter_mm": 150.0,
    "casing_register_axial_length_mm": 5.0,
    "casing_register_height_mm": 3.0,
    "inner_gas_path_diameter_mm": 80.0,
    "outer_gas_path_diameter_mm": 140.0,
    "root_chord_mm": 22.0,
    "root_stagger_deg": 20.0,
    "root_thickness_ratio": 0.16,
    "shaft_clearance_diameter_mm": 30.0,
    "stage_outer_envelope_mm": 156.0,
    "stator_axial_length_mm": 30.0,
    "tip_chord_mm": 14.0,
    "tip_thickness_ratio": 0.10,
    "tip_twist_deg": -15.0,
    "vane_count": 12,
    "vane_root_overlap_mm": 2.0,
    "vane_tip_overlap_mm": 2.0,
}


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def test_axial_compressor_stator_record_is_policy_valid_and_quarantined() -> None:
    record = axial_compressor_stator_recipe_record()

    validate_source(record.source.text, policy="untrusted_recipe")
    assert record.admission_status == "quarantined"
    assert record.validation_history == ()
    assert record.execution_policy.allow_trusted_fallback is False
    assert record.execution_policy.requires_split_build_import_measure is True
    assert "loft" in record.source.text
    assert "airfoil_camber_ratio" in record.source.text


@pytest.mark.parametrize(
    "mutation",
    (
        {"outer_gas_path_diameter_mm": 80.0},
        {"tip_chord_mm": 30.0},
        {"stage_outer_envelope_mm": 155.0},
        {"vane_count": 24, "root_chord_mm": 50.0, "root_thickness_ratio": 0.20},
    ),
)
def test_axial_compressor_stator_rejects_inconsistent_interfaces(
    mutation: dict[str, float | int],
) -> None:
    with pytest.raises(ValidationError):
        parameterize_axial_compressor_stator({**STATOR_VALUES, **mutation})


def test_axial_compressor_stator_passes_contained_artifact_and_brep_metrology(
    tmp_path: Path,
) -> None:
    selected = parameterize_axial_compressor_stator(STATOR_VALUES)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="axial-compressor-stator",
        timeout_s=180,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "axial-compressor-stator.step"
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
    shape = cq.importers.importStep(str(step_path)).val()
    assert shape.isValid()
    assert len(shape.Solids()) == 1

    maximum_radius = max(math.hypot(vertex.Center().x, vertex.Center().y) for vertex in shape.Vertices())
    assert 2.0 * maximum_radius == pytest.approx(STATOR_VALUES["stage_outer_envelope_mm"], abs=0.02)
    face_types = Counter(face.geomType() for face in shape.Faces())
    assert face_types["BSPLINE"] >= STATOR_VALUES["vane_count"] * 8
    assert any(
        2.0 * face._geomAdaptor().Radius()
        == pytest.approx(STATOR_VALUES["shaft_clearance_diameter_mm"], abs=0.001)
        for face in shape.Faces()
        if face.geomType() == "CYLINDER"
    )
