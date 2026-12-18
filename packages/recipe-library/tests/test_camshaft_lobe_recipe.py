from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from cad_runner import run_generated_part_source, verify_generated_step_artifact
from cad_runner.source_policy import validate_source
from pydantic import ValidationError

from recipe_library import parameterize_camshaft_lobe, camshaft_lobe_recipe_record


CAMSHAFT_LOBE_PARAMETER_SETS = (
    {
        "base_circle_diameter_mm": 20.0,
        "valve_lift_mm": 2.0,
        "lobe_width_mm": 8.0,
        "shaft_bore_diameter_mm": 6.0,
        "opening_flank_angle_deg": 30.0,
        "closing_flank_angle_deg": 30.0,
        "nose_dwell_angle_deg": 5.0,
    },
    {
        "base_circle_diameter_mm": 30.0,
        "valve_lift_mm": 8.0,
        "lobe_width_mm": 24.0,
        "shaft_bore_diameter_mm": 20.0,
        "opening_flank_angle_deg": 95.0,
        "closing_flank_angle_deg": 135.0,
        "nose_dwell_angle_deg": 30.0,
    },
    {
        "base_circle_diameter_mm": 80.0,
        "valve_lift_mm": 20.0,
        "lobe_width_mm": 50.0,
        "shaft_bore_diameter_mm": 40.0,
        "opening_flank_angle_deg": 120.0,
        "closing_flank_angle_deg": 150.0,
        "nose_dwell_angle_deg": 45.0,
    },
)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def test_camshaft_lobe_record_is_immutable_policy_valid_and_not_pretrusted() -> None:
    first = camshaft_lobe_recipe_record()
    second = camshaft_lobe_recipe_record()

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
        {"base_circle_diameter_mm": 20.0, "shaft_bore_diameter_mm": 16.0},
        {
            "opening_flank_angle_deg": 160.0,
            "closing_flank_angle_deg": 180.0,
            "nose_dwell_angle_deg": 10.0,
        },
        {"base_circle_diameter_mm": 20.0, "valve_lift_mm": 16.0},
    ),
)
def test_camshaft_lobe_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float],
) -> None:
    with pytest.raises(ValidationError):
        parameterize_camshaft_lobe({**CAMSHAFT_LOBE_PARAMETER_SETS[1], **mutation})


@pytest.mark.parametrize("values", CAMSHAFT_LOBE_PARAMETER_SETS)
def test_camshaft_lobe_passes_governed_artifact_and_brep_checks(
    tmp_path: Path, values: dict[str, float]
) -> None:
    selected = parameterize_camshaft_lobe(values)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="camshaft-lobe",
        timeout_s=60,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "camshaft-lobe.step"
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
    assert envelope["z_size"] == pytest.approx(values["lobe_width_mm"], abs=0.001)
    assert envelope["x_size"] > values["base_circle_diameter_mm"]
    assert envelope["y_size"] >= values["base_circle_diameter_mm"]
    assert envelope["x_size"] <= values["base_circle_diameter_mm"] + 2.0 * values["valve_lift_mm"]
    assert envelope["y_size"] <= values["base_circle_diameter_mm"] + 2.0 * values["valve_lift_mm"]
