from __future__ import annotations

import pytest

from agent_orchestrator.engineering_lifecycle import (
    LifecycleCommand,
    LifecycleCriterionEvaluation,
    LifecycleCriterionResult,
    LifecycleDisposition,
    UniversalLifecycleEngine,
    _canonical_hash,
)
from design_planner import UniversalPlanner
from design_state import (
    ArtifactRecord,
    EngineeringClaim,
    EngineeringTruthState,
    EvidenceBinding,
    FactClassification,
    LifecycleStage,
    ProgramDecision,
    Provenance,
    ReleaseState,
    UniversalEvidenceRecord,
    UniversalProjectState,
    VerificationResult,
    WorkState,
)


CREATED = "2026-07-26T12:00:00Z"
TRUST_ROOT_ID = "test.lifecycle-evaluator-root"
TRUSTED_ISSUER_ID = "test.lifecycle-criterion-reviewer"
TRUSTED_EVALUATOR_KEY = bytes.fromhex("19" * 32)
CALLER_MINTED_KEY = bytes.fromhex("a7" * 32)


def _engine() -> UniversalLifecycleEngine:
    return UniversalLifecycleEngine(
        trusted_evaluator_keys={
            (TRUST_ROOT_ID, TRUSTED_ISSUER_ID): TRUSTED_EVALUATOR_KEY,
        }
    )


def _state():
    return UniversalPlanner().plan(
        "Create a serviceable mechanical system for a 2 kN weather-exposed duty.",
        use_model=False,
        created_at=CREATED,
    )


def _state_with_resolution_evidence() -> UniversalProjectState:
    state = _state()
    requirement = state.spec.requirements[0]
    evidence = UniversalEvidenceRecord(
        id="evidence-unsupported-obligation-resolution",
        evidence_type="deterministic_obligation_resolution",
        producer="test-obligation-resolver",
        tool_id="test.obligation-resolver",
        tool_version="1.0.0",
        input_hashes=["5" * 64],
        output_hashes=["6" * 64],
        method="Independent fixture record resolving the named unsupported work.",
        created_at=CREATED,
        requirement_ids=[requirement.id],
        revision_id=state.spec.revision_id,
        result=VerificationResult.PASS,
        provenance=Provenance(
            classification=FactClassification.VERIFIED_RESULT,
            actor="test-obligation-resolver",
            created_at=CREATED,
            input_hashes=["5" * 64],
        ),
    )
    return UniversalProjectState.seal(
        id=state.id,
        spec=state.spec.model_copy(update={"evidence": [evidence]}),
        graph=state.graph,
        engineering_program=state.engineering_program,
        revision_history=state.revision_history,
    )


def _command(
    state,
    *,
    command_id: str,
    stage: LifecycleStage = LifecycleStage.NEED,
    qualify_criteria: bool = True,
    evaluator_key: bytes = TRUSTED_EVALUATOR_KEY,
    evaluator_trust_root_id: str = TRUST_ROOT_ID,
    evaluator_issuer_id: str = TRUSTED_ISSUER_ID,
    **updates,
) -> LifecycleCommand:
    program = state.engineering_program
    assert program is not None
    allowed_outputs = UniversalLifecycleEngine.allowed_output_record_ids(
        state,
        stage,
    )
    payload = {
        "command_id": command_id,
        "expected_revision_id": state.spec.revision_id,
        "expected_state_hash": state.state_hash,
        "stage": stage,
        "actor": "engineering-agent",
        "requested_at": CREATED,
        "concise_rationale": f"Checkpointed {stage.value} with reproducible records.",
        "output_record_ids": allowed_outputs[:1],
    }
    payload.update(updates)
    if (
        qualify_criteria
        and "criterion_evaluations" not in payload
        and not payload.get("unsupported_obligations")
    ):
        output_record_ids = tuple(payload.get("output_record_ids", ()))
        evidence_ids = tuple(payload.get("evidence_ids", ()))
        if output_record_ids or evidence_ids:
            records = UniversalLifecycleEngine._record_payloads(state)
            output_record_hashes = {
                record_id: _canonical_hash(records[record_id])
                for record_id in output_record_ids
            }
            evidence_record_hashes = {
                record_id: _canonical_hash(records[record_id])
                for record_id in evidence_ids
            }
            checkpoint = next(
                checkpoint
                for checkpoint in program.lifecycle_checkpoints
                if checkpoint.stage is stage
            )
            prior_unresolved = tuple(
                (checkpoint.model_extra or {}).get(
                    "unresolved_unsupported_obligations",
                    (),
                )
            )
            obligation_resolutions = dict(
                payload.get("unsupported_obligation_resolutions", {})
            )
            payload["criterion_evaluations"] = tuple(
                LifecycleCriterionEvaluation.signed(
                    trust_key=evaluator_key,
                    evaluation_id=f"evaluation-{command_id}-{index}",
                    checkpoint_id=checkpoint.id,
                    stage=stage,
                    criterion=criterion,
                    trust_root_id=evaluator_trust_root_id,
                    issuer_id=evaluator_issuer_id,
                    evaluator_id=TRUSTED_ISSUER_ID,
                    evaluator_version="1.0.0",
                    status="satisfied",
                    parent_revision_id=state.spec.revision_id,
                    parent_state_hash=state.state_hash,
                    output_record_hashes=output_record_hashes,
                    evidence_record_hashes=evidence_record_hashes,
                    prior_unresolved_unsupported_obligations=prior_unresolved,
                    unsupported_obligation_resolutions=obligation_resolutions,
                    evaluation_method=(
                        "Fixture evaluator checked the exact declared criterion "
                        "against the content-bound records."
                    ),
                    summary="The exact declared criterion is satisfied.",
                )
                for index, criterion in enumerate(
                    checkpoint.exit_criteria,
                    start=1,
                )
            )
    return LifecycleCommand.model_validate(payload)


def _resign_evaluation(
    evaluation: LifecycleCriterionEvaluation,
    **updates,
) -> LifecycleCriterionEvaluation:
    payload = evaluation.model_dump(
        mode="json",
        exclude={
            "contract_id",
            "contract_version",
            "criterion_hash",
            "signature",
            "evaluation_hash",
        },
    )
    payload.update(updates)
    payload["stage"] = LifecycleStage(payload["stage"])
    return LifecycleCriterionEvaluation.signed(
        trust_key=TRUSTED_EVALUATOR_KEY,
        **payload,
    )


def _with_signed_prerelease_checkpoints(
    state: UniversalProjectState,
    *,
    sequences: set[int] | None = None,
) -> UniversalProjectState:
    program = state.engineering_program
    assert program is not None
    engine = _engine()
    records = engine._record_payloads(state)
    selected_sequences = sequences or set(range(1, 13))
    checkpoints = []
    for checkpoint in program.lifecycle_checkpoints:
        if checkpoint.sequence not in selected_sequences:
            checkpoints.append(checkpoint)
            continue
        allowed_outputs = engine.allowed_output_record_ids(
            state,
            checkpoint.stage,
        )
        preferred_output = {
            LifecycleStage.ANALYSIS_AND_SIMULATION: (
                "evidence-release-readiness"
            ),
            LifecycleStage.VERIFICATION: (
                "evidence-binding-release-readiness"
            ),
        }.get(checkpoint.stage)
        output_record_id = (
            preferred_output
            if preferred_output in allowed_outputs
            else allowed_outputs[0]
            if allowed_outputs
            else program.need.id
        )
        output_record_hashes = {
            output_record_id: _canonical_hash(records[output_record_id])
        }
        output_record_semantic_hashes = engine._semantic_record_hashes(
            state,
            (output_record_id,),
        )
        evaluations = tuple(
            LifecycleCriterionEvaluation.signed(
                trust_key=TRUSTED_EVALUATOR_KEY,
                evaluation_id=(
                    f"evaluation-release-chain-{checkpoint.sequence}-{index}"
                ),
                checkpoint_id=checkpoint.id,
                stage=checkpoint.stage,
                criterion=criterion,
                trust_root_id=TRUST_ROOT_ID,
                issuer_id=TRUSTED_ISSUER_ID,
                evaluator_id=TRUSTED_ISSUER_ID,
                evaluator_version="1.0.0",
                status="satisfied",
                parent_revision_id=state.spec.revision_id,
                parent_state_hash=state.state_hash,
                output_record_hashes=output_record_hashes,
                evaluation_method=(
                    "Fixture authority evaluated the exact checkpoint criterion."
                ),
                summary="The signed fixture checkpoint criterion is satisfied.",
            )
            for index, criterion in enumerate(
                checkpoint.exit_criteria,
                start=1,
            )
        )
        results = engine._evaluate_exit_criteria(
            checkpoint,
            state=state,
            output_record_hashes=output_record_hashes,
            evidence_record_hashes={},
            evaluations=evaluations,
            prior_unresolved_unsupported_obligations=(),
            unsupported_obligation_resolutions={},
        )
        completed = checkpoint.model_copy(
            update={
                "status": "completed",
                "output_record_ids": (output_record_id,),
                "output_record_hashes": output_record_hashes,
                "output_record_semantic_hashes": (
                    output_record_semantic_hashes
                ),
                "evidence_record_hashes": {},
                "evidence_record_semantic_hashes": {},
                "exit_criteria_satisfied": checkpoint.exit_criteria,
                "exit_criterion_results": results,
                "evaluated_parent_revision_id": state.spec.revision_id,
                "evaluated_parent_state_hash": state.state_hash,
                "prior_unresolved_unsupported_obligations": (),
                "evaluated_unsupported_obligation_resolutions": {},
                "unresolved_unsupported_obligations": (),
                "resolved_unsupported_obligations": {},
                "unsupported_obligation_record_hash_history": {
                    output_record_id: (
                        output_record_hashes[output_record_id],
                    )
                },
            }
        )
        checkpoints.append(
            completed.model_copy(
                update={
                    "completion_authentication_tags": (
                        engine._sign_checkpoint_completion(
                            completed,
                            results,
                        )
                    )
                }
            )
        )
    signed_program = program.model_copy(
        update={"lifecycle_checkpoints": tuple(checkpoints)}
    )
    return UniversalProjectState.seal(
        id=state.id,
        spec=state.spec,
        graph=state.graph,
        engineering_program=signed_program,
        revision_history=state.revision_history,
    )


def _advance_authenticated_checkpoints(
    state: UniversalProjectState,
    *,
    through_sequence: int,
) -> UniversalProjectState:
    """Exercise the real immutable transition path through one sequence."""

    engine = _engine()
    current = state
    for sequence in range(1, through_sequence + 1):
        assert current.engineering_program is not None
        checkpoint = current.engineering_program.lifecycle_checkpoints[
            sequence - 1
        ]
        current, receipt = engine.transition(
            current,
            _command(
                current,
                command_id=f"command-release-chain-{sequence:02d}",
                stage=checkpoint.stage,
            ),
            new_revision_id=f"revision-release-chain-{sequence:02d}",
            created_at=f"2026-07-26T12:{sequence:02d}:30Z",
        )
        assert receipt.checkpoint_status == "completed"
    return current


def _release_candidate_state(
    *,
    signed_checkpoints: bool = True,
) -> UniversalProjectState:
    state = _state()
    program = state.engineering_program
    assert program is not None
    requirement = state.spec.requirements[0]
    decision = ProgramDecision(
        id="decision-release-readiness",
        question="Which release concept is selected?",
        outcome="Use the deterministic fixture concept.",
        rationale="The fixture concept satisfies the bounded test mission.",
        owner="test-design-authority",
        status="approved",
    )
    artifact = ArtifactRecord(
        id="artifact-release-readiness",
        artifact_type="fixture_design",
        graph_node_ids=[state.graph.nodes[0].id],
        revision_id=state.spec.revision_id,
        path_or_identity="fixture://release-design",
        media_type="application/vnd.lattice.fixture",
        content_hash="7" * 64,
        provenance=Provenance(
            classification=FactClassification.VERIFIED_RESULT,
            actor="test-design-authority",
            created_at=CREATED,
        ),
    )
    prototype_artifact = ArtifactRecord(
        id="artifact-prototype-release-readiness",
        artifact_type="fixture_prototype",
        graph_node_ids=[state.graph.nodes[0].id],
        revision_id=state.spec.revision_id,
        path_or_identity="fixture://release-prototype",
        media_type="application/vnd.lattice.fixture",
        content_hash="8" * 64,
        provenance=Provenance(
            classification=FactClassification.VERIFIED_RESULT,
            actor="test-prototype-authority",
            created_at=CREATED,
        ),
    )
    evidence = UniversalEvidenceRecord(
        id="evidence-release-readiness",
        evidence_type="deterministic_requirement_check",
        producer="release-readiness-fixture",
        tool_id="test.requirement-check",
        tool_version="1.0.0",
        input_hashes=["1" * 64],
        output_hashes=["2" * 64],
        method="independent deterministic fixture check",
        created_at=CREATED,
        requirement_ids=[requirement.id],
        configuration_ids=[program.configurations[0].id],
        dependency_fingerprint="d" * 64,
        configuration_fingerprint="e" * 64,
        applicability_fingerprint="f" * 64,
        revision_id=state.spec.revision_id,
        result=VerificationResult.PASS,
        provenance=Provenance(
            classification=FactClassification.VERIFIED_RESULT,
            actor="test-verifier",
            created_at=CREATED,
            input_hashes=["1" * 64],
        ),
    )
    binding = EvidenceBinding(
        id="evidence-binding-release-readiness",
        evidence_id=evidence.id,
        claim_id="claim-release-readiness",
        evidence_class="deterministic",
        revision_id=program.revision_id,
        dependency_fingerprint="3" * 64,
        configuration_fingerprint=program.configurations[0].fingerprint,
        applicability_fingerprint="4" * 64,
        validity="current",
    )
    claim = EngineeringClaim(
        id="claim-release-readiness",
        statement="The mandatory fixture requirement passes.",
        status="passed",
        truth_state=EngineeringTruthState.DETERMINISTIC,
        requirement_ids=(requirement.id,),
        evidence_binding_ids=(binding.id,),
        mandatory=True,
    )
    claim_graph = program.claim_evidence_graph.model_copy(
        update={"claims": (claim,), "evidence_bindings": (binding,)}
    )
    release_boundaries = tuple(
        boundary.model_copy(
            update={
                "status": "release_ready",
                "claim_ids": (claim.id,),
            }
        )
        for boundary in program.release_boundaries
    )
    release_program = program.model_copy(
        update={
            "claim_evidence_graph": claim_graph,
            "release_boundaries": release_boundaries,
            "decisions": (decision,),
        }
    )
    criterion = state.spec.verification_criteria[0]
    verification_task_id = criterion.verification_task_id
    release_spec = state.spec.model_copy(
        update={
            "evidence": [evidence],
            "artifacts": [artifact, prototype_artifact],
            "requirements": [
                requirement.model_copy(update={"evidence_ids": [evidence.id]}),
                *state.spec.requirements[1:],
            ],
            "verification_criteria": [
                item.model_copy(
                    update={
                        "evidence_ids": [evidence.id],
                        "result": VerificationResult.PASS,
                    }
                )
                if item.id == criterion.id
                else item
                for item in state.spec.verification_criteria
            ],
            "tasks": [
                task.model_copy(
                    update={
                        "status": WorkState.COMPLETED,
                        "result": VerificationResult.PASS,
                        "evidence_ids": [evidence.id],
                    }
                )
                if task.id == verification_task_id
                else task
                for task in state.spec.tasks
            ],
        }
    )
    candidate = UniversalProjectState.seal(
        id=state.id,
        spec=release_spec,
        graph=state.graph,
        engineering_program=release_program,
        revision_history=state.revision_history,
    )
    if signed_checkpoints:
        return _advance_authenticated_checkpoints(
            candidate,
            through_sequence=12,
        )
    assert candidate.engineering_program is not None
    status_only = candidate.engineering_program.model_copy(
        update={
            "lifecycle_checkpoints": tuple(
                checkpoint.model_copy(update={"status": "completed"})
                if checkpoint.sequence < 13
                else checkpoint
                for checkpoint in candidate.engineering_program.lifecycle_checkpoints
            )
        }
    )
    return UniversalProjectState.seal(
        id=candidate.id,
        spec=candidate.spec,
        graph=candidate.graph,
        engineering_program=status_only,
        revision_history=candidate.revision_history,
    )

def test_lifecycle_commits_immutable_revision_and_rejects_stale_parent() -> None:
    initial = _state()
    program = initial.engineering_program
    assert program is not None
    engine = _engine()

    advanced, receipt = engine.transition(
        initial,
        _command(initial, command_id="command-need-complete"),
        new_revision_id="revision-lifecycle-need",
        created_at="2026-07-26T12:01:00Z",
    )

    assert receipt.disposition is LifecycleDisposition.COMPLETED
    assert receipt.prior_state_hash == initial.state_hash
    assert receipt.new_state_hash == advanced.state_hash
    assert receipt.next_stage is LifecycleStage.STAKEHOLDER_REQUIREMENTS
    assert len(advanced.revision_history) == len(initial.revision_history) + 1
    assert initial.spec.revision_id != advanced.spec.revision_id
    assert initial.engineering_program == program
    assert advanced.engineering_program is not None
    assert advanced.engineering_program.lifecycle_checkpoints[0].status == "completed"
    assert advanced.engineering_program.lifecycle_checkpoints[0].model_extra[
        "evaluated_parent_state_hash"
    ] == initial.state_hash
    assert receipt.output_record_hashes
    assert receipt.exit_criteria_satisfied
    assert receipt.criterion_results[0].trust_root_id == TRUST_ROOT_ID
    assert receipt.criterion_results[0].issuer_id == TRUSTED_ISSUER_ID
    assert receipt.criterion_results[0].source_evaluation_id
    assert receipt.criterion_results[0].source_evaluation_signature
    assert advanced.engineering_program.notebook.entries[-1].command_hash == (
        receipt.command_hash
    )

    with pytest.raises(ValueError, match="parent revision or state hash is stale"):
        engine.transition(
            advanced,
            _command(initial, command_id="command-stale"),
            new_revision_id="revision-lifecycle-stale",
            created_at="2026-07-26T12:02:00Z",
        )


def test_missing_capability_blocks_then_resumes_same_checkpoint() -> None:
    initial = _state()
    engine = _engine()
    blocked, gap_receipt = engine.transition(
        initial,
        _command(
            initial,
            command_id="command-gap",
            output_record_ids=(),
            missing_capability_ids=("analysis.rotordynamics",),
        ),
        new_revision_id="revision-capability-gap",
        created_at="2026-07-26T12:03:00Z",
    )
    assert gap_receipt.disposition is LifecycleDisposition.ACQUIRE_CAPABILITY
    assert gap_receipt.checkpoint_status == "blocked"
    assert gap_receipt.next_stage is LifecycleStage.NEED

    resumed, resumed_receipt = engine.transition(
        blocked,
        _command(
            blocked,
            command_id="command-gap-resumed",
            output_record_ids=(blocked.engineering_program.need.id,),
        ),
        new_revision_id="revision-capability-resumed",
        created_at="2026-07-26T12:04:00Z",
    )
    assert resumed_receipt.disposition is LifecycleDisposition.COMPLETED
    assert resumed_receipt.next_stage is LifecycleStage.STAKEHOLDER_REQUIREMENTS
    assert resumed.spec.parent_revision_id == blocked.spec.revision_id


def test_clarification_partial_and_refusal_are_distinct_truthful_outcomes() -> None:
    engine = _engine()
    initial = _state()
    clarified, clarification = engine.transition(
        initial,
        _command(
            initial,
            command_id="command-question",
            output_record_ids=(),
            blocking_questions=(
                "What authenticated maximum load and duty cycle govern sizing?",
            ),
        ),
        new_revision_id="revision-clarification",
        created_at="2026-07-26T12:05:00Z",
    )
    assert clarification.disposition is LifecycleDisposition.CLARIFICATION_REQUIRED
    assert clarified.engineering_program.lifecycle_checkpoints[0].status == "blocked"

    obligation = (
        "wind-tunnel correlation requires an accredited physical facility"
    )
    partial_source = _state_with_resolution_evidence()
    partial, partial_receipt = engine.transition(
        partial_source,
        _command(
            partial_source,
            command_id="command-partial",
            unsupported_obligations=(obligation,),
        ),
        new_revision_id="revision-partial",
        created_at="2026-07-26T12:06:00Z",
    )
    assert partial_receipt.disposition is LifecycleDisposition.PARTIAL
    assert partial.engineering_program.lifecycle_checkpoints[0].status == (
        "completed_partial"
    )
    assert partial_receipt.next_stage is LifecycleStage.NEED
    assert engine.readiness(partial).active_stage is LifecycleStage.NEED
    partial_checkpoint = partial.engineering_program.lifecycle_checkpoints[0]
    assert partial_checkpoint.model_extra[
        "unresolved_unsupported_obligations"
    ] == (obligation,)

    still_partial, omitted_receipt = engine.transition(
        partial,
        _command(
            partial,
            command_id="command-partial-obligation-omitted",
            output_record_ids=(partial.engineering_program.need.id,),
        ),
        new_revision_id="revision-partial-obligation-omitted",
        created_at="2026-07-26T12:06:30Z",
    )
    assert omitted_receipt.disposition is LifecycleDisposition.PARTIAL
    assert omitted_receipt.unsupported_obligations == (obligation,)
    assert omitted_receipt.next_stage is LifecycleStage.NEED
    assert still_partial.engineering_program.lifecycle_checkpoints[0].model_extra[
        "unresolved_unsupported_obligations"
    ] == (obligation,)
    resolution_evidence_id = "evidence-unsupported-obligation-resolution"
    source_evidence = next(
        evidence
        for evidence in partial_source.spec.evidence
        if evidence.id == resolution_evidence_id
    )
    carried_twice = next(
        evidence
        for evidence in still_partial.spec.evidence
        if evidence.id == resolution_evidence_id
    )
    assert carried_twice.carried_forward_from_revision_id == (
        source_evidence.revision_id
    )
    assert still_partial.evidence_is_current(carried_twice)
    assert engine._semantic_record_hashes(
        still_partial,
        (resolution_evidence_id,),
    ) == engine._semantic_record_hashes(
        partial_source,
        (resolution_evidence_id,),
    )

    with pytest.raises(ValueError, match="never-before-bound record ID"):
        engine.transition(
            still_partial,
            _command(
                still_partial,
                command_id="command-partial-identical-output",
                output_record_ids=(still_partial.engineering_program.need.id,),
                unsupported_obligation_resolutions={
                    obligation: (still_partial.engineering_program.need.id,),
                },
            ),
            new_revision_id="revision-partial-identical-output",
            created_at="2026-07-26T12:06:40Z",
        )

    remediated, remediation_receipt = engine.transition(
        still_partial,
        _command(
            still_partial,
            command_id="command-partial-remediated",
            output_record_ids=(still_partial.engineering_program.need.id,),
            evidence_ids=(resolution_evidence_id,),
            unsupported_obligation_resolutions={
                obligation: (resolution_evidence_id,),
            },
        ),
        new_revision_id="revision-partial-remediated",
        created_at="2026-07-26T12:06:50Z",
    )
    assert remediation_receipt.disposition is LifecycleDisposition.COMPLETED
    assert remediation_receipt.checkpoint_status == "completed"
    assert remediation_receipt.next_stage is LifecycleStage.STAKEHOLDER_REQUIREMENTS
    assert remediated.engineering_program.lifecycle_checkpoints[0].status == "completed"
    remediated_checkpoint = remediated.engineering_program.lifecycle_checkpoints[0]
    assert remediated_checkpoint.model_extra[
        "unresolved_unsupported_obligations"
    ] == ()
    assert remediated_checkpoint.model_extra["resolved_unsupported_obligations"][
        obligation
    ] == {
        resolution_evidence_id: remediation_receipt.criterion_results[
            0
        ].evidence_record_hashes[resolution_evidence_id]
    }
    remediation_result = remediation_receipt.criterion_results[0]
    assert remediation_result.prior_unresolved_unsupported_obligations == (
        obligation,
    )
    assert remediation_result.unsupported_obligation_resolutions == {
        obligation: (resolution_evidence_id,),
    }

    refused_source = _state()
    refused, refusal = engine.transition(
        refused_source,
        _command(
            refused_source,
            command_id="command-refused",
            output_record_ids=(),
            refusal_reason="Requested operation exceeds the authenticated authority boundary.",
        ),
        new_revision_id="revision-refused",
        created_at="2026-07-26T12:07:00Z",
    )
    assert refusal.disposition is LifecycleDisposition.REFUSED
    assert refused.engineering_program.lifecycle_checkpoints[0].status == "refused"


def test_resolution_rejects_caller_added_mapping_and_carried_evidence_id() -> None:
    engine = _engine()
    obligation = "specialist correlation remains unsupported"
    evidence_id = "evidence-unsupported-obligation-resolution"

    source = _state_with_resolution_evidence()
    partial, _receipt = engine.transition(
        source,
        _command(
            source,
            command_id="command-resolution-signature-source",
            unsupported_obligations=(obligation,),
        ),
        new_revision_id="revision-resolution-signature-source",
        created_at="2026-07-26T12:07:10Z",
    )
    signed_without_mapping = _command(
        partial,
        command_id="command-resolution-signature-reuse",
        output_record_ids=(partial.engineering_program.need.id,),
        evidence_ids=(evidence_id,),
    )
    caller_added_mapping = signed_without_mapping.model_copy(
        update={
            "unsupported_obligation_resolutions": {
                obligation: (evidence_id,),
            }
        }
    )
    with pytest.raises(ValueError, match="resolutions do not match the command"):
        engine.transition(
            partial,
            caller_added_mapping,
            new_revision_id="revision-resolution-signature-reuse",
            created_at="2026-07-26T12:07:20Z",
        )
    with pytest.raises(
        ValueError,
        match="requires qualified satisfied criterion evaluations",
    ):
        engine.transition(
            partial,
            _command(
                partial,
                command_id="command-unsigned-obligation-resolution",
                qualify_criteria=False,
                output_record_ids=(partial.engineering_program.need.id,),
                evidence_ids=(evidence_id,),
                unsupported_obligation_resolutions={
                    obligation: (evidence_id,),
                },
            ),
            new_revision_id="revision-unsigned-obligation-resolution",
            created_at="2026-07-26T12:07:25Z",
        )

    bound_source = _state_with_resolution_evidence()
    bound_partial, _receipt = engine.transition(
        bound_source,
        _command(
            bound_source,
            command_id="command-carried-evidence-source",
            evidence_ids=(evidence_id,),
            unsupported_obligations=(obligation,),
        ),
        new_revision_id="revision-carried-evidence-source",
        created_at="2026-07-26T12:07:30Z",
    )
    with pytest.raises(ValueError, match="never-before-bound record ID"):
        engine.transition(
            bound_partial,
            _command(
                bound_partial,
                command_id="command-carried-evidence-resolution",
                output_record_ids=(bound_partial.engineering_program.need.id,),
                evidence_ids=(evidence_id,),
                unsupported_obligation_resolutions={
                    obligation: (evidence_id,),
                },
            ),
            new_revision_id="revision-carried-evidence-resolution",
            created_at="2026-07-26T12:07:40Z",
        )


def test_production_release_requires_release_ready_technical_boundary() -> None:
    engine = _engine()
    prepared = _release_candidate_state()
    assert prepared.engineering_program is not None
    blocked_program = prepared.engineering_program.model_copy(
        update={
            "release_boundaries": tuple(
                boundary.model_copy(update={"status": "draft"})
                for boundary in prepared.engineering_program.release_boundaries
            )
        }
    )
    prepared = UniversalProjectState.seal(
        id=prepared.id,
        spec=prepared.spec,
        graph=prepared.graph,
        engineering_program=blocked_program,
        revision_history=prepared.revision_history,
    )
    boundary_id = prepared.engineering_program.release_boundaries[0].id
    blocked, receipt = engine.transition(
        prepared,
        _command(
            prepared,
            command_id="command-release",
            stage=LifecycleStage.PRODUCTION_RELEASE,
            output_record_ids=(boundary_id,),
        ),
        new_revision_id="revision-release-blocked",
        created_at="2026-07-26T12:13:00Z",
    )

    assert receipt.disposition is LifecycleDisposition.PARTIAL
    assert receipt.checkpoint_status == "blocked"
    assert "technical release boundary is not release-ready" in receipt.blockers
    assert not any("ApprovalGateService" in blocker for blocker in receipt.blockers)
    readiness = engine.readiness(blocked)
    assert not readiness.can_release
    assert readiness.active_stage is LifecycleStage.PRODUCTION_RELEASE


def test_stage_completion_rejects_unrelated_and_reused_static_records() -> None:
    engine = _engine()
    initial = _state()
    stakeholder, _receipt = engine.transition(
        initial,
        _command(initial, command_id="command-stage-specific-need"),
        new_revision_id="revision-stage-specific-need",
        created_at="2026-07-26T12:14:00Z",
    )
    assert stakeholder.engineering_program is not None
    with pytest.raises(ValueError, match="unrelated to the stage"):
        engine.transition(
            stakeholder,
            _command(
                stakeholder,
                command_id="command-reuse-need",
                stage=LifecycleStage.STAKEHOLDER_REQUIREMENTS,
                output_record_ids=(stakeholder.engineering_program.need.id,),
            ),
            new_revision_id="revision-stage-specific-invalid",
            created_at="2026-07-26T12:15:00Z",
        )

    # The deterministic seed has no trade study or decision. It therefore
    # cannot fake concept design by recycling the pre-existing product graph.
    state = stakeholder
    for sequence, stage in enumerate(
        (
            LifecycleStage.STAKEHOLDER_REQUIREMENTS,
            LifecycleStage.CONCEPT_OF_OPERATIONS,
            LifecycleStage.SYSTEM_REQUIREMENTS,
            LifecycleStage.ARCHITECTURE_DEFINITION,
        ),
        start=16,
    ):
        state, receipt = engine.transition(
            state,
            _command(
                state,
                command_id=f"command-stage-specific-{stage.value}",
                stage=stage,
            ),
            new_revision_id=f"revision-stage-specific-{sequence}",
            created_at=f"2026-07-26T12:{sequence}:00Z",
        )
        assert receipt.disposition is LifecycleDisposition.COMPLETED
    assert engine.allowed_output_record_ids(
        state,
        LifecycleStage.CONCEPT_DESIGN,
    ) == ()
    with pytest.raises(ValueError, match="stage-specific output"):
        engine.transition(
            state,
            _command(
                state,
                command_id="command-fake-concept",
                stage=LifecycleStage.CONCEPT_DESIGN,
                output_record_ids=(),
            ),
            new_revision_id="revision-stage-specific-concept",
            created_at="2026-07-26T12:20:00Z",
        )


def test_release_readiness_fails_closed_at_need_and_rejects_caller_booleans() -> None:
    engine = _engine()
    initial = _state()
    assert initial.engineering_program is not None
    release_ready_program = initial.engineering_program.model_copy(
        update={
            "release_boundaries": tuple(
                boundary.model_copy(update={"status": "release_ready"})
                for boundary in initial.engineering_program.release_boundaries
            )
        }
    )
    release_ready_at_need = UniversalProjectState.seal(
        id=initial.id,
        spec=initial.spec,
        graph=initial.graph,
        engineering_program=release_ready_program,
        revision_history=initial.revision_history,
    )
    readiness = engine.readiness(release_ready_at_need)
    assert not readiness.can_release
    assert "lifecycle checkpoints through validation are incomplete" in (
        readiness.blockers
    )
    assert "no mandatory engineering claims are defined" in readiness.blockers
    with pytest.raises(TypeError, match="external_release_authorized"):
        engine.readiness(  # type: ignore[call-arg]
            release_ready_at_need,
            external_release_authorized=True,
        )
    with pytest.raises(TypeError, match="authenticated_physical_evidence_ids"):
        engine.transition(  # type: ignore[call-arg]
            initial,
            _command(initial, command_id="command-no-raw-physical-auth"),
            new_revision_id="revision-no-raw-physical-auth",
            created_at="2026-07-26T12:21:00Z",
            authenticated_physical_evidence_ids=(),
        )


def test_release_readiness_separates_technical_verification_from_authority() -> None:
    engine = _engine()
    candidate = _release_candidate_state()
    readiness = engine.readiness(candidate)
    assert not readiness.external_release_authorized
    assert not readiness.can_release
    assert readiness.completed_stage_count == 12
    assert readiness.active_stage is LifecycleStage.PRODUCTION_RELEASE
    assert "immutable configuration-bound human ReleaseAuthorization is absent" in (
        readiness.blockers
    )

    boundary_id = candidate.engineering_program.release_boundaries[0].id
    verified, receipt = engine.transition(
        candidate,
        _command(
            candidate,
            command_id="command-complete-technical-release",
            stage=LifecycleStage.PRODUCTION_RELEASE,
            output_record_ids=(boundary_id,),
        ),
        new_revision_id="revision-technical-release-verified",
        created_at="2026-07-26T13:10:00Z",
    )
    assert receipt.disposition is LifecycleDisposition.COMPLETED
    assert verified.spec.release_state.value == "verified"
    assert (
        engine.authenticated_production_release_checkpoint(verified).stage
        is LifecycleStage.PRODUCTION_RELEASE
    )
    verified_readiness = engine.readiness(verified)
    assert not verified_readiness.external_release_authorized
    assert not verified_readiness.can_release
    assert verified_readiness.completed_stage_count == 13
    assert verified_readiness.active_stage is LifecycleStage.OPERATION_AND_SUSTAINMENT
    with pytest.raises(ValueError, match="append-only operational records"):
        engine.transition(
            verified,
            _command(
                verified,
                command_id="command-no-baseline-operation-mutation",
                stage=LifecycleStage.OPERATION_AND_SUSTAINMENT,
            ),
            new_revision_id="revision-invalid-post-release-mutation",
            created_at="2026-07-26T13:11:00Z",
        )


def test_valid_signed_prerelease_chain_is_stage_bound_and_monotonic() -> None:
    engine = _engine()
    state = _release_candidate_state(signed_checkpoints=False)

    for sequence in range(1, 13):
        assert state.engineering_program is not None
        checkpoint = state.engineering_program.lifecycle_checkpoints[sequence - 1]
        allowed_outputs = set(
            engine.allowed_output_record_ids(state, checkpoint.stage)
        )
        assert allowed_outputs

        state, receipt = engine.transition(
            state,
            _command(
                state,
                command_id=f"command-monotonic-chain-{sequence:02d}",
                stage=checkpoint.stage,
            ),
            new_revision_id=f"revision-monotonic-chain-{sequence:02d}",
            created_at=f"2026-07-26T13:{sequence:02d}:00Z",
        )

        assert state.engineering_program is not None
        completed = state.engineering_program.lifecycle_checkpoints[sequence - 1]
        assert receipt.checkpoint_status == "completed"
        assert completed.model_extra["committed_revision_id"] == (
            state.spec.revision_id
        )
        assert set(completed.model_extra["output_record_ids"]).issubset(
            allowed_outputs
        )
        readiness = engine.readiness(state)
        assert readiness.completed_stage_count == sequence
        assert readiness.active_stage is (
            LifecycleStage.PRODUCTION_RELEASE
            if sequence == 12
            else state.engineering_program.lifecycle_checkpoints[sequence].stage
        )

    evidence_id = "evidence-release-readiness"
    source_evidence = next(
        record for record in state.spec.evidence if record.id == evidence_id
    )
    source_semantic_hashes = engine._semantic_record_hashes(
        state,
        (evidence_id,),
    )
    boundary_id = state.engineering_program.release_boundaries[0].id
    revised, _receipt = engine.transition(
        state,
        _command(
            state,
            command_id="command-semantic-carry-forward",
            stage=LifecycleStage.PRODUCTION_RELEASE,
            output_record_ids=(boundary_id,),
        ),
        new_revision_id="revision-semantic-carry-forward",
        created_at="2026-07-26T13:20:00Z",
    )
    carried = next(
        record for record in revised.spec.evidence if record.id == evidence_id
    )
    target = carried.applicability_target

    assert target is not None
    assert target.target_revision_id == revised.spec.revision_id
    assert carried.dependency_fingerprint == target.dependency_fingerprint
    assert carried.configuration_fingerprint == target.configuration_fingerprint
    assert carried.applicability_fingerprint == target.applicability_fingerprint
    assert carried.carried_forward_from_revision_id == source_evidence.revision_id
    assert revised.evidence_is_current(carried)
    assert engine._semantic_record_hashes(revised, (evidence_id,)) == (
        source_semantic_hashes
    )
    revised_readiness = engine.readiness(revised)
    assert revised.spec.release_state.value == "verified"
    assert revised_readiness.completed_stage_count == 13
    assert revised_readiness.active_stage is LifecycleStage.OPERATION_AND_SUSTAINMENT
    assert (
        engine.authenticated_production_release_checkpoint(revised).stage
        is LifecycleStage.PRODUCTION_RELEASE
    )

    with pytest.raises(ValueError, match="append-only operational records"):
        engine.transition(
            revised,
            _command(
                revised,
                command_id="command-no-second-baseline-carry",
                stage=LifecycleStage.OPERATION_AND_SUSTAINMENT,
            ),
            new_revision_id="revision-no-second-baseline-carry",
            created_at="2026-07-26T13:21:00Z",
        )


def test_release_rejects_batch_signed_single_revision_checkpoint_set() -> None:
    engine = _engine()
    candidate = _release_candidate_state(signed_checkpoints=False)
    batch_signed = _with_signed_prerelease_checkpoints(
        candidate,
        sequences=set(range(1, 14)),
    )
    forged_verified = UniversalProjectState.seal(
        id=batch_signed.id,
        spec=batch_signed.spec.model_copy(
            update={"release_state": ReleaseState.VERIFIED}
        ),
        graph=batch_signed.graph,
        engineering_program=batch_signed.engineering_program,
        revision_history=batch_signed.revision_history,
    )

    with pytest.raises(ValueError, match="monotonic authenticated revision"):
        engine.authenticated_production_release_checkpoint(forged_verified)


def test_release_requires_pristine_postrelease_checkpoints() -> None:
    engine = _engine()
    prerelease = _release_candidate_state()
    assert prerelease.engineering_program is not None
    boundary_id = prerelease.engineering_program.release_boundaries[0].id
    verified, _receipt = engine.transition(
        prerelease,
        _command(
            prerelease,
            command_id="command-postrelease-baseline",
            stage=LifecycleStage.PRODUCTION_RELEASE,
            output_record_ids=(boundary_id,),
        ),
        new_revision_id="revision-postrelease-baseline",
        created_at="2026-07-26T13:30:00Z",
    )
    assert verified.engineering_program is not None
    checkpoints = verified.engineering_program.lifecycle_checkpoints
    mutated_operation = checkpoints[13].model_copy(
        update={"status": "completed"}
    )
    forged_program = verified.engineering_program.model_copy(
        update={
            "lifecycle_checkpoints": (
                *checkpoints[:13],
                mutated_operation,
                checkpoints[14],
            )
        }
    )
    forged = UniversalProjectState.seal(
        id=verified.id,
        spec=verified.spec,
        graph=verified.graph,
        engineering_program=forged_program,
        revision_history=verified.revision_history,
    )

    with pytest.raises(ValueError, match="pristine pending post-release"):
        engine.authenticated_production_release_checkpoint(forged)

    extended_operation = checkpoints[13].model_copy(
        update={"future_extension_note": "minor-compatible metadata"}
    )
    extended_program = verified.engineering_program.model_copy(
        update={
            "lifecycle_checkpoints": (
                *checkpoints[:13],
                extended_operation,
                checkpoints[14],
            )
        }
    )
    extended = UniversalProjectState.seal(
        id=verified.id,
        spec=verified.spec,
        graph=verified.graph,
        engineering_program=extended_program,
        revision_history=verified.revision_history,
    )
    assert (
        engine.authenticated_production_release_checkpoint(extended).sequence
        == 13
    )


@pytest.mark.parametrize(
    "changed_context",
    ("branch", "dependency", "configuration", "method"),
)
def test_carried_evidence_fails_closed_when_host_context_changes(
    changed_context: str,
) -> None:
    engine = _engine()
    source = _release_candidate_state()
    assert source.engineering_program is not None
    boundary_id = source.engineering_program.release_boundaries[0].id
    carried_state, _receipt = engine.transition(
        source,
        _command(
            source,
            command_id=f"command-context-source-{changed_context}",
            stage=LifecycleStage.PRODUCTION_RELEASE,
            output_record_ids=(boundary_id,),
        ),
        new_revision_id=f"revision-context-source-{changed_context}",
        created_at="2026-07-26T13:22:00Z",
    )
    evidence_id = "evidence-release-readiness"
    carried = next(
        record
        for record in carried_state.spec.evidence
        if record.id == evidence_id
    )
    assert carried_state.evidence_is_current(carried)

    if changed_context == "branch":
        changed_branch = "branch-adversarial-replay"
        tampered = carried_state.model_copy(
            update={
                "spec": carried_state.spec.model_copy(
                    update={"branch_id": changed_branch}
                ),
                "graph": carried_state.graph.model_copy(
                    update={"branch_id": changed_branch}
                ),
            }
        )
    elif changed_context == "dependency":
        requirement_id = carried.requirement_ids[0]
        tampered = carried_state.model_copy(
            update={
                "spec": carried_state.spec.model_copy(
                    update={
                        "requirements": [
                            requirement.model_copy(
                                update={
                                    "normalized_wording": (
                                        f"{requirement.normalized_wording} "
                                        "with an unreviewed dependency change"
                                    )
                                }
                            )
                            if requirement.id == requirement_id
                            else requirement
                            for requirement in carried_state.spec.requirements
                        ]
                    }
                )
            }
        )
    elif changed_context == "configuration":
        assert carried_state.engineering_program is not None
        configuration_id = carried.configuration_ids[0]
        tampered = carried_state.model_copy(
            update={
                "engineering_program": (
                    carried_state.engineering_program.model_copy(
                        update={
                            "configurations": tuple(
                                configuration.model_copy(
                                    update={
                                        "name": (
                                            f"{configuration.name} "
                                            "with an unreviewed change"
                                        )
                                    }
                                )
                                if configuration.id == configuration_id
                                else configuration
                                for configuration in (
                                    carried_state.engineering_program.configurations
                                )
                            )
                        }
                    )
                )
            }
        )
    else:
        tampered_evidence = carried.model_copy(
            update={"method": "unreviewed replacement verification method"}
        )
        tampered = carried_state.model_copy(
            update={
                "spec": carried_state.spec.model_copy(
                    update={
                        "evidence": [
                            tampered_evidence
                            if record.id == evidence_id
                            else record
                            for record in carried_state.spec.evidence
                        ]
                    }
                )
            }
        )

    tampered_evidence = next(
        record for record in tampered.spec.evidence if record.id == evidence_id
    )
    assert not tampered.evidence_is_current(tampered_evidence)
    assert evidence_id not in engine.allowed_output_record_ids(
        tampered,
        LifecycleStage.ANALYSIS_AND_SIMULATION,
    )
    with pytest.raises(ValueError, match="is not current"):
        engine._semantic_record_hashes(
            tampered,
            (evidence_id,),
            require_current=True,
        )
    readiness = engine.readiness(tampered)
    assert readiness.passing_mandatory_claim_count == 0
    assert not readiness.can_release


def test_authenticated_release_chain_rejects_mutated_signed_need() -> None:
    engine = _engine()
    signed = _release_candidate_state()
    assert signed.engineering_program is not None
    mutated_program = signed.engineering_program.model_copy(
        update={
            "need": signed.engineering_program.need.model_copy(
                update={
                    "problem_or_opportunity": (
                        "A different, unreviewed problem replaced the signed need."
                    )
                }
            )
        }
    )
    mutated = UniversalProjectState.seal(
        id=signed.id,
        spec=signed.spec,
        graph=signed.graph,
        engineering_program=mutated_program,
        revision_history=signed.revision_history,
    )
    readiness = engine.readiness(mutated)

    assert not readiness.external_release_authorized
    assert not readiness.can_release
    assert readiness.completed_stage_count == 11
    assert readiness.active_stage is LifecycleStage.NEED
    assert "lifecycle checkpoints through validation are incomplete" in (
        readiness.blockers
    )


@pytest.mark.parametrize(
    "mutation",
    ("blank_result_hashes", "missing_evaluated_parent"),
)
def test_authenticated_release_chain_rejects_incomplete_persisted_receipts(
    mutation: str,
) -> None:
    engine = _engine()
    signed = _release_candidate_state()
    assert signed.engineering_program is not None
    checkpoints = []
    for checkpoint in signed.engineering_program.lifecycle_checkpoints:
        if checkpoint.sequence >= 13:
            checkpoints.append(checkpoint)
            continue
        if mutation == "blank_result_hashes":
            raw_results = []
            for result in checkpoint.model_extra["exit_criterion_results"]:
                payload = result.model_dump(mode="json", exclude_none=False)
                payload["source_evaluation_hash"] = ""
                payload["result_hash"] = ""
                raw_results.append(payload)
            checkpoints.append(
                checkpoint.model_copy(
                    update={"exit_criterion_results": tuple(raw_results)}
                )
            )
            continue
        payload = checkpoint.model_dump(mode="json", exclude_none=False)
        payload.pop("evaluated_parent_revision_id")
        payload.pop("evaluated_parent_state_hash")
        checkpoints.append(checkpoint.__class__.model_validate(payload))
    tampered_program = signed.engineering_program.model_copy(
        update={"lifecycle_checkpoints": tuple(checkpoints)}
    )
    tampered = UniversalProjectState.seal(
        id=signed.id,
        spec=signed.spec,
        graph=signed.graph,
        engineering_program=tampered_program,
        revision_history=signed.revision_history,
    )
    readiness = engine.readiness(tampered)

    assert not readiness.external_release_authorized
    assert not readiness.can_release
    assert readiness.completed_stage_count == 0
    assert readiness.active_stage is LifecycleStage.NEED


def test_authenticated_release_chain_rejects_cleared_unsupported_obligation() -> None:
    engine = _engine()
    candidate = _release_candidate_state(signed_checkpoints=False)
    obligation = "accredited fatigue testing remains unsupported"
    signed_command = _command(
        candidate,
        command_id="command-release-obligation-partial",
    )
    partial_command = signed_command.model_copy(
        update={"unsupported_obligations": (obligation,)}
    )
    partial, receipt = engine.transition(
        candidate,
        partial_command,
        new_revision_id="revision-release-obligation-partial",
        created_at="2026-07-26T14:10:00Z",
    )
    assert receipt.checkpoint_status == "completed_partial"
    assert receipt.criterion_results[0].status == "satisfied"
    assert partial.engineering_program is not None
    first = partial.engineering_program.lifecycle_checkpoints[0]
    assert first.model_extra["unresolved_unsupported_obligations"] == (
        obligation,
    )

    chained = _with_signed_prerelease_checkpoints(
        partial,
        sequences=set(range(2, 13)),
    )
    assert chained.engineering_program is not None
    forged_first = chained.engineering_program.lifecycle_checkpoints[
        0
    ].model_copy(
        update={
            "status": "completed",
            "unresolved_unsupported_obligations": (),
        }
    )
    forged_program = chained.engineering_program.model_copy(
        update={
            "lifecycle_checkpoints": (
                forged_first,
                *chained.engineering_program.lifecycle_checkpoints[1:],
            )
        }
    )
    forged = UniversalProjectState.seal(
        id=chained.id,
        spec=chained.spec,
        graph=chained.graph,
        engineering_program=forged_program,
        revision_history=chained.revision_history,
    )
    readiness = engine.readiness(forged)

    assert not readiness.external_release_authorized
    assert not readiness.can_release
    assert readiness.completed_stage_count == 11
    assert readiness.active_stage is LifecycleStage.NEED


def test_partial_prerelease_checkpoint_blocks_release() -> None:
    engine = _engine()
    candidate = _release_candidate_state()
    assert candidate.engineering_program is not None
    checkpoints = tuple(
        checkpoint.model_copy(update={"status": "completed_partial"})
        if checkpoint.stage is LifecycleStage.ANALYSIS_AND_SIMULATION
        else checkpoint
        for checkpoint in candidate.engineering_program.lifecycle_checkpoints
    )
    partial_program = candidate.engineering_program.model_copy(
        update={"lifecycle_checkpoints": checkpoints}
    )
    partial = UniversalProjectState.seal(
        id=candidate.id,
        spec=candidate.spec,
        graph=candidate.graph,
        engineering_program=partial_program,
        revision_history=candidate.revision_history,
    )
    readiness = engine.readiness(partial)
    assert not readiness.can_release
    assert "lifecycle checkpoints through validation are incomplete" in (
        readiness.blockers
    )


def test_release_rejects_status_only_or_untrusted_completed_checkpoints() -> None:
    trusted_engine = _engine()
    status_only = _release_candidate_state(signed_checkpoints=False)
    forged_readiness = trusted_engine.readiness(status_only)

    assert not forged_readiness.can_release
    assert forged_readiness.active_stage is LifecycleStage.NEED
    assert forged_readiness.completed_stage_count == 0
    assert "lifecycle checkpoints through validation are incomplete" in (
        forged_readiness.blockers
    )

    signed = _release_candidate_state()
    no_trust_readiness = UniversalLifecycleEngine().readiness(signed)
    assert not no_trust_readiness.can_release
    assert no_trust_readiness.active_stage is LifecycleStage.NEED
    assert no_trust_readiness.completed_stage_count == 0
    assert "lifecycle checkpoints through validation are incomplete" in (
        no_trust_readiness.blockers
    )

    assert signed.engineering_program is not None
    first_checkpoint = signed.engineering_program.lifecycle_checkpoints[0]
    first_result = first_checkpoint.model_extra["exit_criterion_results"][0]
    altered_result = first_result.model_copy(
        update={
            "source_evaluation_signature": "0" * 64,
            "source_evaluation_hash": "",
        }
    )
    altered_evaluation = trusted_engine._evaluation_from_result(altered_result)
    altered_result_payload = altered_result.model_dump(mode="json")
    altered_result_payload.update(
        {
            "source_evaluation_hash": altered_evaluation.evaluation_hash,
            "result_hash": "",
        }
    )
    altered_result = LifecycleCriterionResult.model_validate(
        altered_result_payload
    )
    altered_checkpoint = first_checkpoint.model_copy(
        update={"exit_criterion_results": (altered_result,)}
    )
    altered_program = signed.engineering_program.model_copy(
        update={
            "lifecycle_checkpoints": (
                altered_checkpoint,
                *signed.engineering_program.lifecycle_checkpoints[1:],
            )
        }
    )
    altered = UniversalProjectState.seal(
        id=signed.id,
        spec=signed.spec,
        graph=signed.graph,
        engineering_program=altered_program,
        revision_history=signed.revision_history,
    )
    altered_readiness = trusted_engine.readiness(altered)
    assert altered_readiness.active_stage is LifecycleStage.NEED
    assert altered_readiness.completed_stage_count == 11


def test_static_seed_criterion_fails_closed_without_qualified_evaluation() -> None:
    engine = _engine()
    initial = _state()
    blocked, receipt = engine.transition(
        initial,
        _command(
            initial,
            command_id="command-no-criterion-evaluation",
            qualify_criteria=False,
        ),
        new_revision_id="revision-no-criterion-evaluation",
        created_at="2026-07-26T13:11:00Z",
    )

    assert receipt.disposition is LifecycleDisposition.PARTIAL
    assert receipt.checkpoint_status == "blocked"
    assert receipt.exit_criteria_satisfied == ()
    assert receipt.criterion_results[0].status == "not_satisfied"
    assert receipt.criterion_results[0].source_evaluation_hash is None
    assert "lacks a qualified satisfied evaluation" in receipt.blockers[0]
    assert blocked.engineering_program.lifecycle_checkpoints[0].status == "blocked"
    assert engine.readiness(blocked).active_stage is LifecycleStage.NEED


def test_satisfied_criterion_evaluation_requires_bound_records() -> None:
    initial = _state()
    assert initial.engineering_program is not None
    checkpoint = initial.engineering_program.lifecycle_checkpoints[0]

    with pytest.raises(ValueError, match="requires bound evidence"):
        LifecycleCriterionEvaluation.signed(
            trust_key=TRUSTED_EVALUATOR_KEY,
            evaluation_id="evaluation-no-evidence",
            checkpoint_id=checkpoint.id,
            stage=checkpoint.stage,
            criterion=checkpoint.exit_criteria[0],
            trust_root_id=TRUST_ROOT_ID,
            issuer_id=TRUSTED_ISSUER_ID,
            evaluator_id=TRUSTED_ISSUER_ID,
            evaluator_version="1.0.0",
            status="satisfied",
            parent_revision_id=initial.spec.revision_id,
            parent_state_hash=initial.state_hash,
            evaluation_method="No records were actually checked.",
            summary="Unsupported satisfaction assertion.",
        )


def test_default_engine_rejects_satisfied_evaluation_without_trust_root() -> None:
    engine = UniversalLifecycleEngine()
    initial = _state()

    with pytest.raises(ValueError, match="issuer or trust root is not trusted"):
        engine.transition(
            initial,
            _command(initial, command_id="command-missing-host-trust"),
            new_revision_id="revision-missing-host-trust",
            created_at="2026-07-26T13:11:30Z",
        )


def test_engine_copies_host_trust_registry_at_construction() -> None:
    registry = {
        (TRUST_ROOT_ID, TRUSTED_ISSUER_ID): TRUSTED_EVALUATOR_KEY,
    }
    engine = UniversalLifecycleEngine(trusted_evaluator_keys=registry)
    registry[(TRUST_ROOT_ID, TRUSTED_ISSUER_ID)] = CALLER_MINTED_KEY
    initial = _state()

    advanced, receipt = engine.transition(
        initial,
        _command(initial, command_id="command-immutable-host-trust"),
        new_revision_id="revision-immutable-host-trust",
        created_at="2026-07-26T13:11:35Z",
    )

    assert receipt.disposition is LifecycleDisposition.COMPLETED
    assert advanced.engineering_program.lifecycle_checkpoints[0].status == "completed"


@pytest.mark.parametrize(
    ("command_updates", "message"),
    (
        (
            {"evaluator_key": CALLER_MINTED_KEY},
            "criterion evaluation signature is invalid",
        ),
        (
            {
                "evaluator_key": CALLER_MINTED_KEY,
                "evaluator_trust_root_id": "caller.minted-root",
            },
            "issuer or trust root is not trusted",
        ),
    ),
)
def test_caller_minted_evaluator_trust_is_rejected(
    command_updates,
    message,
) -> None:
    engine = _engine()
    initial = _state()

    with pytest.raises(ValueError, match=message):
        engine.transition(
            initial,
            _command(
                initial,
                command_id="command-caller-minted-evaluator",
                **command_updates,
            ),
            new_revision_id="revision-caller-minted-evaluator",
            created_at="2026-07-26T13:11:40Z",
        )


def test_authenticated_evaluation_rejects_payload_tampering() -> None:
    engine = _engine()
    initial = _state()
    command = _command(initial, command_id="command-tampered-evaluation")
    evaluation_payload = command.criterion_evaluations[0].model_dump(mode="json")
    evaluation_payload["summary"] = "Caller altered the signed semantic result."
    evaluation_payload["evaluation_hash"] = ""
    tampered = LifecycleCriterionEvaluation.model_validate(evaluation_payload)
    invalid = command.model_copy(update={"criterion_evaluations": (tampered,)})

    with pytest.raises(ValueError, match="criterion evaluation signature is invalid"):
        engine.transition(
            initial,
            invalid,
            new_revision_id="revision-tampered-evaluation",
            created_at="2026-07-26T13:11:50Z",
        )


@pytest.mark.parametrize(
    ("mutation", "message"),
    (
        (
            {"parent_state_hash": "f" * 64},
            "criterion evaluation parent is stale",
        ),
        (
            {"output_record_hashes": {"unrelated-record": "e" * 64}},
            "criterion evaluation output evidence is stale",
        ),
    ),
)
def test_stale_or_invalid_criterion_evaluation_is_rejected(
    mutation,
    message,
) -> None:
    engine = _engine()
    initial = _state()
    command = _command(initial, command_id="command-invalid-evaluation")
    evaluation = _resign_evaluation(command.criterion_evaluations[0], **mutation)
    invalid = command.model_copy(update={"criterion_evaluations": (evaluation,)})

    with pytest.raises(ValueError, match=message):
        engine.transition(
            initial,
            invalid,
            new_revision_id=f"revision-{next(iter(mutation))}",
            created_at="2026-07-26T13:12:00Z",
        )
