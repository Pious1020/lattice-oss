from __future__ import annotations

import json

import pytest

from advanced_cad.freeform import (
    ControlCage,
    Selection,
    Symmetry,
    edit_form,
    form_sculpt,
)
from advanced_cad.geometry import Mesh
from advanced_cad.surfaces import Surface, patch_surface, stitch_surfaces, thicken_surface


def _handle_cage(*, subdivision_level: int = 2) -> ControlCage:
    # A tapered, symmetric closed grip cage. It is intentionally represented as
    # subdivision control geometry rather than claiming T-Spline compatibility.
    positions = (
        (-8.0, -13.0, -45.0),
        (8.0, -13.0, -45.0),
        (8.0, 13.0, -45.0),
        (-8.0, 13.0, -45.0),
        (-13.0, -18.0, 45.0),
        (13.0, -18.0, 45.0),
        (13.0, 18.0, 45.0),
        (-13.0, 18.0, 45.0),
    )
    faces = (
        (0, 3, 2, 1),
        (4, 5, 6, 7),
        (0, 1, 5, 4),
        (1, 2, 6, 5),
        (2, 3, 7, 6),
        (3, 0, 4, 7),
    )
    return form_sculpt(
        positions,
        faces,
        closed=True,
        subdivision_level=subdivision_level,
        symmetry=Symmetry("x"),
    )


def test_ergonomic_handle_has_persistent_ids_and_renderable_subdivision() -> None:
    cage = _handle_cage()
    serialized = cage.serialize()
    restored = ControlCage.deserialize(serialized)

    assert restored.serialize() == serialized
    assert tuple(sorted(restored.vertices)) == tuple(f"v{index:04d}" for index in range(8))
    assert len(set(restored.edges)) == 12
    assert len(set(restored.faces)) == 6
    assert json.loads(serialized)["symmetry"]["axis"] == "x"

    base = cage.to_mesh(level=0)
    sculpted = cage.to_mesh()
    assert len(sculpted.vertices) > len(base.vertices)
    assert len(sculpted.triangles) > len(base.triangles)
    assert sculpted.topology().watertight
    assert all(vertex_id.startswith("r2:") for vertex_id in sculpted.vertex_ids)


def test_edit_form_supports_symmetry_falloff_crease_and_undo() -> None:
    cage = _handle_cage(subdivision_level=1)
    before = cage.serialize()
    selected = "v0000"
    mirrored = "v0001"
    result = edit_form(
        cage,
        Selection("vertex", (selected,)),
        translation=(0.0, 0.0, 4.0),
        rotation_degrees=4.0,
        rotation_axis=(0.0, 1.0, 0.0),
        scale=(1.0, 1.05, 1.0),
        origin=(0.0, 0.0, 0.0),
        falloff="smooth",
        falloff_steps=1,
    )

    assert result.applied and not result.rolled_back
    left = cage.vertices[selected].position
    right = cage.vertices[mirrored].position
    assert right == pytest.approx((-left[0], left[1], left[2]))
    assert len(result.affected_vertex_ids) > 1
    assert cage.undo()
    assert cage.serialize() == before

    edge_id = next(iter(sorted(cage.edges)))
    crease = edit_form(cage, Selection("edge", (edge_id,)), crease_weight=0.85)
    assert crease.applied
    assert cage.edges[edge_id].crease_weight == pytest.approx(0.85)


def test_invalid_transaction_reports_and_rolls_back() -> None:
    cage = _handle_cage(subdivision_level=0)
    before = cage.serialize()
    result = edit_form(
        cage,
        Selection("region", ("f0000",)),
        scale=0.0,
        origin=(0.0, 0.0, 0.0),
    )

    assert not result.applied
    assert result.rolled_back
    assert cage.serialize() == before
    assert any(item.code == "degenerate_face" for item in result.diagnostics)


def test_self_intersecting_edit_is_diagnosed_and_rolled_back() -> None:
    cage = form_sculpt(
        (
            (-2, -2, 0),
            (2, -2, 0),
            (0, 2, 0),
            (0, -1, 1),
            (0, 1, 1),
            (0, 0, 3),
        ),
        ((0, 1, 2), (3, 4, 5)),
        closed=False,
        subdivision_level=0,
    )
    before = cage.serialize()

    result = edit_form(
        cage,
        Selection("face", ("f0001",)),
        translation=(0, 0, -1.5),
    )

    assert result.rolled_back
    assert cage.serialize() == before
    assert any(item.code == "self_intersection" for item in result.diagnostics)


@pytest.mark.parametrize(
    ("kind", "entity"),
    (("edge", "e:v0000|v0001"), ("face", "f0000"), ("region", "f0000")),
)
def test_edge_face_and_region_selections_transform(kind: str, entity: str) -> None:
    cage = _handle_cage(subdivision_level=0)
    result = edit_form(cage, Selection(kind, (entity,)), translation=(0, 0, 0.5))  # type: ignore[arg-type]

    assert result.applied
    assert result.affected_vertex_ids


def test_open_form_conversion_is_honest_about_brep_limitation() -> None:
    cage = form_sculpt(
        ((-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)),
        ((0, 1, 2, 3),),
        closed=False,
        subdivision_level=1,
    )
    result = cage.convert(tolerance=1e-4)

    assert result.brep is None
    assert not result.closed_valid
    assert result.tolerance == pytest.approx(1e-4)
    assert result.estimated_max_error > 0.0
    assert {item.code for item in result.diagnostics} == {"brep_requires_closed_manifold"}


def test_patched_and_thickened_housing_surface_is_closed() -> None:
    boundary = (
        (-20.0, -14.0, 0.0),
        (20.0, -14.0, 0.4),
        (22.0, 12.0, 1.2),
        (0.0, 17.0, 2.5),
        (-22.0, 12.0, 1.0),
    )
    patch = patch_surface(boundary, continuity="tangent", tolerance=1e-5, name="housing-skin")
    thickened = thicken_surface(patch.surface, 2.4, side="inward", tolerance=1e-5)

    assert not patch.planar
    assert patch.achieved_continuity == "G0"
    assert any(item.code == "continuity_downgraded" for item in patch.diagnostics)
    assert thickened.side == "inward"
    assert thickened.topology.watertight
    assert not thickened.topology.free_edges
    assert not thickened.topology.nonmanifold_edges


@pytest.mark.parametrize(
    ("side", "expected_z"),
    (
        ("outward", (0.0, 2.0)),
        ("inward", (-2.0, 0.0)),
        ("two-sided", (-1.0, 1.0)),
    ),
)
def test_thicken_supports_each_offset_direction(
    side: str, expected_z: tuple[float, float]
) -> None:
    patch = patch_surface(((0, 0, 0), (4, 0, 0), (4, 3, 0), (0, 3, 0)))
    result = thicken_surface(patch.surface, 2.0, side=side)  # type: ignore[arg-type]
    lower, upper = result.surface.mesh.bounds()

    assert (lower[2], upper[2]) == pytest.approx(expected_z)
    assert result.topology.watertight


def test_planar_patch_reports_supported_tangent_continuity() -> None:
    boundary = ((0, 0, 0), (4, 0, 0), (4, 3, 0), (0, 3, 0))
    patch = patch_surface(
        boundary,
        continuity="G1",
        adjacent_normals=((0, 0, 1),) * 4,
    )

    assert patch.planar
    assert patch.achieved_continuity == "G1"
    assert patch.maximum_planarity_deviation == pytest.approx(0.0)


def test_stitched_closed_shell_has_explicit_topology_proof() -> None:
    points = ((0.0, 0.0, 0.0), (12.0, 0.0, 0.0), (0.0, 9.0, 0.0), (0.0, 0.0, 7.0))
    outward_faces = ((0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3))
    surfaces = []
    for face_index, face in enumerate(outward_faces):
        # Each face owns its vertices, as separately imported surfaces would.
        mesh = Mesh(tuple(points[index] for index in face), ((0, 1, 2),))
        surfaces.append(Surface(mesh, f"shell-face-{face_index}"))

    stitched = stitch_surfaces(surfaces, tolerance=1e-7)

    assert stitched.proof.merged_vertex_count == 8
    assert stitched.proof.watertight
    assert stitched.proof.free_edges == ()
    assert stitched.proof.gap_sizes == ()
    assert stitched.proof.orientation_conflicts == ()
    assert stitched.proof.nonmanifold_edges == ()
    assert stitched.proof.solid_status in {"mesh_watertight", "brep_solid"}
    assert stitched.conversion.closed_valid


def test_stitch_does_not_claim_watertightness_across_a_gap() -> None:
    first = Mesh(((0, 0, 0), (1, 0, 0), (0, 1, 0)), ((0, 1, 2),))
    second = Mesh(((0, 0, 0.02), (1, 0, 0.02), (0, 1, 0.02)), ((0, 2, 1),))
    stitched = stitch_surfaces((first, second), tolerance=1e-4)

    assert not stitched.proof.watertight
    assert stitched.proof.free_edges
    assert max(stitched.proof.gap_sizes) >= 0.019
    assert stitched.proof.solid_status == "open"
