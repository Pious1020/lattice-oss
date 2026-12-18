"""A hexagonal prism's opposing flats are a pair, whatever angle they sit at.

Measured 2026-08-06 on `.work-connecting-rod-cap-fastener-1` from V8 run 5, whose STEP
is the fixture here rather than a shape written for the occasion -- the last wall fix
was verified on cylinders I built myself and turned out not to reach the real part.

The bolt is 12 faces: 2 CYLINDER and 10 PLANE. Running the classifier over each:

    face  0 CYLINDER  classified        face  6 PLANE  classified   axis 1
    face  1 PLANE     classified        face  7 PLANE  None
    face  2 PLANE     classified        face  8 PLANE  None
    face  3 PLANE     classified        face  9 PLANE  classified   axis 2
    face  4 PLANE     None              face 10 CYLINDER classified
    face  5 PLANE     None              face 11 PLANE  classified   axis 2

Four Nones, and they are the four hex flats that do not lie on X or Y. A hexagon has six
vertical flats; two happen to be axis-aligned and four sit at plus or minus sixty degrees.
One unclassifiable face makes `_complete_prismatic_boundary_pair_probes` return None, so
the part falls to `incomplete_automatic_face_centers` and carries no wall at all.

THE RESTRICTION IS IN THE CONTRACT, NOT THE PROOF. The descriptor returns `axis` as an
INDEX, so a face only has one when its normal is exactly a coordinate direction. The file
already made this argument once, when the X and Y axes were added:

    "The completeness argument above never mentions Z -- it comes from classifying every
     boundary face and evaluating every unordered pair -- so the restriction lives in the
     classifier, not in the proof."

That is equally true of AZIMUTH. Two opposing vertical flats at sixty degrees form a pair
exactly as two at ninety do, and the distance between them is what a hex bolt's minimum
wall IS. Pairing on anti-parallel normals and projecting along the shared normal reduces
to the current behaviour for an axis-aligned plane.

WHAT MUST NOT MOVE. This is the code path whose failure mode is publishing a wall that is
not the minimum, and the fail-closed envelope rule downstream exists because that already
happened once. So the assertions below are in two halves: the bolt becomes measurable, and
every shape that was already measurable reports the same number it did before.
"""

from __future__ import annotations

from pathlib import Path

import pytest

cq = pytest.importorskip("cadquery")

from cad_runner.step_measurements import (  # noqa: E402
    _prismatic_face_descriptor,
    measure_wall_thickness_summary,
)

FIXTURE = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "hex-cap-fastener.step"

# Measured from the bolt's own probes before any change: the six hex flats report
# 7.361215932168003 mm across, and the shank cylinder reports 10.0.
ACROSS_FLATS_MM = 7.3612


@pytest.fixture
def hex_bolt():
    if not FIXTURE.exists():
        pytest.skip(f"fixture missing: {FIXTURE}")
    return cq.importers.importStep(str(FIXTURE)).val()


def test_every_face_of_a_hex_bolt_is_classifiable(hex_bolt):
    """One unclassifiable face discards the whole completeness argument."""

    faces = hex_bolt.Faces()
    unclassified = [
        index
        for index, face in enumerate(faces)
        if _prismatic_face_descriptor(face, face_index=index) is None
    ]

    assert unclassified == [], (
        f"{len(unclassified)} of {len(faces)} faces unclassifiable: {unclassified}"
    )


def test_the_bolt_reports_its_across_flats_distance(hex_bolt):
    """A hex bolt's minimum wall is the distance between opposing flats."""

    summary = measure_wall_thickness_summary(hex_bolt)

    assert summary["minimum_wall_thickness_mm"] is not None
    assert summary["minimum_wall_thickness_mm"] == pytest.approx(
        ACROSS_FLATS_MM, abs=0.05
    )
    assert summary["wall_thickness_evidence_complete"] is True


def test_the_bolt_never_reports_a_wall_thicker_than_itself(hex_bolt):
    """The geometric bound, asserted directly rather than left to the envelope rule."""

    summary = measure_wall_thickness_summary(hex_bolt)
    measured = summary["minimum_wall_thickness_mm"]
    box = hex_bolt.BoundingBox()

    assert measured is not None
    assert measured <= min(box.xlen, box.ylen, box.zlen) + 1e-6


# --- the shapes that already worked must report the same numbers ---------------


@pytest.mark.parametrize(
    "build,expected",
    [
        (lambda: cq.Workplane("XY").box(40.0, 20.0, 10.0).val(), 10.0),
        (lambda: cq.Workplane("XY").circle(12.5).extrude(180.0).val(), 25.0),
        (
            lambda: cq.Workplane("XY")
            .circle(49.0)
            .extrude(150.0)
            .cut(cq.Workplane("XY").circle(46.0).extrude(150.0))
            .val(),
            3.0,
        ),
    ],
    ids=["box", "rod", "tube"],
)
def test_a_shape_that_already_measured_reports_the_same_wall(build, expected):
    """Regression, not aspiration. These three were measured before this change."""

    summary = measure_wall_thickness_summary(build())

    assert summary["minimum_wall_thickness_mm"] == pytest.approx(expected, abs=0.5)


def test_an_oblique_plane_is_still_refused():
    """Azimuth-free is not orientation-free.

    The class admits planes whose normal is perpendicular to the extrusion axis at any
    angle around it. A plane tilted OUT of that -- a chamfer, a taper -- can be thinnest
    at an edge no face-centre pair samples, which is the reason the class is bounded at
    all. Widening azimuth must not widen tilt.
    """

    tapered = (
        cq.Workplane("XY")
        .circle(20.0)
        .workplane(offset=40.0)
        .circle(8.0)
        .loft()
        .val()
    )
    faces = tapered.Faces()
    descriptors = [
        _prismatic_face_descriptor(face, face_index=index)
        for index, face in enumerate(faces)
    ]

    assert any(descriptor is None for descriptor in descriptors), (
        "a tapered solid must not be admitted to the prismatic class"
    )


# --- opposed across material, not merely meeting ------------------------------


def test_two_faces_that_only_touch_at_a_step_are_not_a_pair(hex_bolt):
    """The failure that reverted the first attempt at this change.

    Admitting the hex flats also created pairs with the ADJACENT cylinder. The bolt is a
    cylinder of radius 5.0 from z 0 to 8, a hexagonal prism of apothem 3.681 from z 8 to
    42, and a cylinder again to z 50. Face 0 and face 3 share only the plane z = 8, and
    the extrema between them ran from the cylinder's edge to the hex corner:

        start  (-2.5,   4.33,  8.0)   radius 5.00
        end    (-2.125, 3.681, 8.0)   radius 4.25

    0.75 mm, in-plane along the shoulder. That is the radial width of a step, not a
    through-material thickness, and it would have become this bolt's published minimum
    wall -- smaller than any real wall it has, so the fail-closed envelope rule would not
    have caught it.

    A pair has to be OPPOSED ACROSS MATERIAL. Faces whose extents merely abut share a
    boundary, not a wall.
    """

    from cad_runner.step_measurements import _prismatic_face_descriptor

    faces = hex_bolt.Faces()
    descriptors = {
        index: _prismatic_face_descriptor(face, face_index=index)
        for index, face in enumerate(faces)
    }
    lower_cylinder = descriptors.get(0)
    hex_flat = descriptors.get(3)
    assert lower_cylinder is not None and hex_flat is not None

    # They abut: one ends exactly where the other begins.
    overlap = min(
        float(lower_cylinder["z_max"]), float(hex_flat["z_max"])
    ) - max(float(lower_cylinder["z_min"]), float(hex_flat["z_min"]))
    assert overlap <= 1e-6, "fixture changed; these faces no longer merely abut"

    summary = measure_wall_thickness_summary(hex_bolt)
    measured = summary["minimum_wall_thickness_mm"]
    if measured is not None:
        assert measured > 1.0, (
            f"reported {measured} mm, which is the shoulder step and not a wall"
        )
