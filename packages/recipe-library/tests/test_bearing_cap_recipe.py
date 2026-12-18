from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from cad_runner import run_generated_part_source, verify_generated_step_artifact
from cad_runner.source_policy import validate_source
from pydantic import ValidationError

from recipe_library import parameterize_bearing_cap, bearing_cap_recipe_record


BEARING_CAP_PARAMETER_SETS = (
    {
        "bearing_bore_diameter_mm": 30.0,
        "bolt_center_distance_mm": 50.0,
        "bolt_hole_diameter_mm": 6.0,
        "bolt_row_offset_mm": 20.0,
        "cap_length_mm": 70.0,
        "cap_thickness_mm": 10.0,
        "cap_width_mm": 45.0,
        "minimum_wall_mm": 2.0,
        "outer_corner_radius_mm": 1.0,
    },
    {
        "bearing_bore_diameter_mm": 52.0,
        "bolt_center_distance_mm": 86.0,
        "bolt_hole_diameter_mm": 12.0,
        "bolt_row_offset_mm": 40.0,
        "cap_length_mm": 110.0,
        "cap_thickness_mm": 18.0,
        "cap_width_mm": 70.0,
        "minimum_wall_mm": 3.0,
        "outer_corner_radius_mm": 8.0,
    },
    {
        "bearing_bore_diameter_mm": 100.0,
        "bolt_center_distance_mm": 160.0,
        "bolt_hole_diameter_mm": 24.0,
        "bolt_row_offset_mm": 100.0,
        "cap_length_mm": 220.0,
        "cap_thickness_mm": 45.0,
        "cap_width_mm": 140.0,
        "minimum_wall_mm": 12.0,
        "outer_corner_radius_mm": 12.0,
    },
)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def test_bearing_cap_declares_reviewable_relational_defaults_in_its_record() -> None:
    record = bearing_cap_recipe_record()
    defaults = {rule.parameter: rule for rule in record.declared_defaults}

    assert tuple(defaults) == (
        "bolt_row_offset_mm",
        "minimum_wall_mm",
        "outer_corner_radius_mm",
    )
    assert defaults["bolt_row_offset_mm"].basis == "geometric_relation"
    assert defaults["minimum_wall_mm"].basis == "rule_of_thumb"
    assert defaults["outer_corner_radius_mm"].basis == "rule_of_thumb"
    assert all(rule.rationale and rule.relation for rule in defaults.values())
    assert all(rule.minimum < rule.maximum for rule in defaults.values())
    serialized = record.model_dump(mode="json")
    assert len(serialized["declared_defaults"]) == 3


def test_bearing_cap_brief_values_override_declared_defaults() -> None:
    required_values = {
        "bearing_bore_diameter_mm": 52.0,
        "bolt_center_distance_mm": 86.0,
        "bolt_hole_diameter_mm": 12.0,
        "cap_length_mm": 110.0,
        "cap_thickness_mm": 18.0,
        "cap_width_mm": 70.0,
    }
    defaulted = parameterize_bearing_cap(required_values).runner_parameters()
    assert defaulted["bolt_row_offset_mm"] == 35.0
    assert defaulted["minimum_wall_mm"] == 4.0
    assert defaulted["outer_corner_radius_mm"] == 8.0

    brief_values = {
        **required_values,
        "bolt_row_offset_mm": 40.0,
        "minimum_wall_mm": 5.5,
        "outer_corner_radius_mm": 6.5,
    }
    complete = parameterize_bearing_cap(brief_values).runner_parameters()

    assert complete["bolt_row_offset_mm"] == 40.0
    assert complete["minimum_wall_mm"] == 5.5
    assert complete["outer_corner_radius_mm"] == 6.5


def test_bearing_cap_record_is_immutable_policy_valid_and_not_pretrusted() -> None:
    first = bearing_cap_recipe_record()
    second = bearing_cap_recipe_record()

    validate_source(first.source.text, policy="untrusted_recipe")
    assert first == second
    assert first.source.sha256 == second.source.sha256
    assert first.admission_status == "quarantined"
    assert first.validation_history == ()
    assert first.execution_policy.allow_trusted_fallback is False
    assert first.execution_policy.requires_split_build_import_measure is True


@pytest.mark.parametrize(
    "mutation",
    (
        {"cap_length_mm": 90.0, "bolt_center_distance_mm": 86.0},
        {"bearing_bore_diameter_mm": 90.0, "cap_width_mm": 45.0},
        {"bolt_row_offset_mm": 62.0, "cap_width_mm": 70.0},
    ),
)
def test_bearing_cap_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float],
) -> None:
    with pytest.raises(ValidationError):
        parameterize_bearing_cap({**BEARING_CAP_PARAMETER_SETS[1], **mutation})


@pytest.mark.parametrize("values", BEARING_CAP_PARAMETER_SETS)
def test_bearing_cap_passes_governed_artifact_and_brep_checks(
    tmp_path: Path, values: dict[str, float]
) -> None:
    selected = parameterize_bearing_cap(values)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="bearing-cap",
        timeout_s=60,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "bearing-cap.step"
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
    assert envelope["x_size"] == pytest.approx(values["cap_length_mm"], abs=0.001)
    assert envelope["y_size"] == pytest.approx(values["cap_width_mm"], abs=0.001)
    assert envelope["z_size"] == pytest.approx(values["cap_thickness_mm"], abs=0.001)
