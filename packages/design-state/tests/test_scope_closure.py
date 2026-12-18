from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from design_state import (
    ClauseCompletionReceipt,
    ClosureEvidenceArtifact,
    ClosureEvidenceState,
    ClosurePathReferences,
    ExternalBlockerCategory,
    ExternalClosureBlocker,
    IntegrationBaseline,
    ScopeClosureClause,
    ScopeClosureDecision,
    ScopeClosureLedger,
    ScopeSourceKind,
    closure_fingerprint,
    load_scope_closure_ledger,
)


SOURCE_CLAUSE = (
    "Maintain a durable Scope Closure Ledger whose completion is reconstructed "
    "from exact evidence."
)


def _baseline() -> IntegrationBaseline:
    return IntegrationBaseline(
        pull_request=72,
        base_ref="pious/universal-code-cad-workbench",
        base_sha="5" * 40,
        head_ref="pious/universal-mechanical-engineer",
        head_sha="3" * 40,
        commit_count=26,
        reviewed=False,
        required_checks_green=False,
        integration_disposition="retained as an explicitly stacked integration input",
    )


def _represented_clause(
    *,
    clause_id: str = "scope.ledger.001",
    dependencies: tuple[str, ...] = (),
    blocker: ExternalClosureBlocker | None = None,
    source_ordinal: int = 1,
    source_start_line: int = 1,
    source_clause: str = SOURCE_CLAUSE,
) -> ScopeClosureClause:
    return ScopeClosureClause(
        clause_id=clause_id,
        source_section="Scope Closure Ledger",
        source_ordinal=source_ordinal,
        source_start_line=source_start_line,
        source_end_line=source_start_line + source_clause.count("\n"),
        source_kind=ScopeSourceKind.PARAGRAPH,
        source_clause=source_clause,
        owner="production-closure",
        dependency_clause_ids=dependencies,
        required_state=ClosureEvidenceState.IMPLEMENTED,
        blocker=blocker,
        next_action="Implement the production ledger path and attach independent evidence.",
    )


def _receipt(
    *,
    clause_id: str = "scope.ledger.001",
    source_clause: str = SOURCE_CLAUSE,
    state: ClosureEvidenceState = ClosureEvidenceState.IMPLEMENTED,
) -> ClauseCompletionReceipt:
    return ClauseCompletionReceipt(
        receipt_id=f"receipt.{clause_id}",
        clause_id=clause_id,
        source_clause_sha256=closure_fingerprint(source_clause),
        achieved_state=state,
        repository_remote="https://github.com/example/lattice.git",
        repository_commit="a" * 40,
        repository_tree_sha256="b" * 64,
        program_hashes=("c" * 64,),
        configuration_hashes=("d" * 64,),
        toolchain_hashes=("e" * 64,),
        evidence_hashes=("f" * 64,),
        evidence_ids=("evidence-ledger-tests",),
        independent_actor_ids=("oracle-ledger-contract",),
        issued_at="2026-07-26T21:00:00Z",
    )


def _implemented_clause() -> ScopeClosureClause:
    return ScopeClosureClause(
        clause_id="scope.ledger.001",
        source_section="Scope Closure Ledger",
        source_ordinal=1,
        source_start_line=1,
        source_end_line=1,
        source_kind=ScopeSourceKind.PARAGRAPH,
        source_clause=SOURCE_CLAUSE,
        owner="production-closure",
        required_state=ClosureEvidenceState.IMPLEMENTED,
        current_state=ClosureEvidenceState.IMPLEMENTED,
        production_entry_points=("design_state.ScopeClosureLedger",),
        references=ClosurePathReferences(
            code=("packages/design-state/design_state/scope_closure.py",),
            schemas=("contracts/scope-closure-ledger.v1.schema.json",),
            tests=("packages/design-state/tests/test_scope_closure.py",),
        ),
        implementation_evidence_ids=("evidence-ledger-tests",),
        independent_oracle_ids=("oracle-ledger-contract",),
        next_action="Promote only after independent integration evidence is retained.",
        completion_receipt=_receipt(),
    )


def _ledger(*clauses: ScopeClosureClause) -> ScopeClosureLedger:
    first_line = min(clause.source_start_line for clause in clauses)
    last_line = max(clause.source_end_line for clause in clauses)
    source_lines = [""] * (last_line - first_line + 1)
    for clause in clauses:
        for offset, line in enumerate(clause.source_clause.split("\n")):
            source_lines[clause.source_start_line - first_line + offset] = line
    source_scope = "\n".join(source_lines)
    artifact_states: dict[str, ClosureEvidenceState] = {}
    artifact_hashes: dict[str, str] = {}
    evidence_fields = (
        ("implementation_evidence_ids", ClosureEvidenceState.IMPLEMENTED),
        ("integration_evidence_ids", ClosureEvidenceState.INTEGRATED),
        ("independent_evidence_ids", ClosureEvidenceState.INDEPENDENTLY_VERIFIED),
        ("live_evidence_ids", ClosureEvidenceState.LIVE_DEMONSTRATED),
        ("physical_evidence_ids", ClosureEvidenceState.PHYSICALLY_VALIDATED),
        ("authority_evidence_ids", ClosureEvidenceState.AUTHORITY_ACCEPTED),
    )
    state_rank = {state: index for index, state in enumerate(ClosureEvidenceState)}
    for clause in clauses:
        for field_name, state in evidence_fields:
            for evidence_id in getattr(clause, field_name):
                current = artifact_states.get(
                    evidence_id,
                    ClosureEvidenceState.REPRESENTED,
                )
                artifact_states[evidence_id] = max(
                    (current, state),
                    key=state_rank.__getitem__,
                )
        if clause.blocker is not None:
            for evidence_id in clause.blocker.evidence_ids:
                artifact_states.setdefault(
                    evidence_id,
                    ClosureEvidenceState.REPRESENTED,
                )
        if clause.completion_receipt is not None:
            for evidence_id, evidence_hash in zip(
                clause.completion_receipt.evidence_ids,
                clause.completion_receipt.evidence_hashes,
                strict=True,
            ):
                artifact_states.setdefault(evidence_id, clause.current_state)
                artifact_hashes[evidence_id] = evidence_hash
    evidence_artifacts = tuple(
        ClosureEvidenceArtifact(
            evidence_id=evidence_id,
            supports_state=artifact_states[evidence_id],
            description=f"Test evidence for {evidence_id}.",
            producer_actor_id="test-oracle",
            created_at="2026-07-26T21:00:00Z",
            artifact_sha256=artifact_hashes.get(evidence_id, "1" * 64),
            repository_path=f"docs/evidence/{evidence_id}.json",
            source_commit=(
                "a" * 40
                if artifact_states[evidence_id]
                is not ClosureEvidenceState.REPRESENTED
                else None
            ),
            result_summary="Retained test evidence.",
        )
        for evidence_id in sorted(artifact_states)
    )
    return ScopeClosureLedger(
        ledger_id="ledger.production-closure",
        mission_id="mission.universal-engineering-production-closure",
        source_document_id="owner.production-closure.2026-07-26",
        source_document_sha256="f" * 64,
        source_scope_sha256=hashlib.sha256(source_scope.encode("utf-8")).hexdigest(),
        source_scope_start_line=first_line,
        source_scope_end_line=last_line,
        source_scope_ends_with_newline=False,
        repository_remote="https://github.com/example/lattice.git",
        created_at="2026-07-26T21:00:00Z",
        updated_at="2026-07-26T21:00:00Z",
        integration_baselines=(_baseline(),),
        evidence_artifacts=evidence_artifacts,
        clauses=clauses,
    )


def test_representation_does_not_complete_implemented_clause() -> None:
    ledger = _ledger(_represented_clause())

    decision = ledger.reconstruct_completion()

    assert decision.complete is False
    assert decision.completed_clause_ids == ()
    assert decision.incomplete_clause_ids == ("scope.ledger.001",)
    assert decision.state_counts[ClosureEvidenceState.REPRESENTED] == 1
    assert ledger.clauses[0].satisfied is False


def test_completion_is_reconstructed_without_a_caller_boolean() -> None:
    ledger = _ledger(_implemented_clause())

    decision = ledger.reconstruct_completion()

    assert decision.complete is True
    assert decision.completed_clause_ids == ("scope.ledger.001",)
    assert decision.incomplete_clause_ids == ()
    assert ledger.clauses[0].completion_receipt is not None
    assert len(ledger.clauses[0].completion_receipt.receipt_hash) == 64
    assert len(ledger.ledger_hash) == 64
    assert len(decision.decision_hash) == 64

    ledger_payload = ledger.model_dump(mode="json")
    ledger_payload["complete"] = True
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ScopeClosureLedger.model_validate(ledger_payload)

    decision_payload = decision.model_dump(mode="json")
    decision_payload["complete"] = True
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ScopeClosureDecision.model_validate(decision_payload)


def test_implemented_state_requires_real_entry_code_tests_and_execution_evidence() -> None:
    payload = _represented_clause().model_dump(mode="json")
    payload["current_state"] = "implemented"

    with pytest.raises(ValidationError, match="production entry point"):
        ScopeClosureClause.model_validate(payload)

    payload["production_entry_points"] = ["design_state.ScopeClosureLedger"]
    payload["references"]["code"] = [
        "packages/design-state/design_state/scope_closure.py"
    ]
    payload["references"]["tests"] = [
        "packages/design-state/tests/test_scope_closure.py"
    ]
    with pytest.raises(ValidationError, match="execution evidence"):
        ScopeClosureClause.model_validate(payload)


@pytest.mark.parametrize(
    ("state", "missing_field", "message"),
    [
        (
            ClosureEvidenceState.INTEGRATED,
            "integration_evidence_ids",
            "native/API workflow evidence",
        ),
        (
            ClosureEvidenceState.INDEPENDENTLY_VERIFIED,
            "independent_evidence_ids",
            "independent evidence",
        ),
        (
            ClosureEvidenceState.LIVE_DEMONSTRATED,
            "live_evidence_ids",
            "live evidence",
        ),
        (
            ClosureEvidenceState.PHYSICALLY_VALIDATED,
            "physical_evidence_ids",
            "physical evidence",
        ),
        (
            ClosureEvidenceState.AUTHORITY_ACCEPTED,
            "authority_evidence_ids",
            "authority evidence",
        ),
    ],
)
def test_higher_states_require_their_distinct_evidence(
    state: ClosureEvidenceState,
    missing_field: str,
    message: str,
) -> None:
    payload = _implemented_clause().model_dump(mode="json")
    payload["completion_receipt"] = None
    payload["current_state"] = state.value
    payload.update(
        {
            "integration_evidence_ids": ["evidence-native-api"],
            "independent_evidence_ids": ["evidence-independent"],
            "independent_oracle_ids": ["oracle-independent"],
            "live_evidence_ids": ["evidence-live"],
            "physical_evidence_ids": ["evidence-physical"],
            "authority_evidence_ids": ["evidence-authority"],
        }
    )
    payload[missing_field] = []

    with pytest.raises(ValidationError, match=message):
        ScopeClosureClause.model_validate(payload)


def test_tampered_source_receipt_and_ledger_hashes_fail_closed() -> None:
    receipt_payload = _receipt().model_dump(mode="json")
    receipt_payload["evidence_hashes"] = ["1" * 64]
    with pytest.raises(ValidationError, match="receipt hash is stale"):
        ClauseCompletionReceipt.model_validate(receipt_payload)

    clause_payload = _implemented_clause().model_dump(mode="json")
    clause_payload["source_clause"] = "A changed requirement."
    with pytest.raises(ValidationError, match="source clause hash is stale"):
        ScopeClosureClause.model_validate(clause_payload)

    ledger_payload = _ledger(_implemented_clause()).model_dump(mode="json")
    ledger_payload["updated_at"] = "2026-07-27T00:00:00Z"
    with pytest.raises(ValidationError, match="ledger hash is stale"):
        ScopeClosureLedger.model_validate(ledger_payload)


def test_external_blocker_remains_exact_and_does_not_complete_clause() -> None:
    blocker = ExternalClosureBlocker(
        category=ExternalBlockerCategory.HUMAN_AUTHORITY,
        exact_dependency="An authorized release engineer must sign the frozen package.",
        responsible_external_actor="authorized human release engineer",
        evidence_ids=("ci-job-89835663917",),
        first_observed_at="2026-07-26T20:01:54Z",
        resumable_action="Verify the signer role and ingest the exact signature receipt.",
    )
    ledger = _ledger(_represented_clause(blocker=blocker))

    decision = ledger.reconstruct_completion()

    assert decision.complete is False
    assert decision.externally_blocked_clause_ids == ("scope.ledger.001",)
    assert ledger.clauses[0].blocker == blocker


def test_dependencies_must_exist_and_remain_acyclic() -> None:
    with pytest.raises(ValidationError, match="unknown dependencies"):
        _ledger(_represented_clause(dependencies=("scope.missing.001",)))

    first = _represented_clause(
        clause_id="scope.first.001",
        dependencies=("scope.second.001",),
    )
    second = _represented_clause(
        clause_id="scope.second.001",
        dependencies=("scope.first.001",),
        source_ordinal=2,
        source_start_line=2,
        source_clause="A second exact source clause.",
    )
    with pytest.raises(ValidationError, match="must be acyclic"):
        _ledger(first, second)


def test_completed_clause_stays_incomplete_until_dependencies_complete() -> None:
    prerequisite = _represented_clause(
        clause_id="scope.prerequisite.001",
    )
    dependent_payload = _implemented_clause().model_dump(mode="json")
    dependent_payload["clause_id"] = "scope.dependent.001"
    dependent_payload["source_ordinal"] = 2
    dependent_payload["source_start_line"] = 2
    dependent_payload["source_end_line"] = 2
    dependent_payload["source_clause"] = "A completed dependent clause."
    dependent_payload["source_clause_sha256"] = ""
    dependent_payload["dependency_clause_ids"] = [prerequisite.clause_id]
    dependent_payload["completion_receipt"]["receipt_id"] = (
        "receipt.scope.dependent.001"
    )
    dependent_payload["completion_receipt"]["clause_id"] = "scope.dependent.001"
    dependent_payload["completion_receipt"]["source_clause_sha256"] = (
        closure_fingerprint(dependent_payload["source_clause"])
    )
    dependent_payload["completion_receipt"]["receipt_hash"] = ""
    dependent = ScopeClosureClause.model_validate(dependent_payload)

    decision = _ledger(prerequisite, dependent).reconstruct_completion()

    assert decision.completed_clause_ids == ()
    assert decision.incomplete_clause_ids == (
        "scope.prerequisite.001",
        "scope.dependent.001",
    )


def test_completion_receipt_must_bind_repository_clause_evidence_and_actor() -> None:
    clause = _implemented_clause()
    payload = _ledger(clause).model_dump(mode="json")
    payload["ledger_hash"] = ""
    payload["clauses"][0]["completion_receipt"]["repository_remote"] = (
        "https://github.com/example/other.git"
    )
    payload["clauses"][0]["completion_receipt"]["receipt_hash"] = ""
    with pytest.raises(ValidationError, match="another repository"):
        ScopeClosureLedger.model_validate(payload)

    payload = _ledger(clause).model_dump(mode="json")
    payload["ledger_hash"] = ""
    payload["evidence_artifacts"].append(
        ClosureEvidenceArtifact(
            evidence_id="unrelated-evidence",
            supports_state=ClosureEvidenceState.IMPLEMENTED,
            description="Unrelated retained test evidence.",
            producer_actor_id="test-oracle",
            created_at="2026-07-26T21:00:00Z",
            artifact_sha256="2" * 64,
            repository_path="docs/evidence/unrelated-evidence.json",
            source_commit="a" * 40,
            result_summary="Unrelated evidence.",
        ).model_dump(mode="json")
    )
    payload["clauses"][0]["completion_receipt"]["evidence_ids"] = [
        "unrelated-evidence"
    ]
    payload["clauses"][0]["completion_receipt"]["evidence_hashes"] = ["2" * 64]
    payload["clauses"][0]["completion_receipt"]["receipt_hash"] = ""
    with pytest.raises(ValidationError, match="omits clause evidence"):
        ScopeClosureLedger.model_validate(payload)

    payload = _ledger(clause).model_dump(mode="json")
    payload["ledger_hash"] = ""
    payload["clauses"][0]["completion_receipt"]["independent_actor_ids"] = [
        "unrelated-actor"
    ]
    payload["clauses"][0]["completion_receipt"]["receipt_hash"] = ""
    with pytest.raises(ValidationError, match="omits its independent actor"):
        ScopeClosureLedger.model_validate(payload)


def test_source_scope_hash_proves_exact_line_coverage() -> None:
    payload = _ledger(_represented_clause()).model_dump(mode="json")
    payload["ledger_hash"] = ""
    payload["clauses"][0]["source_clause"] = "A substituted clause."
    payload["clauses"][0]["source_clause_sha256"] = ""

    with pytest.raises(ValidationError, match="reconstruct the declared source"):
        ScopeClosureLedger.model_validate(payload)


def test_evidence_catalog_rejects_unknown_underclassified_or_mismatched_hashes() -> None:
    clause = _implemented_clause()

    payload = _ledger(clause).model_dump(mode="json")
    payload["ledger_hash"] = ""
    payload["evidence_artifacts"] = []
    with pytest.raises(ValidationError, match="unknown evidence artifacts"):
        ScopeClosureLedger.model_validate(payload)

    payload = _ledger(clause).model_dump(mode="json")
    payload["ledger_hash"] = ""
    payload["evidence_artifacts"][0]["supports_state"] = "represented"
    payload["evidence_artifacts"][0]["source_commit"] = None
    with pytest.raises(ValidationError, match="does not support implemented"):
        ScopeClosureLedger.model_validate(payload)

    payload = _ledger(clause).model_dump(mode="json")
    payload["ledger_hash"] = ""
    payload["clauses"][0]["completion_receipt"]["evidence_hashes"] = ["2" * 64]
    payload["clauses"][0]["completion_receipt"]["receipt_hash"] = ""
    with pytest.raises(ValidationError, match="do not match artifacts"):
        ScopeClosureLedger.model_validate(payload)


def test_personal_absolute_or_escaping_references_are_rejected() -> None:
    with pytest.raises(ValidationError, match="personal or absolute"):
        ClosurePathReferences(code=("/Users/example/private.py",))
    with pytest.raises(ValidationError, match="escape the repository"):
        ClosurePathReferences(code=("packages/design-state/../../../private.py",))


def test_ledger_json_round_trip_preserves_derived_hashes() -> None:
    ledger = _ledger(_implemented_clause())

    decoded = ScopeClosureLedger.model_validate_json(ledger.model_dump_json())

    assert decoded == ledger
    assert decoded.reconstruct_completion() == ledger.reconstruct_completion()


def test_checked_in_scope_closure_schema_is_deterministic_export() -> None:
    contract = (
        Path(__file__).resolve().parents[3]
        / "contracts"
        / "scope-closure-ledger.v1.schema.json"
    )
    expected = (
        json.dumps(
            ScopeClosureLedger.model_json_schema(),
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )

    assert contract.read_text(encoding="utf-8") == expected


def test_checked_in_owner_ledger_is_exact_incomplete_and_deterministic() -> None:
    repository_root = Path(__file__).resolve().parents[3]
    ledger_path = (
        repository_root
        / "docs"
        / "engineering"
        / "production-closure"
        / "scope-closure-ledger.v1.json"
    )
    raw_ledger = ledger_path.read_text(encoding="utf-8")
    ledger = load_scope_closure_ledger(ledger_path)
    decision = ledger.reconstruct_completion()

    assert ledger.source_document_sha256 == (
        "3caa054de471b0ee7f4e558226954c8b724b3a76a3c4b828050cebb797ca71e8"
    )
    assert ledger.source_scope_sha256 == (
        "0707ed9525c87ef19a415354dd3b2c66bb1e42b8d8866b893c461177b262ec03"
    )
    assert (ledger.source_scope_start_line, ledger.source_scope_end_line) == (3, 904)
    assert len(ledger.clauses) == 408
    assert all(
        clause.current_state is ClosureEvidenceState.REPRESENTED
        for clause in ledger.clauses
    )
    assert decision.complete is False
    assert decision.completed_clause_ids == ()
    assert len(decision.incomplete_clause_ids) == 408
    assert len(decision.externally_blocked_clause_ids) == 3
    assert [baseline.pull_request for baseline in ledger.integration_baselines] == [
        64,
        66,
        70,
        71,
        72,
    ]
    assert "/Users/" not in raw_ledger
    assert raw_ledger == (
        json.dumps(ledger.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
    )
    for artifact in ledger.evidence_artifacts:
        if artifact.repository_path is None:
            continue
        artifact_path = repository_root / artifact.repository_path
        assert artifact_path.is_file()
        assert hashlib.sha256(artifact_path.read_bytes()).hexdigest() == (
            artifact.artifact_sha256
        )
    for clause in ledger.clauses:
        for reference in clause.references.all_paths():
            assert (repository_root / reference).exists()


def test_scope_ledger_generator_covers_each_nonblank_source_line(
    tmp_path: Path,
) -> None:
    repository_root = Path(__file__).resolve().parents[3]
    source = tmp_path / "owner-brief.txt"
    output = tmp_path / "ledger.json"
    source.write_text(
        "A preamble instruction.\n\n"
        "Mission\n"
        "=======\n\n"
        "- First exact requirement.\n"
        "- Second exact requirement.",
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            str(repository_root / "scripts" / "generate_scope_closure_ledger.py"),
            str(source),
            "--output",
            str(output),
            "--scope-start-line",
            "1",
            "--timestamp",
            "2026-07-26T21:10:19Z",
        ],
        cwd=repository_root,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    ledger = load_scope_closure_ledger(output)
    assert [clause.source_kind for clause in ledger.clauses] == [
        ScopeSourceKind.PARAGRAPH,
        ScopeSourceKind.SECTION,
        ScopeSourceKind.LIST_ITEM,
        ScopeSourceKind.LIST_ITEM,
    ]
    assert [clause.source_start_line for clause in ledger.clauses] == [1, 3, 6, 7]
    assert ledger.reconstruct_completion().complete is False
