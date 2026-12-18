"""An authored measurement reaches an artifact only after it earns the right to.

The barrier, the execution protocol and the calibration harness already exist and
already have tests. Nothing joined them: a caller could execute an authored program
against a real artifact without ever holding it against a known answer first, and a
program that returns a constant would be indistinguishable from one that measures.

These tests pin the join. Calibration is the admission gate, and the gate runs
before the artifact is touched, so a program that cannot reproduce known answers
never sees the part at all.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import cadquery as cq
import pytest

from cad_runner.authored_measurement import (
    AuthoredMeasurementRefused,
    measure_with_authored_program,
)

CORRECT_VOLUME = """
def measure(solids):
    return sum(solid.Volume() for solid in solids)
"""

# Returns a number without consulting the geometry. Executing it would produce a
# well-formed measurement of nothing.
CONSTANT = """
def measure(solids):
    return 42.0
"""

# Agrees with volume on a box and diverges on every other shape.
BOUNDING_BOX_VOLUME = """
def measure(solids):
    total = 0.0
    for solid in solids:
        box = solid.BoundingBox()
        total += box.xlen * box.ylen * box.zlen
    return total
"""


@pytest.fixture
def bored_plate(tmp_path: Path) -> tuple[Path, str, float]:
    """A part that is not a box, so a bounding-box program cannot fake it."""

    solid = (
        cq.Workplane("XY")
        .box(80.0, 60.0, 10.0)
        .faces(">Z")
        .workplane()
        .hole(20.0)
    )
    step_path = tmp_path / "part.step"
    cq.exporters.export(solid, str(step_path))
    digest = hashlib.sha256(step_path.read_bytes()).hexdigest()
    return step_path, digest, solid.val().Volume()


def test_a_calibrated_program_measures_the_artifact(bored_plate):
    step_path, digest, expected_volume = bored_plate

    measured = measure_with_authored_program(
        measurement_name="volume",
        program=CORRECT_VOLUME,
        calibration_suite="volume_mm3",
        step_path=step_path,
        step_sha256=digest,
    )

    assert measured.value == pytest.approx(expected_volume, rel=1e-6)
    assert measured.artifact_sha256 == digest
    assert measured.calibration_cases_run == 4


def test_a_program_that_ignores_the_geometry_never_reaches_the_artifact(bored_plate):
    step_path, digest, _volume = bored_plate

    with pytest.raises(AuthoredMeasurementRefused) as refusal:
        measure_with_authored_program(
            measurement_name="volume",
            program=CONSTANT,
            calibration_suite="volume_mm3",
            step_path=step_path,
            step_sha256=digest,
        )

    # The refusal names what failed, not merely that something did.
    assert "volume_mm3" in str(refusal.value)
    assert refusal.value.failures


def test_a_plausible_but_wrong_program_is_refused(bored_plate):
    step_path, digest, _volume = bored_plate

    with pytest.raises(AuthoredMeasurementRefused):
        measure_with_authored_program(
            measurement_name="volume",
            program=BOUNDING_BOX_VOLUME,
            calibration_suite="volume_mm3",
            step_path=step_path,
            step_sha256=digest,
        )


def test_an_unknown_obligation_is_refused_rather_than_measured(bored_plate):
    """No suite means no known answer, so the program cannot be trusted at all."""

    step_path, digest, _volume = bored_plate

    with pytest.raises(AuthoredMeasurementRefused) as refusal:
        measure_with_authored_program(
            measurement_name="fatigue life",
            program=CORRECT_VOLUME,
            calibration_suite="fatigue_life",
            step_path=step_path,
            step_sha256=digest,
        )

    assert "fatigue_life" in str(refusal.value)


def test_a_tampered_artifact_is_refused_after_calibration_passes(bored_plate):
    """Calibration proves the instrument. The hash proves which bytes it read."""

    step_path, _digest, _volume = bored_plate

    with pytest.raises(AuthoredMeasurementRefused):
        measure_with_authored_program(
            measurement_name="volume",
            program=CORRECT_VOLUME,
            calibration_suite="volume_mm3",
            step_path=step_path,
            step_sha256="0" * 64,
        )


def test_an_authored_measurement_does_not_claim_to_be_proof(bored_plate):
    """Passing a randomized suite is evidence of calibration, not of correctness.

    Unanimity over a finite suite does not establish behaviour outside it. For
    any suite there are indefinitely many programs that agree on every drawn
    case and diverge elsewhere -- on unrepresented topology, near degeneracies,
    or on production solids that do not resemble the generator. Randomizing the
    specimens defeats memorisation; it does not turn sampling into proof.

    So the result must say what it actually is. A caller that wants to publish a
    claim has to look at this field and decide, rather than inheriting authority
    from the fact that a number came back at all.
    """

    step_path, digest, _volume = bored_plate

    measured = measure_with_authored_program(
        measurement_name="volume",
        program=CORRECT_VOLUME,
        calibration_suite="volume_mm3",
        step_path=step_path,
        step_sha256=digest,
    )

    assert measured.evidence_status == "calibration_passed"
    assert not measured.authorises_publication


def test_the_admission_call_cannot_be_handed_the_answer(bored_plate):
    """The barrier has to hold at authoring time, not only at execution time.

    Withholding the nominal value from the executing program does nothing if the
    model that WROTE the program already saw "wall thickness = 5 mm plus or
    minus 0.1". The answer is then compiled into the source, and the program can
    return it, special-case the production artifact, or pick whichever
    characteristic happens to agree.

    This function is the last point that could leak it, so it must refuse to
    accept an expected value, a tolerance, or a verdict even when a caller
    offers one. A caller that has such a value wants a comparison, and
    comparison belongs outside.
    """

    step_path, digest, _volume = bored_plate

    for answer_bearing in ("expected", "expected_value", "tolerance", "tolerance_mm", "verdict"):
        with pytest.raises(TypeError):
            measure_with_authored_program(
                measurement_name="volume",
                program=CORRECT_VOLUME,
                calibration_suite="volume_mm3",
                step_path=step_path,
                step_sha256=digest,
                **{answer_bearing: 1.0},
            )
