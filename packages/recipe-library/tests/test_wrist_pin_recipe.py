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

from recipe_library import parameterize_wrist_pin, wrist_pin_recipe_record


WRIST_PIN_PARAMETER_SETS = (
    {
        "inner_diameter_mm": 6.0,
        "length_mm": 15.0,
        "minimum_wall_thickness_mm": 1.0,
        "outer_diameter_mm": 8.0,
    },
    {
        "inner_diameter_mm": 16.0,
        "length_mm": 120.0,
        "minimum_wall_thickness_mm": 2.0,
        "outer_diameter_mm": 20.0,
    },
    {
        "inner_diameter_mm": 60.0,
        "length_mm": 160.0,
        "minimum_wall_thickness_mm": 8.0,
        "outer_diameter_mm": 80.0,
    },
)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _cylinder_diameters(step_path: Path) -> list[float]:
    shape = cq.importers.importStep(str(step_path)).val()
    measured = []
    for face in shape.Faces():
        surface = BRepAdaptor_Surface(face.wrapped)
        if surface.GetType() == GeomAbs_Cylinder:
            measured.append(surface.Cylinder().Radius() * 2.0)
    return measured


def test_wrist_pin_declares_reviewable_relational_defaults() -> None:
    record = wrist_pin_recipe_record()
    defaults = {rule.parameter: rule for rule in record.declared_defaults}

    assert tuple(defaults) == (
        "inner_diameter_mm",
        "minimum_wall_thickness_mm",
    )
    assert {rule.basis for rule in defaults.values()} == {"rule_of_thumb"}
    assert all(rule.rationale and rule.relation for rule in defaults.values())
    assert all(rule.dependencies for rule in defaults.values())
    assert all(rule.minimum < rule.maximum for rule in defaults.values())
    serialized = record.model_dump(mode="json")
    assert len(serialized["declared_defaults"]) == 2


def test_wrist_pin_brief_value_overrides_dependent_default() -> None:
    selected = parameterize_wrist_pin(
        {
            "length_mm": 60.0,
            "minimum_wall_thickness_mm": 4.0,
            "outer_diameter_mm": 22.0,
        }
    )
    complete = selected.runner_parameters()

    assert complete["minimum_wall_thickness_mm"] == 4.0
    assert complete["inner_diameter_mm"] == pytest.approx(14.0)


def test_wrist_pin_record_is_policy_valid_and_quarantined() -> None:
    first = wrist_pin_recipe_record()
    second = wrist_pin_recipe_record()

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
        {"inner_diameter_mm": 18.0},
        {"inner_diameter_mm": 20.0},
        {"length_mm": 19.0},
        {"length_mm": 130.0},
    ),
)
def test_wrist_pin_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float],
) -> None:
    values = {**WRIST_PIN_PARAMETER_SETS[1], **mutation}

    with pytest.raises(ValidationError):
        parameterize_wrist_pin(values)


def test_wrist_pin_rejects_missing_unknown_and_ambiguous_inputs() -> None:
    missing = dict(WRIST_PIN_PARAMETER_SETS[1])
    missing.pop("outer_diameter_mm")
    unknown = {**WRIST_PIN_PARAMETER_SETS[1], "bore_diameter_mm": 16.0}

    with pytest.raises(ValueError):
        parameterize_wrist_pin(missing)
    with pytest.raises(ValueError):
        parameterize_wrist_pin(unknown)
    with pytest.raises(ValueError):
        parameterize_wrist_pin(None)  # type: ignore[arg-type]


@pytest.mark.parametrize("values", WRIST_PIN_PARAMETER_SETS)
def test_wrist_pin_passes_governed_artifact_and_brep_metrology(
    tmp_path: Path,
    values: dict[str, float],
) -> None:
    selected = parameterize_wrist_pin(values)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="wrist_pin",
        timeout_s=30,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "wrist_pin.step"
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
    assert envelope["z_size"] == pytest.approx(values["length_mm"], abs=0.001)

    diameters = _cylinder_diameters(step_path)
    assert any(d == pytest.approx(values["inner_diameter_mm"], abs=0.001) for d in diameters)
    assert any(d == pytest.approx(values["outer_diameter_mm"], abs=0.001) for d in diameters)

    expected_volume = (
        math.pi
        * (
            (values["outer_diameter_mm"] / 2.0) ** 2
            - (values["inner_diameter_mm"] / 2.0) ** 2
        )
        * values["length_mm"]
    )
    assert artifact.facts["volume_mm3"] == pytest.approx(expected_volume, rel=1.0e-7)
