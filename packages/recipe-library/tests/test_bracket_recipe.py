from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from cad_runner import run_generated_part_source, verify_generated_step_artifact
from cad_runner.source_policy import validate_source
from pydantic import ValidationError

from recipe_library import bracket_recipe_record, parameterize_bracket
from recipe_library.recipes.bracket import (
    BRACKET_HIGH_LEVEL_PARAMETERS,
    BRACKET_INTERFACE_PARAMETERS,
    BRACKET_RECIPE_DEFAULTS,
)
from recipe_library.selection import build_selection_task


BRACKET_PARAMETER_SETS = (
    {
        "bracket_width_mm": 40.0,
        "horizontal_leg_length_mm": 35.0,
        "vertical_leg_height_mm": 40.0,
        "plate_thickness_mm": 4.0,
        "mounting_hole_diameter_mm": 4.0,
        "hole_spacing_mm": 15.0,
        "inside_fillet_radius_mm": 2.0,
        "minimum_edge_wall_mm": 2.0,
    },
    {
        "bracket_width_mm": 80.0,
        "horizontal_leg_length_mm": 60.0,
        "vertical_leg_height_mm": 80.0,
        "plate_thickness_mm": 8.0,
        "mounting_hole_diameter_mm": 10.0,
        "hole_spacing_mm": 40.0,
        "inside_fillet_radius_mm": 8.0,
        "minimum_edge_wall_mm": 4.0,
    },
    {
        "bracket_width_mm": 120.0,
        "horizontal_leg_length_mm": 110.0,
        "vertical_leg_height_mm": 140.0,
        "plate_thickness_mm": 12.0,
        "mounting_hole_diameter_mm": 16.0,
        "hole_spacing_mm": 70.0,
        "inside_fillet_radius_mm": 16.0,
        "minimum_edge_wall_mm": 8.0,
    },
)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def test_bracket_record_is_immutable_policy_valid_and_not_pretrusted() -> None:
    first = bracket_recipe_record()
    second = bracket_recipe_record()
    validate_source(first.source.text, policy="untrusted_recipe")
    assert first == second
    assert first.admission_status == "quarantined"
    assert first.validation_history == ()
    assert first.execution_policy.allow_trusted_fallback is False
    assert first.execution_policy.requires_split_build_import_measure is True


def test_bracket_selection_contract_classifies_every_parameter() -> None:
    record = bracket_recipe_record()
    specs = {item.key: item for item in record.parameters}
    default_keys = {item.key for item in BRACKET_RECIPE_DEFAULTS}
    required_keys = set(BRACKET_HIGH_LEVEL_PARAMETERS) | set(BRACKET_INTERFACE_PARAMETERS)

    assert set(specs) == required_keys | default_keys
    assert not required_keys & default_keys
    assert all(specs[key].required for key in required_keys)

    entry = next(
        item
        for item in build_selection_task("bracket").catalog
        if item.part_family == "bracket"
    )
    assert entry.selectable is True
    assert {item.key for item in entry.high_level_parameters} == required_keys
    assert set(entry.host_derived_parameters) == default_keys
    for declaration in BRACKET_RECIPE_DEFAULTS:
        spec = specs[declaration.key]
        assert spec.required is False
        assert spec.default == declaration.value
        assert spec.minimum == declaration.minimum
        assert spec.maximum == declaration.maximum
        assert declaration.rationale.strip()


def test_bracket_declared_default_applies_and_brief_value_overrides() -> None:
    required = {
        key: value
        for key, value in BRACKET_PARAMETER_SETS[1].items()
        if key in BRACKET_HIGH_LEVEL_PARAMETERS
    }
    selected = parameterize_bracket(required)
    assert selected.runner_parameters()["minimum_edge_wall_mm"] == 4.0

    required["minimum_edge_wall_mm"] = 5.0
    overridden = parameterize_bracket(required)
    assert overridden.runner_parameters()["minimum_edge_wall_mm"] == 5.0


@pytest.mark.parametrize(
    "mutation",
    (
        {"bracket_width_mm": 70.0, "hole_spacing_mm": 80.0},
        {"horizontal_leg_length_mm": 35.0, "inside_fillet_radius_mm": 30.0},
        {
            "vertical_leg_height_mm": 40.0,
            "mounting_hole_diameter_mm": 24.0,
            "minimum_edge_wall_mm": 12.0,
        },
    ),
)
def test_bracket_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float],
) -> None:
    with pytest.raises(ValidationError):
        parameterize_bracket({**BRACKET_PARAMETER_SETS[1], **mutation})


@pytest.mark.parametrize("values", BRACKET_PARAMETER_SETS)
def test_bracket_passes_governed_artifact_and_brep_checks(
    tmp_path: Path, values: dict[str, float]
) -> None:
    selected = parameterize_bracket(values)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source, selected.runner_parameters(), output, name="bracket", timeout_s=120
    )
    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "bracket.step"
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
    assert envelope["x_size"] == pytest.approx(values["bracket_width_mm"], abs=0.001)
    assert envelope["y_size"] == pytest.approx(values["horizontal_leg_length_mm"], abs=0.001)
    assert envelope["z_size"] == pytest.approx(values["vertical_leg_height_mm"], abs=0.001)
