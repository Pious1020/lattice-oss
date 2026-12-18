"""A bound must not be failed by measurement noise far below any real tolerance.

WHY THIS FILE EXISTS
`bind_requirement` compares a measured value against a stated bound with `<=` and `>=`,
which is right: a part exactly on its limit satisfies the limit. Tolerance is
deliberately NOT applied to a bound, and that is also right -- widening "at least 1 mm"
by a design tolerance would accept 0.95 mm, which is the value the bound exists to
reject (typed_requirements.py:935).

But the measured side is a float out of a BREP kernel, and it never lands exactly on a
derived envelope. Measured on the retained turbine run, rotor blade:

    stated bound   oriented_size_max_mm  at_most  59
    measured       oriented_size_max_mm           59.0000002
    excess                                        2.0e-07 mm

Two hundred picometres -- atomic scale. The part's geometry verified, its render passed `curved
profile`, and publication refused it. Four orders of magnitude below any process this
system can name, and far below the resolution of any physical instrument.

Three of nine comparison refusals across all retained runs have this shape:

    pump     Back plate    oriented_size_max_mm      measured 240 against a maximum of 240
    turbine  Rotor blade   oriented_size_max_mm      measured  59 against a maximum of 59
    turbine  Shroud ring   minimum_wall_thickness_mm measured   1 against a minimum of 1

The refusal text formats both sides with `%g`, so it prints "measured 59 against a
maximum of 59" -- a message describing a state that is not the state. It cost two
sessions of reading to see through it, which is exactly the cost a wrong message
imposes.

The fix here is NOT a design tolerance. It is a floor at measurement resolution:
absolute, tiny, and far below anything manufacturable, so it can never accept 0.95
against a stated 1.0 while it does accept 59.0000002 against 59.
"""

from __future__ import annotations

import pytest

from design_planner.typed_requirements import (
    TypedRequirement,
    bind_requirement,
    bound_is_satisfied,
)

# The real numbers, copied from
# turbine/an-axial-turbine-stage-with-a-20260802-173432/.work-rotor-blade/**/cad-result.json
_MEASURED_ROTOR_MM = 59.0000002
_STATED_ROTOR_MM = 59.0


def _requirement(**overrides: object) -> TypedRequirement:
    fields: dict[str, object] = {
        "requirement_id": "requirement-54aaa695dd33f8ef",
        "source_text": "the blade shall not exceed 59 mm in its longest direction",
        "kind": "overall_dimension",
        "rationale": "stated in the request",
        "measurement": "oriented_size_max",
        "comparison": "at_most",
        "value": _STATED_ROTOR_MM,
    }
    fields.update(overrides)
    return TypedRequirement(**fields)  # type: ignore[arg-type]


def _facts(value: float, name: str = "oriented_size_max_mm") -> dict[str, object]:
    return {"scalar_measurements": {name: value}}


def test_the_fixture_excess_is_real_and_tiny() -> None:
    """Guard the fixture. If it stops being a sub-micron excess it stops testing this."""

    excess = _MEASURED_ROTOR_MM - _STATED_ROTOR_MM
    assert excess > 0.0
    assert excess < 1e-6, excess


def test_a_part_two_hundred_picometres_over_its_bound_is_not_refused() -> None:
    """The reproduction, at the real measured value from the retained rotor blade."""

    binding = bind_requirement(_requirement(), _facts(_MEASURED_ROTOR_MM))

    assert binding.verdict == "verified_correct", binding.reason


def test_a_part_exactly_on_its_bound_is_not_refused() -> None:
    """The inclusive case, which already worked and must keep working."""

    binding = bind_requirement(_requirement(), _facts(_STATED_ROTOR_MM))

    assert binding.verdict == "verified_correct", binding.reason


def test_a_design_miss_is_still_refused() -> None:
    """The bound must keep its teeth. A millimetre over is a real miss, not noise."""

    binding = bind_requirement(_requirement(), _facts(60.0))

    assert binding.verdict == "verified_wrong", binding.reason


def test_a_minimum_bound_is_not_widened_into_accepting_a_thin_wall() -> None:
    """The exact case the no-tolerance rule exists for.

    A wall stated at least 1 mm and measured 0.95 mm must still be refused. If the
    noise floor were a design tolerance rather than a measurement floor, this passes
    and the bound is worthless.
    """

    binding = bind_requirement(
        _requirement(
            measurement="minimum_wall_thickness",
            kind="feature_dimension",
            comparison="at_least",
            value=1.0,
            source_text="no wall thinner than 1 mm",
        ),
        _facts(0.95, name="minimum_wall_thickness_mm"),
    )

    assert binding.verdict == "verified_wrong", binding.reason


def test_a_wall_a_picometre_under_its_minimum_is_not_refused() -> None:
    """The mirror of the rotor case on the `at_least` side.

    The retained turbine shroud ring measured 1 against a minimum of 1 and was refused;
    the same kernel noise applies below a bound as above one.
    """

    binding = bind_requirement(
        _requirement(
            measurement="minimum_wall_thickness",
            kind="feature_dimension",
            comparison="at_least",
            value=1.0,
            source_text="no wall thinner than 1 mm",
        ),
        _facts(1.0 - 2e-7, name="minimum_wall_thickness_mm"),
    )

    assert binding.verdict == "verified_correct", binding.reason


@pytest.mark.parametrize("excess", [1e-3, 1e-2, 0.5])
def test_anything_a_process_could_hold_is_still_a_miss(excess: float) -> None:
    """The floor must sit below every manufacturing tolerance, not near one.

    A micron is the finest thing any process in this system names; the floor sits 1000x below it. If the floor ever
    grows to where a real process could hold the difference, it has stopped being a
    measurement floor and become a silent allowance.
    """

    binding = bind_requirement(
        _requirement(), _facts(_STATED_ROTOR_MM + excess)
    )

    assert binding.verdict == "verified_wrong", (excess, binding.reason)
def test_an_equals_bound_gets_the_same_instrument_floor_as_a_maximum():
    """Instrument resolution is not a design allowance, and equality is not exempt.

    `_KERNEL_NOISE_MM` already floors `at_least` and `at_most`, on the stated
    grounds that it is the resolution of the instrument rather than slack granted
    to the part. That reasoning does not stop at bounds. A stated dimension
    measured to within 1e-6 mm has not been shown wrong by the instrument; it has
    been shown equal to the limit of what the instrument can resolve.

    It matters because a nomination can legitimately carry no design tolerance.
    The publication path forces such a nomination to 0.0, and an allocated
    feature builds its threshold without a tolerance key at all -- measured on a
    retained fleet run, `largest_hole_diameter` with comparison `equals`, unit
    `mm` and tolerance absent. With no floor that asks for exact float equality
    against a BREP measurement, and kernel output is not exactly nominal: the
    same fleet measured an envelope at 70.00000000005952 against a stated 70.
    """

    # Kernel noise on an equality, with no design tolerance to hide behind.
    assert bound_is_satisfied(
        10.000000000001, 10.0, "equals", unit="mm", tolerance_mm=0.0
    )
    assert bound_is_satisfied(
        9.9999999999, 10.0, "equals", unit="mm", tolerance_mm=0.0
    )

    # A real disagreement is still a real disagreement. The floor is 1e-6 mm, not
    # a licence to round.
    assert not bound_is_satisfied(
        10.03, 10.0, "equals", unit="mm", tolerance_mm=0.0
    )

    # A declared tolerance still governs where it is wider than the floor.
    assert bound_is_satisfied(10.03, 10.0, "equals", unit="mm", tolerance_mm=0.05)


def test_the_instrument_floor_does_not_forgive_a_wrong_count():
    """A count has no instrument noise. Four holes are not three holes.

    `tolerance_mm` is a length and is already ignored for counts, so that a
    millimetre tolerance cannot excuse a miscount. The floor is a length too and
    must be ignored for exactly the same reason.
    """

    assert bound_is_satisfied(3.0, 3.0, "equals", unit="count", tolerance_mm=0.0)
    assert not bound_is_satisfied(4.0, 3.0, "equals", unit="count", tolerance_mm=0.0)
    assert not bound_is_satisfied(
        3.0000001, 3.0, "equals", unit="count", tolerance_mm=0.0
    )
