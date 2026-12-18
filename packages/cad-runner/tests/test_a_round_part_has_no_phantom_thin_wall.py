"""A part with no thin wall must not be reported as having one.

WHY THIS FILE EXISTS
`min_wall_mm_est` is the fact the hard `design-intent-<process>-min-wall` rule reads
(engine.py:857 assigns it to `measured_facts["minimum_wall_mm"]`, and
checker.py:138 compares that against the process baseline). It is produced by
`_estimate_min_wall`, which sweeps thin axis-aligned probe boxes on a 12x12 grid and
records the shortest connected solid run.

On a curved silhouette the outermost grid line does not cross the part -- it grazes it.
The resulting run is a short tangential chord, and the estimator reports that chord as
the part's minimum wall. Measured 2026-08-03 on the retained pump run, Shaft Journal
Bearing (a 35 mm ring, 20 mm bore, so a 7.5 mm wall by construction), one cad-result.json
carries both numbers:

    min_wall_mm_est              0.9938023905628115
    minimum_wall_thickness_mm    7.5

The same 0.9938023905628115 comes back from a PLAIN SOLID CYLINDER of the same radius --
no bore, no cavity, no wall of any kind, thinnest real dimension 30 mm. The value is a
property of the radius and the probe grid, not of the part. That is why it is
byte-identical on every repair attempt: the author is asked to thicken a wall that does
not exist, cannot move a number that does not depend on the geometry it controls, and the
attempt budget burns out. `engine.py:962` records the byte-identical symptom and
attributed it to a missing remedy; the remedy now ships, and the wall still measures the
same, because the measurement was never about the wall.

Blast radius, measured over the 416 retained cad-results carrying both numbers: 240
disagree, and on 55 the estimator reads under 1 mm while the kernel reads at or above it
-- every one a round part (camshaft, journal bearings, motor mounts, shaft seals, valves,
scraper rings). Those are hard failures of a rule whose own geometry evidence says the
part is fine.

The fix belongs in the estimator, not in the rule and not in the author. A grazing chord
is an artifact of sampling a curved boundary on a fixed grid; a wall is a distance
between two opposing faces. The tests below pin the two ends: a shape with no thin wall
must not report one, and a shape that genuinely IS thin-walled must still report it.
"""

from __future__ import annotations

import cadquery as cq
import pytest

from cad_runner.driver import _estimate_min_wall


def _estimate(solid: cq.Solid) -> float:
    return _estimate_min_wall(solid, solid.BoundingBox())


def test_a_flat_part_measures_its_true_thickness() -> None:
    """Guard the estimator on geometry with no curved boundary to graze.

    If this ever stops being ~30 the estimator is broken outright and the curved-part
    tests below would be measuring something else.
    """

    box = cq.Workplane("XY").box(35.0, 35.0, 30.0).val()

    assert _estimate(box) == pytest.approx(30.0, abs=1e-3)


def test_a_solid_cylinder_has_no_wall_to_be_thin() -> None:
    """The reproduction, reduced to the smallest shape that shows it.

    A solid cylinder has no wall at all. Its shortest real extent is its 30 mm height.
    Any answer near a millimetre is the grazing chord, not the part.
    """

    cylinder = cq.Workplane("XY").circle(17.5).extrude(30.0).val()

    assert _estimate(cylinder) >= 1.0


def test_the_bored_ring_from_the_retained_pump_run_measures_its_real_wall() -> None:
    """The production shape: 35 mm across, 20 mm bore, 7.5 mm of material each side.

    This is the Shaft Journal Bearing that exhausted its repair budget three times. The
    kernel's own scalar measurement reports 7.5 mm on the retained artifact.
    """

    ring = (
        cq.Workplane("XY").circle(17.5).circle(10.0).extrude(30.0).val()
    )

    assert _estimate(ring) == pytest.approx(7.5, rel=0.05)


def test_a_genuinely_thin_walled_tube_is_still_reported_as_thin() -> None:
    """The rule must keep its teeth.

    A 0.5 mm wall is under every process baseline in `PROCESS_MIN_WALL_MM` except
    `none`, and must keep failing. If a fix for the grazing chord also raises this, it
    has stopped measuring walls and started ignoring them.
    """

    tube = cq.Workplane("XY").circle(17.5).circle(17.0).extrude(30.0).val()

    assert _estimate(tube) == pytest.approx(0.5, rel=0.1)


def test_a_thin_plate_is_still_reported_as_thin() -> None:
    """The flat-geometry mirror of the tube: thinness on a shape with no curvature."""

    plate = cq.Workplane("XY").box(40.0, 40.0, 0.8).val()

    assert _estimate(plate) == pytest.approx(0.8, rel=0.1)
