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

from recipe_library import cylinder_liner_recipe_record, parameterize_cylinder_liner


CYLINDER_LINER_PARAMETER_SETS = (
    {
        "bore_diameter_mm": 30.0,
        "flange_outer_diameter_mm": 40.0,
        "flange_thickness_mm": 2.0,
        "length_mm": 40.0,
        "minimum_deck_land_mm": 2.0,
        "minimum_wall_thickness_mm": 1.5,
        "wall_thickness_mm": 1.5,
    },
    {
        "bore_diameter_mm": 80.0,
        "flange_outer_diameter_mm": 90.0,
        "flange_thickness_mm": 6.0,
        "length_mm": 150.0,
        "minimum_deck_land_mm": 5.0,
        "minimum_wall_thickness_mm": 4.0,
        "wall_thickness_mm": 5.0,
    },
    {
        "bore_diameter_mm": 200.0,
        "flange_outer_diameter_mm": 260.0,
        "flange_thickness_mm": 20.0,
        "length_mm": 400.0,
        "minimum_deck_land_mm": 20.0,
        "minimum_wall_thickness_mm": 12.0,
        "wall_thickness_mm": 20.0,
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


def test_cylinder_liner_declares_reviewable_relational_defaults() -> None:
    record = cylinder_liner_recipe_record()
    defaults = {rule.parameter: rule for rule in record.declared_defaults}

    assert tuple(defaults) == (
        "flange_outer_diameter_mm",
        "flange_thickness_mm",
        "minimum_deck_land_mm",
        "minimum_wall_thickness_mm",
        "wall_thickness_mm",
    )
    assert defaults["flange_outer_diameter_mm"].basis == "geometric_relation"
    assert {
        rule.basis
        for key, rule in defaults.items()
        if key != "flange_outer_diameter_mm"
    } == {"rule_of_thumb"}
    assert all(rule.rationale and rule.relation for rule in defaults.values())
    assert all(rule.dependencies for rule in defaults.values())
    assert all(rule.minimum < rule.maximum for rule in defaults.values())
    serialized = record.model_dump(mode="json")
    assert len(serialized["declared_defaults"]) == 5


def test_cylinder_liner_brief_value_overrides_dependent_defaults() -> None:
    selected = parameterize_cylinder_liner(
        {
            "bore_diameter_mm": 86.0,
            "length_mm": 160.0,
            "wall_thickness_mm": 6.0,
        }
    )
    complete = selected.runner_parameters()

    assert complete["wall_thickness_mm"] == 6.0
    assert complete["minimum_wall_thickness_mm"] == pytest.approx(4.5)
    assert complete["minimum_deck_land_mm"] == pytest.approx(7.5)
    assert complete["flange_outer_diameter_mm"] == pytest.approx(101.0)
    assert complete["flange_thickness_mm"] == pytest.approx(12.8)


def test_cylinder_liner_record_is_policy_valid_and_quarantined() -> None:
    first = cylinder_liner_recipe_record()
    second = cylinder_liner_recipe_record()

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
        {"wall_thickness_mm": 3.0, "minimum_wall_thickness_mm": 4.0},
        {"flange_outer_diameter_mm": 85.0},
        {"flange_outer_diameter_mm": 88.0, "minimum_deck_land_mm": 5.0},
        {"flange_thickness_mm": 20.0, "length_mm": 40.0},
    ),
)
def test_cylinder_liner_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float],
) -> None:
    values = {**CYLINDER_LINER_PARAMETER_SETS[1], **mutation}

    with pytest.raises(ValidationError):
        parameterize_cylinder_liner(values)


def test_cylinder_liner_rejects_missing_unknown_and_ambiguous_inputs() -> None:
    missing = dict(CYLINDER_LINER_PARAMETER_SETS[1])
    missing.pop("bore_diameter_mm")
    unknown = {**CYLINDER_LINER_PARAMETER_SETS[1], "inside_diameter_mm": 80.0}

    with pytest.raises(ValueError):
        parameterize_cylinder_liner(missing)
    with pytest.raises(ValueError):
        parameterize_cylinder_liner(unknown)
    with pytest.raises(ValueError):
        parameterize_cylinder_liner(None)  # type: ignore[arg-type]


@pytest.mark.parametrize("values", CYLINDER_LINER_PARAMETER_SETS)
def test_cylinder_liner_passes_governed_artifact_and_brep_metrology(
    tmp_path: Path,
    values: dict[str, float],
) -> None:
    selected = parameterize_cylinder_liner(values)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="cylinder_liner",
        timeout_s=30,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "cylinder_liner.step"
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
    assert envelope["x_size"] == pytest.approx(values["flange_outer_diameter_mm"], abs=0.001)
    assert envelope["y_size"] == pytest.approx(values["flange_outer_diameter_mm"], abs=0.001)
    assert envelope["z_size"] == pytest.approx(values["length_mm"], abs=0.001)

    diameters = _cylinder_diameters(step_path)
    barrel_outer_diameter = values["bore_diameter_mm"] + 2.0 * values["wall_thickness_mm"]
    assert any(d == pytest.approx(values["bore_diameter_mm"], abs=0.001) for d in diameters)
    assert any(d == pytest.approx(barrel_outer_diameter, abs=0.001) for d in diameters)
    assert any(d == pytest.approx(values["flange_outer_diameter_mm"], abs=0.001) for d in diameters)

    bore_radius = values["bore_diameter_mm"] / 2.0
    barrel_radius = barrel_outer_diameter / 2.0
    flange_radius = values["flange_outer_diameter_mm"] / 2.0
    expected_volume = math.pi * (barrel_radius**2 - bore_radius**2) * values["length_mm"]
    expected_volume += (
        math.pi
        * (flange_radius**2 - barrel_radius**2)
        * values["flange_thickness_mm"]
    )
    assert artifact.facts["volume_mm3"] == pytest.approx(expected_volume, rel=1.0e-7)
