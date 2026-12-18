from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from design_state import (
    ClaimEvidenceGraph,
    CompetencyAssessment,
    DependencyLink,
    EngineeringClaim,
    EngineeringProgram,
    EngineeringTruthState,
    EvidenceBinding,
    LIFECYCLE_STAGES,
    UniversalProjectState,
)


def _state():
    from design_planner import UniversalPlanner

    return UniversalPlanner().plan(
        "Design a bounded mechanical system 20 mm wide and verify its interfaces.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )


def test_program_is_open_frozen_and_preserves_unknown_fields() -> None:
    program = _state().engineering_program
    assert program is not None
    payload = program.model_dump(mode="json")
    payload["future_program_extension"] = {"new_method": "future"}
    payload["capability_registry"]["records"][0]["future_capability_field"] = {
        "value": 7
    }

    decoded = EngineeringProgram.model_validate(payload)

    assert decoded.model_dump()["future_program_extension"] == {
        "new_method": "future"
    }
    assert decoded.capability_registry.records[0].model_dump()[
        "future_capability_field"
    ] == {"value": 7}
    with pytest.raises(ValidationError, match="frozen"):
        decoded.revision_id = "revision-mutated"  # type: ignore[misc]


def test_program_has_exact_complete_lifecycle_and_canonical_graph_views() -> None:
    state = _state()
    program = state.engineering_program
    assert program is not None

    assert tuple(checkpoint.stage for checkpoint in program.lifecycle_checkpoints) == (
        LIFECYCLE_STAGES
    )
    assert tuple(checkpoint.sequence for checkpoint in program.lifecycle_checkpoints) == (
        tuple(range(1, 16))
    )
    assert set(program.requirement_graph.requirement_ids) == {
        requirement.id for requirement in state.spec.requirements
    }
    assert set(program.analysis_graph.task_ids) == {
        task.id for task in state.spec.tasks
    }
    graph_ids = {node.id for node in state.graph.nodes}
    assert set(program.product_definition_graph.node_ids) <= graph_ids
    assert all(checkpoint.status == "pending" for checkpoint in program.lifecycle_checkpoints)


def test_claim_truth_requires_current_and_method_specific_evidence() -> None:
    binding = EvidenceBinding(
        id="evidence-binding-solver",
        evidence_id="evidence-solver",
        claim_id="claim-solver",
        evidence_class="deterministic",
        revision_id="revision-one",
        dependency_fingerprint="a" * 64,
        configuration_fingerprint="b" * 64,
        applicability_fingerprint="c" * 64,
        validity="current",
    )
    claim = EngineeringClaim(
        id="claim-solver",
        statement="The analysis converged.",
        status="passed",
        truth_state=EngineeringTruthState.SOLVER,
        evidence_binding_ids=(binding.id,),
    )
    with pytest.raises(ValidationError, match="requires solver evidence"):
        ClaimEvidenceGraph(
            id="claim-evidence-graph-test",
            claims=(claim,),
            evidence_bindings=(binding,),
        )

    with pytest.raises(ValidationError, match="requires current evidence"):
        ClaimEvidenceGraph(
            id="claim-evidence-graph-test",
            claims=(
                claim.model_copy(
                    update={"truth_state": EngineeringTruthState.DETERMINISTIC}
                ),
            ),
            evidence_bindings=(
                binding.model_copy(update={"validity": "stale"}),
            ),
        )


@pytest.mark.parametrize(
    ("truth_state", "evidence_class"),
    (
        (EngineeringTruthState.SOLVER, "solver"),
        (EngineeringTruthState.PHYSICAL, "physical"),
    ),
)
def test_claim_accepts_current_method_evidence_bound_to_itself(
    truth_state: EngineeringTruthState,
    evidence_class: str,
) -> None:
    claim = EngineeringClaim(
        id="claim-target",
        statement="The mandatory engineering claim passed.",
        status="passed",
        truth_state=truth_state,
        evidence_binding_ids=("evidence-binding-target",),
        mandatory=True,
    )
    binding = EvidenceBinding(
        id="evidence-binding-target",
        evidence_id="evidence-target",
        claim_id=claim.id,
        evidence_class=evidence_class,
        revision_id="revision-one",
        dependency_fingerprint="a" * 64,
        configuration_fingerprint="b" * 64,
        applicability_fingerprint="c" * 64,
        validity="current",
    )

    graph = ClaimEvidenceGraph(
        id="claim-evidence-graph-test",
        claims=(claim,),
        evidence_bindings=(binding,),
    )

    assert graph.claims == (claim,)
    assert graph.evidence_bindings == (binding,)


@pytest.mark.parametrize(
    ("truth_state", "evidence_class"),
    (
        (EngineeringTruthState.SOLVER, "solver"),
        (EngineeringTruthState.PHYSICAL, "physical"),
    ),
)
def test_mandatory_claim_cannot_borrow_another_claims_evidence_binding(
    truth_state: EngineeringTruthState,
    evidence_class: str,
) -> None:
    donor = EngineeringClaim(
        id="claim-donor",
        statement="A separate claim owns the evidence.",
        status="pending",
        truth_state=truth_state,
    )
    borrowed_binding = EvidenceBinding(
        id="evidence-binding-donor",
        evidence_id="evidence-donor",
        claim_id=donor.id,
        evidence_class=evidence_class,
        revision_id="revision-one",
        dependency_fingerprint="a" * 64,
        configuration_fingerprint="b" * 64,
        applicability_fingerprint="c" * 64,
        validity="current",
    )
    target = EngineeringClaim(
        id="claim-target",
        statement="The mandatory engineering claim passed.",
        status="passed",
        truth_state=truth_state,
        evidence_binding_ids=(borrowed_binding.id,),
        mandatory=True,
    )

    with pytest.raises(
        ValidationError,
        match=(
            "claim-target selects evidence bindings owned by another claim: "
            r"\['evidence-binding-donor'\]"
        ),
    ):
        ClaimEvidenceGraph(
            id="claim-evidence-graph-test",
            claims=(donor, target),
            evidence_bindings=(borrowed_binding,),
        )


def test_competency_levels_three_and_four_need_independent_evidence() -> None:
    with pytest.raises(ValidationError, match="requires independent evidence"):
        CompetencyAssessment(
            id="competency-assessment-test",
            subject_id="engineer-test",
            competency_id="competency-requirements",
            level=3,
            evidence_ids=("evidence-review",),
            assessed_at="2026-07-25T00:00:00Z",
            assessor="human-reviewer",
        )


def test_selective_invalidation_retains_and_carries_unaffected_evidence() -> None:
    program = _state().engineering_program
    assert program is not None
    left_source, right_source = program.product_definition_graph.node_ids[:2]
    left_binding = EvidenceBinding(
        id="evidence-binding-left",
        evidence_id="evidence-left",
        claim_id="claim-left",
        evidence_class="deterministic",
        revision_id=program.revision_id,
        dependency_fingerprint="1" * 64,
        configuration_fingerprint="2" * 64,
        applicability_fingerprint="3" * 64,
        validity="current",
    )
    right_binding = EvidenceBinding(
        id="evidence-binding-right",
        evidence_id="evidence-right",
        claim_id="claim-right",
        evidence_class="physical",
        revision_id=program.revision_id,
        dependency_fingerprint="4" * 64,
        configuration_fingerprint="5" * 64,
        applicability_fingerprint="6" * 64,
        validity="current",
    )
    claims = (
        EngineeringClaim(
            id="claim-left",
            statement="Left branch is deterministic.",
            status="passed",
            truth_state=EngineeringTruthState.DETERMINISTIC,
            dependency_ids=(left_source,),
            evidence_binding_ids=(left_binding.id,),
        ),
        EngineeringClaim(
            id="claim-right",
            statement="Right branch was physically verified.",
            status="passed",
            truth_state=EngineeringTruthState.PHYSICAL,
            dependency_ids=(right_source,),
            evidence_binding_ids=(right_binding.id,),
        ),
    )
    links = (
        DependencyLink(
            id="dependency-link-left-claim",
            source_id=left_source,
            target_id="claim-left",
            relationship="supports",
        ),
        DependencyLink(
            id="dependency-link-right-claim",
            source_id=right_source,
            target_id="claim-right",
            relationship="supports",
        ),
    )
    payload = program.model_dump(mode="json")
    payload["dependency_links"].extend(
        link.model_dump(mode="json") for link in links
    )
    payload["claim_evidence_graph"] = ClaimEvidenceGraph(
        id=program.claim_evidence_graph.id,
        claims=claims,
        evidence_bindings=(left_binding, right_binding),
        dependency_link_ids=tuple(link.id for link in links),
    ).model_dump(mode="json")
    bound = EngineeringProgram.model_validate(payload)

    revised = bound.invalidate(
        [left_source],
        new_revision_id="revision-selective-invalidation",
        reason="left branch input changed",
        created_at="2026-07-25T13:00:00Z",
    )

    assert "claim-left" in revised.stale_record_ids
    assert "claim-right" not in revised.stale_record_ids
    assert left_source not in revised.stale_record_ids
    assert set(revised.stale_record_ids) == set(bound.affected_closure([left_source]))
    by_id = {
        binding.id: binding
        for binding in revised.claim_evidence_graph.evidence_bindings
    }
    assert set(by_id) == {left_binding.id, right_binding.id}
    assert by_id[left_binding.id].validity == "stale"
    assert by_id[right_binding.id].validity == "carried_forward"
    assert (
        by_id[right_binding.id].dependency_fingerprint
        == right_binding.dependency_fingerprint
    )
    assert revised.invalidations[-1].carried_forward_evidence_binding_ids == (
        right_binding.id,
    )


def test_final_release_cannot_be_granted_by_embedded_authority() -> None:
    state = _state()
    program = state.engineering_program
    assert program is not None
    payload = program.model_dump(mode="json")
    payload["release_boundaries"][0]["status"] = "released"
    with pytest.raises(ValidationError, match="cannot embed final-release"):
        EngineeringProgram.model_validate(payload)

    payload["authority_records"] = [
        {
            "id": "authority-final-release",
            "actor_id": "caller-claimed-reviewer",
            "actor_name": "Unverified embedded reviewer",
            "human": True,
            "scope": "final_release",
            "decision": "approved",
            "signed_at": "2026-07-25T13:00:00Z",
        }
    ]
    payload["release_boundaries"][0]["authority_record_ids"] = [
        "authority-final-release"
    ]
    with pytest.raises(ValidationError, match="cannot embed final-release"):
        EngineeringProgram.model_validate(payload)


def test_global_ids_and_external_program_refs_are_checked() -> None:
    state = _state()
    program = state.engineering_program
    assert program is not None
    payload = program.model_dump(mode="json")
    payload["notebook"]["id"] = payload["need"]["id"]
    with pytest.raises(ValidationError, match="globally unique"):
        EngineeringProgram.model_validate(payload)

    payload = program.model_dump(mode="json")
    payload["requirement_graph"]["requirement_ids"].append("requirement-unknown")
    program_with_unknown_ref = EngineeringProgram.model_validate(payload)
    with pytest.raises(ValidationError, match="unknown requirements"):
        UniversalProjectState.seal(
            id=state.id,
            spec=state.spec,
            graph=state.graph,
            engineering_program=program_with_unknown_ref,
        )


def test_future_open_record_types_are_preserved() -> None:
    program = _state().engineering_program
    assert program is not None
    payload = deepcopy(program.model_dump(mode="json"))
    payload["work_packages"][0]["status"] = "future_paused_for_new_gate"
    payload["release_boundaries"][0]["kind"] = "future_incremental_release"
    payload["capability_registry"]["records"][0]["availability"] = (
        "future_remote_brokered"
    )

    decoded = EngineeringProgram.model_validate(payload)

    assert decoded.work_packages[0].status == "future_paused_for_new_gate"
    assert decoded.release_boundaries[0].kind == "future_incremental_release"
    assert (
        decoded.capability_registry.records[0].availability
        == "future_remote_brokered"
    )


def test_checked_in_universal_schema_is_deterministic_export() -> None:
    contract = (
        Path(__file__).resolve().parents[3]
        / "contracts"
        / "universal-engineering.v1.schema.json"
    )
    expected = (
        json.dumps(
            UniversalProjectState.model_json_schema(),
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )

    assert contract.read_text(encoding="utf-8") == expected
