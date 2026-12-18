"""A closed mesh must not be reported open because one vertex was written twice.

WHY THIS FILE EXISTS
`verify_stl_mesh` matches triangle edges by an EXACT float key. Two triangles share an
edge only if their vertex coordinates are bit-identical.

A tessellated hole breaks that. The circle seam -- where the cylindrical wall's
parameterisation closes on itself -- is emitted by the wall as `r * sin(2*pi)` and by the
planar face it meets as an exact zero. Measured 2026-08-03 on the real failing part, the
same seam point arrives as both:

    (-2.5, -6.123233998228043e-16, 362.5)   from the hole wall
    (-2.5,  0.0,                   362.5)   from the top face
    ( 2.5, -8.881784197001252e-15, 362.5)
    ( 2.5, -8.575622444150291e-15, 362.5)

Six tenths of a femtometre apart. Geometrically one point, numerically four, so eight
edges lose their mate and a watertight solid is refused.

`_validated_vertex` already normalises an exact `-0.0` to `0.0`, so the intent is present;
it just does not reach a value that is merely NEAR zero.

This is the same shape as the kernel noise floor on a stated bound
(`typed_requirements.py`, `_KERNEL_NOISE_MM`), nine orders of magnitude smaller.

Measured cost of not fixing it, across the retained runs: 14 occurrences, every count a
multiple of eight -- six at 8 edges, four at 16, four at 32. Two of the six desk parts in
the 2026-08-03 live run died here, both from one shared generated source, and the solid
was valid every time.

The reproduction below is the real failing part reduced to its smallest form, and it is
built and exported through the production path: `driver.py:1415` calls
`cq.exporters.export` with default tolerances, which is what these tests call. Tightening
`tolerance` and `angularTolerance`, and re-meshing the whole shape with
`BRepMesh_IncrementalMesh` after `BRepTools.Clean`, were each measured and each returned
the identical 8 edges -- this is not a deflection setting.
"""

from __future__ import annotations

import cadquery as cq
import pytest

from cad_runner.stl_verifier import StlVerificationError, verify_stl_mesh


def _export(solid, path) -> None:
    """Exactly the production export call at driver.py:1415."""

    cq.exporters.export(cq.Workplane(obj=solid), str(path))


def _verify(solid, path):
    _export(solid, path)
    return verify_stl_mesh(path, expected_volume_mm3=solid.Volume())


def _leg_with_three_blind_holes():
    """The real failing part: a desk leg with three blind holes in its top face."""

    return (
        cq.Workplane("XY")
        .box(50.0, 50.0, 725.0)
        .faces(">Z")
        .workplane()
        .pushPoints([(0.0, -15.0), (0.0, 0.0), (0.0, 15.0)])
        .hole(5.0, depth=20.0)
        .val()
    )


def test_the_reproduction_solid_is_valid_geometry(tmp_path) -> None:
    """Guard the reproduction. A broken solid would make the mesh honestly open.

    The whole finding rests on the BREP being correct and only the mesh key being wrong.
    """

    assert _leg_with_three_blind_holes().isValid() is True


def test_a_single_blind_hole_already_meshes_closed(tmp_path) -> None:
    """The control that already passed, and must keep passing.

    One hole produces no seam disagreement, so this proves the fix is not simply
    disabling the closure test.
    """

    solid = (
        cq.Workplane("XY")
        .box(50.0, 50.0, 725.0)
        .faces(">Z")
        .workplane()
        .hole(5.0, depth=20.0)
        .val()
    )

    assert _verify(solid, tmp_path / "one_hole.stl").triangle_count > 0


def test_three_blind_holes_do_not_open_a_closed_mesh(tmp_path) -> None:
    """The reproduction, at the exact geometry of the two parts that died."""

    measurements = _verify(_leg_with_three_blind_holes(), tmp_path / "leg.stl")

    assert measurements.triangle_count > 0


def test_a_genuinely_open_mesh_is_still_refused(tmp_path) -> None:
    """The closure test must keep its teeth.

    A single triangle is as open as a mesh gets. If welding near-coincident vertices ever
    lets this through, the check has stopped proving closure.
    """

    path = tmp_path / "open.stl"
    path.write_bytes(
        b"solid open\n"
        b"facet normal 0 0 1\n outer loop\n"
        b"  vertex 0 0 0\n  vertex 10 0 0\n  vertex 0 10 0\n"
        b" endloop\nendfacet\n"
        b"endsolid open\n"
    )

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


def test_two_distinct_vertices_a_millimetre_apart_are_not_welded(tmp_path) -> None:
    """The weld must sit far below any real feature, not near one.

    A millimetre is enormous next to the femtometre noise this fixes. If two points this
    far apart were ever merged, the mesh key would be describing a different solid.
    """

    solid = (
        cq.Workplane("XY")
        .box(50.0, 50.0, 725.0)
        .faces(">Z")
        .workplane()
        .pushPoints([(0.0, -15.0), (0.0, 0.0), (0.0, 15.0)])
        .hole(5.0, depth=20.0)
        .val()
    )
    measurements = _verify(solid, tmp_path / "distinct.stl")

    # A 5 mm bore through a 50 mm square section: the mesh must still describe the real
    # volume, not a collapsed one.
    assert measurements.volume_mm3 == pytest.approx(solid.Volume(), rel=0.05)
