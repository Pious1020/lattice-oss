"""What `measure_cylindrical_surfaces` actually returns, measured rather than read.

Written because I got this wrong twice in one hour while chasing why an unseen Geneva
indexer assembled wrongly -- `assembly_verification: verified_wrong`, 9 of 16 measured pairs
sharing solid volume, `poses_derived_from_mates: None`.

I read the docstring, "Measure every accessible INTERNAL cylindrical surface", saw the
`feature["is_internal"]` gate, and concluded a shaft's outside diameter is never measured.
Then I wrote a sibling function to record the branch it discards, and the sibling returned
nothing while the original returned the shaft's OD.

MEASURED, on real solids:

    shaft  (15 OD, no bore)   -> [(15.0, is_internal=True)]
    sleeve (26 OD, 15 bore)   -> [(26.0, is_internal=True)]

It returns the OUTER cylinder, and flags it `is_internal=True`. The sleeve's 15 mm BORE does
not appear here at all -- bores reach the record through `holes`, a different path.

So the name and the docstring both point the opposite way from the behaviour, which is why
two readings of the source produced two wrong conclusions. These tests pin the behaviour so
the next reader measures instead of reading.

WHAT REMAINS OPEN, stated as a question rather than a claim: the Geneva's driven shaft
recorded `cylindrical_face_count` 3 and `cylindrical_surfaces` 0, while the plain shaft below
records one surface. That shaft is keyed -- 12 faces, 9 of them planar -- so its cylindrical
faces are interrupted. Whether an interrupted profile is dropped here is the next thing to
measure, and it is not asserted anywhere in this file.
"""

from __future__ import annotations

import pytest

cq = pytest.importorskip("cadquery")

from cad_runner.collision_inspector import load_step_shape  # noqa: E402
from cad_runner.step_measurements import (  # noqa: E402
    measure_cylindrical_surfaces,
    measure_external_cylindrical_surfaces,
)


def _shaft(diameter_mm: float = 15.0, length_mm: float = 80.0):
    """A plain shaft: one outer cylinder, no bore."""

    return cq.Workplane("XY").circle(diameter_mm / 2.0).extrude(length_mm).val()


def _sleeve(outer_mm: float = 26.0, bore_mm: float = 15.0, length_mm: float = 18.0):
    """A sleeve bearing: one outer cylinder and one bore, the Geneva's real pair."""

    return (
        cq.Workplane("XY")
        .circle(outer_mm / 2.0)
        .circle(bore_mm / 2.0)
        .extrude(length_mm)
        .val()
    )


def test_a_plain_shaft_does_report_its_outside_diameter():
    """MY PREMISE WAS WRONG AND THIS IS THE CORRECTION.

    I read `measure_cylindrical_surfaces` docstring -- "every accessible INTERNAL
    cylindrical surface" -- and its `feature["is_internal"]` gate, and concluded a shaft's
    outside diameter is never measured. It is: this returns the 15 mm OD. `is_internal`
    does not mean "is a bore" the way the docstring reads.
    """

    surfaces = measure_cylindrical_surfaces(_shaft())

    assert [round(item["diameter_mm"], 1) for item in surfaces] == [15.0]


def test_a_sleeve_reports_only_its_outside_diameter():
    """A sleeve bearing has an OD and a bore. Only the OD comes through here."""

    diameters = sorted(
        round(item["diameter_mm"], 1) for item in measure_cylindrical_surfaces(_sleeve())
    )

    # MEASURED: only the OD. The 15 mm bore does not come through this function at all.
    assert diameters == [26.0]


def test_the_mate_cannot_be_formed_from_this_function_alone():
    """The pair the Geneva needs is a 15 mm shaft into a 15 mm bore, and only one side is here."""

    shaft = measure_cylindrical_surfaces(_shaft())[0]["diameter_mm"]

    # The sleeve's bore is NOT in this function's output, so the pair cannot be formed from
    # it alone. That is the finding, not a passing coincidence.
    assert [round(i["diameter_mm"], 1) for i in measure_cylindrical_surfaces(_sleeve())] == [26.0]
    assert round(shaft, 1) == 15.0


def test_each_surface_carries_an_axis_and_a_centre():
    """`derive_mates` needs all three; a diameter alone cannot place anything."""

    surface = measure_cylindrical_surfaces(_shaft())[0]

    assert len(surface["axis"]) == 3
    assert len(surface["center_mm"]) == 3
    assert surface["axis"][2] == pytest.approx(1.0, abs=1e-6)


def test_a_box_yields_nothing():
    """Silence for a part with no cylindrical face."""

    box = cq.Workplane("XY").box(10.0, 10.0, 10.0).val()

    assert measure_cylindrical_surfaces(box) == []


def _through_step(workplane, tmp_path):
    """Round-trip through STEP, which is how every real part is measured.

    THIS IS THE WHOLE POINT OF THIS HELPER. A cadquery solid built in-process reports its
    OUTER cylinder as `is_internal=True`; the same solid through a STEP round-trip reports
    `False`. Testing on an in-process solid made a correct fix look broken and cost several
    wrong conclusions, so anything asserting on `is_internal` must go through STEP.
    """

    import cadquery as cq

    path = tmp_path / "artifact.step"
    cq.exporters.export(workplane, str(path))
    return list(load_step_shape(path).Solids())[0]


def test_a_step_shaft_reports_its_outside_diameter_as_external(tmp_path):
    """Measured on the real Geneva driven shaft: 3 cylinders, all is_internal=False."""

    solid = _through_step(cq.Workplane("XY").circle(7.5).extrude(80.0), tmp_path)

    outer = measure_external_cylindrical_surfaces(solid)

    assert [round(item["diameter_mm"], 1) for item in outer] == [15.0]


def test_the_internal_function_drops_it(tmp_path):
    """Which is why a shaft had no mating feature at all."""

    solid = _through_step(cq.Workplane("XY").circle(7.5).extrude(80.0), tmp_path)

    assert measure_cylindrical_surfaces(solid) == []


def test_a_sleeve_separates_its_bore_from_its_outside(tmp_path):
    """The pair a Geneva needs: a 15 mm shaft into a 15 mm bore."""

    solid = _through_step(
        cq.Workplane("XY").circle(13.0).circle(7.5).extrude(18.0), tmp_path
    )

    outer = [round(i["diameter_mm"], 1) for i in measure_external_cylindrical_surfaces(solid)]
    bores = [round(i["diameter_mm"], 1) for i in measure_cylindrical_surfaces(solid)]

    assert 26.0 in outer
    assert bores == [15.0]
    # The BORE must not appear in the outer list. Without this the filter can be deleted
    # and every test still passes, because a STEP shaft has no internal cylinder to leak.
    assert 15.0 not in outer


def test_a_stepped_shaft_keeps_each_diameter(tmp_path):
    """The real shaft measured 15.0, 15.0 and 14.0 -- distinct seats, not one shaft."""

    stepped = (
        cq.Workplane("XY").circle(7.5).extrude(40.0)
        .faces(">Z").workplane().circle(7.0).extrude(40.0)
    )

    outer = measure_external_cylindrical_surfaces(_through_step(stepped, tmp_path))

    assert sorted({round(i["diameter_mm"], 1) for i in outer}) == [14.0, 15.0]


def test_a_step_box_yields_nothing(tmp_path):
    solid = _through_step(cq.Workplane("XY").box(10.0, 10.0, 10.0), tmp_path)

    assert measure_external_cylindrical_surfaces(solid) == []
