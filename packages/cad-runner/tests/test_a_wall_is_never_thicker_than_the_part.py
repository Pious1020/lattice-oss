"""A minimum material thickness can never exceed the part's smallest extent.

This is a geometric bound, not a heuristic. The smallest bounding-box extent is the
width of the thinnest axis-aligned slab containing the solid, so every through-material
path along that axis is at most that long, and the minimum over all directions is at
most that again. No CAD is needed to know it.

Measured 2026-08-05, the trusted metrology violates it. A solid cylinder reaches
`complete_axis_aligned_z_prismatic_boundary_pairs`, declares
`wall_thickness_evidence_complete` True, and reports its LENGTH as the minimum wall:

    rod = cq.Workplane("XY").circle(12.5).extrude(180.0)   # D=25, L=180
    measure_wall_thickness_summary(rod.val())["minimum_wall_thickness_mm"]  ->  180.0

The true answer is the diameter, 25.0. The cause is that completeness is derived from
every unordered pair of DISTINCT boundary faces, and a solid cylinder's lateral face has
no opposing distinct face -- the material opposite it is the same face, across the axis
-- so the diameter is never a candidate pair. Only the two end planes are.

Two artifacts in bench-fleet-20260803 published the impossible number:
pump/pump-shaft at 180.0 mm inside a 25 x 25 x 180 envelope, and turbine/turbine-shaft
at 200.0 mm inside 40 x 40 x 200. Both are
`verified_for_stated_requirements`.

This direction is the dangerous one. A wall reported thicker than it is accepts a part
that should have been refused, and `HANDOFF.md` already records that no test covered it.
"""

from __future__ import annotations

import pytest

from cad_runner.step_measurements import measure_wall_thickness_summary

cq = pytest.importorskip("cadquery")


def _smallest_extent(solid) -> float:
    box = solid.BoundingBox()
    return min(box.xlen, box.ylen, box.zlen)


def _wall(solid):
    summary = measure_wall_thickness_summary(solid)
    return summary["minimum_wall_thickness_mm"], summary["wall_thickness_evidence_complete"]


def test_a_solid_rod_never_reports_its_length_as_a_wall():
    """The reproduction. D=25, L=180: the answer is at most 25, never 180."""

    rod = cq.Workplane("XY").circle(12.5).extrude(180.0).val()
    thickness, complete = _wall(rod)
    if complete:
        assert thickness is not None
        assert thickness <= 25.0 + 1e-6, (
            f"reported {thickness} mm through a part only 25 mm across"
        )
    else:
        # Refusing is a first-class success. What must never happen is a complete
        # verdict carrying an impossible number.
        assert thickness is None


@pytest.mark.parametrize(
    "name,build",
    [
        ("rod_z", lambda: cq.Workplane("XY").circle(12.5).extrude(180.0)),
        ("short_rod_z", lambda: cq.Workplane("XY").circle(20.0).extrude(5.0)),
        ("plate", lambda: cq.Workplane("XY").box(60.0, 40.0, 3.0)),
        ("tube_z", lambda: cq.Workplane("XY").circle(20.0).circle(14.0).extrude(50.0)),
    ],
)
def test_a_reported_wall_never_exceeds_the_smallest_extent(name, build):
    """The general invariant, across the shapes this scope actually admits."""

    solid = build().val()
    thickness, complete = _wall(solid)
    if not complete:
        return
    assert thickness is not None, name
    assert thickness <= _smallest_extent(solid) + 1e-6, (
        f"{name}: reported {thickness} mm in a part whose smallest extent is "
        f"{_smallest_extent(solid)} mm"
    )


def test_a_plate_still_reports_its_thickness():
    """The guard must not cost a correct measurement.

    A 3 mm plate's minimum wall genuinely IS its 3 mm thickness, and that equals its
    smallest extent, so a bound written as `<=` keeps it and a bound written as `<`
    would throw it away.
    """

    plate = cq.Workplane("XY").box(60.0, 40.0, 3.0).val()
    thickness, complete = _wall(plate)
    assert complete is True
    assert thickness == pytest.approx(3.0, abs=1e-6)


def test_a_tube_still_reports_its_radial_wall():
    """Outer radius 20, inner 14, so the wall is 6 mm and the length is 50."""

    tube = cq.Workplane("XY").circle(20.0).circle(14.0).extrude(50.0).val()
    thickness, complete = _wall(tube)
    if complete:
        assert thickness == pytest.approx(6.0, abs=1e-6)
