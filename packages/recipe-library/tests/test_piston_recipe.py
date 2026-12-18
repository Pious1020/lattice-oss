from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from agent_orchestrator import cad_verification as verification
from cad_runner import run_generated_part_source, verify_generated_step_artifact
from cad_runner.source_policy import validate_source
from pydantic import ValidationError

from recipe_library import parameterize_piston, piston_recipe_record


PISTON_PARAMETER_SETS = (
    {
        "crown_thickness_mm": 2.0,
        "dome_height_mm": 8.0,
        "outer_diameter_mm": 86.0,
        "overall_height_mm": 70.0,
        "ring_groove_count": 3,
        "ring_groove_depth_mm": 4.0,
        "ring_groove_spacing_mm": 3.0,
        "ring_groove_width_mm": 2.0,
        "skirt_wall_thickness_mm": 9.0,
        "wrist_pin_axis_height_mm": 24.0,
        "wrist_pin_bore_diameter_mm": 22.0,
    },
    {
        "crown_thickness_mm": 2.5,
        "dome_height_mm": 7.0,
        "outer_diameter_mm": 75.0,
        "overall_height_mm": 62.0,
        "ring_groove_count": 3,
        "ring_groove_depth_mm": 3.5,
        "ring_groove_spacing_mm": 2.5,
        "ring_groove_width_mm": 1.8,
        "skirt_wall_thickness_mm": 8.0,
        "wrist_pin_axis_height_mm": 21.0,
        "wrist_pin_bore_diameter_mm": 18.0,
    },
    {
        "crown_thickness_mm": 3.0,
        "dome_height_mm": 10.0,
        "outer_diameter_mm": 100.0,
        "overall_height_mm": 82.0,
        "ring_groove_count": 4,
        "ring_groove_depth_mm": 4.5,
        "ring_groove_spacing_mm": 3.0,
        "ring_groove_width_mm": 2.2,
        "skirt_wall_thickness_mm": 10.0,
        "wrist_pin_axis_height_mm": 28.0,
        "wrist_pin_bore_diameter_mm": 26.0,
    },
)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def test_piston_declares_reviewable_relational_defaults_in_its_record() -> None:
    record = piston_recipe_record()
    defaults = {rule.parameter: rule for rule in record.declared_defaults}

    assert tuple(defaults) == (
        "crown_thickness_mm",
        "dome_height_mm",
        "ring_groove_depth_mm",
        "ring_groove_spacing_mm",
        "ring_groove_width_mm",
        "skirt_wall_thickness_mm",
        "wrist_pin_axis_height_mm",
    )
    assert all(rule.rationale and rule.relation for rule in defaults.values())
    assert all(rule.minimum < rule.maximum for rule in defaults.values())
    assert {rule.basis for rule in defaults.values()} == {"rule_of_thumb"}
    serialized = record.model_dump(mode="json")
    assert len(serialized["declared_defaults"]) == 7


def test_piston_brief_value_overrides_declared_default() -> None:
    brief_values = {
        "crown_thickness_mm": 4.25,
        "outer_diameter_mm": 86.0,
        "overall_height_mm": 70.0,
        "ring_groove_count": 3,
        "skirt_wall_thickness_mm": 7.0,
        "wrist_pin_bore_diameter_mm": 22.0,
    }

    selected = parameterize_piston(brief_values)
    complete = selected.runner_parameters()

    assert complete["crown_thickness_mm"] == 4.25
    assert complete["skirt_wall_thickness_mm"] == 7.0
    assert complete["ring_groove_depth_mm"] == pytest.approx(3.15)
    assert complete["ring_groove_width_mm"] == pytest.approx(1.892)


def test_piston_record_is_immutable_policy_valid_and_not_pretrusted() -> None:
    first = piston_recipe_record()
    second = piston_recipe_record()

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
        {"ring_groove_depth_mm": 8.0, "skirt_wall_thickness_mm": 8.0},
        {"wrist_pin_axis_height_mm": 10.0, "wrist_pin_bore_diameter_mm": 22.0},
        {"ring_groove_count": 5, "wrist_pin_axis_height_mm": 34.0},
    ),
)
def test_piston_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float | int],
) -> None:
    values = {**PISTON_PARAMETER_SETS[0], **mutation}

    with pytest.raises(ValidationError):
        parameterize_piston(values)


@pytest.mark.parametrize("values", PISTON_PARAMETER_SETS)
def test_piston_recipe_passes_governed_artifact_and_brep_checks(
    tmp_path: Path,
    values: dict[str, float | int],
) -> None:
    selected = parameterize_piston(values)
    output = tmp_path / "source-output"

    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="piston",
        timeout_s=30,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "piston.step"
    assert step_path.is_file()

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
    assert envelope["x_size"] == pytest.approx(values["outer_diameter_mm"], abs=0.001)
    assert envelope["y_size"] == pytest.approx(values["outer_diameter_mm"], abs=0.001)
    assert envelope["z_size"] == pytest.approx(values["overall_height_mm"], abs=0.001)

    brief = (
        f"A piston for an internal combustion engine: "
        f"{values['outer_diameter_mm']} mm bore, "
        f"{values['ring_groove_count']} ring grooves, "
        f"a {values['wrist_pin_bore_diameter_mm']} mm wrist pin bore through the skirt, "
        f"domed crown, overall {values['outer_diameter_mm']} x "
        f"{values['outer_diameter_mm']} x {values['overall_height_mm']} mm"
    )
    required, structural = verification.derive_generated_verification_requirements(brief)
    requirement = next(
        item
        for item in required
        if item.check_id == verification.ACKNOWLEDGED_GAP_CHECK_ID
    )
    assert {item.check_id for item in (*required, *structural)} == {
        "overall_envelope",
        verification.ACKNOWLEDGED_GAP_CHECK_ID,
        verification.ARTIFACT_INTEGRITY_CHECK_ID,
    }

    observed = verification._piston_brep_observation({"step_path": str(step_path)})
    measured = verification._evaluate_check(
        requirement,
        {
            "implementation_status": "implemented",
            "tool_id": verification.ACKNOWLEDGED_GAP_CHECK_ID,
            "actual": observed,
            "method": "opencascade_piston_feature_metrology",
        },
    )

    assert measured.status == "verified_correct"
    assert all(
        assertion["status"] == "verified_correct"
        for assertion in measured.actual["assertions"].values()
    )
