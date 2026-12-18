"""A derived span is falsifiable; a declared one is not.

AC-06 fails with a deck clearance of -117 mm because the deck plane is DECLARED --
"not placed from a measured crankcase datum chain". Nothing computed where the deck
had to be, so nothing could notice it was wrong. These tests fix the arithmetic in
place and reproduce that exact failure from the governing spec.
"""

from __future__ import annotations

import math

import pytest

from assembly_graph.stack_up import (
    StackContribution,
    StackUp,
    slider_crank_deck_stack,
    worst_basis_of,
)

# The governing spec of the compressed-air demonstrator:
# 86 mm bore, 40 mm stroke, 150 mm rod centres.
GOVERNING = dict(
    stroke_mm=40.0,
    rod_centres_mm=150.0,
    piston_compression_height_mm=30.0,
    required_clearance_mm=1.0,
    stroke_source="governing spec: 40 mm stroke",
    rod_source="governing spec: 150 mm rod centres",
    compression_height_source="measured on the piston artifact",
)


def test_the_deck_height_the_governing_spec_actually_requires():
    """20 (throw) + 150 (rod) + 30 (crown above pin) + 1 (clearance) = 201 mm."""

    stack = slider_crank_deck_stack(**GOVERNING)
    assert stack.required_span_mm == pytest.approx(201.0)
    assert "stroke/2 = 40/2 = 20" in stack.contributions[0].source


def test_the_arithmetic_is_written_out_so_a_reader_can_check_it():
    stack = slider_crank_deck_stack(**GOVERNING)
    assert stack.arithmetic() == (
        "throw_radius=20 + rod_centres=150 + piston_compression_height=30 "
        "+ clearance=1 = 201 mm"
    )


def test_a_deck_placed_by_the_other_spec_is_caught_with_the_real_shortfall():
    """The ACD-001 numbers (30 mm stroke, 90 mm rod centres) put the deck at 136 mm.
    Building to the governing spec and placing to that one is the actual defect."""

    stack = slider_crank_deck_stack(**GOVERNING)
    other_spec_deck = 15.0 + 90.0 + 30.0 + 1.0
    result = stack.check(other_spec_deck)
    assert result.verdict == "verified_wrong"
    assert result.margin_mm == pytest.approx(-65.0)
    assert "65 mm short" in result.reason


def test_a_correct_deck_clears_and_reports_its_margin():
    stack = slider_crank_deck_stack(**GOVERNING)
    result = stack.check(203.5)
    assert result.clears
    assert result.margin_mm == pytest.approx(2.5)


def test_a_deck_exactly_at_the_requirement_clears():
    """The clearance is already inside the required span; equality is not a failure."""

    stack = slider_crank_deck_stack(**GOVERNING)
    assert stack.check(201.0).clears


def test_one_hundredth_of_a_millimetre_short_does_not_clear():
    stack = slider_crank_deck_stack(**GOVERNING)
    result = stack.check(200.99)
    assert result.verdict == "verified_wrong"


def test_a_missing_measurement_is_undecidable_never_a_pass():
    """The failure being fixed is a span nobody checked. Absence must not read green."""

    stack = slider_crank_deck_stack(**GOVERNING)
    for absent in (None, float("nan"), float("inf")):
        result = stack.check(absent)
        assert result.verdict == "not_verifiable"
        assert result.margin_mm is None


def test_a_stack_is_only_as_measured_as_its_weakest_term():
    """A total hides its provenance. `worst_basis` refuses to."""

    stack = slider_crank_deck_stack(**GOVERNING)
    assert stack.worst_basis == "stated"  # rod centres are stated, not measured
    measured = slider_crank_deck_stack(
        **{**GOVERNING, "compression_height_basis": "measured"}
    )
    assert measured.worst_basis == "stated"


def test_the_throw_is_derived_from_the_stroke_not_accepted_separately():
    """Two numbers that must satisfy stroke = 2*throw are two chances to disagree,
    and the contradiction would be invisible inside a total."""

    stack = slider_crank_deck_stack(**{**GOVERNING, "stroke_mm": 50.0})
    throw = next(c for c in stack.contributions if c.name == "throw_radius")
    assert throw.value_mm == pytest.approx(25.0)
    assert throw.basis == "derived"


def test_a_contribution_must_say_where_it_came_from():
    with pytest.raises(ValueError, match="where it came from"):
        StackContribution(name="mystery", value_mm=10.0, basis="stated", source="  ")


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_non_finite_contribution_is_rejected(bad):
    with pytest.raises(ValueError, match="must be finite"):
        StackContribution(name="x", value_mm=bad, basis="stated", source="s")


def test_a_boolean_is_not_a_length():
    with pytest.raises(TypeError, match="number of millimetres"):
        StackContribution(name="x", value_mm=True, basis="stated", source="s")


def test_an_empty_stack_is_refused_rather_than_trivially_satisfied():
    """Zero contributions would make any span clear, which is worse than no check."""

    with pytest.raises(ValueError, match="proves nothing"):
        StackUp(name="empty", contributions=(), required_clearance_mm=1.0)


def test_duplicate_contribution_names_are_refused():
    item = StackContribution(name="same", value_mm=1.0, basis="stated", source="s")
    with pytest.raises(ValueError, match="must be unique"):
        StackUp(name="dup", contributions=(item, item), required_clearance_mm=0.0)


def test_a_negative_required_clearance_is_refused():
    item = StackContribution(name="a", value_mm=1.0, basis="stated", source="s")
    with pytest.raises(ValueError, match="non-negative"):
        StackUp(name="neg", contributions=(item,), required_clearance_mm=-1.0)


def test_a_zero_stroke_is_refused():
    with pytest.raises(ValueError, match="positive number of millimetres"):
        slider_crank_deck_stack(**{**GOVERNING, "stroke_mm": 0.0})


def test_the_stack_is_domain_free_a_drawer_is_the_same_question():
    """Nothing here is about engines: does the moving thing fit under the fixed one?"""

    stack = StackUp(
        name="drawer in cabinet",
        contributions=(
            StackContribution(
                name="drawer_height", value_mm=180.0, basis="measured",
                source="bounding_box_mm.z_size on the drawer artifact",
            ),
            StackContribution(
                name="runner_thickness", value_mm=12.5, basis="stated",
                source="runner datasheet",
            ),
        ),
        required_clearance_mm=2.0,
    )
    assert stack.required_span_mm == pytest.approx(194.5)
    assert stack.check(200.0).clears
    assert stack.check(190.0).verdict == "verified_wrong"


def test_the_weakest_basis_across_several_stacks_is_the_headline():
    a = slider_crank_deck_stack(**GOVERNING)
    b = StackUp(
        name="all measured",
        contributions=(
            StackContribution(
                name="m", value_mm=1.0, basis="measured", source="artifact",
            ),
        ),
        required_clearance_mm=0.0,
    )
    assert worst_basis_of([a.check(300.0), b.check(2.0)]) == "stated"
    assert worst_basis_of([b.check(2.0)]) == "measured"


def test_summarising_no_results_is_an_error_not_a_default():
    with pytest.raises(ValueError, match="no stack-up results"):
        worst_basis_of([])


# --- The deck relation graded itself on `height > 0.0`: any deck above the crank axis
# --- passed. That is how a 117 mm shortfall stayed green until the sweep hit it.

from assembly_graph.mating_manifest import deck_height_is_adequate  # noqa: E402


def test_a_deck_that_is_too_low_is_now_caught():
    """201 mm required by the governing spec; 136 mm is what the other spec gives."""

    assert deck_height_is_adequate(136.0, 201.0) is False
    assert deck_height_is_adequate(201.0, 201.0) is True
    assert deck_height_is_adequate(203.5, 201.0) is True


def test_the_old_rule_would_have_passed_the_broken_deck():
    """Pins the exact defect: positive, and nowhere near tall enough."""

    broken = 84.0
    assert broken > 0.0  # the old check
    assert deck_height_is_adequate(broken, 201.0) is False  # the new one


def test_without_a_derived_requirement_only_existence_can_be_checked():
    """Honest about its own limit rather than inventing a requirement."""

    assert deck_height_is_adequate(84.0, None) is True
    assert deck_height_is_adequate(0.0, None) is False
    assert deck_height_is_adequate(-5.0, None) is False


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_non_finite_height_is_never_adequate(bad):
    assert deck_height_is_adequate(bad, 201.0) is False


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_non_finite_requirement_is_not_silently_ignored(bad):
    """Falling back to the existence check would restore the false green."""

    assert deck_height_is_adequate(300.0, bad) is False


def test_a_boolean_is_not_a_height():
    assert deck_height_is_adequate(True, 201.0) is False
    assert deck_height_is_adequate(300.0, True) is False


def test_the_stack_up_and_the_deck_check_agree_on_the_governing_spec():
    """The two halves of the fix must produce the same number, or the derivation and
    the gate are measuring different things."""

    stack = slider_crank_deck_stack(**GOVERNING)
    assert deck_height_is_adequate(stack.required_span_mm, stack.required_span_mm)
    assert not deck_height_is_adequate(
        stack.required_span_mm - 0.01, stack.required_span_mm
    )


def test_the_producer_and_the_validator_use_the_same_adequacy_rule():
    """The same `height > 0.0` false green existed in BOTH the deck-relation validator
    and the crankcase measurement that feeds it. Fixing one alone leaves the other
    reporting a clean verdict on a deck 117 mm too low, so they must share one rule."""

    import inspect

    from assembly_graph import mating_manifest

    source = inspect.getsource(mating_manifest.measure_crankcase_placement)
    assert "deck_height_is_adequate" in source
    assert "deck_height > 0.0" not in source


def test_the_measurement_accepts_the_derived_requirement():
    import inspect

    from assembly_graph.mating_manifest import measure_crankcase_placement

    parameters = inspect.signature(measure_crankcase_placement).parameters
    assert "required_deck_height_mm" in parameters
    # Optional, so existing callers keep working -- but then only existence is checked,
    # and the reason string has to say so rather than implying a full pass.
    assert parameters["required_deck_height_mm"].default is None
