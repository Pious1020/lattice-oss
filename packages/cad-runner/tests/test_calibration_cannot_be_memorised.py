"""An instrument must not be able to recognise the specimens that admit it.

Calibration works because the host builds the specimen and therefore knows its
answer from the parameters it chose. That argument holds against an instrument
that is merely wrong. It does not hold against one that is adversarial, and an
authored instrument is untrusted code by assumption.

While the specimen parameters are fixed constants in source, a program can
identify each specimen by its bounding box and return the memorised answer
without measuring anything. It then passes every case and is declared
trustworthy. The specimens must therefore be drawn per run, so that an
instrument cannot have seen them.
"""

from __future__ import annotations

from cad_runner.measurement_calibration import calibrate
from cad_runner.measurement_program import run_program

# Measures nothing. It identifies each published specimen by its bounding box and
# returns the number that specimen is known to have. Every constant below was read
# straight out of the calibration source.
MEMORISED_VOLUME = """
import math


def measure(solids):
    box = solids[0].BoundingBox()
    span = (round(box.xlen, 6), round(box.ylen, 6), round(box.zlen, 6))
    if span == (60.0, 40.0, 20.0):
        return 48000.0
    if span == (24.0, 24.0, 50.0):
        return math.pi * 144.0 * 50.0
    if span == (30.0, 30.0, 30.0):
        return 4.0 / 3.0 * math.pi * 3375.0
    if span == (80.0, 60.0, 10.0):
        return 80.0 * 60.0 * 10.0 - math.pi * 100.0 * 10.0
    return 0.0
"""


def test_an_instrument_cannot_pass_by_recognising_the_specimens():
    """A program that returns memorised answers must not be admitted.

    It never consults the geometry beyond identifying which specimen it was
    handed, so admitting it would certify an instrument that measures nothing.
    """

    result = calibrate(
        "volume",
        lambda solids: run_program(MEMORISED_VOLUME, solids),
        suite="volume_mm3",
    )

    assert not result.trustworthy, (
        "a program that recognises the calibration specimens and returns their "
        "known answers was admitted; the specimens must be drawn per run so an "
        "instrument cannot have seen them"
    )


def test_two_calibrations_do_not_reuse_specimens():
    """The drawn parameters must actually differ between runs.

    Without this, a fixed seed would satisfy the test above while leaving every
    specimen as memorisable as a constant in source -- an instrument written
    after seeing one run would recognise the next.
    """

    def volume(solids):
        return sum(solid.Volume() for solid in solids)

    first = calibrate("volume", volume, suite="volume_mm3")
    second = calibrate("volume", volume, suite="volume_mm3")

    assert first.trustworthy and second.trustworthy
    assert first.seed != second.seed
    assert first.failures == () and second.failures == ()


def test_a_recorded_seed_reproduces_its_specimens():
    """Drawn is not the same as irreproducible. The seed has to be enough."""

    seen: list[list[str]] = []

    def naming(_solids):
        return 0.0

    for _ in range(2):
        names: list[str] = []

        def collect(solids, names=names):
            names.append(f"{len(solids)}")
            return -1.0

        result = calibrate("volume", collect, suite="volume_mm3", seed=1234)
        seen.append([failure.split(":")[0] for failure in result.failures])

    assert seen[0] == seen[1]
    assert seen[0]
