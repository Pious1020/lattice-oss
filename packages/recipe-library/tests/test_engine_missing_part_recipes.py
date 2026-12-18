from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any, Callable

import pytest
from cad_runner import (
    run_generated_part_source,
    verify_generated_step_artifact,
    verify_generated_step_artifact_with_declared_structure,
)
from cad_runner.source_policy import validate_source

from recipe_library.recipes.ball_bearing import (
    ball_bearing_recipe_record,
    parameterize_ball_bearing,
)
from recipe_library.recipes.camshaft_shaft import (
    camshaft_shaft_recipe_record,
    parameterize_camshaft_shaft,
)
from recipe_library.recipes.crankshaft_shaft import (
    crankshaft_shaft_recipe_record,
    parameterize_crankshaft_shaft,
)
from recipe_library.recipes.exhaust_valve import (
    exhaust_valve_recipe_record,
    parameterize_exhaust_valve,
)
from recipe_library.recipes.flywheel import (
    _rim_inner_radius_mm,
    flywheel_recipe_record,
    parameterize_flywheel,
)
from recipe_library.recipes.intake_valve import (
    intake_valve_recipe_record,
    parameterize_intake_valve,
)


RecipeFactory = Callable[[dict[str, float | int]], Any]
RecordFactory = Callable[[], Any]


RECIPE_CASES = (
    (
        "crankshaft_shaft",
        crankshaft_shaft_recipe_record,
        parameterize_crankshaft_shaft,
        {
            "main_journal_diameter_mm": 40.0,
            "main_journal_length_mm": 25.0,
            "throw_interface_diameter_mm": 55.0,
            "throw_interface_length_mm": 30.0,
            "output_stub_diameter_mm": 30.0,
            "output_stub_length_mm": 45.0,
            "output_keyway_width_mm": 6.0,
            "output_keyway_depth_mm": 3.0,
        },
        (55.0, 55.0, 125.0),
        1,
    ),
    (
        "camshaft_shaft",
        camshaft_shaft_recipe_record,
        parameterize_camshaft_shaft,
        {
            "bearing_journal_diameter_mm": 20.0,
            "bearing_journal_length_mm": 18.0,
            "lobe_land_diameter_mm": 30.0,
            "lobe_land_length_mm": 24.0,
            "drive_stub_diameter_mm": 16.0,
            "drive_stub_length_mm": 30.0,
            "drive_keyway_width_mm": 4.0,
            "drive_keyway_depth_mm": 2.0,
        },
        (30.0, 30.0, 90.0),
        1,
    ),
    (
        "intake_valve",
        intake_valve_recipe_record,
        parameterize_intake_valve,
        {
            "head_diameter_mm": 36.0,
            "head_thickness_mm": 6.0,
            "seat_face_width_mm": 1.5,
            "seat_angle_deg": 45.0,
            "stem_diameter_mm": 6.0,
            "stem_length_mm": 90.0,
            "tip_diameter_mm": 7.0,
            "tip_length_mm": 4.0,
        },
        (36.0, 36.0, 100.0),
        1,
    ),
    (
        "exhaust_valve",
        exhaust_valve_recipe_record,
        parameterize_exhaust_valve,
        {
            "head_diameter_mm": 30.0,
            "head_thickness_mm": 7.0,
            "seat_face_width_mm": 1.8,
            "seat_angle_deg": 45.0,
            "stem_diameter_mm": 6.5,
            "stem_length_mm": 92.0,
            "tip_diameter_mm": 7.5,
            "tip_length_mm": 4.0,
        },
        (30.0, 30.0, 103.0),
        1,
    ),
    (
        "ball_bearing",
        ball_bearing_recipe_record,
        parameterize_ball_bearing,
        {
            "ball_count": 10,
            "ball_diameter_mm": 7.0,
            "bore_diameter_mm": 25.0,
            "outer_diameter_mm": 62.0,
            "width_mm": 18.0,
        },
        (62.0, 62.0, 18.0),
        12,
    ),
    (
        "flywheel",
        flywheel_recipe_record,
        parameterize_flywheel,
        {
            "bore_diameter_mm": 20.0,
            "hub_outer_diameter_mm": 50.0,
            "keyway_depth_mm": 3.0,
            "keyway_width_mm": 6.0,
            "material_density_kg_m3": 7800.0,
            "outer_diameter_mm": 300.0,
            "required_inertia_kg_m2": 0.11,
            "web_thickness_mm": 10.0,
            "width_mm": 30.0,
        },
        (300.0, 300.0, 30.0),
        1,
    ),
)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def test_flywheel_declares_canonical_density_and_inertia_units() -> None:
    parameters = {item.key: item for item in flywheel_recipe_record().parameters}

    assert parameters["material_density_kg_m3"].unit == "kg_m3"
    assert parameters["required_inertia_kg_m2"].unit == "kg_m2"


def test_flywheel_radius_solution_preserves_si_polar_inertia() -> None:
    bore_diameter_mm = 20.0
    hub_outer_diameter_mm = 50.0
    density_kg_m3 = 7_800.0
    outer_diameter_mm = 300.0
    required_inertia_kg_m2 = 0.11
    web_thickness_mm = 10.0
    width_mm = 30.0
    rim_inner_radius_mm = _rim_inner_radius_mm(
        bore_diameter_mm,
        hub_outer_diameter_mm,
        density_kg_m3,
        outer_diameter_mm,
        required_inertia_kg_m2,
        web_thickness_mm,
        width_mm,
    )

    bore_radius_mm = bore_diameter_mm / 2.0
    hub_radius_mm = hub_outer_diameter_mm / 2.0
    outer_radius_mm = outer_diameter_mm / 2.0
    solved_inertia_kg_m2 = density_kg_m3 * math.pi * 0.5 * 1.0e-15 * (
        width_mm * (hub_radius_mm**4 - bore_radius_mm**4)
        + web_thickness_mm * (rim_inner_radius_mm**4 - hub_radius_mm**4)
        + width_mm * (outer_radius_mm**4 - rim_inner_radius_mm**4)
    )

    assert solved_inertia_kg_m2 == pytest.approx(required_inertia_kg_m2)


@pytest.mark.parametrize(
    ("_name", "record_factory", "_parameterize", "_values", "_bbox", "_solids"), RECIPE_CASES
)
def test_engine_missing_part_records_are_quarantined_and_policy_valid(
    _name: str,
    record_factory: RecordFactory,
    _parameterize: RecipeFactory,
    _values: dict[str, float | int],
    _bbox: tuple[float, float, float],
    _solids: int,
) -> None:
    record = record_factory()

    validate_source(record.source.text, policy="untrusted_recipe")
    assert record.admission_status == "quarantined"
    assert record.validation_history == ()
    assert record.execution_policy.allow_trusted_fallback is False
    assert record.execution_policy.requires_split_build_import_measure is True


@pytest.mark.parametrize(
    ("name", "_record_factory", "parameterize", "values", "expected_bbox", "expected_solids"),
    RECIPE_CASES,
)
def test_engine_missing_parts_pass_governed_artifact_checks(
    tmp_path: Path,
    name: str,
    _record_factory: RecordFactory,
    parameterize: RecipeFactory,
    values: dict[str, float | int],
    expected_bbox: tuple[float, float, float],
    expected_solids: int,
) -> None:
    selected = parameterize(values)
    output = tmp_path / name
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name=name,
        timeout_s=30,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == expected_solids
    assert built.facts["is_valid"] is True
    step_path = output / f"{name}.step"
    sha256, size_bytes = _identity(step_path)
    if expected_solids > 1:
        artifact = verify_generated_step_artifact_with_declared_structure(
            step_path,
            expected_sha256=sha256,
            expected_size_bytes=size_bytes,
            expected_solid_count=expected_solids,
            canonical_stl_path=tmp_path / f"{name}-canonical.stl",
        )
    else:
        artifact = verify_generated_step_artifact(
            step_path,
            expected_sha256=sha256,
            expected_size_bytes=size_bytes,
            canonical_stl_path=tmp_path / f"{name}-canonical.stl",
        )

    assert artifact.ok, (artifact.status, artifact.error_type, artifact.error)
    assert artifact.facts["solid_count"] == expected_solids
    assert artifact.facts["is_valid"] is True
    bbox = artifact.facts["bounding_box_mm"]
    assert bbox["x_size"] == pytest.approx(expected_bbox[0], abs=0.001)
    assert bbox["y_size"] == pytest.approx(expected_bbox[1], abs=0.001)
    assert bbox["z_size"] == pytest.approx(expected_bbox[2], abs=0.001)
