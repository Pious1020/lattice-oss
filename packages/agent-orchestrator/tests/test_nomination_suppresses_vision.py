"""A word may lose its render gate ONLY to a check that will run and can fail.

The loop's goal is "100% of parts published", which is trivially reachable by
deleting gates. These tests pin the four ways this mechanism could delete one.
"""

from types import SimpleNamespace
from typing import Literal, get_args

import pytest

from agent_orchestrator.generated_cad import (
    GeneratedCadExecutor,
    _requested_visual_feature_ids,
    _terms_settled_by_this_parts_nominations,
)
from design_planner.typed_requirements import Binding, RequirementReport


def _record(measurement, *, mandatory=True, value=1.0, comparison="at_least"):
    return SimpleNamespace(
        id=f"req-{measurement}",
        mandatory=mandatory,
        acceptance_threshold={
            "measurement": measurement,
            "path": f"scalar_measurements.{measurement}",
            "value": value,
            "comparison": comparison,
        },
    )


def _state(*records):
    return SimpleNamespace(spec=SimpleNamespace(requirements=list(records)))


def test_a_part_with_no_nomination_is_byte_identical():
    """The floor must not move for parts that nominate nothing.

    A bare adjective yields no measured check, so removing its render gate would
    leave the word verified by nothing at all.
    """

    brief = "box hollow flat faces"
    assert _requested_visual_feature_ids(brief) == (
        "whole_artifact",
        "requested-01-box",
        "requested-01-hollow",
        "requested-01-flat",
        "requested-01-faces",
    )
    assert _terms_settled_by_this_parts_nominations(_state()) == ()


def test_a_qualifying_nomination_moves_the_word_to_metrology():
    terms = _terms_settled_by_this_parts_nominations(
        _state(_record("inner_boundary_count"))
    )
    assert terms == ("cutout", "groove", "hollow", "opening", "pocket", "slot")
    assert _requested_visual_feature_ids("box hollow flat faces", terms) == (
        "whole_artifact",
        "requested-01-box",
        "requested-01-flat",
        "requested-01-faces",
    )


def test_a_moved_term_stays_in_vision_without_its_nomination():
    brief = "box hole"
    assert _requested_visual_feature_ids(brief) == (
        "whole_artifact",
        "requested-01-box",
        "requested-01-hole",
    )

    terms = _terms_settled_by_this_parts_nominations(_state(_record("hole_count")))
    assert terms == ("hole", "holes")
    assert _requested_visual_feature_ids(brief, terms) == (
        "whole_artifact",
        "requested-01-box",
    )


def test_comparison_vocabulary_matches_handled_nomination_operators():
    from design_planner.typed_requirements import Comparison

    assert frozenset(get_args(Comparison)) == frozenset(
        ("equals", "at_least", "at_most")
    )


def test_an_added_comparison_fails_closed(monkeypatch):
    import design_planner.typed_requirements as typed_requirements

    monkeypatch.setattr(
        typed_requirements,
        "Comparison",
        Literal["equals", "at_least", "at_most", "within"],
    )
    # Existing qualifying nomination must refuse suppression while vocabulary is
    # extended without a corresponding absence-semantics implementation.
    assert _terms_settled_by_this_parts_nominations(
        _state(_record("inner_boundary_count"))
    ) == ()


def test_a_count_nomination_proving_ABSENCE_never_suppresses():
    """Direction matters: a check that can fail is not a check that proves the word.

    `inner_boundary_count at_most 0` is mandatory, unconditional, valued and
    comparison-bearing -- it satisfies every other guard -- and it PASSES by
    proving the part has no interior at all. Honouring it would delete the render
    gate on "hollow" for a part metrology just proved is solid.
    """

    assert _terms_settled_by_this_parts_nominations(
        _state(_record("inner_boundary_count", comparison="at_most", value=0.0))
    ) == ()
    assert _terms_settled_by_this_parts_nominations(
        _state(_record("inner_boundary_count", comparison="equals", value=0.0))
    ) == ()
    # ...but a genuine presence requirement still qualifies.
    assert _terms_settled_by_this_parts_nominations(
        _state(_record("inner_boundary_count", comparison="equals", value=2.0))
    ) == ("cutout", "groove", "hollow", "opening", "pocket", "slot")


@pytest.mark.parametrize(
    ("comparison", "value"),
    (("equals", 0.0), ("at_most", 0.0), ("at_least", 0.0)),
)
def test_a_non_count_nomination_proving_absence_never_suppresses(comparison, value):
    """Absence direction applies to non-count catalogue units too."""

    assert _terms_settled_by_this_parts_nominations(
        _state(
            _record(
                "overall_size_x",
                comparison=comparison,
                value=value,
            )
        )
    ) == ()


def test_an_un_nominated_requirement_never_suppresses():
    record = SimpleNamespace(
        id="req-no-measurement",
        mandatory=True,
        acceptance_threshold=None,
    )
    assert _terms_settled_by_this_parts_nominations(_state(record)) == ()


def test_a_conditional_measurement_never_suppresses(monkeypatch):
    """`not_applicable` is deliberately non-blocking, so it cannot buy a gate.

    Use the nomination-only entry with conditional availability to ensure this test
    exercises the availability guard itself, not merely an entry with no settled terms.
    """

    from design_planner.typed_requirements import MEASUREMENTS_BY_NAME

    # Real conditional catalogue entry: no nomination-only settled term.
    assert _terms_settled_by_this_parts_nominations(
        _state(_record("largest_hole_diameter"))
    ) == ()

    monkeypatch.setitem(
        MEASUREMENTS_BY_NAME,
        "inner_boundary_count",
        MEASUREMENTS_BY_NAME["inner_boundary_count"].model_copy(
            update={"availability": "conditional"}
        ),
    )
    assert _terms_settled_by_this_parts_nominations(
        _state(_record("inner_boundary_count"))
    ) == ()


def test_a_non_mandatory_nomination_never_suppresses():
    """The publication hold filters `record.mandatory`; a non-mandatory
    nomination never blocks, so it must not remove a check either."""

    assert _terms_settled_by_this_parts_nominations(
        _state(_record("inner_boundary_count", mandatory=False))
    ) == ()


def test_a_valueless_or_comparisonless_nomination_never_suppresses():
    """A name is not a check: a valueless nomination is failed for having no
    value to compare, so it buys nothing here."""

    assert _terms_settled_by_this_parts_nominations(
        _state(_record("inner_boundary_count", value=None))
    ) == ()
    assert _terms_settled_by_this_parts_nominations(
        _state(_record("inner_boundary_count", comparison=""))
    ) == ()


def test_an_unrelated_nomination_does_not_un_gate_a_word():
    """The suppression set is the union over the entries ACTUALLY nominated,
    never the global catalogue union. An overall size measures nothing about
    being a shaft."""

    assert _terms_settled_by_this_parts_nominations(
        _state(_record("overall_size_x"))
    ) == ()
    assert _requested_visual_feature_ids(
        "box hollow flat faces",
        _terms_settled_by_this_parts_nominations(_state(_record("overall_size_x"))),
    ) == (
        "whole_artifact",
        "requested-01-box",
        "requested-01-hollow",
        "requested-01-flat",
        "requested-01-faces",
    )


def test_the_global_floor_is_structurally_unmoved():
    """`settles_when_nominated` must never leak into the catalogue-wide union."""

    from design_planner.typed_requirements import (
        MEASUREMENT_CATALOGUE,
        terms_settled_by_measurement,
    )

    union = terms_settled_by_measurement()
    nominated_only = {
        term for entry in MEASUREMENT_CATALOGUE for term in entry.settles_when_nominated
    }
    assert nominated_only, "the mechanism is inert if no entry declares one"
    assert not (nominated_only & union), (
        "a term in both fields is skipped for every part, which is the global "
        "loosening this separation exists to prevent"
    )


def test_nominated_measurement_verdicts_ignore_non_mandatory_records():
    """Pin the out-of-diff mandatory filter that makes suppression safe."""

    proven, failures, _inapplicable = GeneratedCadExecutor._nominated_measurement_verdicts(
        _state(_record("overall_size_x", mandatory=False)),
        measured_facts={},
        verification_report=None,
    )
    assert proven == {}
    assert failures == ()


def test_blocked_nominations_exclude_not_applicable():
    """Pin the out-of-diff availability invariant used by suppression."""

    inapplicable = Binding(
        requirement_id="req-hole",
        kind="overall_dimension",
        verdict="not_applicable",
        measurement_path="scalar_measurements.largest_hole_diameter_mm",
        stated_value=1.0,
        reason="part has no hole",
    )
    report = RequirementReport(bindings=[inapplicable])
    assert report.blocked_nominations == []

    missing = inapplicable.model_copy(
        update={"verdict": "not_verifiable"},
    )
    assert RequirementReport(bindings=[missing]).blocked_nominations == [missing]
