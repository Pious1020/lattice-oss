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

from recipe_library.recipes.crankcase import (
    CRANKCASE_HIGH_LEVEL_PARAMETERS,
    CRANKCASE_INTERFACE_PARAMETERS,
    CRANKCASE_RECIPE_DEFAULTS,
    crankcase_recipe_record,
    parameterize_crankcase,
)
from recipe_library.selection import build_selection_task


CRANKCASE_PARAMETER_SETS = (
    {
        "case_height_mm": 80.0,
        "case_length_mm": 100.0,
        "case_width_mm": 90.0,
        "deck_thickness_mm": 8.0,
        "head_bolt_circle_diameter_mm": 70.0,
        "head_bolt_count": 4,
        "head_bolt_hole_diameter_mm": 6.0,
        "liner_outer_diameter_mm": 50.0,
        "liner_register_bore_diameter_mm": 50.05,
        "main_bearing_wall_thickness_mm": 8.0,
        "main_bore_axis_height_mm": 30.0,
        "main_bore_diameter_mm": 20.05,
        "main_journal_diameter_mm": 20.0,
        "minimum_case_wall_mm": 4.0,
        "mounting_foot_extension_mm": 8.0,
        "mounting_foot_height_mm": 6.0,
        "rod_swing_radius_mm": 10.0,
        "side_wall_thickness_mm": 5.0,
        "sump_floor_thickness_mm": 5.0,
        "throw_offset_mm": 5.0,
    },
    {
        "case_height_mm": 180.0,
        "case_length_mm": 180.0,
        "case_width_mm": 160.0,
        "deck_thickness_mm": 18.0,
        "head_bolt_circle_diameter_mm": 130.0,
        "head_bolt_count": 6,
        "head_bolt_hole_diameter_mm": 10.0,
        "liner_outer_diameter_mm": 90.0,
        "liner_register_bore_diameter_mm": 90.08,
        "main_bearing_wall_thickness_mm": 18.0,
        "main_bore_axis_height_mm": 80.0,
        "main_bore_diameter_mm": 50.06,
        "main_journal_diameter_mm": 50.0,
        "minimum_case_wall_mm": 8.0,
        "mounting_foot_extension_mm": 20.0,
        "mounting_foot_height_mm": 12.0,
        "rod_swing_radius_mm": 18.0,
        "side_wall_thickness_mm": 12.0,
        "sump_floor_thickness_mm": 12.0,
        "throw_offset_mm": 35.0,
    },
    {
        "case_height_mm": 240.0,
        "case_length_mm": 280.0,
        "case_width_mm": 220.0,
        "deck_thickness_mm": 30.0,
        "head_bolt_circle_diameter_mm": 180.0,
        "head_bolt_count": 8,
        "head_bolt_hole_diameter_mm": 16.0,
        "liner_outer_diameter_mm": 120.0,
        "liner_register_bore_diameter_mm": 120.1,
        "main_bearing_wall_thickness_mm": 30.0,
        "main_bore_axis_height_mm": 120.0,
        "main_bore_diameter_mm": 100.1,
        "main_journal_diameter_mm": 100.0,
        "minimum_case_wall_mm": 10.0,
        "mounting_foot_extension_mm": 35.0,
        "mounting_foot_height_mm": 25.0,
        "rod_swing_radius_mm": 25.0,
        "side_wall_thickness_mm": 20.0,
        "sump_floor_thickness_mm": 25.0,
        "throw_offset_mm": 50.0,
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


def test_crankcase_record_is_policy_valid_and_quarantined() -> None:
    first = crankcase_recipe_record()
    second = crankcase_recipe_record()

    validate_source(first.source.text, policy="untrusted_recipe")
    assert first == second
    assert first.source.sha256 == second.source.sha256
    assert first.admission_status == "quarantined"
    assert first.validation_history == ()
    assert first.execution_policy.allow_trusted_fallback is False
    assert first.execution_policy.requires_split_build_import_measure is True


def test_crankcase_selection_contract_classifies_every_parameter() -> None:
    record = crankcase_recipe_record()
    specs = {item.key: item for item in record.parameters}
    default_keys = {item.key for item in CRANKCASE_RECIPE_DEFAULTS}
    required_keys = set(CRANKCASE_HIGH_LEVEL_PARAMETERS) | set(CRANKCASE_INTERFACE_PARAMETERS)

    assert set(specs) == required_keys | default_keys
    assert not required_keys & default_keys
    assert all(specs[key].required for key in required_keys)

    entry = next(
        item
        for item in build_selection_task("crankcase").catalog
        if item.part_family == "crankcase"
    )
    assert entry.selectable is True
    assert {item.key for item in entry.high_level_parameters} == required_keys
    assert set(entry.host_derived_parameters) == default_keys
    for declaration in CRANKCASE_RECIPE_DEFAULTS:
        spec = specs[declaration.key]
        assert spec.required is False
        assert spec.default == declaration.value
        assert spec.minimum == declaration.minimum
        assert spec.maximum == declaration.maximum
        assert declaration.rationale.strip()


def test_crankcase_declared_defaults_apply_and_brief_value_overrides() -> None:
    required = {
        key: value
        for key, value in CRANKCASE_PARAMETER_SETS[1].items()
        if key in set(CRANKCASE_HIGH_LEVEL_PARAMETERS) | set(CRANKCASE_INTERFACE_PARAMETERS)
    }
    selected = parameterize_crankcase(required)
    defaults = {item.key: item.value for item in CRANKCASE_RECIPE_DEFAULTS}

    assert selected.runner_parameters() == {**required, **defaults}

    required["mounting_foot_extension_mm"] = 22.0
    overridden = parameterize_crankcase(required)
    assert overridden.runner_parameters()["mounting_foot_extension_mm"] == 22.0


@pytest.mark.parametrize(
    "mutation",
    (
        {"main_bore_diameter_mm": 49.0},
        {"liner_register_bore_diameter_mm": 95.0},
        {"case_width_mm": 110.0},
        {"head_bolt_circle_diameter_mm": 100.0},
        {"main_bore_axis_height_mm": 55.0},
        {"side_wall_thickness_mm": 6.0},
    ),
)
def test_crankcase_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float],
) -> None:
    values = {**CRANKCASE_PARAMETER_SETS[1], **mutation}

    with pytest.raises(ValidationError):
        parameterize_crankcase(values)


def test_crankcase_rejects_missing_unknown_and_nonmapping_inputs() -> None:
    missing = dict(CRANKCASE_PARAMETER_SETS[1])
    missing.pop("main_journal_diameter_mm")
    unknown = {**CRANKCASE_PARAMETER_SETS[1], "main_bearing_bore_mm": 50.06}

    with pytest.raises(ValueError):
        parameterize_crankcase(missing)
    with pytest.raises(ValueError):
        parameterize_crankcase(unknown)
    with pytest.raises(ValueError):
        parameterize_crankcase(None)  # type: ignore[arg-type]


@pytest.mark.parametrize("values", CRANKCASE_PARAMETER_SETS)
def test_crankcase_passes_contained_artifact_and_brep_metrology(
    tmp_path: Path,
    values: dict[str, float | int],
) -> None:
    selected = parameterize_crankcase(values)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="crankcase",
        timeout_s=30,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "crankcase.step"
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
    assert envelope["x_size"] == pytest.approx(values["case_length_mm"], abs=0.001)
    assert envelope["y_size"] == pytest.approx(
        values["case_width_mm"] + 2.0 * values["mounting_foot_extension_mm"],
        abs=0.001,
    )
    assert envelope["z_size"] == pytest.approx(values["case_height_mm"], abs=0.001)

    cylinders = _cylinders(step_path)
    main_bores = [
        item
        for item in cylinders
        if item["diameter"] == pytest.approx(values["main_bore_diameter_mm"], abs=0.001)
        and abs(item["direction"][0]) == pytest.approx(1.0, abs=1.0e-6)
        and item["location"][1] == pytest.approx(0.0, abs=0.001)
        and item["location"][2] == pytest.approx(
            values["main_bore_axis_height_mm"], abs=0.001
        )
    ]
    # One cylindrical BREP face can contain the two disconnected wall segments;
    # its single measured axis proves both bearing supports are exactly coaxial.
    assert len(main_bores) >= 1
    assert any(
        item["diameter"]
        == pytest.approx(values["liner_register_bore_diameter_mm"], abs=0.001)
        and abs(item["direction"][2]) == pytest.approx(1.0, abs=1.0e-6)
        and item["location"][0] == pytest.approx(0.0, abs=0.001)
        and item["location"][1] == pytest.approx(0.0, abs=0.001)
        for item in cylinders
    )
    bolt_holes = [
        item
        for item in cylinders
        if item["diameter"]
        == pytest.approx(values["head_bolt_hole_diameter_mm"], abs=0.001)
        and abs(item["direction"][2]) == pytest.approx(1.0, abs=1.0e-6)
        and math.hypot(item["location"][0], item["location"][1])
        == pytest.approx(values["head_bolt_circle_diameter_mm"] / 2.0, abs=0.001)
    ]
    assert len(bolt_holes) == values["head_bolt_count"]

    shape = cq.importers.importStep(str(step_path)).val()
    deck_faces = [
        face for face in shape.Faces() if face.geomType() == "PLANE" and face.Center().z > 0.0
    ]
    assert any(
        face.Center().z == pytest.approx(values["case_height_mm"], abs=0.001)
        for face in deck_faces
    )
