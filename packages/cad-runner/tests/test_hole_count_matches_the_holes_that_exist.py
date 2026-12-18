"""`hole_count` must count the holes a part actually has.

WHY THIS FILE EXISTS

It was written to reproduce a suspected defect and instead disproved it, which is the
reason the rule is to write the failing test first.

Measured 2026-08-04, a probe reported `hole_count` 2 on plates carrying what it believed
were three and four holes, while `cylindrical_face_count`, read off the same solid in the
same call, reported 3 and 4. That looked like this repository's dominant bug class -- one
fact counted twice and drifted.

It was not. The probe placed holes at y = +/-30 on a plate spanning y = -30 to +30, so two
of them were centred on the edge and opened into notches rather than holes. `hole_count`
was right and the probe was wrong.

The file is kept because `hole_count` is one of the 35 catalogue measurements: a requirement
can nominate it and a part publishes or refuses on the answer, and nothing else pinned it
against a known number of drilled holes. Every value comes from `measure_step_file`, the
production entrypoint, rather than from a re-read of the kernel one level off the live path.
"""

from __future__ import annotations

import pathlib
import tempfile

import pytest

cq = pytest.importorskip("cadquery")

from cad_runner.step_measurements import measure_step_file  # noqa: E402

PLATE_X = 80.0
PLATE_Y = 60.0
PLATE_Z = 8.0
HOLE_D = 6.6

# Positions chosen so no two holes touch and every one is a clean through-hole.
POSITIONS = [
    (30.0, 0.0),
    (-30.0, 0.0),
    (0.0, 20.0),
    (0.0, -20.0),
    (15.0, 20.0),
]


def _measure(hole_positions):
    part = cq.Workplane("XY").box(PLATE_X, PLATE_Y, PLATE_Z, centered=(True, True, False))
    part = (
        part.faces(">Z")
        .workplane(centerOption="CenterOfBoundBox")
        .pushPoints(list(hole_positions))
        .hole(HOLE_D)
    )
    with tempfile.TemporaryDirectory(prefix="hole-count-") as temporary:
        step_path = pathlib.Path(temporary) / "plate.step"
        cq.exporters.export(part, str(step_path))
        return measure_step_file(step_path)["facts"]


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5])
def test_hole_count_equals_the_number_of_holes_drilled(count: int) -> None:
    """A plate with N through-holes measures `hole_count` N."""

    facts = _measure(POSITIONS[:count])

    assert facts["hole_count"] == count


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5])
def test_hole_count_agrees_with_the_cylindrical_faces_on_the_same_solid(count: int) -> None:
    """Two counts of one fact, taken in one call, must not disagree.

    Each through-hole in these plates contributes exactly one cylindrical face, so on this
    family the two censuses are the same number. Asserted separately from the count itself
    because a disagreement localises the defect: it says the solid is fine and one of the
    two readers is wrong.
    """

    facts = _measure(POSITIONS[:count])

    assert facts["hole_count"] == facts["scalar_measurements"]["cylindrical_face_count"]
