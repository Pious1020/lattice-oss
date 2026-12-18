from __future__ import annotations

import hashlib
from pathlib import Path

import cadquery as cq
import pytest
from cad_runner import run_generated_part_source, verify_generated_step_artifact
from cad_runner.source_policy import validate_source
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Cylinder
from pydantic import ValidationError

from recipe_library import crankshaft_throw_recipe_record, parameterize_crankshaft_throw


CRANKSHAFT_THROW_PARAMETER_SETS = (
    {
        "counterweight_diameter_mm": 30.0,
        "counterweight_offset_mm": 5.0,
        "main_journal_diameter_mm": 15.0,
        "main_journal_length_mm": 8.0,
        "minimum_web_radial_wall_mm": 2.0,
        "rod_journal_diameter_mm": 12.0,
        "rod_journal_length_mm": 8.0,
        "throw_offset_mm": 5.0,
        "web_thickness_mm": 5.0,
    },
    {
        "counterweight_diameter_mm": 70.0,
        "counterweight_offset_mm": 15.0,
        "main_journal_diameter_mm": 50.0,
        "main_journal_length_mm": 20.0,
        "minimum_web_radial_wall_mm": 5.0,
        "rod_journal_diameter_mm": 40.0,
        "rod_journal_length_mm": 28.0,
        "throw_offset_mm": 20.0,
        "web_thickness_mm": 12.0,
    },
    {
        "counterweight_diameter_mm": 180.0,
        "counterweight_offset_mm": 80.0,
        "main_journal_diameter_mm": 100.0,
        "main_journal_length_mm": 80.0,
        "minimum_web_radial_wall_mm": 20.0,
        "rod_journal_diameter_mm": 90.0,
        "rod_journal_length_mm": 80.0,
        "throw_offset_mm": 75.0,
        "web_thickness_mm": 50.0,
    },
)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _cylinders(step_path: Path) -> list[tuple[float, float, float]]:
    shape = cq.importers.importStep(str(step_path)).val()
    measured = []
    for face in shape.Faces():
        surface = BRepAdaptor_Surface(face.wrapped)
        if surface.GetType() == GeomAbs_Cylinder:
            cylinder = surface.Cylinder()
            location = cylinder.Axis().Location()
            measured.append((cylinder.Radius() * 2.0, location.X(), location.Y()))
    return measured


def test_crankshaft_throw_declares_reviewable_relational_defaults() -> None:
    record = crankshaft_throw_recipe_record()
    defaults = {rule.parameter: rule for rule in record.declared_defaults}

    assert tuple(defaults) == (
        "counterweight_diameter_mm",
        "counterweight_offset_mm",
        "minimum_web_radial_wall_mm",
        "web_thickness_mm",
    )
    assert {rule.basis for rule in defaults.values()} == {"rule_of_thumb"}
    assert all(rule.rationale and rule.relation for rule in defaults.values())
    assert all(rule.dependencies for rule in defaults.values())
    assert all(rule.minimum < rule.maximum for rule in defaults.values())
    serialized = record.model_dump(mode="json")
    assert len(serialized["declared_defaults"]) == 4


def test_crankshaft_throw_brief_value_overrides_dependent_defaults() -> None:
    selected = parameterize_crankshaft_throw(
        {
            "main_journal_diameter_mm": 50.0,
            "main_journal_length_mm": 20.0,
            "minimum_web_radial_wall_mm": 5.0,
            "rod_journal_diameter_mm": 40.0,
            "rod_journal_length_mm": 28.0,
            "throw_offset_mm": 20.0,
        }
    )
    complete = selected.runner_parameters()

    assert complete["minimum_web_radial_wall_mm"] == 5.0
    assert complete["counterweight_diameter_mm"] == pytest.approx(63.0)
    assert complete["counterweight_offset_mm"] == pytest.approx(11.0)
    assert complete["web_thickness_mm"] == pytest.approx(12.0)


def test_crankshaft_throw_record_is_policy_valid_and_quarantined() -> None:
    first = crankshaft_throw_recipe_record()
    second = crankshaft_throw_recipe_record()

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
        {"minimum_web_radial_wall_mm": 6.0, "web_thickness_mm": 5.0},
        {"throw_offset_mm": 55.0},
        {"counterweight_offset_mm": 60.0},
        {"counterweight_diameter_mm": 45.0},
        {"throw_offset_mm": 5.0},
    ),
)
def test_crankshaft_throw_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float],
) -> None:
    values = {**CRANKSHAFT_THROW_PARAMETER_SETS[1], **mutation}

    with pytest.raises(ValidationError):
        parameterize_crankshaft_throw(values)


def test_crankshaft_throw_rejects_missing_unknown_and_ambiguous_inputs() -> None:
    missing = dict(CRANKSHAFT_THROW_PARAMETER_SETS[1])
    missing.pop("throw_offset_mm")
    unknown = {**CRANKSHAFT_THROW_PARAMETER_SETS[1], "stroke_mm": 40.0}

    with pytest.raises(ValueError):
        parameterize_crankshaft_throw(missing)
    with pytest.raises(ValueError):
        parameterize_crankshaft_throw(unknown)
    with pytest.raises(ValueError):
        parameterize_crankshaft_throw(None)  # type: ignore[arg-type]


@pytest.mark.parametrize("values", CRANKSHAFT_THROW_PARAMETER_SETS)
def test_crankshaft_throw_passes_governed_artifact_and_brep_metrology(
    tmp_path: Path,
    values: dict[str, float],
) -> None:
    selected = parameterize_crankshaft_throw(values)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="crankshaft_throw",
        timeout_s=30,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 1
    assert built.facts["is_valid"] is True
    step_path = output / "crankshaft_throw.step"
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
    axial_length = (
        2.0 * values["main_journal_length_mm"]
        + 2.0 * values["web_thickness_mm"]
        + values["rod_journal_length_mm"]
    )
    assert envelope["z_size"] == pytest.approx(axial_length, abs=0.001)

    cylinders = _cylinders(step_path)
    assert any(
        diameter == pytest.approx(values["main_journal_diameter_mm"], abs=0.001)
        and x == pytest.approx(0.0, abs=0.001)
        and y == pytest.approx(0.0, abs=0.001)
        for diameter, x, y in cylinders
    )
    assert any(
        diameter == pytest.approx(values["rod_journal_diameter_mm"], abs=0.001)
        and x == pytest.approx(values["throw_offset_mm"], abs=0.001)
        and y == pytest.approx(0.0, abs=0.001)
        for diameter, x, y in cylinders
    )
    assert any(
        diameter == pytest.approx(values["counterweight_diameter_mm"], abs=0.001)
        and x == pytest.approx(-values["counterweight_offset_mm"], abs=0.001)
        and y == pytest.approx(0.0, abs=0.001)
        for diameter, x, y in cylinders
    )

    center = cq.importers.importStep(str(step_path)).val().Center()
    assert center.y == pytest.approx(0.0, abs=1.0e-8)
    assert center.z == pytest.approx(axial_length / 2.0, abs=1.0e-8)
