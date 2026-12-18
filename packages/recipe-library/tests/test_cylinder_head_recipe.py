from __future__ import annotations

import hashlib
import math
from pathlib import Path

import cadquery as cq
import pytest
from cad_runner import run_generated_part_source, verify_generated_step_artifact
from cad_runner.source_policy import validate_source
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Cylinder
from pydantic import ValidationError

from recipe_library.recipes.cylinder_head import (
    CYLINDER_HEAD_HIGH_LEVEL_PARAMETERS,
    CYLINDER_HEAD_INTERFACE_PARAMETERS,
    CYLINDER_HEAD_RECIPE_DEFAULTS,
    cylinder_head_recipe_record,
    parameterize_cylinder_head,
)
from recipe_library.selection import build_selection_task


CYLINDER_HEAD_PARAMETER_SETS = (
    {
        "combustion_chamber_diameter_mm": 50.0,
        "combustion_chamber_volume_mm3": 5_000.0,
        "head_bolt_circle_diameter_mm": 70.0,
        "head_bolt_count": 4,
        "head_bolt_hole_diameter_mm": 6.0,
        "head_height_mm": 40.0,
        "head_length_mm": 90.0,
        "head_width_mm": 90.0,
        "liner_outer_diameter_mm": 50.0,
        "liner_register_bore_diameter_mm": 50.05,
        "liner_register_depth_mm": 1.0,
        "minimum_wall_mm": 4.0,
        "spark_bore_diameter_mm": 8.0,
        "valve_guide_bore_diameter_mm": 5.0,
        "valve_seat_bore_diameter_mm": 14.0,
        "valve_seat_depth_mm": 2.0,
        "valve_spacing_mm": 30.0,
        "valve_stem_diameter_mm": 4.9,
    },
    {
        "combustion_chamber_diameter_mm": 90.0,
        "combustion_chamber_volume_mm3": 50_000.0,
        "head_bolt_circle_diameter_mm": 130.0,
        "head_bolt_count": 6,
        "head_bolt_hole_diameter_mm": 10.0,
        "head_height_mm": 80.0,
        "head_length_mm": 170.0,
        "head_width_mm": 160.0,
        "liner_outer_diameter_mm": 90.0,
        "liner_register_bore_diameter_mm": 90.08,
        "liner_register_depth_mm": 3.0,
        "minimum_wall_mm": 8.0,
        "spark_bore_diameter_mm": 10.0,
        "valve_guide_bore_diameter_mm": 10.0,
        "valve_seat_bore_diameter_mm": 30.0,
        "valve_seat_depth_mm": 5.0,
        "valve_spacing_mm": 58.0,
        "valve_stem_diameter_mm": 9.94,
    },
    {
        "combustion_chamber_diameter_mm": 140.0,
        "combustion_chamber_volume_mm3": 150_000.0,
        "head_bolt_circle_diameter_mm": 180.0,
        "head_bolt_count": 8,
        "head_bolt_hole_diameter_mm": 16.0,
        "head_height_mm": 140.0,
        "head_length_mm": 260.0,
        "head_width_mm": 220.0,
        "liner_outer_diameter_mm": 140.0,
        "liner_register_bore_diameter_mm": 140.1,
        "liner_register_depth_mm": 8.0,
        "minimum_wall_mm": 10.0,
        "spark_bore_diameter_mm": 10.0,
        "valve_guide_bore_diameter_mm": 17.1,
        "valve_seat_bore_diameter_mm": 50.0,
        "valve_seat_depth_mm": 10.0,
        "valve_spacing_mm": 80.0,
        "valve_stem_diameter_mm": 17.0,
    },
)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _cylinders(step_path: Path) -> list[dict[str, object]]:
    shape = cq.importers.importStep(str(step_path)).val()
    measured: list[dict[str, object]] = []
    for face in shape.Faces():
        surface = BRepAdaptor_Surface(face.wrapped)
        if surface.GetType() != GeomAbs_Cylinder:
            continue
        cylinder = surface.Cylinder()
        location = cylinder.Axis().Location()
        direction = cylinder.Axis().Direction()
        measured.append(
            {
                "diameter": cylinder.Radius() * 2.0,
                "location": (location.X(), location.Y(), location.Z()),
                "direction": (direction.X(), direction.Y(), direction.Z()),
            }
        )
    return measured


def test_cylinder_head_record_is_policy_valid_and_quarantined() -> None:
    first = cylinder_head_recipe_record()
    second = cylinder_head_recipe_record()

    validate_source(first.source.text, policy="untrusted_recipe")
    assert first == second
    assert first.source.sha256 == second.source.sha256
    assert first.admission_status == "quarantined"
    assert first.validation_history == ()
    assert first.execution_policy.allow_trusted_fallback is False
    assert first.execution_policy.requires_split_build_import_measure is True


def test_cylinder_head_selection_contract_classifies_every_parameter() -> None:
    record = cylinder_head_recipe_record()
    specs = {item.key: item for item in record.parameters}
    default_keys = {item.key for item in CYLINDER_HEAD_RECIPE_DEFAULTS}
    required_keys = set(CYLINDER_HEAD_HIGH_LEVEL_PARAMETERS) | set(
        CYLINDER_HEAD_INTERFACE_PARAMETERS
    )

    assert set(specs) == required_keys | default_keys
    assert not required_keys & default_keys
    assert all(specs[key].required for key in required_keys)

    entry = next(
        item
        for item in build_selection_task("cylinder head").catalog
        if item.part_family == "cylinder_head"
    )
    assert entry.selectable is True
    assert {item.key for item in entry.high_level_parameters} == required_keys
    assert set(entry.host_derived_parameters) == default_keys
    for declaration in CYLINDER_HEAD_RECIPE_DEFAULTS:
        spec = specs[declaration.key]
        assert spec.required is False
        assert spec.default == declaration.value
        assert spec.minimum == declaration.minimum
        assert spec.maximum == declaration.maximum
        assert declaration.rationale.strip()


def test_cylinder_head_declared_defaults_apply_and_brief_value_overrides() -> None:
    required_keys = set(CYLINDER_HEAD_HIGH_LEVEL_PARAMETERS) | set(
        CYLINDER_HEAD_INTERFACE_PARAMETERS
    )
    required = {
        key: value
        for key, value in CYLINDER_HEAD_PARAMETER_SETS[1].items()
        if key in required_keys
    }
    selected = parameterize_cylinder_head(required)
    defaults = {item.key: item.value for item in CYLINDER_HEAD_RECIPE_DEFAULTS}

    assert selected.runner_parameters() == {**required, **defaults}

    required["valve_seat_depth_mm"] = 7.0
    overridden = parameterize_cylinder_head(required)
    assert overridden.runner_parameters()["valve_seat_depth_mm"] == 7.0


@pytest.mark.parametrize(
    "mutation",
    (
        {"liner_register_bore_diameter_mm": 94.0},
        {"valve_guide_bore_diameter_mm": 9.0},
        {"combustion_chamber_diameter_mm": 95.0},
        {"valve_spacing_mm": 40.0},
        {"head_bolt_circle_diameter_mm": 110.0},
        {"minimum_wall_mm": 15.0},
    ),
)
def test_cylinder_head_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float],
) -> None:
    values = {**CYLINDER_HEAD_PARAMETER_SETS[1], **mutation}

    with pytest.raises(ValidationError):
        parameterize_cylinder_head(values)


def test_cylinder_head_rejects_missing_unknown_and_nonmapping_inputs() -> None:
    missing = dict(CYLINDER_HEAD_PARAMETER_SETS[1])
    missing.pop("valve_stem_diameter_mm")
    unknown = {**CYLINDER_HEAD_PARAMETER_SETS[1], "guide_fit_diameter_mm": 9.94}

    with pytest.raises(ValueError):
        parameterize_cylinder_head(missing)
    with pytest.raises(ValueError):
        parameterize_cylinder_head(unknown)
    with pytest.raises(ValueError):
        parameterize_cylinder_head(None)  # type: ignore[arg-type]


@pytest.mark.parametrize("values", CYLINDER_HEAD_PARAMETER_SETS)
def test_cylinder_head_passes_contained_artifact_and_brep_metrology(
    tmp_path: Path,
    values: dict[str, float | int],
) -> None:
    selected = parameterize_cylinder_head(values)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="cylinder_head",
        timeout_s=30,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "cylinder_head.step"
    step_sha256, step_size = _identity(step_path)
    artifact = verify_generated_step_artifact(
        step_path,
        expected_sha256=step_sha256,
        expected_size_bytes=step_size,
        canonical_stl_path=tmp_path / "canonical.stl",
    )

    assert artifact.ok, (artifact.status, artifact.error_type, artifact.error)
    assert artifact.facts["solid_count"] == 1
    assert artifact.facts["is_valid"] is True
    envelope = artifact.facts["bounding_box_mm"]
    assert envelope["x_size"] == pytest.approx(values["head_length_mm"], abs=0.001)
    assert envelope["y_size"] == pytest.approx(values["head_width_mm"], abs=0.001)
    assert envelope["z_size"] == pytest.approx(values["head_height_mm"], abs=0.001)

    cylinders = _cylinders(step_path)
    assert any(
        item["diameter"]
        == pytest.approx(values["liner_register_bore_diameter_mm"], abs=0.001)
        and abs(item["direction"][2]) == pytest.approx(1.0, abs=1.0e-6)
        and item["location"][0] == pytest.approx(0.0, abs=0.001)
        and item["location"][1] == pytest.approx(0.0, abs=0.001)
        for item in cylinders
    )
    assert any(
        item["diameter"]
        == pytest.approx(values["combustion_chamber_diameter_mm"], abs=0.001)
        and item["location"][0] == pytest.approx(0.0, abs=0.001)
        and item["location"][1] == pytest.approx(0.0, abs=0.001)
        for item in cylinders
    )

    seat_bores = [
        item
        for item in cylinders
        if item["diameter"]
        == pytest.approx(values["valve_seat_bore_diameter_mm"], abs=0.001)
        and item["location"][1] == pytest.approx(0.0, abs=0.001)
        and abs(item["location"][0])
        == pytest.approx(values["valve_spacing_mm"] / 2.0, abs=0.001)
    ]
    guide_bores = [
        item
        for item in cylinders
        if item["diameter"]
        == pytest.approx(values["valve_guide_bore_diameter_mm"], abs=0.001)
        and item["location"][1] == pytest.approx(0.0, abs=0.001)
        and abs(item["location"][0])
        == pytest.approx(values["valve_spacing_mm"] / 2.0, abs=0.001)
    ]
    assert len(seat_bores) == 2
    assert len(guide_bores) == 2
    assert any(
        item["diameter"] == pytest.approx(values["spark_bore_diameter_mm"], abs=0.001)
        and item["location"][0] == pytest.approx(0.0, abs=0.001)
        and item["location"][1] == pytest.approx(0.0, abs=0.001)
        for item in cylinders
    )
    bolt_holes = [
        item
        for item in cylinders
        if item["diameter"]
        == pytest.approx(values["head_bolt_hole_diameter_mm"], abs=0.001)
        and math.hypot(item["location"][0], item["location"][1])
        == pytest.approx(values["head_bolt_circle_diameter_mm"] / 2.0, abs=0.001)
    ]
    assert len(bolt_holes) == values["head_bolt_count"]

    shape = cq.importers.importStep(str(step_path)).val()
    assert any(
        face.geomType() == "PLANE" and face.Center().z == pytest.approx(0.0, abs=0.001)
        for face in shape.Faces()
    )
    chamber_roof = (
        values["liner_register_depth_mm"]
        + values["combustion_chamber_volume_mm3"]
        / (math.pi * (values["combustion_chamber_diameter_mm"] / 2.0) ** 2)
    )
    assert any(
        face.geomType() == "PLANE"
        and face.Center().z == pytest.approx(chamber_roof, abs=0.001)
        for face in shape.Faces()
    )
