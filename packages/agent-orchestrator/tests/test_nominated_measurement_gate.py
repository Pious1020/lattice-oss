"""A nomination must be an obligation, not a shortcut.

The planner nominates the measurement that would settle each requirement. That makes
the requirement CREDITABLE. Only taking the measurement and comparing it makes the
requirement CREDITED. If those two ever collapse into one, nominating a measurement
becomes a way to earn a pass without taking one -- a worse false-green than the
regexes this replaces, because it looks rigorous.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.generated_cad import (
    GeneratedCadExecutor,
    _nominated_measurement,
)


class _Record:
    def __init__(self, rid, wording, threshold, mandatory=True):
        self.id = rid
        self.original_wording = wording
        self.acceptance_threshold = threshold
        self.mandatory = mandatory
        self.verification_method = (
            "typed requirement measurement" if threshold else None
        )


class _Spec:
    def __init__(self, requirements):
        self.requirements = requirements


class _State:
    def __init__(self, requirements):
        self.spec = _Spec(requirements)


_X600 = {
    "kind": "overall_dimension",
    "measurement": "overall_size_x",
    "path": "bounding_box_mm.x_size",
    "unit": "mm",
    "value": 600.0,
    "tolerance_mm": 0.05,
}
_NO_HOLES = {
    "kind": "feature_count",
    "measurement": "hole_count",
    "path": "hole_count",
    "unit": "count",
    "value": 0.0,
    "tolerance_mm": 0.05,
}


def _verdicts(records, facts):
    # Drops the inapplicable set. The tests below assert on proven/failures only, and
    # the set has its own tests; threading it through every caller here would add
    # noise without adding coverage.
    proven, failures, _inapplicable = GeneratedCadExecutor._nominated_measurement_verdicts(
        _State(records), measured_facts=facts, verification_report=None
    )
    return proven, failures


def test_an_agreeing_measurement_credits_the_requirement():
    proven, failures = _verdicts(
        [_Record("r-x", "600 mm wide", _X600)],
        {"bounding_box_mm": {"x_size": 600.0}},
    )
    assert failures == ()
    assert set(proven) == {"r-x"}


def test_a_disagreeing_measurement_blocks_and_names_both_numbers():
    proven, failures = _verdicts(
        [_Record("r-x", "600 mm wide", _X600)],
        {"bounding_box_mm": {"x_size": 812.0}},
    )
    assert proven == {}
    assert failures == (
        "requirement r-x nominated bounding_box_mm.x_size: measured 812 against 600",
    )


def test_a_nomination_whose_measurement_never_arrived_blocks():
    """The whole failure mode this guards: credit for a measurement not taken."""

    proven, failures = _verdicts([_Record("r-x", "600 mm wide", _X600)], {})
    assert proven == {}
    assert "no measurement was produced" in failures[0]


def test_zero_holes_is_credited_when_the_census_agrees():
    proven, failures = _verdicts(
        [_Record("r-h", "no holes", _NO_HOLES)], {"hole_count": 0}
    )
    assert failures == ()
    assert set(proven) == {"r-h"}


def test_a_part_that_should_have_no_holes_but_does_is_blocked():
    proven, failures = _verdicts(
        [_Record("r-h", "no holes", _NO_HOLES)], {"hole_count": 4}
    )
    assert proven == {}
    assert "measured 4 against 0" in failures[0]


def test_a_count_is_compared_exactly_not_within_a_millimetre_tolerance():
    """`tolerance_mm` is a LENGTH tolerance and must never loosen a count."""

    proven, failures = _verdicts(
        [_Record("r-h", "no holes", {**_NO_HOLES, "tolerance_mm": 5.0})],
        {"hole_count": 3},
    )
    assert proven == {}
    assert failures


def test_a_requirement_with_no_nomination_is_left_to_the_existing_gate():
    material = _Record("r-m", "machined from aluminium", None)
    assert _nominated_measurement(material) is None
    proven, failures = _verdicts([material], {"bounding_box_mm": {"x_size": 600.0}})
    assert (proven, failures) == ({}, ())


@pytest.mark.parametrize("bad", [{"path": ""}, {"path": 7}, {}, None])
def test_a_malformed_nomination_is_not_a_nomination(bad):
    assert _nominated_measurement(_Record("r", "w", bad)) is None


def test_a_true_boolean_is_not_a_measurement():
    """`True == 1` in Python; a flag must never satisfy a count of one."""

    proven, failures = _verdicts(
        [_Record("r-h", "one hole", {**_NO_HOLES, "value": 1.0})],
        {"hole_count": True},
    )
    assert proven == {}
    assert "no measurement was produced" in failures[0]


# --- A missing measurement must say WHY --------------------------------------
#
# Still blocking; only the message changes. A reader who sees "no measurement was
# produced" cannot tell a broken host from a nomination pointed at a routine this
# part can never satisfy, and those two need opposite fixes.

_BORE_VIA_PATTERN = {
    "kind": "feature_dimension",
    "measurement": "hole_diameter",
    "path": "hole_pattern.hole_diameter_mm",
    "unit": "mm",
    "value": 22.0,
    "tolerance_mm": 0.05,
}
_NO_PATTERN_PLANE = "fewer than two coplanar, parallel holes establish no pattern plane"
_PATTERN_DECLINED_REPORT = {
    "measured_checks": [
        {
            "check_id": "hole_pattern_metrology",
            "implementation_status": "not_attempted",
            "actual": {"reason": _NO_PATTERN_PLANE},
            "message": _NO_PATTERN_PLANE,
        }
    ]
}


def test_a_missing_measurement_reports_the_routines_own_reason():
    proven, failures, _inapplicable = GeneratedCadExecutor._nominated_measurement_verdicts(
        _State([_Record("r-bore", "22 mm bore", _BORE_VIA_PATTERN)]),
        # The bore diameter WAS measured, by the census that needs no pattern. The
        # requirement still fails, because it nominated the pattern routine and that
        # is the number nobody took -- but the reason now names the precondition.
        measured_facts={"scalar_measurements": {"largest_hole_diameter_mm": 22.0}},
        verification_report=_PATTERN_DECLINED_REPORT,
    )
    assert proven == {}
    assert failures == (
        "requirement r-bore nominated hole_pattern.hole_diameter_mm and no "
        f"measurement was produced: {_NO_PATTERN_PLANE}",
    )


def test_the_reason_is_omitted_rather_than_invented_when_none_was_recorded():
    _proven, failures = _verdicts(
        [_Record("r-bore", "22 mm bore", _BORE_VIA_PATTERN)],
        {"scalar_measurements": {"largest_hole_diameter_mm": 22.0}},
    )
    assert failures == (
        "requirement r-bore nominated hole_pattern.hole_diameter_mm and no "
        "measurement was produced",
    )


def test_a_declining_routine_never_credits_the_requirement_it_explains():
    """The reason is a report, not a substitute measurement.

    A census that measured the same bore is sitting in the facts. It must not
    settle a requirement that nominated a different routine, or explaining a gap
    would become a way through it.
    """

    proven, failures, _inapplicable = GeneratedCadExecutor._nominated_measurement_verdicts(
        _State([_Record("r-bore", "22 mm bore", _BORE_VIA_PATTERN)]),
        measured_facts={"scalar_measurements": {"largest_hole_diameter_mm": 22.0}},
        verification_report=_PATTERN_DECLINED_REPORT,
    )
    assert proven == {}
    assert len(failures) == 1


# --- The gate must honour a BOUND the same way the typed layer does, or the two
# --- disagree and a part passes one and fails the other.

_MIN_WALL = {
    "kind": "feature_dimension",
    "measurement": "minimum_wall_thickness",
    "path": "scalar_measurements.minimum_wall_thickness_mm",
    "unit": "mm",
    "value": 1.0,
    "tolerance_mm": 0.05,
    "comparison": "at_least",
}


@pytest.mark.parametrize("measured", [1.0, 2.0, 35.0])
def test_the_gate_credits_any_value_above_a_minimum(measured):
    proven, failures = _verdicts(
        [_Record("r-w", "every wall at least 1 mm thick", _MIN_WALL)],
        {"scalar_measurements": {"minimum_wall_thickness_mm": measured}},
    )
    assert failures == ()
    assert set(proven) == {"r-w"}


def test_the_gate_still_blocks_a_wall_below_the_minimum():
    proven, failures = _verdicts(
        [_Record("r-w", "every wall at least 1 mm thick", _MIN_WALL)],
        {"scalar_measurements": {"minimum_wall_thickness_mm": 0.0533}},
    )
    assert proven == {}
    assert "a minimum of 1" in failures[0]


def test_a_bound_in_the_gate_ignores_its_tolerance_too():
    """0.95 with a 0.05 tolerance would pass an equality check and must not pass a
    bound -- the two layers have to agree or a part passes one and fails the other."""

    proven, failures = _verdicts(
        [_Record("r-w", "every wall at least 1 mm thick", _MIN_WALL)],
        {"scalar_measurements": {"minimum_wall_thickness_mm": 0.95}},
    )
    assert proven == {}
    assert failures


# --- The gate and the typed binder must apply the SAME availability rule, or a part
# --- passes one layer and fails the other.

_WALL = {
    "kind": "feature_dimension",
    "measurement": "minimum_wall_thickness",
    "path": "scalar_measurements.minimum_wall_thickness_mm",
    "unit": "mm",
    "value": 1.0,
    "tolerance_mm": 0.05,
    "comparison": "at_least",
}


def test_a_conditional_measurement_a_part_cannot_have_does_not_block():
    """A wrist pin is solid and has no wall. Refusing it would fail a correct part for
    lacking a feature nobody required of it."""

    proven, failures = _verdicts(
        [_Record("r-w", "minimum wall thickness at least 1 mm", _WALL)],
        {"bounding_box_mm": {"x_size": 20.0}},
    )
    assert failures == ()
    # Not blocked, and not credited either.
    assert proven == {}


def test_a_conditional_measurement_that_is_present_is_still_enforced():
    """Being conditional is not an escape hatch."""

    proven, failures = _verdicts(
        [_Record("r-w", "minimum wall thickness at least 1 mm", _WALL)],
        {"scalar_measurements": {"minimum_wall_thickness_mm": 0.05}},
    )
    assert proven == {}
    assert failures and "minimum of 1" in failures[0]


def test_an_unconditional_measurement_that_is_absent_still_blocks():
    proven, failures = _verdicts([_Record("r-x", "600 mm wide", _X600)], {})
    assert proven == {}
    assert "no measurement was produced" in failures[0]


def test_the_gate_and_the_typed_binder_agree_on_availability():
    """Read from ONE catalogue. A second copy of which measurements are conditional is
    a second thing to drift, and this codebase was bitten three times in one day by two
    lists that had to agree and did not."""

    from design_planner.typed_requirements import MEASUREMENTS_BY_NAME

    from agent_orchestrator.generated_cad import _requirement_is_inapplicable
    from design_planner.typed_requirements import _precondition_unmet

    # A part with no holes and no walls: every conditional measurement is inapplicable,
    # every unconditional one is not.
    facts = {"hole_count": 0, "bounding_box_mm": {"x_size": 10.0}}
    for name, entry in MEASUREMENTS_BY_NAME.items():
        expected = entry.availability == "conditional" and _precondition_unmet(
            entry, facts
        )
        assert _requirement_is_inapplicable({"measurement": name}, facts) == expected, name


def test_a_part_WITH_holes_still_blocks_on_a_missing_hole_measurement():
    """The distinction that makes this safe. Six holes and no pattern measurement is a
    real gap; calling it "does not apply" would let a mis-nomination pass as a shrug."""

    from agent_orchestrator.generated_cad import _requirement_is_inapplicable

    assert not _requirement_is_inapplicable(
        {"measurement": "hole_diameter"}, {"hole_count": 6}
    )
    assert _requirement_is_inapplicable(
        {"measurement": "hole_diameter"}, {"hole_count": 0}
    )


# --- Visual-repair escalation: the cheap model does the volume, the strong model does
# --- the attempt where the cheap one has already shown it cannot see its own mistake.


def test_visual_repair_escalates_only_when_switched_on(monkeypatch):
    """Off by default. It changes which model a run bills, and that is not a default
    anyone should get without measuring it."""

    from agent_orchestrator.generated_cad import PromptKind, _CapturedAuthoringModel

    model = object.__new__(_CapturedAuthoringModel)
    model._prompt_kind = PromptKind.VISUAL

    monkeypatch.delenv("LATTICE_ESCALATE_VISUAL_REPAIR", raising=False)
    assert model._authoring_role() == "cad_authoring"

    monkeypatch.setenv("LATTICE_ESCALATE_VISUAL_REPAIR", "1")
    assert model._authoring_role() == "design_review"


def test_only_a_VISUAL_repair_escalates(monkeypatch):
    """A dimensional failure is a measured number, not a shape judgement -- the cheap
    model is told exactly what to change, so there is nothing for a stronger one to see
    that the feedback does not already say."""

    from agent_orchestrator.generated_cad import PromptKind, _CapturedAuthoringModel

    monkeypatch.setenv("LATTICE_ESCALATE_VISUAL_REPAIR", "1")
    model = object.__new__(_CapturedAuthoringModel)
    for kind in (PromptKind.DIMENSIONAL, PromptKind.INITIAL_IMPLEMENTATION):
        model._prompt_kind = kind
        assert model._authoring_role() == "cad_authoring", kind
    model._prompt_kind = PromptKind.VISUAL
    assert model._authoring_role() == "design_review"
