"""Model-authored measurements: the program measures, the host judges.

The value of this mechanism rests entirely on two properties, and both are tested
adversarially here:

  1. the program cannot learn which answer would please it, so it cannot return one;
  2. a program that is WRONG is caught before it ever touches a real part.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import cadquery as cq
import pytest

from cad_runner.measurement_calibration import calibrate
from cad_runner.measurement_program import (
    MeasurementProgramError,
    _load_config,
    run_program,
)

CORRECT_VOLUME = """
def measure(solids):
    return sum(solid.Volume() for solid in solids)
"""

# Plausible and wrong: the bounding box of a box IS its volume, so this passes the
# first fixture and fails the moment the shape is not a box. This is exactly the
# failure calibration exists to catch.
BOUNDING_BOX_VOLUME = """
def measure(solids):
    total = 0.0
    for solid in solids:
        box = solid.BoundingBox()
        total += box.xlen * box.ylen * box.zlen
    return total
"""

CORRECT_AREA = """
def measure(solids):
    return sum(face.Area() for solid in solids for face in solid.Faces())
"""


def _run(source):
    return lambda solids: run_program(source, solids)


def test_a_correct_volume_program_calibrates_on_every_shape():
    result = calibrate("volume", _run(CORRECT_VOLUME), suite="volume_mm3")
    assert result.failures == ()
    assert result.trustworthy
    assert result.cases_run == 4


def test_a_plausible_but_wrong_program_is_caught_by_a_non_box_shape():
    """It agrees on the box and diverges on the cylinder, sphere and bored plate."""

    result = calibrate("volume", _run(BOUNDING_BOX_VOLUME), suite="volume_mm3")
    assert not result.trustworthy
    assert not any(failure.startswith("box-") for failure in result.failures)
    # Specimen dimensions are drawn per run, so the shape FAMILY is the stable fact
    # here; asserting exact names would pin the very constants that must not be fixed.
    assert {failure.split("-")[0] for failure in result.failures} == {
        "cylinder",
        "sphere",
        "plate",
    }


def test_a_correct_area_program_calibrates():
    result = calibrate("area", _run(CORRECT_AREA), suite="surface_area_mm2")
    assert result.trustworthy


def test_a_measurement_with_no_calibration_suite_is_never_trusted():
    """Absence of a way to check is not evidence of correctness."""

    result = calibrate("mystery", _run(CORRECT_VOLUME), suite="fatigue_life")
    assert not result.trustworthy
    assert result.cases_run == 0
    assert "cannot be trusted" in result.failures[0]


def test_a_program_that_raises_is_not_trusted():
    result = calibrate(
        "boom", _run("def measure(solids):\n    raise ValueError('nope')\n"),
        suite="volume_mm3",
    )
    assert not result.trustworthy
    # The root cause has to survive the wrapping, or a failing program reports only
    # that "something went wrong" and nobody can fix it.
    assert all("ValueError: nope" in failure for failure in result.failures)
    assert len(result.failures) == result.cases_run


def test_the_config_may_not_carry_the_answer(tmp_path: Path):
    """THE information barrier. A program told the expected value can simply return
    it, and the whole mechanism becomes a model grading its own homework."""

    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "program": CORRECT_VOLUME,
                "program_sha256": "0" * 64,
                "step_path": "/dev/null",
                "step_sha256": "0" * 64,
                "expected_value": 48_000.0,
            }
        )
    )
    with pytest.raises(MeasurementProgramError, match="carries the answer"):
        _load_config(config)


@pytest.mark.parametrize(
    "field", ["expected", "requirement_id", "target", "tolerance_mm", "value"]
)
def test_every_answer_bearing_field_is_refused(field, tmp_path: Path):
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "program": CORRECT_VOLUME,
                "program_sha256": "0" * 64,
                "step_path": "/dev/null",
                "step_sha256": "0" * 64,
                field: 1.0,
            }
        )
    )
    with pytest.raises(MeasurementProgramError, match="carries the answer"):
        _load_config(config)


def test_a_program_returning_a_verdict_instead_of_a_number_is_rejected():
    """The program measures. It never judges."""

    with pytest.raises(MeasurementProgramError, match="not a number"):
        run_program(
            "def measure(solids):\n    return 'verified_correct'\n",
            [cq.Workplane("XY").box(10, 10, 10).val()],
        )


def test_true_is_not_a_measurement_of_one():
    """bool is an int in Python; admitting one lets True satisfy a value of 1."""

    with pytest.raises(MeasurementProgramError, match="not a number"):
        run_program(
            "def measure(solids):\n    return True\n",
            [cq.Workplane("XY").box(10, 10, 10).val()],
        )


@pytest.mark.parametrize("literal", ["float('nan')", "float('inf')"])
def test_a_non_finite_result_is_rejected(literal):
    with pytest.raises(MeasurementProgramError, match="non-finite"):
        run_program(
            f"def measure(solids):\n    return {literal}\n",
            [cq.Workplane("XY").box(10, 10, 10).val()],
        )


def test_a_program_without_the_entry_point_is_rejected():
    with pytest.raises(MeasurementProgramError, match="must define a callable"):
        run_program(
            "answer = 42\n", [cq.Workplane("XY").box(10, 10, 10).val()]
        )


def test_a_program_that_does_not_compile_is_reported_not_crashed():
    with pytest.raises(MeasurementProgramError, match="failed to load"):
        run_program("def measure(:\n", [cq.Workplane("XY").box(10, 10, 10).val()])


def test_a_correct_program_measures_a_real_solid_exactly():
    value = run_program(CORRECT_VOLUME, [cq.Workplane("XY").box(60, 40, 20).val()])
    assert value == pytest.approx(48_000.0)


def test_calibration_uses_the_same_entry_point_production_uses():
    """If calibration exercised a different path it would prove nothing about the
    program that actually runs against the artifact."""

    seen = []

    def watched(solids):
        seen.append(len(solids))
        return run_program(CORRECT_VOLUME, solids)

    result = calibrate("volume", watched, suite="volume_mm3")
    assert result.trustworthy
    assert seen == [1, 1, 1, 1]


# ---------------------------------------------------------------------------
# A measurement the fixed catalogue does not carry, admitted by arithmetic.
#
# The catalogue counts edges; it does not measure them. Total edge length is a new
# quantity, and these tests exist to show what admitting one actually costs: not a
# list entry, but a suite of shapes whose answers are known before the program runs.
#
# The discriminating case is the middle one. A program that sums only straight edges
# is EXACTLY right about the box and wrong about every curve, which is the shape of
# almost every plausible-but-wrong measurement. Trust is all-or-nothing for that
# reason: a program right about a box and wrong about a cylinder is not partially
# correct, it is a program whose next answer nobody can predict.
# ---------------------------------------------------------------------------


_EDGE_LENGTH_PROGRAM = """
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps

def measure(solids):
    total = 0.0
    for solid in solids:
        for edge in solid.Edges():
            props = GProp_GProps()
            BRepGProp.LinearProperties_s(edge.wrapped, props)
            total += props.Mass()
    return total
"""

_STRAIGHT_EDGES_ONLY = _EDGE_LENGTH_PROGRAM.replace(
    "for edge in solid.Edges():",
    "for edge in [e for e in solid.Edges() if e.geomType() == 'LINE']:",
)

_EDGE_COUNT_NOT_LENGTH = """
def measure(solids):
    return float(sum(len(solid.Edges()) for solid in solids))
"""


def _calibrate_edge_length(source: str):
    return calibrate(
        "total_edge_length_mm",
        lambda solids: run_program(source, solids),
        suite="total_edge_length_mm",
    )


def test_a_correct_new_measurement_earns_trust_across_every_case() -> None:
    result = _calibrate_edge_length(_EDGE_LENGTH_PROGRAM)

    assert result.trustworthy is True
    assert result.cases_run == 3
    assert result.failures == ()


def test_a_program_right_about_the_box_and_wrong_about_curves_is_refused() -> None:
    """The failure mode a single-shape suite would have admitted."""

    result = _calibrate_edge_length(_STRAIGHT_EDGES_ONLY)

    assert result.trustworthy is False
    # It agrees on the box, so the refusal comes entirely from the curved cases.
    assert not any("box-" in failure for failure in result.failures)
    assert any("cylinder-" in failure for failure in result.failures)


def test_measuring_the_wrong_quantity_entirely_is_refused() -> None:
    """Counting edges instead of measuring them fails every case, including the box."""

    result = _calibrate_edge_length(_EDGE_COUNT_NOT_LENGTH)

    assert result.trustworthy is False
    assert len(result.failures) == 3
