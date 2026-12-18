"""An optional requirement must raise no publication obligation.

WHY THIS EXISTS
Production regression, measured on `bench-62-20260802-143611`: desk published 0 of 6
parts and bookshelf 0 of 6, every one refused with

    generated-CAD publication gate rejected the candidate:
    publication requirements differ from persisted design state

raised at `generated_workspace.py:2799` on
`tuple(candidate.requirements) != tuple(expected_rules)`.

The two sides compute the same fact -- "does this requirement earn a credit-bearing
rule?" -- and disagree:

  * the candidate side (`generated_cad.py:9858`) builds its verifications from
    `canonical_state.spec.requirements` filtered by `if record.mandatory`, so a
    non-mandatory requirement never earns a rule;
  * the design-state side (`_design_requirement_rules`, below) projected a rule for
    every requirement whose verification was supported, mandatory or not.

`8c5ea40c` made an ASSUMED allocated feature non-mandatory -- deliberately, so that a
feature the host invented raises no obligation. The candidate side honoured that
immediately. The design-state side did not, so the two tuples diverged by exactly the
assumed entries and publication refused parts whose geometry was measured correct.

`mandatory` is the field that means "obligation"; every gate filters on it. A rule that
requires evidence for a requirement no gate enforces is an obligation by another name.

The fixture is copied verbatim from the refused run -- desk / desktop-panel, six
requirements, of which two `allocated-feature-*` entries are optional and supported.
Hand-building it would test the dict the test wrote rather than the one production
produced.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from engineering_workspaces.generated_workspace import _design_requirement_rules
from engineering_workspaces.publication import RequirementEvidenceRule

_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "refused_publication_design_requirements.json"
)


def _requirements() -> list[dict[str, Any]]:
    return json.loads(_FIXTURE.read_text())


def _rules(requirements: list[dict[str, Any]]):
    rules, evidence = _design_requirement_rules(
        requirements,
        rule_type=RequirementEvidenceRule,
        field_name="design-state requirements",
    )
    return rules, evidence


def test_the_fixture_still_carries_the_shape_that_refused() -> None:
    """Guard the fixture itself, so the tests below cannot quietly stop testing.

    If a future change to the projection drops optional requirements from design state
    altogether, this fails and says so, rather than leaving the two tests after it
    passing vacuously against a fixture with nothing optional in it.
    """

    requirements = _requirements()
    optional_supported = [
        record["id"]
        for record in requirements
        if not record["canonical_record"]["mandatory"]
        and record["verification"]["supported"] is True
    ]
    assert len(optional_supported) == 2, optional_supported
    assert all(item.startswith("allocated-feature-") for item in optional_supported)
    # The reader takes `mandatory` off the evidence rule, not the canonical record.
    # Both are projected from `record.mandatory` by `_design_state_for`, and every
    # requirement in this real fixture carries the same answer in all three places.
    for record in requirements:
        obligation = record["canonical_record"]["mandatory"]
        assert record["evidence_rule"]["mandatory"] is obligation, record["id"]
        assert record["priority"] == ("mandatory" if obligation else "optional")


def test_an_optional_requirement_earns_no_credit_bearing_rule() -> None:
    """The reproduction. Design state must promise only what the candidate can emit.

    The candidate side emits a rule for a mandatory, supported requirement and nothing
    else. Three of the six fixture requirements qualify: one is unsupported (no evidence
    method exists for "shall be 6061-T6 aluminum") and two are optional.
    """

    requirements = _requirements()
    mandatory_ids = {
        record["id"]
        for record in requirements
        if record["canonical_record"]["mandatory"]
    }

    rules, _ = _rules(requirements)

    emitted = [rule.requirement_id for rule in rules]
    assert set(emitted) <= mandatory_ids, sorted(set(emitted) - mandatory_ids)
    assert sorted(emitted) == sorted(
        [
            "host-constraint-fb825e57bcfe92f2bed330e730696a0c",
            "requirement-4a21a4fd2c8952c6",
            "requirement-bb304b863d92fc74",
        ]
    )


def test_an_optional_requirement_stays_visible_in_the_evidence_report() -> None:
    """Withholding the obligation must not hide the requirement.

    The rule and the assertion answer different questions. The rule asks whether
    publication requires evidence; the assertion records what became of the requirement.
    An optional requirement is still part of the design and still went unproven, so
    dropping it from `evidence_records` would delete it from `assertions`,
    `not_verifiable_requirement_ids` and the advisories in
    `_decision_with_requirement_evidence` -- an audit report that silently narrows its
    own scope.

    It is carried with `mandatory=False` so the report can say which entries were
    obligations without recomputing that fact anywhere else.
    """

    requirements = _requirements()
    _, evidence = _rules(requirements)

    by_id = {record.requirement_id: record for record in evidence}
    assert set(by_id) == {record["id"] for record in requirements}

    optional = by_id["allocated-feature-82f6fc0038c0286db525680217bd7783"]
    assert optional.mandatory is False  # carried on the record, not on the report
    assert optional.supported is True

    unsupported = {record.requirement_id for record in evidence if not record.supported}
    assert unsupported == {"requirement-d48e67fc411e1531"}


def test_an_optional_requirement_is_still_validated() -> None:
    """Withholding the obligation must not skip the checks either.

    An evidence rule with no accepted evidence types is only legal when the requirement
    carries an explicit unsupported verdict -- no accepted methods, `supported` false,
    `evidence_type` null. Returning early on `mandatory` before that check let an
    optional requirement carry a self-contradictory rule and be silently dropped.
    Confirmed against this fixture: it was accepted and three rules came back.
    """

    requirements = _requirements()
    optional = next(
        record for record in requirements if not record["canonical_record"]["mandatory"]
    )
    optional["evidence_rule"]["accepted_evidence_types"] = []
    optional["evidence_rule"]["accepted_methods"] = ["a method with no evidence type"]
    del optional["verification"]

    with pytest.raises(Exception, match="without an explicit unsupported"):
        _rules(requirements)


def test_a_mandatory_requirement_still_earns_its_rule() -> None:
    """The guard stays in force. This fix withholds obligations, it does not weaken them.

    Flipping the two optional entries to mandatory must bring them straight back, so
    the predicate is `mandatory` itself and not the `allocated-feature-` prefix or any
    other proxy for it.
    """

    requirements = _requirements()
    for record in requirements:
        record["canonical_record"]["mandatory"] = True
        record["evidence_rule"]["mandatory"] = True
        record["priority"] = "mandatory"

    rules, _ = _rules(requirements)

    assert len(rules) == 5
    assert {
        "allocated-feature-19c8d84b0c954f37cdc67e2a8030c8c9",
        "allocated-feature-82f6fc0038c0286db525680217bd7783",
    } <= {rule.requirement_id for rule in rules}


def test_design_state_with_no_mandatory_supported_requirement_is_still_refused() -> None:
    """A design state that can credit nothing must not publish.

    `_design_requirement_rules` raises when no credit-bearing rule survives. Making
    optional requirements non-credit-bearing must not open a path where a part with
    only optional requirements publishes against an empty rule set.
    """

    requirements = _requirements()
    for record in requirements:
        record["canonical_record"]["mandatory"] = False
        record["evidence_rule"]["mandatory"] = False
        record["priority"] = "optional"

    with pytest.raises(Exception, match="no credit-bearing requirement rules"):
        _rules(requirements)


def test_satisfaction_is_measured_over_obligations_only() -> None:
    """An unproven option is not a shortfall.

    `fully_satisfied` used to compare `verified_correct` against the length of the whole
    requirement sequence. An optional requirement can never be credited -- it earns no
    rule, so no evidence is ever selected against it -- which would have reported every
    part carrying an assumed feature as short of fully satisfied for a reason that is not
    a shortfall. The optional entry still appears in `assertions` and `counts`; only the
    verdict is scoped.
    """

    from dataclasses import replace as _replace

    from engineering_workspaces.generated_workspace import (
        _DesignRequirementEvidence,
        _decision_with_requirement_evidence,
    )
    from engineering_workspaces.publication import (
        EvidenceProducerKind,
        EvidenceResult,
        PublicationDecision,
        EvidenceRecord,
        PublicationStatus,
    )

    evidence_record = EvidenceRecord(
        evidence_id="evidence-mandatory-proof",
        evidence_type="measurement:bounding_box_mm.x_size",
        producer="cad-verification",
        producer_kind=EvidenceProducerKind.ENGINEERING_TOOL,
        tool_id="tool-cad-verification",
        tool_version="1.0.0",
        input_hashes=("0" * 64,),
        output_hashes=("1" * 64,),
        units="mm",
        method="typed requirement measurement",
        timestamp="2026-08-02T00:00:00Z",
        requirement_ids=("requirement-obligation",),
        criterion_ids=(),
        result=EvidenceResult.PASS,
        revision_id="revision-0123456789abcdef01234567",
        limitations=(),
    )

    class _Candidate:
        evidence = (evidence_record,)

    decision = PublicationDecision(
        allowed=True,
        candidate_id="candidate-0123456789abcdef01234567",
        revision_id="revision-0123456789abcdef01234567",
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
        blocking_reasons=(),
        advisory_reasons=(),
        unverified_requirement_ids=(),
        evidence_ids=("evidence-mandatory-proof",),
        manifest_hash="2" * 64,
    )

    requirements = (
        _DesignRequirementEvidence(
            requirement_id="requirement-obligation",
            supported=True,
            mandatory=True,
        ),
        _DesignRequirementEvidence(
            requirement_id="allocated-feature-an-assumed-one",
            supported=True,
            mandatory=False,
        ),
    )

    _annotated, report = _decision_with_requirement_evidence(
        decision,
        candidate=_Candidate(),
        requirements=requirements,
    )

    assert report["fully_satisfied"] is True
    assert report["counts"] == {
        "verified_correct": 1,
        "verified_wrong": 0,
        "not_verifiable": 0,
        "not_attempted": 1,
    }
    by_id = {item["requirement_id"]: item for item in report["assertions"]}
    assert by_id["allocated-feature-an-assumed-one"]["status"] == "not_attempted"
    # `mandatory` is deliberately absent from the persisted assertion mapping: adding a
    # key changes the report that `_verify_publication` recomputes and compares, which
    # would break every publication already on disk.
    assert sorted(by_id["requirement-obligation"]) == [
        "credited",
        "reason",
        "requirement_id",
        "status",
    ]

    # The scoping must not hide a real shortfall: make the obligation unproven and the
    # verdict has to flip, whatever the optional entry says.
    unproven = (_replace(requirements[0], requirement_id="requirement-unproven"),) + (
        requirements[1],
    )
    _annotated2, report2 = _decision_with_requirement_evidence(
        decision,
        candidate=_Candidate(),
        requirements=unproven,
    )
    assert report2["fully_satisfied"] is False
