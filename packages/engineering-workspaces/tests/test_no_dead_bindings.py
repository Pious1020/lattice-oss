"""Evidence nobody reads must fail the run, not ride along unnoticed.

ROADMAP Phase 1 row 3, done-criterion verbatim: "Injecting an unused evidence, binding,
or capability **fails the run**."

Measured 2026-08-05 by reading `PublicationGate.evaluate`. Its selection loop iterates the
candidate's RULES and pulls the evidence each rule names:

    for rule in candidate.requirements:
        candidates = [item for item in evidence_by_requirement.get(rule.requirement_id, ()) ...]
        if valid:
            selected_evidence.extend(item.evidence_id for item in valid)

An evidence record naming a `requirement_id` that no rule declares is never visited by that
loop, so it is neither selected nor rejected -- it is simply not read. `PublicationCandidate`
validates duplicate evidence IDs and duplicate requirement rules, and says nothing about an
evidence record no rule can consume. Separately, a record whose `revision_id` disagrees with
the candidate is dropped by a bare `continue` before the loop, silently.

This is the repository's named second bug class -- a measurement runs and nobody reads the
result -- reaching the publication gate itself, which is the one place that decides whether a
claim ships. A survey of the live path found six such structures; this file pins the one the
gate can decide on its own.

The direction matters. Rejecting unread evidence makes the guarantee STRICTER: it cannot
raise the publication rate, and it closes the gap where a well-formed record that proves
nothing rides along inside a passing candidate.
"""

from __future__ import annotations

import pytest

from engineering_workspaces.publication import (
    CheckStatus,
    EvidenceProducerKind,
    EvidenceRecord,
    EvidenceResult,
    PublicationCandidate,
    PublicationGate,
    PublicationStatus,
    RequirementEvidenceRule,
)

HASH_A = "a" * 64
HASH_B = "b" * 64


def _evidence(
    *,
    evidence_id: str,
    evidence_type: str,
    requirement_id: str,
    revision_id: str = "revision-one",
) -> EvidenceRecord:
    return EvidenceRecord(
        evidence_id=evidence_id,
        evidence_type=evidence_type,
        producer="fixture independent verifier",
        producer_kind=EvidenceProducerKind.ENGINEERING_TOOL,
        tool_id="fixture.verifier",
        tool_version="1.0.0",
        input_hashes=(HASH_A,),
        output_hashes=(HASH_B,),
        units="mm",
        method="independent deterministic fixture",
        timestamp="2026-07-25T00:00:00Z",
        requirement_ids=(requirement_id,),
        result=EvidenceResult.PASS,
        revision_id=revision_id,
        configuration_ids=("configuration-open", "configuration-closed"),
        criterion_ids=(f"criterion-{requirement_id.removeprefix('requirement-')}",),
        human_review_status="not_required",
    )


def _candidate(evidence: tuple[EvidenceRecord, ...]) -> PublicationCandidate:
    return PublicationCandidate(
        candidate_id="candidate-one",
        revision_id="revision-one",
        checks={
            name: CheckStatus.PASS
            for name in (
                "source_policy",
                "compilation",
                "geometry",
                "topology",
                "identity",
                "measurements",
                "calculations",
                "analyses",
                "manufacturing",
                "assembly",
                "visual",
                "preservation",
                "reproducibility",
            )
        },
        requirements=(
            RequirementEvidenceRule(
                requirement_id="requirement-dimension",
                accepted_evidence_types=("structured_measurement",),
                required_configuration_ids=("configuration-open",),
                accepted_methods=("independent deterministic fixture",),
                required_input_hashes=(HASH_A,),
                required_criterion_ids=("criterion-dimension",),
            ),
        ),
        evidence=evidence,
        artifact_hashes={"assembly-step": HASH_A},
        configuration_ids=("configuration-open", "configuration-closed"),
    )


_SATISFYING = _evidence(
    evidence_id="evidence-dimension",
    evidence_type="structured_measurement",
    requirement_id="requirement-dimension",
)


def _decide(candidate: PublicationCandidate):
    return PublicationGate().evaluate(
        candidate, requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS
    )


def test_the_baseline_candidate_publishes():
    """Guards the rest of the file: the fixture must pass before an injection can mean
    anything. A test that cannot distinguish the injection from a broken fixture proves
    nothing."""

    decision = _decide(_candidate((_SATISFYING,)))
    assert decision.allowed is True
    assert "evidence-dimension" in decision.evidence_ids


def test_evidence_no_rule_can_consume_fails_the_run():
    """The injection. A well-formed record naming a requirement nobody declared."""

    injected = _evidence(
        evidence_id="evidence-unused",
        evidence_type="structured_measurement",
        requirement_id="requirement-nobody-declared",
    )
    decision = _decide(_candidate((_SATISFYING, injected)))
    assert decision.allowed is False
    assert any("evidence-unused" in reason for reason in decision.blocking_reasons), (
        f"unused evidence rode along unnoticed; reasons were {decision.blocking_reasons}"
    )


def test_evidence_from_another_revision_fails_the_run():
    """A record dropped by a bare `continue` today. Silently ignoring it is the same
    defect wearing a different costume."""

    injected = _evidence(
        evidence_id="evidence-stale",
        evidence_type="structured_measurement",
        requirement_id="requirement-dimension",
        revision_id="revision-zero",
    )
    decision = _decide(_candidate((_SATISFYING, injected)))
    assert decision.allowed is False
    assert any("evidence-stale" in reason for reason in decision.blocking_reasons), (
        f"stale-revision evidence was skipped silently; reasons were "
        f"{decision.blocking_reasons}"
    )


def test_an_unselected_record_is_never_credited():
    """Failing the run must not be achieved by counting the record as proof."""

    injected = _evidence(
        evidence_id="evidence-unused",
        evidence_type="structured_measurement",
        requirement_id="requirement-nobody-declared",
    )
    decision = _decide(_candidate((_SATISFYING, injected)))
    assert "evidence-unused" not in decision.evidence_ids


@pytest.mark.parametrize("evidence_type", ["structured_measurement", "solver_result"])
def test_the_rule_is_about_being_unread_not_about_the_type(evidence_type):
    """A record is dead because no rule consumes it, not because of what kind it is."""

    injected = _evidence(
        evidence_id="evidence-unused",
        evidence_type=evidence_type,
        requirement_id="requirement-nobody-declared",
    )
    decision = _decide(_candidate((_SATISFYING, injected)))
    assert decision.allowed is False
