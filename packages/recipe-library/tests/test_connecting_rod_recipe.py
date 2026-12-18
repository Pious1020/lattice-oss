from __future__ import annotations

import hashlib
from pathlib import Path

import cadquery as cq
import pytest
from cad_runner import run_generated_part_source
from cad_runner.runner import verify_generated_step_artifact_with_declared_structure
from cad_runner.source_policy import validate_source
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Cylinder
from pydantic import ValidationError

from recipe_library import connecting_rod_recipe_record, parameterize_connecting_rod


CONNECTING_ROD_PARAMETER_SETS = (
    {
        "big_end_bore_diameter_mm": 20.0,
        "big_end_outer_diameter_mm": 30.0,
        "centre_to_centre_mm": 70.0,
        "edge_flange_width_mm": 1.5,
        "end_thickness_mm": 8.0,
        "minimum_boss_wall_mm": 2.0,
        "minimum_web_thickness_mm": 2.0,
        "shank_big_end_width_mm": 10.0,
        "shank_small_end_width_mm": 8.0,
        "small_end_bore_diameter_mm": 8.0,
        "small_end_outer_diameter_mm": 14.0,
        "web_thickness_mm": 2.0,
    },
    {
        "big_end_bore_diameter_mm": 48.0,
        "big_end_outer_diameter_mm": 68.0,
        "centre_to_centre_mm": 150.0,
        "edge_flange_width_mm": 4.0,
        "end_thickness_mm": 24.0,
        "minimum_boss_wall_mm": 6.0,
        "minimum_web_thickness_mm": 5.0,
        "shank_big_end_width_mm": 32.0,
        "shank_small_end_width_mm": 18.0,
        "small_end_bore_diameter_mm": 22.0,
        "small_end_outer_diameter_mm": 34.0,
        "web_thickness_mm": 6.0,
    },
    {
        "big_end_bore_diameter_mm": 120.0,
        "big_end_outer_diameter_mm": 150.0,
        "centre_to_centre_mm": 400.0,
        "edge_flange_width_mm": 12.0,
        "end_thickness_mm": 50.0,
        "minimum_boss_wall_mm": 15.0,
        "minimum_web_thickness_mm": 12.0,
        "shank_big_end_width_mm": 60.0,
        "shank_small_end_width_mm": 40.0,
        "small_end_bore_diameter_mm": 50.0,
        "small_end_outer_diameter_mm": 80.0,
        "web_thickness_mm": 25.0,
    },
    {
        "big_end_bore_diameter_mm": 48.0,
        "big_end_outer_diameter_mm": 62.0,
        "centre_to_centre_mm": 145.0,
        "edge_flange_width_mm": 3.0,
        "end_thickness_mm": 22.0,
        "minimum_boss_wall_mm": 4.0,
        "minimum_web_thickness_mm": 4.0,
        "shank_big_end_width_mm": 30.0,
        "shank_small_end_width_mm": 20.0,
        "small_end_bore_diameter_mm": 22.0,
        "small_end_outer_diameter_mm": 34.0,
        "web_thickness_mm": 8.0,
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


def test_connecting_rod_record_is_policy_valid_and_quarantined() -> None:
    first = connecting_rod_recipe_record()
    second = connecting_rod_recipe_record()

    validate_source(first.source.text, policy="untrusted_recipe")
    assert first == second
    assert first.source.sha256 == second.source.sha256
    assert first.declared_output_structure == {"expected_solid_count": 2}
    assert first.admission_status == "quarantined"
    assert first.validation_history == ()
    assert first.execution_policy.allow_trusted_fallback is False
    assert first.execution_policy.requires_split_build_import_measure is True


@pytest.mark.parametrize(
    "mutation",
    (
        {"web_thickness_mm": 4.0, "minimum_web_thickness_mm": 5.0},
        {"big_end_outer_diameter_mm": 56.0, "minimum_boss_wall_mm": 6.0},
        {
            "centre_to_centre_mm": 70.0,
            "big_end_outer_diameter_mm": 100.0,
            "small_end_outer_diameter_mm": 50.0,
        },
        {"edge_flange_width_mm": 10.0},
    ),
)
def test_connecting_rod_relational_failures_are_rejected_before_execution(
    mutation: dict[str, float],
) -> None:
    values = {**CONNECTING_ROD_PARAMETER_SETS[1], **mutation}

    with pytest.raises(ValidationError):
        parameterize_connecting_rod(values)


def test_connecting_rod_rejects_missing_unknown_and_ambiguous_inputs() -> None:
    missing = dict(CONNECTING_ROD_PARAMETER_SETS[1])
    missing.pop("centre_to_centre_mm")
    unknown = {**CONNECTING_ROD_PARAMETER_SETS[1], "web_thick_mm": 6.0}

    with pytest.raises(ValueError):
        parameterize_connecting_rod(missing)
    with pytest.raises(ValueError):
        parameterize_connecting_rod(unknown)
    with pytest.raises(ValueError):
        parameterize_connecting_rod(None)  # type: ignore[arg-type]


def test_connecting_rod_declared_defaults_preserve_brief_outer_diameters(
    tmp_path: Path,
) -> None:
    stated = {
        "big_end_bore_diameter_mm": 48.0,
        "big_end_outer_diameter_mm": 62.0,
        "centre_to_centre_mm": 145.0,
        "end_thickness_mm": 22.0,
        "small_end_bore_diameter_mm": 22.0,
        "small_end_outer_diameter_mm": 34.0,
    }

    selected = parameterize_connecting_rod(stated)
    resolved = selected.runner_parameters()

    assert resolved["big_end_outer_diameter_mm"] == 62.0
    assert resolved["small_end_outer_diameter_mm"] == 34.0
    assert resolved["minimum_boss_wall_mm"] == pytest.approx(3.96)
    assert resolved["shank_small_end_width_mm"] == pytest.approx(11.88)
    assert resolved["shank_big_end_width_mm"] == pytest.approx(15.84)
    assert resolved["edge_flange_width_mm"] == pytest.approx(1.9008)
    assert resolved["minimum_web_thickness_mm"] == pytest.approx(2.2)
    assert resolved["web_thickness_mm"] == pytest.approx(6.6)

    built = run_generated_part_source(
        selected.source,
        resolved,
        tmp_path / "declared-default-output",
        name="connecting_rod",
        timeout_s=30,
    )
    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 2
    bbox = built.facts["bbox_mm"]
    assert bbox["max"][0] - bbox["min"][0] == pytest.approx(193.0, abs=0.001)
    assert bbox["max"][1] - bbox["min"][1] == pytest.approx(62.0, abs=0.001)
    assert bbox["max"][2] - bbox["min"][2] == pytest.approx(22.0, abs=0.001)


@pytest.mark.parametrize("values", CONNECTING_ROD_PARAMETER_SETS)
def test_connecting_rod_passes_governed_artifact_and_brep_metrology(
    tmp_path: Path,
    values: dict[str, float],
) -> None:
    selected = parameterize_connecting_rod(values)
    output = tmp_path / "source-output"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="connecting_rod",
        timeout_s=30,
    )

    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 2
    assert built.facts["is_valid"] is True
    step_path = output / "connecting_rod.step"
    step_sha256, step_size = _identity(step_path)
    artifact = verify_generated_step_artifact_with_declared_structure(
        step_path,
        expected_sha256=step_sha256,
        expected_size_bytes=step_size,
        canonical_stl_path=tmp_path / "canonical.stl",
        expected_solid_count=2,
    )

    assert artifact.ok, (artifact.status, artifact.error_type, artifact.error)
    assert artifact.facts["solid_count"] == 2
    assert artifact.facts["is_valid"] is True
    envelope = artifact.facts["bounding_box_mm"]
    assert envelope["x_size"] == pytest.approx(
        values["centre_to_centre_mm"]
        + values["big_end_outer_diameter_mm"] / 2.0
        + values["small_end_outer_diameter_mm"] / 2.0,
        abs=0.001,
    )
    assert envelope["y_size"] == pytest.approx(values["big_end_outer_diameter_mm"], abs=0.001)
    assert envelope["z_size"] == pytest.approx(values["end_thickness_mm"], abs=0.001)

    cylinders = _cylinders(step_path)
    assert any(
        diameter == pytest.approx(values["big_end_bore_diameter_mm"], abs=0.001)
        and x == pytest.approx(0.0, abs=0.001)
        and y == pytest.approx(0.0, abs=0.001)
        for diameter, x, y in cylinders
    )
    assert any(
        diameter == pytest.approx(values["small_end_bore_diameter_mm"], abs=0.001)
        and x == pytest.approx(values["centre_to_centre_mm"], abs=0.001)
        and y == pytest.approx(0.0, abs=0.001)
        for diameter, x, y in cylinders
    )

    shape = cq.importers.importStep(str(step_path)).val()
    center = shape.Center()
    assert center.y == pytest.approx(0.0, abs=0.001)
    assert center.z == pytest.approx(0.0, abs=0.001)
    planar_z = [face.Center().z for face in shape.Faces() if face.geomType() == "PLANE"]
    assert any(z == pytest.approx(values["web_thickness_mm"] / 2.0, abs=0.001) for z in planar_z)
    assert any(z == pytest.approx(-values["web_thickness_mm"] / 2.0, abs=0.001) for z in planar_z)


def test_cap_removed_sequence_clears_between_web_journal(tmp_path: Path) -> None:
    values = {
        "big_end_bore_diameter_mm": 40.0125,
        "big_end_outer_diameter_mm": 62.0,
        "centre_to_centre_mm": 150.0,
        "edge_flange_width_mm": 3.0,
        "end_thickness_mm": 22.0,
        "minimum_boss_wall_mm": 4.0,
        "minimum_web_thickness_mm": 4.0,
        "shank_big_end_width_mm": 30.0,
        "shank_small_end_width_mm": 20.0,
        "small_end_bore_diameter_mm": 22.0105,
        "small_end_outer_diameter_mm": 34.0,
        "web_thickness_mm": 8.0,
    }
    selected = parameterize_connecting_rod(values)
    output = tmp_path / "assembly-sequence"
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name="connecting_rod",
        timeout_s=30,
    )
    assert built.ok, (built.status, built.error_type, built.error)
    assert built.facts["solid_count"] == 2

    shape = cq.importers.importStep(str(output / "connecting_rod.step")).val()
    solids = shape.Solids()
    rod_body = max(solids, key=lambda solid: solid.BoundingBox().xmax)
    cap = min(solids, key=lambda solid: solid.BoundingBox().xmin)

    # The coincident x=0 bounds prove that the parting plane contains the
    # crankpin axis; removing the negative-x cap opens the body half-bore.
    assert rod_body.BoundingBox().xmin == pytest.approx(0.0, abs=0.001)
    assert cap.BoundingBox().xmax == pytest.approx(0.0, abs=0.001)

    # Relative motion equivalent to moving the open rod half over a fixed
    # 40 mm journal: the journal approaches from the cap side with the cap off.
    for journal_x in (-52.0, -40.0, -30.0, -20.0, -10.0, 0.0):
        journal = (
            cq.Workplane("XY", origin=(journal_x, 0.0, -14.0))
            .circle(20.0)
            .extrude(28.0)
            .val()
        )
        assert rod_body.intersect(journal).Volume() == pytest.approx(0.0, abs=1.0e-6)

    # With the body seated, the cap follows the mirror-image collision-free
    # path and closes around the journal.  The 22 mm rod fits in the 28 mm gap.
    for journal_x in (52.0, 40.0, 30.0, 20.0, 10.0, 0.0):
        journal = (
            cq.Workplane("XY", origin=(journal_x, 0.0, -14.0))
            .circle(20.0)
            .extrude(28.0)
            .val()
        )
        assert cap.intersect(journal).Volume() == pytest.approx(0.0, abs=1.0e-6)
    assert 28.0 - values["end_thickness_mm"] == pytest.approx(6.0)
    assert values["big_end_bore_diameter_mm"] - 40.0 == pytest.approx(0.0125)

    bolt_offset = (
        values["big_end_bore_diameter_mm"] + values["big_end_outer_diameter_mm"]
    ) / 4.0
    bolt_faces = []
    for face in shape.Faces():
        surface = BRepAdaptor_Surface(face.wrapped)
        if surface.GetType() != GeomAbs_Cylinder:
            continue
        cylinder = surface.Cylinder()
        direction = cylinder.Axis().Direction()
        location = cylinder.Axis().Location()
        if abs(direction.X()) > 0.999:
            bolt_faces.append((2.0 * cylinder.Radius(), location.Y(), location.Z()))
    assert any(
        diameter == pytest.approx(6.0, abs=0.001)
        and abs(y) == pytest.approx(bolt_offset, abs=0.001)
        and z == pytest.approx(0.0, abs=0.001)
        for diameter, y, z in bolt_faces
    )
    assert bolt_offset - values["big_end_bore_diameter_mm"] / 2.0 > 3.0
