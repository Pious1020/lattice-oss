from __future__ import annotations

import hashlib
import json
from dataclasses import replace

import pytest

from agent_orchestrator import (
    ImageAttachment,
    inspect_image,
)
from agent_orchestrator.production import build_production_tool_stack
from agent_orchestrator.universal_runtime import (
    GovernedResearchReceipt,
    _RESEARCH_RECEIPT_SCHEMA,
    _research_hashes,
    _research_signature,
)
from design_planner import UniversalPlanner
from design_state import (
    EngineeringTaskRecord,
    FactClassification,
    Provenance,
    SourceFactRecord,
    SourceRecord,
    UniversalEvidenceRecord,
    UniversalProjectState,
    VerificationResult,
    WorkState,
    content_sha256,
)
from model_router.router import Ledger, Router


def _provenance(source_id: str = "source-new") -> Provenance:
    return Provenance(
        classification=FactClassification.SOURCED_FACT,
        actor="research-gateway",
        created_at="2026-07-25T00:00:00Z",
        source_ids=[source_id],
    )


def _issue_external_research_evidence(
    secret: bytes,
    state: UniversalProjectState,
    *,
    source: SourceRecord,
    facts: list[SourceFactRecord],
    task_id: str,
) -> tuple[UniversalEvidenceRecord, GovernedResearchReceipt]:
    """Simulate the separately deployed governed-read service."""

    task_hash, facts_hash = _research_hashes(
        state,
        source=source,
        facts=facts,
        task_id=task_id,
    )
    evidence = UniversalEvidenceRecord(
        id=f"evidence-{hashlib.sha256(facts_hash.encode()).hexdigest()[:16]}",
        evidence_type="governed_research_extraction",
        producer="lattice-research-gateway",
        tool_id="research.governed_document_read",
        tool_version="1.0.0",
        input_hashes=[source.content_hash, task_hash],
        output_hashes=[facts_hash],
        method="governed document read and structured fact extraction",
        created_at=source.retrieved_at,
        revision_id=state.spec.revision_id,
        result=VerificationResult.PASS,
        provenance={
            "classification": FactClassification.VERIFIED_RESULT,
            "actor": "lattice-research-gateway",
            "created_at": source.retrieved_at,
            "source_ids": [source.id],
            "input_hashes": [source.content_hash, task_hash],
        },
    )
    unsigned = {
        "evidence_id": evidence.id,
        "evidence_sha256": content_sha256(evidence.model_dump(mode="json")),
        "facts_sha256": facts_hash,
        "graph_revision_id": state.graph.revision_id,
        "revision_id": state.spec.revision_id,
        "schema_version": _RESEARCH_RECEIPT_SCHEMA,
        "source_record_sha256": content_sha256(source.model_dump(mode="json")),
        "source_id": source.id,
        "source_sha256": source.content_hash,
        "state_id": state.id,
        "state_sha256": state.state_hash,
        "task_id": task_id,
        "task_status": WorkState.PENDING.value,
        "task_sha256": task_hash,
    }
    return (
        evidence,
        GovernedResearchReceipt(
            **unsigned,
            signature=_research_signature(secret, unsigned),
        ),
    )


def test_research_facts_resume_task_and_keep_conflict_visible(
    tmp_path,
    monkeypatch,
) -> None:
    research_key = b"r" * 32
    monkeypatch.setenv(
        "LATTICE_RESEARCH_EVIDENCE_HMAC_KEY",
        research_key.hex(),
    )
    state = UniversalPlanner().plan("Design a mechanism with a sourced bearing", use_model=False)
    prior_source = SourceRecord(
        id="source-prior",
        url="https://manufacturer.example/prior-bearing",
        title="Prior manufacturer bearing drawing",
        manufacturer="Example",
        retrieved_at="2026-07-24T00:00:00Z",
        mime_type="application/pdf",
        content_hash="b" * 64,
        retrieval_method="governed_document_read",
        authority_rank=1,
    )
    prior = SourceFactRecord(
        id="fact-prior",
        source_id="source-prior",
        field_name="dynamic_load_N",
        parsed_value=1000,
        confidence=0.8,
        selected=True,
        provenance=_provenance(prior_source.id),
    )
    state = type(state).seal(
        id=state.id,
        graph=state.graph,
        spec=state.spec.model_copy(
            update={"sources": [prior_source], "source_facts": [prior]}
        ),
    )
    source = SourceRecord(
        id="source-new",
        url="https://manufacturer.example/bearing",
        title="Manufacturer bearing drawing",
        manufacturer="Example",
        retrieved_at="2026-07-25T00:00:00Z",
        mime_type="application/pdf",
        content_hash="a" * 64,
        retrieval_method="governed_document_read",
        authority_rank=1,
    )
    new = SourceFactRecord(
        id="fact-new",
        source_id=source.id,
        field_name="dynamic_load_N",
        parsed_value=1200,
        confidence=0.95,
        selected=True,
        provenance=_provenance(),
    )
    pending_research_task = next(
        task for task in state.spec.tasks if task.task_type == "research"
    )
    intake = build_production_tool_stack(
        tmp_path / "production-tools",
        verify_entry_points=False,
    ).research_evidence_intake
    assert intake is not None
    assert not hasattr(intake, "issue")
    evidence, receipt = _issue_external_research_evidence(
        research_key,
        state,
        source=source,
        facts=[new],
        task_id=pending_research_task.id,
    )
    with pytest.raises(ValueError, match="at least one"):
        intake.ingest_research(
            state,
            source=source,
            facts=[],
            evidence=evidence,
            receipt=receipt,
            task_id=pending_research_task.id,
        )
    with pytest.raises(ValueError, match="not bound"):
        intake.ingest_research(
            state,
            source=source,
            facts=[new],
            evidence=evidence.model_copy(update={"output_hashes": ["c" * 64]}),
            receipt=receipt,
            task_id=pending_research_task.id,
        )
    with pytest.raises(ValueError, match="exact pending"):
        intake.ingest_research(
            state,
            source=source,
            facts=[new],
            evidence=evidence,
            receipt=receipt,
            task_id="task-not-this-one",
        )
    with pytest.raises(ValueError, match="not bound"):
        intake.ingest_research(
            state,
            source=source,
            facts=[new],
            evidence=evidence,
            receipt=replace(receipt, signature="0" * 64),
            task_id=pending_research_task.id,
        )
    _other_evidence, other_receipt = _issue_external_research_evidence(
        b"w" * 32,
        state,
        source=source,
        facts=[new],
        task_id=pending_research_task.id,
    )
    with pytest.raises(ValueError, match="not bound"):
        intake.ingest_research(
            state,
            source=source,
            facts=[new],
            evidence=evidence,
            receipt=other_receipt,
            task_id=pending_research_task.id,
        )
    resumed = intake.ingest_research(
        state,
        source=source,
        facts=[new],
        evidence=evidence,
        receipt=receipt,
        task_id=pending_research_task.id,
    )
    assert resumed.spec.conflicts[0].fact_ids == ["fact-prior", "fact-new"]
    assert resumed.spec.source_facts[-1].selected is False
    research_task = next(
        task for task in resumed.spec.tasks if task.task_type == "research"
    )
    assert research_task.result == "pass"
    assert len(research_task.evidence_ids) == 1
    stored_evidence = resumed.spec.evidence[-1]
    assert research_task.evidence_ids == [stored_evidence.id]
    assert stored_evidence == evidence

    superseded_state = type(state).seal(
        id=state.id,
        graph=state.graph,
        spec=state.spec.model_copy(
            update={
                "tasks": [
                    task.model_copy(update={"status": WorkState.SUPERSEDED})
                    if task.id == pending_research_task.id
                    else task
                    for task in state.spec.tasks
                ]
            }
        ),
    )
    with pytest.raises(ValueError, match="exact pending"):
        intake.ingest_research(
            superseded_state,
            source=source,
            facts=[new],
            evidence=evidence,
            receipt=receipt,
            task_id=pending_research_task.id,
        )


class _VisionModel:
    model_id = "fixture-vision-model"
    bounded_multimodal_completion_version = 1

    def __init__(self, observations: list[dict[str, object]] | None = None) -> None:
        self.received = b""
        self.observations = observations
        if observations is None:
            self.observations = [
                {
                    "observation_type": "interface",
                    "description": "Two visible mounting holes",
                    "relative_relationships": ["holes appear aligned"],
                    "labels": [],
                    "occlusions": ["rear face"],
                    "ambiguities": ["physical spacing unknown"],
                    "confidence": 0.8,
                }
            ]

    def complete_multimodal_bounded(
        self, prompt, images, max_tokens, *, cancel, deadline
    ):
        self.received = images[0][2]
        return (
            json.dumps(
                {
                    "observations": self.observations,
                }
            ),
            10,
            10,
        )


def _state_with_image_inspection_task() -> UniversalProjectState:
    state = UniversalPlanner().plan(
        "Design a consumer mechanism from an image",
        use_model=False,
    )
    prior_task = state.spec.tasks[0]
    image_task = EngineeringTaskRecord.model_validate(
        {
            **prior_task.model_dump(mode="json", exclude_none=False),
            "task_type": "image_inspection",
        }
    )
    spec = type(state.spec).model_validate(
        {
            **state.spec.model_dump(mode="json", exclude_none=False),
            "tasks": [
                image_task.model_dump(mode="json", exclude_none=False),
                *(
                    task.model_dump(mode="json", exclude_none=False)
                    for task in state.spec.tasks[1:]
                ),
            ],
        }
    )
    return UniversalProjectState.seal(
        id=state.id,
        spec=spec,
        graph=state.graph,
        engineering_program=state.engineering_program,
        revision_history=state.revision_history,
    )


def test_vision_path_binds_hash_and_never_persists_raw_bytes(tmp_path) -> None:
    state = _state_with_image_inspection_task()
    model = _VisionModel()
    router = Router(
        ledger=Ledger(path=tmp_path / "ledger.json"),
        models={"vision": model},
    )
    secret_bytes = b"not-a-real-png-private-image-bytes"
    inspected = inspect_image(
        state,
        ImageAttachment(
            attachment_id="attachment-image",
            filename="reference.png",
            media_type="image/png",
            content=secret_bytes,
            width_px=640,
            height_px=480,
        ),
        router=router,
    )
    assert model.received == secret_bytes
    observation = inspected.spec.image_observations[0]
    assert observation.image_hash == __import__("hashlib").sha256(secret_bytes).hexdigest()
    assert observation.exact_dimension_claim is False
    assert secret_bytes.decode() not in inspected.model_dump_json()
    assert secret_bytes.decode() not in (tmp_path / "ledger.json").read_text()
    image_task = next(
        task for task in inspected.spec.tasks if task.task_type == "image_inspection"
    )
    assert image_task.status is WorkState.COMPLETED
    assert image_task.result is VerificationResult.PASS
    assert len(inspected.spec.evidence) == 1
    stored_evidence = inspected.spec.evidence[0]
    assert image_task.evidence_ids == [stored_evidence.id]
    assert observation.id not in image_task.evidence_ids
    assert observation.model_provider == "unreported-by-model-router"
    assert observation.model_id == "unreported-by-model-router"
    assert state.state_hash in stored_evidence.input_hashes
    assert observation.image_hash in stored_evidence.input_hashes
    assert stored_evidence.output_hashes == [content_sha256(observation)]
    assert image_task.output_hashes == stored_evidence.output_hashes
    assert inspected.state_hash == inspected.calculate_state_hash()
    rehydrated = UniversalProjectState.model_validate_json(inspected.model_dump_json())
    assert rehydrated.model_dump(mode="json") == inspected.model_dump(mode="json")
    assert (
        rehydrated.state_hash
        == rehydrated.calculate_state_hash()
        == inspected.state_hash
    )


def test_empty_vision_observations_do_not_complete_or_pass_task(tmp_path) -> None:
    state = _state_with_image_inspection_task()
    router = Router(
        ledger=Ledger(path=tmp_path / "ledger.json"),
        models={"vision": _VisionModel(observations=[])},
    )

    inspected = inspect_image(
        state,
        ImageAttachment(
            attachment_id="attachment-empty-observations",
            filename="reference.png",
            media_type="image/png",
            content=b"schema-valid-image-with-no-observations",
            width_px=640,
            height_px=480,
        ),
        router=router,
    )

    image_task = next(
        task for task in inspected.spec.tasks if task.task_type == "image_inspection"
    )
    assert image_task.status is WorkState.PENDING
    assert image_task.result is VerificationResult.NOT_EVALUATED
    assert image_task.evidence_ids == []
    assert inspected.spec.image_observations == []
    assert inspected.spec.evidence == []
    assert inspected.state_hash == state.state_hash
