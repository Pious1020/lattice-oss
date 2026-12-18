"""A ring lying on X or Y has a wall, and the host should be able to measure it.

`_prismatic_face_descriptor` accepts an axis-aligned PLANE on any dominant axis but accepts
a CYLINDER only when its axis is parallel to Z:

    axis = _canonical_axis(cylinder["axis"])
    if abs(axis[2]) < 1.0 - 1e-9 or any(abs(axis[index]) > 1e-9 for index in (0, 1)):
        return None

The completeness argument in `_complete_prismatic_boundary_pair_probes` never mentions Z --
it comes from classifying every boundary face and evaluating every unordered pair. So the
restriction lives in the classifier, not the proof.

Measured 2026-08-05 by calling the real classifier and the real pair-probe on the retained
STEP of each of the 16 preliminary parts in `bench-fleet-20260803`, after rotating the part
so its cylinder axis lies on Z:

    admitted by the class today                       0 of 16
    admitted after bringing the axis to Z            14 of 16

and the values that came out matched geometry the kernel had measured independently:
`input-shaft-bearing-a` 11.0 against (42 - 20)/2, `intermediate-shaft-bearing-a` 13.5
against (52 - 25)/2, `output-shaft-bearing-b` 16.0, `stage-1-driven-gear` 25.0 as the face
width below its 37.5 radial wall.

Rotating and re-measuring reuses the existing completeness proof verbatim rather than
re-deriving it for a second axis. The rotation is a quarter turn about a coordinate axis, so
it is a signed coordinate swap up to floating-point trig: the error is ~1e-14 mm on a 180 mm
part, seven orders of magnitude below `_GEOMETRIC_TOLERANCE_MM`. It is NOT bit-exact, and an
earlier note in `OVERNIGHT_PLAN.md` claiming it was is corrected there.

The impossible-wall guard from `fdfa260b` still runs after this, so a solid rod -- whose
lateral face has no opposing distinct face, and which therefore reports its LENGTH -- still
fails closed rather than publishing a wall thicker than the part.
"""

from __future__ import annotations

import math

import pytest

from cad_runner.step_measurements import measure_wall_thickness_summary

cq = pytest.importorskip("cadquery")


def _wall(solid):
    summary = measure_wall_thickness_summary(solid)
    return (
        summary["minimum_wall_thickness_mm"],
        summary["wall_thickness_evidence_complete"],
        summary["wall_thickness_scope"],
    )


def _ring(plane: str, outer_r: float, inner_r: float, width: float):
    """A ring whose axis is normal to `plane`: XY gives Z, YZ gives X, XZ gives Y."""

    return cq.Workplane(plane).circle(outer_r).circle(inner_r).extrude(width).val()


def test_a_ring_on_z_is_measurable_today():
    """The baseline. Without this passing, the others prove nothing about the axis."""

    thickness, complete, _scope = _wall(_ring("XY", 21.0, 10.0, 12.0))
    assert complete is True
    assert thickness == pytest.approx(11.0, abs=1e-6)


@pytest.mark.parametrize(
    "plane,axis_name",
    [("YZ", "x"), ("XZ", "y")],
)
def test_the_same_ring_is_measurable_on_x_and_y(plane, axis_name):
    """The gearbox bearings are exactly this shape: outer 42, bore 20, 12 wide, axis on X.

    Radial wall (42 - 20) / 2 = 11.0, which is thinner than the 12 mm width, so 11.0 is the
    minimum material thickness whichever axis the part happens to lie on. A measurement that
    depends on the part's orientation in the assembly frame is not a measurement.
    """

    thickness, complete, _scope = _wall(_ring(plane, 21.0, 10.0, 12.0))
    assert complete is True, f"a ring on {axis_name} produced no complete wall evidence"
    assert thickness == pytest.approx(11.0, abs=1e-6)


@pytest.mark.parametrize("plane", ["XY", "YZ", "XZ"])
def test_the_answer_does_not_depend_on_the_axis(plane):
    """Same solid, three orientations, one answer."""

    thickness, complete, _scope = _wall(_ring(plane, 30.0, 25.0, 40.0))
    assert complete is True
    assert thickness == pytest.approx(5.0, abs=1e-6)


@pytest.mark.parametrize("plane", ["XY", "YZ", "XZ"])
def test_a_solid_rod_still_fails_closed_on_every_axis(plane):
    """The guard from fdfa260b must survive the generalization.

    A solid cylinder's lateral face has no opposing distinct face, so the pair probe reports
    the distance between its two end planes -- its LENGTH. Widening the class to more axes
    must not widen that error onto more parts.
    """

    rod = cq.Workplane(plane).circle(12.5).extrude(180.0).val()
    thickness, complete, _scope = _wall(rod)
    if complete:
        assert thickness is not None
        assert thickness <= 25.0 + 1e-6, (
            f"reported {thickness} mm through a rod only 25 mm across, on {plane}"
        )
    else:
        assert thickness is None


def test_a_plate_is_unaffected():
    """The generalization must not disturb the geometry that already worked."""

    thickness, complete, _scope = _wall(cq.Workplane("XY").box(60.0, 40.0, 3.0).val())
    assert complete is True
    assert thickness == pytest.approx(3.0, abs=1e-6)


def test_the_reported_coordinate_returns_to_the_parts_own_frame():
    """The forward rotation is applied to the solid and the inverse to reported points.

    If those two ever drift apart, the thickness stays right and the coordinate silently
    points somewhere else -- a number that describes a state which is not the state.

    A bounding-box check is NOT enough and this test used to make one. The ring's box is
    nearly cubic, so a point left in the ROTATED frame still lands inside it: dropping the
    inverse entirely moved the reported point from (11.25, 19.40, 8.04) to
    (8.04, 19.40, -11.25), and both satisfy x in [0, 12], y and z in [-21, 21]. The mutation
    passed. So the assertion is geometric instead -- the point must lie ON one of the two
    cylindrical surfaces, which the rotated point does not.
    """

    outer, inner, width = 21.0, 10.0, 12.0
    ring = _ring("YZ", outer, inner, width)
    summary = measure_wall_thickness_summary(ring)
    assert summary["wall_thickness_evidence_complete"] is True
    point = summary["minimum_wall_thickness_coordinate_mm"]
    assert point is not None

    # The ring's axis is X, so a surface point satisfies sqrt(y^2 + z^2) == outer or inner,
    # and sits within the extruded width.
    radius = math.hypot(point[1], point[2])
    assert any(abs(radius - expected) <= 1e-6 for expected in (outer, inner)), (
        f"reported wall coordinate {point} has radius {radius}, which is neither the "
        f"{outer} outer nor the {inner} inner surface -- the inverse map is wrong"
    )
    assert -1e-6 <= point[0] <= width + 1e-6, (
        f"reported wall coordinate {point} lies outside the {width} mm width"
    )


def test_the_scope_names_the_axis_that_carried_the_measurement():
    """A reader must be able to tell which frame produced the number."""

    from cad_runner.step_measurements import measure_wall_thickness_summary as measure

    assert measure(_ring("XY", 21.0, 10.0, 12.0))["wall_thickness_scope"] == (
        "complete_axis_aligned_z_prismatic_boundary_pairs"
    )
    assert measure(_ring("YZ", 21.0, 10.0, 12.0))["wall_thickness_scope"] == (
        "complete_axis_aligned_x_prismatic_boundary_pairs"
    )
    assert measure(_ring("XZ", 21.0, 10.0, 12.0))["wall_thickness_scope"] == (
        "complete_axis_aligned_y_prismatic_boundary_pairs"
    )
