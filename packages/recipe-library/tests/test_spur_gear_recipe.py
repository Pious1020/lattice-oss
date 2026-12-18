from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from cad_runner import run_generated_part_source, verify_generated_step_artifact
from cad_runner.source_policy import validate_source
from pydantic import ValidationError

from recipe_library import parameterize_spur_gear, spur_gear_recipe_record


SPUR_GEAR_PARAMETER_SETS = (
    {
        "tooth_count": 12,
        "module_mm": 1.0,
        "pressure_angle_deg": 14.5,
        "face_width_mm": 5.0,
        "bore_diameter_mm": 4.0,
        "keyway_width_mm": 2.0,
        "keyway_depth_mm": 1.0,
    },
    {
        "tooth_count": 32,
        "module_mm": 2.0,
        "pressure_angle_deg": 20.0,
        "face_width_mm": 20.0,
        "bore_diameter_mm": 20.0,
        "keyway_width_mm": 6.0,
        "keyway_depth_mm": 3.0,
    },
    {
        "tooth_count": 80,
        "module_mm": 6.0,
        "pressure_angle_deg": 30.0,
        "face_width_mm": 60.0,
        "bore_diameter_mm": 100.0,
        "keyway_width_mm": 20.0,
        "keyway_depth_mm": 12.0,
    },
)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def test_spur_gear_declares_nonstandard_keyway_rules_honestly() -> None:
    record = spur_gear_recipe_record()
    defaults = {rule.parameter: rule for rule in record.declared_defaults}

    assert tuple(defaults) == ("keyway_depth_mm", "keyway_width_mm")
    assert {rule.basis for rule in defaults.values()} == {"rule_of_thumb"}
    assert {rule.standards_status for rule in defaults.values()} == {
        "not_standard_based"
    }
    assert defaults["keyway_depth_mm"].source_parameter == "module_mm"
    assert defaults["keyway_width_mm"].source_parameter == "bore_diameter_mm"
    assert all("DIN 6885-1:2021-11" in rule.rationale for rule in defaults.values())
    assert all(rule.rationale and rule.relation for rule in defaults.values())
    assert all(rule.minimum < rule.maximum for rule in defaults.values())
    serialized = record.model_dump(mode="json")
    assert len(serialized["declared_defaults"]) == 2


def test_spur_gear_brief_values_override_keyway_defaults() -> None:
    selected = parameterize_spur_gear(
        {
            "bore_diameter_mm": 20.0,
            "face_width_mm": 20.0,
            "keyway_depth_mm": 3.0,
            "keyway_width_mm": 6.0,
            "module_mm": 2.0,
            "pressure_angle_deg": 20.0,
            "tooth_count": 24,
        }
    )
    complete = selected.runner_parameters()

    assert complete["keyway_depth_mm"] == 3.0
    assert complete["keyway_width_mm"] == 6.0


def test_spur_gear_record_is_immutable_policy_valid_and_not_pretrusted() -> None:
    first = spur_gear_recipe_record()
    second = spur_gear_recipe_record()

    validate_source(first.source.text, policy="untrusted_recipe")
    assert "involute = t - math.atan(t)" in first.source.text
    assert first == second
    assert first.source.sha256 == second.source.sha256
    assert first.admission_status == "quarantined"
    assert first.validation_history == ()
    assert first.execution_policy.allow_trusted_fallback is False
    assert first.execution_policy.requires_split_build_import_measure is True


@pytest.mark.parametrize(
    "mutation",
    (
        {"bore_diameter_mm": 50.0, "keyway_depth_mm": 12.0},
        {"bore_diameter_mm": 20.0, "keyway_width_mm": 16.0},
        {"module_mm": 4.0, "face_width_mm": 8.0},
    ),
)
def test_spur_gear_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float],
) -> None:
    with pytest.raises(ValidationError):
        parameterize_spur_gear({**SPUR_GEAR_PARAMETER_SETS[1], **mutation})


@pytest.mark.parametrize("values", SPUR_GEAR_PARAMETER_SETS)
def test_spur_gear_passes_governed_artifact_and_brep_checks(
    tmp_path: Path, values: dict[str, float | int]
) -> None:
    selected = parameterize_spur_gear(values)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="spur-gear",
        timeout_s=120,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "spur-gear.step"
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
    outside_diameter = values["module_mm"] * (values["tooth_count"] + 2)
    assert envelope["x_size"] == pytest.approx(outside_diameter, abs=0.03)
    assert envelope["y_size"] == pytest.approx(outside_diameter, abs=0.03)
    assert envelope["z_size"] == pytest.approx(values["face_width_mm"], abs=0.001)
