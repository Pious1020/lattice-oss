"""A solid of revolution's thinnest through-material path is its diameter.

Measured 2026-08-06 on the V8 run: 15 of 82 finished parts were refused publication
for THIS AND NOTHING ELSE --

    solid measured (solid_count=1) and verification pass, but publication status is
    'preliminary' ... requirement (minimum wall thickness) nominated a measurement
    this part cannot have, so it stays visible and uncredited rather than verified

Every one is a bolt, a fastener or a pin. Their geometry verified; the host simply
could not measure a wall, so it correctly declined to credit a wall requirement.
Refusing is right. Being unable to measure is the part worth fixing.

WHY IT CANNOT MEASURE ONE. `_automatic_wall_probes` skips every face whose
`geomType()` is not `PLANE`, so a cylinder's lateral face is never probed and only
its two end planes are. A probe cast inward from an end plane runs the LENGTH of the
rod, so a 10 x 10 x 50 mm fastener reports 50 mm against a smallest extent of 10 mm,
and `measure_wall_thickness_summary` fails it closed as
`incomplete_thickness_exceeded_envelope`.

That fail-closed rule is correct and stays. It was written for a measured incident:
a 25 x 25 x 180 shaft reported 180.0 mm with its evidence declared COMPLETE, and two
artifacts published a wall thicker than the whole part. The bound is a geometric
fact -- no through-material path can exceed the smallest bounding-box extent -- and
the permissive direction is the dangerous one.

So this does not relax the check. It supplies the measurement the check was starving
for: probing the lateral face radially gives the diameter of a rod and the wall of a
tube, which is what a minimum wall means for those shapes.
"""

from __future__ import annotations

import pytest

cq = pytest.importorskip("cadquery")

from cad_runner.step_measurements import (  # noqa: E402
    measure_wall_thickness_summary,
)


@pytest.fixture
def solid_rod():
    """The exact shape from the recorded incident: 25 mm across, 180 mm long."""

    return cq.Workplane("XY").circle(12.5).extrude(180.0).val()


@pytest.fixture
def fastener():
    """The V8 part that was refused: a 10 mm shank, 50 mm long."""

    return cq.Workplane("XY").circle(5.0).extrude(50.0).val()


@pytest.fixture
def thick_tube():
    """98 OD, 92 ID, 150 long -- the cylinder liner, whose wall is 3 mm."""

    outer = cq.Workplane("XY").circle(49.0).extrude(150.0)
    return outer.cut(cq.Workplane("XY").circle(46.0).extrude(150.0)).val()


def test_a_solid_rod_reports_its_diameter_not_its_length(solid_rod):
    """25 mm is the thinnest way through a 25 mm rod. 180 mm is the longest."""

    summary = measure_wall_thickness_summary(solid_rod)

    assert summary["minimum_wall_thickness_mm"] == pytest.approx(25.0, abs=0.5)
    assert summary["wall_thickness_evidence_complete"] is True


def test_the_refused_fastener_becomes_measurable(fastener):
    """The 15 parts this exists for."""

    summary = measure_wall_thickness_summary(fastener)

    assert summary["minimum_wall_thickness_mm"] == pytest.approx(10.0, abs=0.5)
    assert summary["wall_thickness_evidence_complete"] is True


def test_a_tube_still_reports_its_wall_and_not_its_diameter(thick_tube):
    """A radial probe from the outer surface must stop at the bore, not cross it.

    This is the measurement that must NOT change. A liner reporting 98 mm instead of
    3 mm would be the same defect in the opposite direction.
    """

    summary = measure_wall_thickness_summary(thick_tube)

    assert summary["minimum_wall_thickness_mm"] == pytest.approx(3.0, abs=0.5)


def test_nothing_reports_a_wall_thicker_than_the_part(solid_rod, fastener, thick_tube):
    """The geometric bound the fail-closed rule enforces, asserted directly.

    No through-material path can exceed the smallest bounding-box extent. This held
    before by refusing to answer; it must still hold now that there is an answer.
    """

    for solid in (solid_rod, fastener, thick_tube):
        summary = measure_wall_thickness_summary(solid)
        measured = summary["minimum_wall_thickness_mm"]
        if measured is None:
            continue
        box = solid.BoundingBox()
        smallest = min(box.xlen, box.ylen, box.zlen)
        assert measured <= smallest + 1e-6, (
            f"reported a wall of {measured} inside a smallest extent of {smallest}"
        )


def test_a_plain_box_is_unchanged():
    """A prismatic part never depended on the lateral-face path.

    Its minimum wall is its smallest extent, measured from opposing planes, and this
    change must not disturb it.
    """

    box = cq.Workplane("XY").box(40.0, 20.0, 10.0).val()

    summary = measure_wall_thickness_summary(box)

    assert summary["minimum_wall_thickness_mm"] == pytest.approx(10.0, abs=0.5)
    assert summary["wall_thickness_evidence_complete"] is True


# --- the completeness claim, and what must not be admitted under it ------------


def test_a_cylinder_with_material_removed_is_not_admitted():
    """Completeness rests on the solid BEING the cylinder its faces suggest.

    A cross-drilled rod can be thinnest where nothing is probed, so admitting it
    would publish a wall that is not the minimum. The volume identity is what
    separates the two, and it is asserted here rather than trusted.
    """

    from cad_runner.step_measurements import _is_exact_right_circular_cylinder

    rod = cq.Workplane("XY").circle(12.5).extrude(180.0).val()
    assert _is_exact_right_circular_cylinder(rod, rod.Faces()) is True

    cross_hole = (
        cq.Workplane("YZ").circle(3.0).extrude(40.0).translate((-20.0, 0.0, 90.0))
    )
    drilled = (
        cq.Workplane("XY").circle(12.5).extrude(180.0).cut(cross_hole).val()
    )
    assert _is_exact_right_circular_cylinder(drilled, drilled.Faces()) is False


def test_a_flatted_shaft_is_not_admitted():
    """A D-shaft's faces still read as a cylinder plus planes. Its volume does not."""

    from cad_runner.step_measurements import _is_exact_right_circular_cylinder

    flatted = (
        cq.Workplane("XY")
        .circle(12.5)
        .extrude(180.0)
        .cut(cq.Workplane("XY").box(40.0, 40.0, 180.0).translate((0, 22.0, 90.0)))
        .val()
    )

    assert _is_exact_right_circular_cylinder(flatted, flatted.Faces()) is False


def test_a_tube_is_not_admitted_as_an_exact_cylinder():
    """A bored part has four faces and a volume the identity rejects.

    Its wall is already measured correctly by the existing path, and it must keep
    reaching that path rather than this one.
    """

    from cad_runner.step_measurements import _is_exact_right_circular_cylinder

    outer = cq.Workplane("XY").circle(49.0).extrude(150.0)
    tube = outer.cut(cq.Workplane("XY").circle(46.0).extrude(150.0)).val()

    assert _is_exact_right_circular_cylinder(tube, tube.Faces()) is False


def test_the_scope_name_is_the_same_string_on_both_sides_of_containment():
    """step_measurements runs where design_state cannot be imported, so the name is
    written twice. Two copies of one fact drift; this is the test that they do not."""

    from cad_runner.step_measurements import (
        _WALL_SCOPE_EXACT_RIGHT_CIRCULAR_CYLINDER,
    )
    from design_state.wall_scopes import (
        EXACT_GLOBAL_WALL_SCOPES,
        WALL_SCOPE_EXACT_RIGHT_CIRCULAR_CYLINDER,
    )

    assert (
        _WALL_SCOPE_EXACT_RIGHT_CIRCULAR_CYLINDER
        == WALL_SCOPE_EXACT_RIGHT_CIRCULAR_CYLINDER
    )
    # And it must count as exact-global evidence, or the measurement is produced and
    # then discarded by the consumer that reads the scope.
    assert WALL_SCOPE_EXACT_RIGHT_CIRCULAR_CYLINDER in EXACT_GLOBAL_WALL_SCOPES
