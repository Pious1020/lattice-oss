from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

import engineering_workspaces.generated_workspace as workspace_module
from engineering_workspaces.generated_workspace import (
    CandidateDisposition,
    CheckpointRecord,
    EvidenceRecord,
    EvidenceStatus,
    GeneratedEngineeringWorkspace,
    SourceCandidateMetadata,
    SourceRevision,
    ValidationOutcome,
    WorkspaceError,
    canonical_json_bytes,
)
from engineering_workspaces.publication import (
    CheckStatus,
    EvidenceProducerKind,
    EvidenceRecord as PublicationEvidenceRecord,
    EvidenceResult,
    PublicationCandidate,
    PublicationStatus,
    RequirementEvidenceRule,
)

CREATED_AT = "2026-07-25T12:00:00Z"
CANDIDATE_AT = "2026-07-25T12:01:00Z"
EVIDENCE_AT = "2026-07-25T12:02:00Z"
ACCEPTED_AT = "2026-07-25T12:02:30Z"
CHECKPOINT_AT = "2026-07-25T12:03:00Z"
PAYLOAD_BYTES = b"portable fixture artifact bytes\n"
PAYLOAD_HASH = hashlib.sha256(PAYLOAD_BYTES).hexdigest()


def _create(tmp_path: Path, name: str = "generated-workspace") -> GeneratedEngineeringWorkspace:
    workspace = GeneratedEngineeringWorkspace.create(
        tmp_path / name,
        workspace_id="workspace-portable-001",
        project_id="project-composition-001",
        design_state={
            "schema": "test-design-state/v1",
            "revision": "design-001",
            "parameter_revision": "parameters-001",
            "requirements": [{"id": "REQ-ENVELOPE-001"}],
        },
        toolchain={
            "revision": "tools-001",
            "python": "3.12",
            "cad_kernel": "fixture-kernel-1",
        },
        prompt_versions={"initial": "1.0.0", "kernel_repair": "1.0.0"},
        model_routes={"engineering_author": "gpt-oss-120b"},
        created_at=CREATED_AT,
    )
    workspace.record_artifact(
        "solid-main",
        PAYLOAD_BYTES,
        artifact_type="solid",
        recorded_at=CREATED_AT,
    )
    return workspace


def _record_fixture_artifact(
    workspace: GeneratedEngineeringWorkspace,
    artifact_id: str,
    *,
    content: bytes = PAYLOAD_BYTES,
    recorded_at: str,
) -> str:
    return workspace.record_artifact(
        artifact_id,
        content,
        artifact_type="test-record",
        media_type="application/octet-stream",
        recorded_at=recorded_at,
    ).sha256


def _passing_metadata(**overrides: object) -> SourceCandidateMetadata:
    values: dict[str, object] = {
        "prompt_identity": "initial-implementation",
        "prompt_version": "1.0.0",
        "model_identity": "gpt-oss-120b",
        "purpose": "implement a dimensioned multi-body composition",
        "source_policy": ValidationOutcome.PASS,
        "compile": ValidationOutcome.PASS,
        "execution": ValidationOutcome.PASS,
        "tests": ValidationOutcome.PASS,
        "artifacts": ValidationOutcome.PASS,
        "evidence": ValidationOutcome.PASS,
        "diagnostics": (),
        "requirements_expected_to_change": ("REQ-ENVELOPE-001",),
        "preserve_requirements": (),
        "artifact_hashes": {"solid-main": PAYLOAD_HASH},
        "timestamp": CANDIDATE_AT,
    }
    values.update(overrides)
    return SourceCandidateMetadata(**values)  # type: ignore[arg-type]


def _rewrite_json(path: Path, value: object) -> None:
    path.write_bytes(canonical_json_bytes(value) + b"\n")


def _rehash_workspace_without_semantic_validation(
    workspace: GeneratedEngineeringWorkspace,
) -> None:
    """Model an attacker who can recompute every public hash but not change semantics."""

    manifest = workspace.manifest
    entries = workspace._scan_entries()
    root_hash = workspace._tree_hash(entries, manifest)
    committed_manifest = replace(manifest, root_content_hash=root_hash)
    manifest_bytes = canonical_json_bytes(committed_manifest.to_mapping()) + b"\n"
    lock = {
        "schema": workspace_module.LOCK_SCHEMA,
        "workspace_schema": workspace_module.WORKSPACE_SCHEMA,
        "workspace_id": committed_manifest.workspace_id,
        "manifest_sha256": workspace_module._sha256(manifest_bytes),
        "root_content_hash": root_hash,
        "entries": entries,
    }
    accepted = workspace._accepted_record_for_manifest(committed_manifest)
    export = workspace._build_export_manifest(
        manifest=committed_manifest,
        lock=lock,
        accepted=accepted,
    )
    (workspace.root / "workspace.json").write_bytes(manifest_bytes)
    _rewrite_json(workspace.root / "lock.json", lock)
    _rewrite_json(workspace.root / "exports" / "manifest.json", export)


def _record_passing_evidence(
    workspace: GeneratedEngineeringWorkspace,
    *,
    revision_id: str,
    source_content_hash: str,
    timestamp: str = EVIDENCE_AT,
    output_hash: str = PAYLOAD_HASH,
) -> EvidenceRecord:
    persisted_hash = _record_fixture_artifact(
        workspace,
        "verification-report",
        recorded_at=timestamp,
    )
    if output_hash != persisted_hash:
        raise AssertionError("fixture output hash does not match persisted bytes")
    return workspace.record_evidence(
        EvidenceRecord(
            evidence_type="deterministic_verification",
            producer="contained-test-adapter",
            tool="fixture-verifier",
            tool_version="1.0.0",
            method="content-addressed deterministic verification",
            requirement_ids=("REQ-ENVELOPE-001",),
            revision_id=revision_id,
            status=EvidenceStatus.PASS,
            input_hashes={"source": source_content_hash},
            output_hashes={"verification-report": output_hash},
            timestamp=timestamp,
        )
    )


def _accept_with_evidence(
    workspace: GeneratedEngineeringWorkspace,
    *,
    revision_id: str,
    source_content_hash: str,
    evidence_at: str = EVIDENCE_AT,
    accepted_at: str = ACCEPTED_AT,
) -> SourceRevision:
    evidence = _record_passing_evidence(
        workspace,
        revision_id=revision_id,
        source_content_hash=source_content_hash,
        timestamp=evidence_at,
    )
    assert evidence.evidence_id is not None
    return workspace.accept_source_candidate(
        revision_id,
        evidence_ids=(evidence.evidence_id,),
        accepted_at=accepted_at,
    )


def test_create_open_copy_and_root_hash_are_portable(tmp_path: Path) -> None:
    workspace = _create(tmp_path)

    required_paths = {
        "workspace.json",
        "lock.json",
        "requirements/requirements.json",
        "design/design-state.json",
        "parameters/schema.json",
        "source/parts",
        "source/assemblies",
        "source/analyses",
        "source/calculations",
        "source/manufacturing",
        "source/inspections",
        "source/plugins",
        "source/tests",
        "references/manifest.json",
        "builds/build-manifest.json",
        "candidates/accepted",
        "candidates/failed",
        "candidates/superseded",
        "artifacts/artifact-index.json",
        "artifacts/content",
        "artifacts/records",
        "artifacts/geometry",
        "evidence/requirement-evidence.json",
        "logs/execution",
        "prompts/registry.json",
        "revisions/revisions.jsonl",
        "checkpoints/checkpoint-index.json",
        "exports/manifest.json",
        "provenance/tools.json",
    }
    assert required_paths <= {
        path.relative_to(workspace.root).as_posix()
        for path in workspace.root.rglob("*")
    }
    root_hash = workspace.verify()
    assert root_hash == workspace.manifest.root_content_hash
    assert len(root_hash) == 64
    assert workspace.accepted_source_revision is None
    assert workspace.artifact_bytes("solid-main") == PAYLOAD_BYTES
    artifact = workspace.artifact_record("solid-main")
    assert artifact.sha256 == PAYLOAD_HASH
    assert (workspace.root / artifact.content_path).read_bytes() == PAYLOAD_BYTES

    copied_root = tmp_path / "portable-copy"
    shutil.copytree(workspace.root, copied_root)
    copied = GeneratedEngineeringWorkspace.open(copied_root)

    assert copied.root != workspace.root
    assert copied.manifest.to_mapping() == workspace.manifest.to_mapping()
    assert copied.verify() == root_hash
    assert copied.export_manifest() == workspace.export_manifest()
    assert copied.artifact_bytes("solid-main") == PAYLOAD_BYTES
    assert not any(
        str(workspace.root) in path.read_text(errors="ignore")
        for path in copied_root.rglob("*")
        if path.is_file()
    )

    independently_created = _create(tmp_path, "independently-created")
    assert independently_created.verify() == root_hash
    assert independently_created.export_manifest() == workspace.export_manifest()


def test_create_rejects_relative_nonempty_and_symlink_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(WorkspaceError, match="absolute"):
        GeneratedEngineeringWorkspace.create(
            Path("relative"),
            workspace_id="workspace-001",
            project_id="project-001",
            design_state={},
            toolchain={},
            prompt_versions={},
            model_routes={},
        )

    nonempty = tmp_path / "nonempty"
    nonempty.mkdir()
    (nonempty / "owned.txt").write_text("leave me")
    with pytest.raises(WorkspaceError, match="empty"):
        GeneratedEngineeringWorkspace.create(
            nonempty,
            workspace_id="workspace-001",
            project_id="project-001",
            design_state={},
            toolchain={},
            prompt_versions={},
            model_routes={},
        )
    assert (nonempty / "owned.txt").read_text() == "leave me"

    target = tmp_path / "real-target"
    target.mkdir()
    linked = tmp_path / "linked-root"
    linked.symlink_to(target, target_is_directory=True)
    with pytest.raises(WorkspaceError, match="symbolic link"):
        GeneratedEngineeringWorkspace.create(
            linked,
            workspace_id="workspace-001",
            project_id="project-001",
            design_state={},
            toolchain={},
            prompt_versions={},
            model_routes={},
        )


@pytest.mark.parametrize("preexisting_root", (False, True))
def test_create_stages_before_atomic_root_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    preexisting_root: bool,
) -> None:
    class SimulatedProcessCrash(RuntimeError):
        pass

    root = tmp_path / "atomically-created"
    if preexisting_root:
        root.mkdir()
    original_write = GeneratedEngineeringWorkspace._write_atomic
    faulted = False

    def crash_during_staging(
        self: GeneratedEngineeringWorkspace,
        path: Path,
        data: bytes,
    ) -> None:
        nonlocal faulted
        if not faulted and ".create-" in self.root.name:
            faulted = True
            raise SimulatedProcessCrash("staging")
        original_write(self, path, data)

    monkeypatch.setattr(
        GeneratedEngineeringWorkspace,
        "_write_atomic",
        crash_during_staging,
    )
    with pytest.raises(SimulatedProcessCrash):
        GeneratedEngineeringWorkspace.create(
            root,
            workspace_id="workspace-atomic-create",
            project_id="project-atomic-create",
            design_state={},
            toolchain={},
            prompt_versions={},
            model_routes={},
            created_at=CREATED_AT,
        )
    assert faulted
    if preexisting_root:
        assert root.is_dir()
        assert not list(root.iterdir())
    else:
        assert not root.exists()


def test_fault_after_atomic_root_rename_leaves_complete_new_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SimulatedProcessCrash(RuntimeError):
        pass

    root = tmp_path / "published-before-crash"
    original_replace = GeneratedEngineeringWorkspace._replace_durable

    def crash_after_root_replace(
        self: GeneratedEngineeringWorkspace,
        source: Path,
        target: Path,
    ) -> None:
        original_replace(self, source, target)
        if target == root:
            raise SimulatedProcessCrash("after root rename")

    monkeypatch.setattr(
        GeneratedEngineeringWorkspace,
        "_replace_durable",
        crash_after_root_replace,
    )
    with pytest.raises(SimulatedProcessCrash):
        GeneratedEngineeringWorkspace.create(
            root,
            workspace_id="workspace-atomic-create",
            project_id="project-atomic-create",
            design_state={},
            toolchain={},
            prompt_versions={},
            model_routes={},
            created_at=CREATED_AT,
        )
    reopened = GeneratedEngineeringWorkspace.open(root)
    assert reopened.verify() == reopened.manifest.root_content_hash


def test_open_rejects_tampered_missing_and_symlinked_bytes(tmp_path: Path) -> None:
    tampered = _create(tmp_path, "tampered")
    design_path = tampered.root / "design" / "design-state.json"
    design_path.write_bytes(design_path.read_bytes() + b" ")
    with pytest.raises(WorkspaceError, match="modified|canonical|hash"):
        GeneratedEngineeringWorkspace.open(tampered.root)

    missing = _create(tmp_path, "missing")
    (missing.root / "parameters" / "units.json").unlink()
    with pytest.raises(WorkspaceError, match="missing"):
        GeneratedEngineeringWorkspace.open(missing.root)

    linked = _create(tmp_path, "linked")
    outside = tmp_path / "outside.json"
    outside.write_text("{}\n")
    target = linked.root / "parameters" / "values.json"
    target.unlink()
    target.symlink_to(outside)
    with pytest.raises(WorkspaceError, match="symbolic link"):
        GeneratedEngineeringWorkspace.open(linked.root)


def test_artifact_bytes_are_required_and_revalidated_after_public_rehash(
    tmp_path: Path,
) -> None:
    workspace = _create(tmp_path)
    with pytest.raises(WorkspaceError, match="missing or mismatched artifact bytes"):
        workspace.record_source_candidate(
            {"parts/unbound.py": "VALUE = 1\n"},
            _passing_metadata(artifact_hashes={"missing-artifact": "f" * 64}),
        )

    tampered_root = tmp_path / "tampered-artifact"
    shutil.copytree(workspace.root, tampered_root)
    tampered = GeneratedEngineeringWorkspace.open(tampered_root)
    artifact = tampered.artifact_record("solid-main")
    content_path = tampered.root / artifact.content_path
    content_path.write_bytes(b"X" * len(PAYLOAD_BYTES))
    _rehash_workspace_without_semantic_validation(tampered)
    with pytest.raises(WorkspaceError, match="artifact content|artifact record"):
        GeneratedEngineeringWorkspace.open(tampered_root)


def test_open_rejects_traversal_duplicate_paths_and_unsupported_schema(
    tmp_path: Path,
) -> None:
    traversal = _create(tmp_path, "traversal")
    lock_path = traversal.root / "lock.json"
    lock = json.loads(lock_path.read_text())
    lock["entries"].append(
        {
            "kind": "file",
            "path": "../outside",
            "sha256": "0" * 64,
            "size_bytes": 0,
        }
    )
    lock["entries"].sort(key=lambda item: item["path"])
    _rewrite_json(lock_path, lock)
    with pytest.raises(WorkspaceError, match="traversal|relative"):
        GeneratedEngineeringWorkspace.open(traversal.root)

    duplicate = _create(tmp_path, "duplicate")
    lock_path = duplicate.root / "lock.json"
    lock = json.loads(lock_path.read_text())
    lock["entries"].append(dict(lock["entries"][0]))
    lock["entries"].sort(key=lambda item: item["path"])
    _rewrite_json(lock_path, lock)
    with pytest.raises(WorkspaceError, match="duplicate"):
        GeneratedEngineeringWorkspace.open(duplicate.root)

    unsupported = _create(tmp_path, "unsupported")
    manifest_path = unsupported.root / "workspace.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["schema"] = "lattice.generated-engineering-workspace/v999"
    _rewrite_json(manifest_path, manifest)
    with pytest.raises(WorkspaceError, match="schema is unsupported"):
        GeneratedEngineeringWorkspace.open(unsupported.root)


def test_root_hash_binds_manifest_identity_not_only_payload_files(tmp_path: Path) -> None:
    workspace = _create(tmp_path)
    manifest_path = workspace.root / "workspace.json"
    lock_path = workspace.root / "lock.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["project_id"] = "project-forged-identity"
    manifest_bytes = canonical_json_bytes(manifest) + b"\n"
    manifest_path.write_bytes(manifest_bytes)
    lock = json.loads(lock_path.read_text())
    lock["manifest_sha256"] = workspace_module._sha256(manifest_bytes)
    _rewrite_json(lock_path, lock)

    with pytest.raises(WorkspaceError, match="root content hash"):
        GeneratedEngineeringWorkspace.open(workspace.root)


def test_source_paths_reject_traversal_and_portable_duplicates(tmp_path: Path) -> None:
    workspace = _create(tmp_path)
    metadata = _passing_metadata()

    with pytest.raises(WorkspaceError, match="traversal"):
        workspace.record_source_candidate({"parts/../escape.py": "bad"}, metadata)
    with pytest.raises(WorkspaceError, match="duplicate portable paths"):
        workspace.record_source_candidate(
            {
                "parts/Profile.py": "first",
                "source/parts/profile.py": "second",
            },
            metadata,
        )


def test_failed_candidate_is_retained_and_never_moves_source_head(tmp_path: Path) -> None:
    workspace = _create(tmp_path)
    failed = workspace.record_source_candidate(
        {"source/parts/profile.py": "def broken(:\n"},
        _passing_metadata(
            compile=ValidationOutcome.FAIL,
            execution=ValidationOutcome.NOT_RUN,
            tests=ValidationOutcome.NOT_RUN,
            artifacts=ValidationOutcome.NOT_RUN,
            evidence=ValidationOutcome.NOT_RUN,
            diagnostics=("SyntaxError: invalid syntax",),
            failure_classification="syntax_error",
        ),
    )

    assert failed.disposition is CandidateDisposition.FAILED
    assert workspace.accepted_source_revision is None
    assert not (workspace.root / "source" / "parts" / "profile.py").exists()
    retained = (
        workspace.root
        / "candidates"
        / "failed"
        / failed.revision_id
        / "files"
        / "parts"
        / "profile.py"
    )
    assert retained.read_text() == "def broken(:\n"
    with pytest.raises(WorkspaceError, match="only a proposed"):
        workspace.accept_source_candidate(
            failed.revision_id,
            evidence_ids=("evidence-placeholder",),
        )

    reopened = GeneratedEngineeringWorkspace.open(workspace.root)
    assert reopened.accepted_source_revision is None
    assert retained.is_file()


def test_successful_repair_can_descend_from_failed_candidate_without_erasing_it(
    tmp_path: Path,
) -> None:
    workspace = _create(tmp_path)
    failed = workspace.record_source_candidate(
        {"parts/profile.py": "def broken(:\n"},
        _passing_metadata(
            compile=ValidationOutcome.FAIL,
            execution=ValidationOutcome.NOT_RUN,
            tests=ValidationOutcome.NOT_RUN,
            artifacts=ValidationOutcome.NOT_RUN,
            evidence=ValidationOutcome.NOT_RUN,
            failure_classification="syntax_error",
        ),
    )
    repaired = workspace.record_source_candidate(
        {"parts/profile.py": "def area(width, height):\n    return width * height\n"},
        _passing_metadata(
            prompt_identity="compiler-repair",
            purpose="repair the syntax diagnostic only",
            diagnostics=("SyntaxError: invalid syntax",),
            parent_revision_id=failed.revision_id,
            preserve_requirements=("REQ-ENVELOPE-001",),
        ),
    )

    assert repaired.parent_revision_id == failed.revision_id
    assert workspace.accepted_source_revision is None
    _accept_with_evidence(
        workspace,
        revision_id=repaired.revision_id,
        source_content_hash=repaired.source_content_hash,
    )

    assert workspace.accepted_source_revision == repaired.revision_id
    assert (
        workspace.root / "source" / "parts" / "profile.py"
    ).read_text().startswith("def area")
    assert (
        workspace.root / "candidates" / "failed" / failed.revision_id
    ).is_dir()


def test_only_explicit_acceptance_materializes_head_and_supersedes_prior_head(
    tmp_path: Path,
) -> None:
    workspace = _create(tmp_path)
    first = workspace.record_source_candidate(
        {"parts/profile.py": "PROFILE_VERSION = 1\n"},
        _passing_metadata(),
    )

    assert first.disposition is CandidateDisposition.PROPOSED
    assert workspace.accepted_source_revision is None
    assert not (workspace.root / "source" / "parts" / "profile.py").exists()

    accepted_first = _accept_with_evidence(
        workspace,
        revision_id=first.revision_id,
        source_content_hash=first.source_content_hash,
    )
    assert accepted_first.disposition is CandidateDisposition.ACCEPTED
    assert workspace.accepted_source_revision == first.revision_id
    first_hash = workspace.manifest.root_content_hash

    second = workspace.record_source_candidate(
        {
            "parts/profile.py": "PROFILE_VERSION = 2\n",
            "calculations/area.py": "def area(a, b):\n    return a * b\n",
        },
        _passing_metadata(
            prompt_identity="dimensional-repair",
            purpose="repair a measured envelope while preserving prior requirements",
            preserve_requirements=("REQ-ENVELOPE-001",),
            timestamp="2026-07-25T12:03:00Z",
        ),
    )
    assert second.base_accepted_revision == first.revision_id
    assert workspace.accepted_source_revision == first.revision_id
    assert (workspace.root / "source" / "parts" / "profile.py").read_text().endswith("1\n")

    accepted_second = _accept_with_evidence(
        workspace,
        revision_id=second.revision_id,
        source_content_hash=second.source_content_hash,
        evidence_at="2026-07-25T12:04:00Z",
        accepted_at="2026-07-25T12:04:30Z",
    )
    assert accepted_second.disposition is CandidateDisposition.ACCEPTED
    assert workspace.accepted_source_revision == second.revision_id
    assert (workspace.root / "source" / "parts" / "profile.py").read_text().endswith("2\n")
    assert (workspace.root / "source" / "calculations" / "area.py").is_file()
    assert (
        workspace.root / "candidates" / "superseded" / first.revision_id
    ).is_dir()
    assert workspace.manifest.root_content_hash != first_hash


def test_evidence_is_requirement_and_revision_bound_for_acceptance(tmp_path: Path) -> None:
    workspace = _create(tmp_path)
    candidate = workspace.record_source_candidate(
        {"parts/profile.py": "PROFILE = (10.0, 20.0)\n"},
        _passing_metadata(),
    )
    _record_fixture_artifact(
        workspace,
        "measurement-report",
        recorded_at=EVIDENCE_AT,
    )
    evidence = workspace.record_evidence(
        EvidenceRecord(
            evidence_type="dimensional_measurement",
            producer="contained-measurement-adapter",
            tool="fixture-measurer",
            tool_version="1.0.0",
            method="axis-aligned bounding-box measurement",
            requirement_ids=("REQ-ENVELOPE-001",),
            revision_id=candidate.revision_id,
            status=EvidenceStatus.PASS,
            input_hashes={"source": candidate.source_content_hash},
            output_hashes={"measurement-report": PAYLOAD_HASH},
            units="mm",
            payload={"measured": 20.0, "required": 20.0, "tolerance": 0.1},
            timestamp=EVIDENCE_AT,
        )
    )

    assert evidence.evidence_id is not None
    accepted = workspace.accept_source_candidate(
        candidate.revision_id,
        evidence_ids=(evidence.evidence_id,),
        accepted_at=ACCEPTED_AT,
    )
    assert accepted.accepted_evidence_ids == (evidence.evidence_id,)
    assert workspace.export_manifest()["accepted_evidence_ids"] == [evidence.evidence_id]

    reopened = GeneratedEngineeringWorkspace.open(workspace.root)
    assert reopened.accepted_source_record is not None
    assert reopened.accepted_source_record.accepted_evidence_ids == (evidence.evidence_id,)

    next_candidate = reopened.record_source_candidate(
        {"parts/profile.py": "PROFILE = (11.0, 20.0)\n"},
        _passing_metadata(timestamp="2026-07-25T12:03:00Z"),
    )
    with pytest.raises(WorkspaceError, match="different revision"):
        reopened.accept_source_candidate(
            next_candidate.revision_id,
            evidence_ids=(evidence.evidence_id,),
        )


def test_acceptance_requires_nonempty_passing_hash_bound_evidence(
    tmp_path: Path,
) -> None:
    workspace = _create(tmp_path)
    candidate = workspace.record_source_candidate(
        {"parts/profile.py": "PROFILE = (10.0, 20.0)\n"},
        _passing_metadata(),
    )

    with pytest.raises(WorkspaceError, match="evidence_ids must not be empty"):
        workspace.accept_source_candidate(candidate.revision_id)
    with pytest.raises(WorkspaceError, match="at least one output hash"):
        workspace.record_evidence(
            EvidenceRecord(
                evidence_type="calculation",
                producer="contained-test-adapter",
                tool="fixture-calculator",
                tool_version="1.0.0",
                method="deterministic calculation",
                requirement_ids=("REQ-ENVELOPE-001",),
                revision_id=candidate.revision_id,
                status=EvidenceStatus.PASS,
                timestamp=EVIDENCE_AT,
            )
        )

    _record_fixture_artifact(
        workspace,
        "calculation-report",
        recorded_at=EVIDENCE_AT,
    )
    failing = workspace.record_evidence(
        EvidenceRecord(
            evidence_type="calculation",
            producer="contained-test-adapter",
            tool="fixture-calculator",
            tool_version="1.0.0",
            method="deterministic calculation",
            requirement_ids=("REQ-ENVELOPE-001",),
            revision_id=candidate.revision_id,
            status=EvidenceStatus.FAIL,
            output_hashes={"calculation-report": PAYLOAD_HASH},
            timestamp=EVIDENCE_AT,
        )
    )
    assert failing.evidence_id is not None
    with pytest.raises(WorkspaceError, match="only passing evidence"):
        workspace.accept_source_candidate(
            candidate.revision_id,
            evidence_ids=(failing.evidence_id,),
            accepted_at=ACCEPTED_AT,
        )

    assert workspace.accepted_source_revision is None
    assert not (workspace.root / "source" / "parts" / "profile.py").exists()


def test_mutation_timestamps_never_move_before_workspace_history(tmp_path: Path) -> None:
    workspace = _create(tmp_path)
    with pytest.raises(WorkspaceError, match="workspace creation"):
        workspace.record_source_candidate(
            {"parts/stale.py": "VALUE = 0\n"},
            _passing_metadata(timestamp="2026-07-25T11:59:59Z"),
        )

    candidate = workspace.record_source_candidate(
        {"parts/profile.py": "VALUE = 1\n"},
        _passing_metadata(),
    )
    with pytest.raises(WorkspaceError, match="last_modified_at"):
        _record_passing_evidence(
            workspace,
            revision_id=candidate.revision_id,
            source_content_hash=candidate.source_content_hash,
            timestamp="2026-07-25T12:00:30Z",
        )

    evidence = _record_passing_evidence(
        workspace,
        revision_id=candidate.revision_id,
        source_content_hash=candidate.source_content_hash,
    )
    assert evidence.evidence_id is not None
    with pytest.raises(WorkspaceError, match="last_modified_at"):
        workspace.accept_source_candidate(
            candidate.revision_id,
            evidence_ids=(evidence.evidence_id,),
            accepted_at="2026-07-25T12:01:30Z",
        )

    workspace.accept_source_candidate(
        candidate.revision_id,
        evidence_ids=(evidence.evidence_id,),
        accepted_at=ACCEPTED_AT,
    )
    with pytest.raises(WorkspaceError, match="last_modified_at"):
        workspace.write_checkpoint(
            CheckpointRecord(
                source_revision_id=candidate.revision_id,
                timestamp=CANDIDATE_AT,
            )
        )
    with pytest.raises(WorkspaceError, match="last_modified_at"):
        workspace.record_source_candidate(
            {"parts/profile.py": "VALUE = 2\n"},
            _passing_metadata(timestamp=EVIDENCE_AT),
        )

    reopened = GeneratedEngineeringWorkspace.open(workspace.root)
    assert reopened.manifest.last_modified_at == ACCEPTED_AT
    assert reopened.accepted_source_revision == candidate.revision_id


@pytest.mark.parametrize(
    "control_path",
    ("workspace.json", "lock.json", "exports/manifest.json"),
)
@pytest.mark.parametrize("fault_position", ("before", "after"))
def test_interrupted_control_generation_recovers_to_complete_old_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    control_path: str,
    fault_position: str,
) -> None:
    class SimulatedProcessCrash(RuntimeError):
        pass

    workspace = _create(tmp_path)
    original_write = workspace._write_atomic
    faulted = False

    def fault_injected_write(path: Path, data: bytes) -> None:
        nonlocal faulted
        relative = path.relative_to(workspace.root).as_posix()
        should_fault = not faulted and relative == control_path
        if should_fault and fault_position == "before":
            faulted = True
            raise SimulatedProcessCrash(control_path)
        original_write(path, data)
        if should_fault:
            faulted = True
            raise SimulatedProcessCrash(control_path)

    monkeypatch.setattr(workspace, "_write_atomic", fault_injected_write)
    with pytest.raises(SimulatedProcessCrash):
        workspace.record_source_candidate(
            {"parts/profile.py": "VALUE = 1\n"},
            _passing_metadata(),
        )
    assert faulted
    assert (workspace.root / workspace_module._PENDING_COMMIT_PATH).is_file()
    assert (workspace.root / workspace_module._OPERATION_INTENT_PATH).is_file()

    monkeypatch.setattr(workspace, "_write_atomic", original_write)
    reopened = GeneratedEngineeringWorkspace.open(workspace.root)

    assert reopened.manifest.source_revision_count == 0
    assert reopened.accepted_source_revision is None
    assert reopened.verify() == reopened.manifest.root_content_hash
    assert not (workspace.root / workspace_module._PENDING_COMMIT_PATH).exists()
    assert not (workspace.root / workspace_module._OPERATION_DIRECTORY).exists()
    assert not list((workspace.root / "candidates" / "proposed").iterdir())


@pytest.mark.parametrize(
    "control_path",
    ("workspace.json", "lock.json", "exports/manifest.json"),
)
def test_interrupted_acceptance_recovers_prior_candidate_and_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    control_path: str,
) -> None:
    class SimulatedProcessCrash(RuntimeError):
        pass

    workspace = _create(tmp_path)
    candidate = workspace.record_source_candidate(
        {"parts/profile.py": "VALUE = 1\n"},
        _passing_metadata(),
    )
    evidence = _record_passing_evidence(
        workspace,
        revision_id=candidate.revision_id,
        source_content_hash=candidate.source_content_hash,
    )
    assert evidence.evidence_id is not None
    original_write = workspace._write_atomic
    faulted = False

    def fault_injected_write(path: Path, data: bytes) -> None:
        nonlocal faulted
        original_write(path, data)
        if (
            not faulted
            and path.relative_to(workspace.root).as_posix() == control_path
        ):
            faulted = True
            raise SimulatedProcessCrash(control_path)

    monkeypatch.setattr(workspace, "_write_atomic", fault_injected_write)
    with pytest.raises(SimulatedProcessCrash):
        workspace.accept_source_candidate(
            candidate.revision_id,
            evidence_ids=(evidence.evidence_id,),
            accepted_at=ACCEPTED_AT,
        )
    assert faulted

    monkeypatch.setattr(workspace, "_write_atomic", original_write)
    reopened = GeneratedEngineeringWorkspace.open(workspace.root)

    assert reopened.accepted_source_revision is None
    assert not (workspace.root / "source" / "parts" / "profile.py").exists()
    export = reopened.export_manifest()
    assert export["accepted_source_revision"] is None
    assert export["accepted_evidence_ids"] == []
    assert not (workspace.root / workspace_module._PENDING_COMMIT_PATH).exists()
    assert (
        workspace.root / "candidates" / "proposed" / candidate.revision_id
    ).is_dir()


@pytest.mark.parametrize("fault_target", ("snapshot", "intent"))
def test_fault_before_durable_operation_intent_leaves_old_workspace_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault_target: str,
) -> None:
    class SimulatedProcessCrash(RuntimeError):
        pass

    workspace = _create(tmp_path)
    old_hash = workspace.verify()
    original_write = workspace._write_atomic
    faulted = False

    def fault_injected_write(path: Path, data: bytes) -> None:
        nonlocal faulted
        relative = path.relative_to(workspace.root).as_posix()
        is_snapshot = relative.startswith(
            f"{workspace_module._OPERATION_SNAPSHOT_PATH}/"
        )
        is_intent = relative == workspace_module._OPERATION_INTENT_PATH
        if not faulted and (
            (fault_target == "snapshot" and is_snapshot)
            or (fault_target == "intent" and is_intent)
        ):
            faulted = True
            raise SimulatedProcessCrash(fault_target)
        original_write(path, data)

    monkeypatch.setattr(workspace, "_write_atomic", fault_injected_write)
    with pytest.raises(SimulatedProcessCrash):
        workspace.record_source_candidate(
            {"parts/profile.py": "VALUE = 1\n"},
            _passing_metadata(),
        )
    assert faulted

    reopened = GeneratedEngineeringWorkspace.open(workspace.root)
    assert reopened.verify() == old_hash
    assert reopened.manifest.source_revision_count == 0
    assert not (workspace.root / workspace_module._OPERATION_DIRECTORY).exists()


def test_intent_is_synced_before_candidate_mutation_and_rename_fault_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SimulatedProcessCrash(RuntimeError):
        pass

    workspace = _create(tmp_path)
    old_hash = workspace.verify()
    original_mkdir = workspace._mkdir_durable
    synced: list[Path] = []
    original_fsync = workspace._fsync_directory

    def tracking_fsync(path: Path) -> None:
        synced.append(path)
        original_fsync(path)

    def crash_at_candidate_directory(path: Path) -> None:
        try:
            relative = path.relative_to(workspace.root).as_posix()
        except ValueError:
            relative = ""
        if relative.startswith("candidates/proposed/revision-"):
            assert (workspace.root / workspace_module._OPERATION_INTENT_PATH).is_file()
            assert workspace.root in synced
            assert workspace.root / workspace_module._OPERATION_DIRECTORY in synced
            raise SimulatedProcessCrash("candidate directory")
        original_mkdir(path)

    monkeypatch.setattr(workspace, "_fsync_directory", tracking_fsync)
    monkeypatch.setattr(workspace, "_mkdir_durable", crash_at_candidate_directory)
    with pytest.raises(SimulatedProcessCrash):
        workspace.record_source_candidate(
            {"parts/profile.py": "VALUE = 1\n"},
            _passing_metadata(),
        )
    reopened = GeneratedEngineeringWorkspace.open(workspace.root)
    assert reopened.verify() == old_hash
    assert reopened.manifest.source_revision_count == 0

    candidate = reopened.record_source_candidate(
        {"parts/profile.py": "VALUE = 1\n"},
        _passing_metadata(),
    )
    evidence = _record_passing_evidence(
        reopened,
        revision_id=candidate.revision_id,
        source_content_hash=candidate.source_content_hash,
    )
    assert evidence.evidence_id is not None
    pre_accept_hash = reopened.verify()
    original_replace = reopened._replace_durable
    rename_synced: list[Path] = []
    original_reopen_fsync = reopened._fsync_directory

    def tracking_reopen_fsync(path: Path) -> None:
        rename_synced.append(path)
        original_reopen_fsync(path)

    def crash_after_candidate_rename(source: Path, target: Path) -> None:
        original_replace(source, target)
        if source.parent == reopened.root / "candidates" / "proposed":
            raise SimulatedProcessCrash("candidate rename")

    monkeypatch.setattr(reopened, "_fsync_directory", tracking_reopen_fsync)
    monkeypatch.setattr(reopened, "_replace_durable", crash_after_candidate_rename)
    with pytest.raises(SimulatedProcessCrash):
        reopened.accept_source_candidate(
            candidate.revision_id,
            evidence_ids=(evidence.evidence_id,),
            accepted_at=ACCEPTED_AT,
        )
    assert reopened.root / "candidates" / "proposed" in rename_synced
    assert reopened.root / "candidates" / "accepted" in rename_synced

    recovered = GeneratedEngineeringWorkspace.open(reopened.root)
    assert recovered.verify() == pre_accept_hash
    assert recovered.accepted_source_revision is None
    assert (
        recovered.root / "candidates" / "proposed" / candidate.revision_id
    ).is_dir()


@pytest.mark.parametrize(
    ("operation", "mutated_path"),
    (
        ("record-evidence", "evidence/records/"),
        ("write-checkpoint", "checkpoints/checkpoint-"),
        ("record-artifact", "artifacts/content/"),
    ),
)
def test_fault_after_first_governed_file_write_restores_exact_old_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    mutated_path: str,
) -> None:
    class SimulatedProcessCrash(RuntimeError):
        pass

    workspace = _create(tmp_path)
    candidate = workspace.record_source_candidate(
        {"parts/profile.py": "VALUE = 1\n"},
        _passing_metadata(),
    )
    if operation in {"record-evidence", "write-checkpoint"}:
        _record_fixture_artifact(
            workspace,
            "operation-report",
            recorded_at=EVIDENCE_AT,
        )
    if operation == "write-checkpoint":
        evidence = workspace.record_evidence(
            EvidenceRecord(
                evidence_type="calculation",
                producer="fixture",
                tool="fixture",
                tool_version="1",
                method="deterministic",
                requirement_ids=("REQ-ENVELOPE-001",),
                revision_id=candidate.revision_id,
                status=EvidenceStatus.PASS,
                output_hashes={"operation-report": PAYLOAD_HASH},
                timestamp=EVIDENCE_AT,
            )
        )
        assert evidence.evidence_id is not None
        workspace.accept_source_candidate(
            candidate.revision_id,
            evidence_ids=(evidence.evidence_id,),
            accepted_at=ACCEPTED_AT,
        )
    old_hash = workspace.verify()
    old_manifest = workspace.manifest.to_mapping()
    original_write = workspace._write_atomic
    faulted = False

    def crash_after_governed_write(path: Path, data: bytes) -> None:
        nonlocal faulted
        original_write(path, data)
        relative = path.relative_to(workspace.root).as_posix()
        if not faulted and relative.startswith(mutated_path):
            if operation == "write-checkpoint" and relative.endswith(
                "checkpoint-index.json"
            ):
                return
            faulted = True
            raise SimulatedProcessCrash(operation)

    monkeypatch.setattr(workspace, "_write_atomic", crash_after_governed_write)
    with pytest.raises(SimulatedProcessCrash):
        if operation == "record-evidence":
            workspace.record_evidence(
                EvidenceRecord(
                    evidence_type="calculation",
                    producer="fixture",
                    tool="fixture",
                    tool_version="1",
                    method="deterministic",
                    requirement_ids=("REQ-ENVELOPE-001",),
                    revision_id=candidate.revision_id,
                    status=EvidenceStatus.PASS,
                    output_hashes={"operation-report": PAYLOAD_HASH},
                    timestamp=EVIDENCE_AT,
                )
            )
        elif operation == "write-checkpoint":
            workspace.write_checkpoint(
                CheckpointRecord(
                    completed_nodes=("accepted",),
                    source_revision_id=candidate.revision_id,
                    timestamp=CHECKPOINT_AT,
                )
            )
        else:
            workspace.record_artifact(
                "new-artifact",
                b"new artifact bytes\n",
                recorded_at=CANDIDATE_AT,
            )
    assert faulted

    reopened = GeneratedEngineeringWorkspace.open(workspace.root)
    assert reopened.verify() == old_hash
    assert reopened.manifest.to_mapping() == old_manifest


def test_checkpoint_reopens_with_complete_resumable_state(tmp_path: Path) -> None:
    workspace = _create(tmp_path)
    candidate = workspace.record_source_candidate(
        {"assemblies/system.py": "COMPONENTS = ('body-a', 'body-b')\n"},
        _passing_metadata(),
    )
    _accept_with_evidence(
        workspace,
        revision_id=candidate.revision_id,
        source_content_hash=candidate.source_content_hash,
    )
    _record_fixture_artifact(
        workspace,
        "body-a",
        recorded_at=CHECKPOINT_AT,
    )
    plugin_manifest_hash = workspace.record_artifact(
        "project-operation-plugin-manifest",
        canonical_json_bytes(
            {
                "plugin_id": "project-operation-001",
                "version": "1.0.0",
            }
        ),
        artifact_type="project-plugin-manifest",
        media_type="application/json",
        recorded_at=CHECKPOINT_AT,
    ).sha256
    checkpoint = workspace.write_checkpoint(
        CheckpointRecord(
            completed_nodes=("calculate-envelope", "build-body-a"),
            source_revision_id=candidate.revision_id,
            artifact_hashes={"body-a": PAYLOAD_HASH},
            cache_state={"build-body-a": {"cache_key": "key-001", "valid": True}},
            pending_nodes=("build-body-b", "assemble-system"),
            blocked_nodes=("assemble-system-checks",),
            open_diagnostics=("body-b awaits a solver worker",),
            remaining_budgets={"model_calls": 3, "wall_seconds": 120},
            requirement_status={"REQ-ENVELOPE-001": "pass"},
            plugin_registrations=(
                {
                    "plugin_id": "project-operation-001",
                    "content_hash": plugin_manifest_hash,
                    "scope": "workspace",
                    "version": "1.0.0",
                },
            ),
            timestamp=CHECKPOINT_AT,
        )
    )

    assert checkpoint.checkpoint_id is not None
    reopened = GeneratedEngineeringWorkspace.open(workspace.root)
    loaded = reopened.load_checkpoint(checkpoint.checkpoint_id)

    assert loaded.to_mapping() == checkpoint.to_mapping()
    assert reopened.checkpoints == (checkpoint,)
    assert loaded.accepted_source_revision == candidate.revision_id
    assert loaded.pending_nodes == ("build-body-b", "assemble-system")
    assert loaded.plugin_registrations[0]["content_hash"] == plugin_manifest_hash


@pytest.mark.parametrize(
    "invalid",
    (
        {"completed_nodes": "node-a"},
        {"pending_nodes": {"node-a": True}},
        {"cache_state": {"node-a": ("tuple-is-not-json",)}},
        {"remaining_budgets": []},
        {"requirement_status": "pass"},
        {"plugin_registrations": "plugin-a"},
        {
            "plugin_registrations": (
                {
                    "plugin_id": "plugin-a",
                    "scope": "workspace",
                },
            )
        },
        {
            "plugin_registrations": (
                {
                    "plugin_id": "plugin-a",
                    "content_hash": PAYLOAD_HASH,
                    "scope": "workspace",
                    "unvalidated": True,
                },
            )
        },
    ),
)
def test_checkpoint_rejects_non_strict_container_and_plugin_shapes(
    tmp_path: Path,
    invalid: dict[str, object],
) -> None:
    workspace = _create(tmp_path)
    record = CheckpointRecord(timestamp=CREATED_AT, **invalid)  # type: ignore[arg-type]
    with pytest.raises(WorkspaceError):
        workspace.write_checkpoint(record)


def test_checkpoint_resume_rejects_stale_head_unless_explicitly_allowed(
    tmp_path: Path,
) -> None:
    workspace = _create(tmp_path)
    first = workspace.record_source_candidate(
        {"parts/profile.py": "VALUE = 1\n"},
        _passing_metadata(),
    )
    _accept_with_evidence(
        workspace,
        revision_id=first.revision_id,
        source_content_hash=first.source_content_hash,
    )
    checkpoint = workspace.write_checkpoint(
        CheckpointRecord(
            completed_nodes=("first-head",),
            source_revision_id=first.revision_id,
            timestamp=CHECKPOINT_AT,
        )
    )
    assert checkpoint.checkpoint_id is not None

    second = workspace.record_source_candidate(
        {"parts/profile.py": "VALUE = 2\n"},
        _passing_metadata(timestamp="2026-07-25T12:04:00Z"),
    )
    _accept_with_evidence(
        workspace,
        revision_id=second.revision_id,
        source_content_hash=second.source_content_hash,
        evidence_at="2026-07-25T12:05:00Z",
        accepted_at="2026-07-25T12:06:00Z",
    )

    reopened = GeneratedEngineeringWorkspace.open(workspace.root)
    with pytest.raises(WorkspaceError, match="stale"):
        reopened.load_checkpoint(checkpoint.checkpoint_id)
    restored = reopened.load_checkpoint(
        checkpoint.checkpoint_id,
        allow_stale=True,
    )
    assert restored.accepted_source_revision == first.revision_id


@pytest.mark.parametrize(
    ("forgery", "expected_error"),
    (
        ("unknown-accepted-head", "accepted source is not valid"),
        ("unpersisted-plugin", "plugin registration content is not persisted"),
    ),
)
def test_rehashed_checkpoint_cannot_forge_history_or_plugin_registration(
    tmp_path: Path,
    forgery: str,
    expected_error: str,
) -> None:
    workspace = _create(tmp_path, "checkpoint-forgery-source")
    candidate = workspace.record_source_candidate(
        {"parts/profile.py": "VALUE = 1\n"},
        _passing_metadata(),
    )
    _accept_with_evidence(
        workspace,
        revision_id=candidate.revision_id,
        source_content_hash=candidate.source_content_hash,
    )
    plugin_manifest_hash = workspace.record_artifact(
        "plugin-a-manifest",
        canonical_json_bytes({"plugin_id": "plugin-a"}),
        artifact_type="project-plugin-manifest",
        media_type="application/json",
        recorded_at=CHECKPOINT_AT,
    ).sha256
    checkpoint = workspace.write_checkpoint(
        CheckpointRecord(
            completed_nodes=("accepted",),
            source_revision_id=candidate.revision_id,
            plugin_registrations=(
                {
                    "plugin_id": "plugin-a",
                    "content_hash": plugin_manifest_hash,
                    "scope": "workspace",
                },
            ),
            timestamp=CHECKPOINT_AT,
        )
    )
    assert checkpoint.checkpoint_id is not None

    forged_root = tmp_path / forgery
    shutil.copytree(workspace.root, forged_root)
    forged = GeneratedEngineeringWorkspace.open(forged_root)
    old_checkpoint_path = (
        forged_root / "checkpoints" / f"{checkpoint.checkpoint_id}.json"
    )
    raw_checkpoint = json.loads(old_checkpoint_path.read_text())
    if forgery == "unknown-accepted-head":
        raw_checkpoint["accepted_source_revision"] = "revision-" + "f" * 24
    else:
        raw_checkpoint["plugin_registrations"][0]["content_hash"] = "f" * 64
    raw_checkpoint["checkpoint_id"] = None
    normalized = workspace_module._normalize_checkpoint(
        CheckpointRecord.from_mapping(raw_checkpoint),
        accepted_source_revision=raw_checkpoint["accepted_source_revision"],
        timestamp=raw_checkpoint["timestamp"],
    )
    assert normalized.checkpoint_id is not None
    old_checkpoint_path.unlink()
    new_checkpoint_path = (
        forged_root / "checkpoints" / f"{normalized.checkpoint_id}.json"
    )
    _rewrite_json(new_checkpoint_path, normalized.to_mapping())
    index_path = forged_root / "checkpoints" / "checkpoint-index.json"
    index = json.loads(index_path.read_text())
    index["records"] = [
        {
            "checkpoint_id": normalized.checkpoint_id,
            "path": f"checkpoints/{normalized.checkpoint_id}.json",
            "sha256": workspace_module._sha256(new_checkpoint_path.read_bytes()),
            "accepted_source_revision": normalized.accepted_source_revision,
            "source_revision_id": normalized.source_revision_id,
            "cancelled": normalized.cancelled,
        }
    ]
    _rewrite_json(index_path, index)
    forged = GeneratedEngineeringWorkspace.open(forged_root, verify=False)
    _rehash_workspace_without_semantic_validation(forged)

    with pytest.raises(WorkspaceError, match=expected_error):
        GeneratedEngineeringWorkspace.open(forged_root)


def test_export_is_canonical_deterministic_and_hash_bound(tmp_path: Path) -> None:
    workspace = _create(tmp_path)
    candidate = workspace.record_source_candidate(
        {"calculations/mass.py": "def mass(volume, density):\n    return volume * density\n"},
        _passing_metadata(),
    )
    _accept_with_evidence(
        workspace,
        revision_id=candidate.revision_id,
        source_content_hash=candidate.source_content_hash,
    )

    first = workspace.export_manifest()
    first_bytes = (workspace.root / "exports" / "manifest.json").read_bytes()
    second = workspace.export_manifest()
    second_bytes = (workspace.root / "exports" / "manifest.json").read_bytes()

    assert first == second
    assert first_bytes == second_bytes == canonical_json_bytes(first) + b"\n"
    body = dict(first)
    export_hash = body.pop("export_sha256")
    assert export_hash == workspace_module._hash_json(body)
    assert first["root_content_hash"] == workspace.manifest.root_content_hash
    assert first["accepted_source_content_hash"] == candidate.source_content_hash


def test_two_clean_rebuilds_from_saved_inputs_have_identical_root_hashes(
    tmp_path: Path,
) -> None:
    def build(name: str) -> tuple[GeneratedEngineeringWorkspace, str, str]:
        workspace = _create(tmp_path, name)
        step_hash = _record_fixture_artifact(
            workspace,
            "body-a-step",
            content=b"portable STEP fixture\n",
            recorded_at=CANDIDATE_AT,
        )
        stl_hash = _record_fixture_artifact(
            workspace,
            "body-a-stl",
            content=b"portable STL fixture\n",
            recorded_at=CANDIDATE_AT,
        )
        candidate = workspace.record_source_candidate(
            {
                "parts/body_a.py": "SIZE_MM = 25.4\n",
                "calculations/interface.py": (
                    "def clearance(target_mm, actual_mm):\n"
                    "    return target_mm - actual_mm\n"
                ),
            },
            _passing_metadata(
                artifact_hashes={
                    "body-a-step": step_hash,
                    "body-a-stl": stl_hash,
                }
            ),
        )
        report_hash = _record_fixture_artifact(
            workspace,
            "measurement-report",
            content=b"portable measurement report\n",
            recorded_at=EVIDENCE_AT,
        )
        evidence = workspace.record_evidence(
            EvidenceRecord(
                evidence_type="dimensional_measurement",
                producer="contained-measurement-adapter",
                tool="fixture-measurer",
                tool_version="1.0.0",
                method="canonical BREP measurement",
                requirement_ids=("REQ-ENVELOPE-001",),
                revision_id=candidate.revision_id,
                status=EvidenceStatus.PASS,
                input_hashes={"source": candidate.source_content_hash},
                output_hashes={"measurement-report": report_hash},
                units="mm",
                timestamp=EVIDENCE_AT,
            )
        )
        assert evidence.evidence_id is not None
        workspace.accept_source_candidate(
            candidate.revision_id,
            evidence_ids=(evidence.evidence_id,),
            accepted_at="2026-07-25T12:02:30Z",
        )
        workspace.write_checkpoint(
            CheckpointRecord(
                completed_nodes=("build-body-a",),
                source_revision_id=candidate.revision_id,
                artifact_hashes={"body-a-step": step_hash},
                requirement_status={"REQ-ENVELOPE-001": "pass"},
                timestamp=CHECKPOINT_AT,
            )
        )
        return (
            workspace,
            candidate.source_content_hash,
            workspace.manifest.root_content_hash,
        )

    first, first_source_hash, first_root_hash = build("clean-build-one")
    second, second_source_hash, second_root_hash = build("clean-build-two")

    assert first_source_hash == second_source_hash
    assert first_root_hash == second_root_hash
    assert first.export_manifest() == second.export_manifest()
    assert first.verify() == second.verify() == first_root_hash


def test_reopen_verifies_candidate_evidence_checkpoint_and_live_source_bytes(
    tmp_path: Path,
) -> None:
    workspace = _create(tmp_path)
    candidate = workspace.record_source_candidate(
        {"parts/profile.py": "VALUE = 1\n"},
        _passing_metadata(),
    )
    _record_fixture_artifact(
        workspace,
        "calculation-report",
        recorded_at=EVIDENCE_AT,
    )
    evidence = workspace.record_evidence(
        EvidenceRecord(
            evidence_type="calculation",
            producer="test",
            tool="deterministic-calculator",
            tool_version="1",
            method="pure function",
            requirement_ids=("REQ-ENVELOPE-001",),
            revision_id=candidate.revision_id,
            status=EvidenceStatus.PASS,
            output_hashes={"calculation-report": PAYLOAD_HASH},
            timestamp=EVIDENCE_AT,
        )
    )
    assert evidence.evidence_id is not None
    workspace.accept_source_candidate(
        candidate.revision_id,
        evidence_ids=(evidence.evidence_id,),
        accepted_at=ACCEPTED_AT,
    )
    workspace.write_checkpoint(
        CheckpointRecord(
            completed_nodes=("published-source",),
            source_revision_id=candidate.revision_id,
            timestamp=CHECKPOINT_AT,
        )
    )

    candidate_file = (
        workspace.root
        / "candidates"
        / "accepted"
        / candidate.revision_id
        / "files"
        / "parts"
        / "profile.py"
    )
    candidate_file.write_text("VALUE = 2\n")
    with pytest.raises(WorkspaceError, match="modified|hash"):
        GeneratedEngineeringWorkspace.open(workspace.root)


def test_workspace_publication_binds_rules_evidence_and_resets_on_new_acceptance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requirement_id = "requirement-envelope"
    unsupported_requirement_id = "requirement-engine-application"
    criterion_id = "criterion-envelope"
    source_content = b"publication source artifact\n"
    source_hash = hashlib.sha256(source_content).hexdigest()
    workspace = GeneratedEngineeringWorkspace.create(
        tmp_path / "publication-workspace",
        workspace_id="workspace-publication-001",
        project_id="project-publication-001",
        design_state={
            "schema": "test-publication-design-state/v1",
            "configurations": [],
            "requirements": [
                {
                    "id": requirement_id,
                    "statement": "The generated envelope must be verified.",
                    "evidence_rule": {
                        "accepted_evidence_types": [
                            "contained-geometry-verification"
                        ],
                        "allow_human_review": False,
                        "mandatory": True,
                        "required_configuration_ids": [],
                        "accepted_methods": [
                            "contained deterministic verification"
                        ],
                        "required_criterion_ids": [criterion_id],
                        "required_input_hashes": [source_hash],
                    },
                },
                {
                    "id": unsupported_requirement_id,
                    "statement": "The piston is for a single-cylinder engine.",
                    "evidence_rule": {
                        "accepted_evidence_types": [],
                        "allow_human_review": False,
                        "mandatory": True,
                        "required_configuration_ids": [],
                        "accepted_methods": [],
                        "required_criterion_ids": [],
                        "required_input_hashes": [source_hash],
                    },
                    "verification": {
                        "evidence_type": None,
                        "limitation": (
                            "application suitability cannot be established by "
                            "the available static geometry checks"
                        ),
                        "supported": False,
                        "verification_method": "unavailable application verification",
                    },
                },
            ],
        },
        toolchain={"revision": "tools-001"},
        prompt_versions={"initial": "1.0.0"},
        model_routes={"engineering_author": "gpt-oss-120b"},
        created_at=CREATED_AT,
    )
    recorded_source_hash = _record_fixture_artifact(
        workspace,
        "artifact-source",
        content=source_content,
        recorded_at=CREATED_AT,
    )
    assert recorded_source_hash == source_hash
    step_hash = _record_fixture_artifact(
        workspace,
        "artifact-step",
        content=b"publication STEP artifact\n",
        recorded_at=CREATED_AT,
    )
    artifact_hashes = {
        "artifact-source": source_hash,
        "artifact-step": step_hash,
    }
    revision = workspace.record_source_candidate(
        {"parts/profile.py": "VALUE = 1\n"},
        _passing_metadata(
            requirements_expected_to_change=(requirement_id,),
            artifact_hashes=artifact_hashes,
        ),
    )
    checks = {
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
    }
    stored_evidence = workspace.record_evidence(
        EvidenceRecord(
            evidence_type="contained-geometry-verification",
            producer="fixture-host",
            tool="fixture-verifier",
            tool_version="1.0.0",
            method="contained deterministic verification",
            requirement_ids=(requirement_id,),
            revision_id=revision.revision_id,
            status=EvidenceStatus.PASS,
            input_hashes={"source": source_hash},
            output_hashes={"artifact-step": step_hash},
            payload={
                "configuration_ids": [],
                "criterion_ids": [criterion_id],
                "publication_checks": {
                    name: status.value for name, status in checks.items()
                },
            },
            timestamp=EVIDENCE_AT,
        )
    )
    assert stored_evidence.evidence_id is not None
    accepted = workspace.accept_source_candidate(
        revision.revision_id,
        evidence_ids=(stored_evidence.evidence_id,),
        accepted_at=ACCEPTED_AT,
    )
    publication_evidence = PublicationEvidenceRecord(
        evidence_id=stored_evidence.evidence_id,
        evidence_type=stored_evidence.evidence_type,
        producer=stored_evidence.producer,
        producer_kind=EvidenceProducerKind.ENGINEERING_TOOL,
        tool_id=stored_evidence.tool,
        tool_version=stored_evidence.tool_version,
        input_hashes=(source_hash,),
        output_hashes=(step_hash,),
        units=None,
        method=stored_evidence.method,
        timestamp=stored_evidence.timestamp or "",
        requirement_ids=(requirement_id,),
        result=EvidenceResult.PASS,
        revision_id=accepted.revision_id,
        criterion_ids=(criterion_id,),
    )
    requirement_rule = RequirementEvidenceRule(
        requirement_id=requirement_id,
        accepted_evidence_types=("contained-geometry-verification",),
        accepted_methods=("contained deterministic verification",),
        required_input_hashes=(source_hash,),
        required_criterion_ids=(criterion_id,),
    )

    def publication_candidate(
        *,
        evidence: PublicationEvidenceRecord = publication_evidence,
        rule: RequirementEvidenceRule = requirement_rule,
    ) -> PublicationCandidate:
        return PublicationCandidate(
            candidate_id=(
                "candidate-"
                + accepted.revision_id.removeprefix("revision-")
            ),
            revision_id=accepted.revision_id,
            checks=checks,
            requirements=(rule,),
            evidence=(evidence,),
            artifact_hashes=artifact_hashes,
        )

    with pytest.raises(WorkspaceError, match="evidence binding"):
        workspace.publish_candidate(
            publication_candidate(
                evidence=replace(
                    publication_evidence,
                    evidence_type="solver-result",
                )
            ),
            requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
        )
    with pytest.raises(WorkspaceError, match="persisted design state"):
        workspace.publish_candidate(
            publication_candidate(
                rule=replace(
                    requirement_rule,
                    accepted_evidence_types=("solver-result",),
                )
            ),
            requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
        )
    unsupported_credit_rule = replace(
        requirement_rule,
        requirement_id=unsupported_requirement_id,
    )
    with pytest.raises(
        WorkspaceError,
        match=(
            "attempts to credit not-verifiable requirements: "
            "requirement-engine-application .*no evidence method exists"
        ),
    ):
        workspace.publish_candidate(
            replace(
                publication_candidate(),
                requirements=(requirement_rule, unsupported_credit_rule),
            ),
            requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
        )

    decision = workspace.publish_candidate(
        publication_candidate(),
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
        published_at=CHECKPOINT_AT,
    )
    assert decision.allowed is True
    assert decision.unverified_requirement_ids == (unsupported_requirement_id,)
    assert decision.advisory_reasons == (
        "requirement-not-verifiable:requirement-engine-application:"
        "no-evidence-method-exists",
    )
    assert workspace.manifest.publication_status == (
        PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS.value
    )
    assert workspace.manifest.reproducibility_status == "reproducible"
    publication_path = workspace.root / "exports" / "publication.json"
    assert publication_path.is_file()
    publication = json.loads(publication_path.read_text())
    assert [
        item["requirement_id"]
        for item in publication["candidate"]["requirements"]
    ] == [requirement_id]
    requirement_evidence = publication["decision"]["requirement_evidence"]
    assert requirement_evidence["fully_satisfied"] is False
    assert requirement_evidence["counts"] == {
        "not_attempted": 0,
        "not_verifiable": 1,
        "verified_correct": 1,
        "verified_wrong": 0,
    }
    assert requirement_evidence["credited_requirement_ids"] == [requirement_id]
    assert requirement_evidence["not_verifiable_requirement_ids"] == [
        unsupported_requirement_id
    ]
    unsupported_assertion = requirement_evidence["assertions"][1]
    assert unsupported_assertion == {
        "credited": False,
        "reason": (
            "no evidence method exists: application suitability cannot be "
            "established by the available static geometry checks"
        ),
        "requirement_id": unsupported_requirement_id,
        "status": "not_verifiable",
    }
    assert GeneratedEngineeringWorkspace.open(workspace.root).verify()

    missing_binding_root = tmp_path / "missing-publication-binding"
    shutil.copytree(workspace.root, missing_binding_root)
    missing_binding_path = (
        missing_binding_root / "exports" / "publication.json"
    )
    missing_binding = json.loads(missing_binding_path.read_text())
    missing_binding["candidate"]["requirements"][0].pop("accepted_methods")
    missing_binding_body = dict(missing_binding)
    missing_binding_body.pop("publication_sha256")
    missing_binding["publication_sha256"] = workspace_module._hash_json(
        missing_binding_body
    )
    _rewrite_json(missing_binding_path, missing_binding)
    missing_binding_workspace = GeneratedEngineeringWorkspace.open(
        missing_binding_root,
        verify=False,
    )
    _rehash_workspace_without_semantic_validation(missing_binding_workspace)
    with pytest.raises(WorkspaceError, match="invalid fields"):
        GeneratedEngineeringWorkspace.open(missing_binding_root)

    legacy_root = tmp_path / "legacy-publication"
    shutil.copytree(workspace.root, legacy_root)
    legacy_path = legacy_root / "exports" / "publication.json"
    legacy_record = json.loads(legacy_path.read_text())
    legacy_record["schema"] = workspace_module._LEGACY_PUBLICATION_SCHEMA
    for field_name in (
        "accepted_methods",
        "required_criterion_ids",
        "required_input_hashes",
    ):
        legacy_record["candidate"]["requirements"][0].pop(field_name)
    legacy_body = dict(legacy_record)
    legacy_body.pop("publication_sha256")
    legacy_record["publication_sha256"] = workspace_module._hash_json(
        legacy_body
    )
    _rewrite_json(legacy_path, legacy_record)
    legacy_manifest_path = legacy_root / "workspace.json"
    legacy_manifest = json.loads(legacy_manifest_path.read_text())
    legacy_design = legacy_manifest["design_state"]
    legacy_design_rule = legacy_design["requirements"][0]["evidence_rule"]
    for field_name in (
        "accepted_methods",
        "required_criterion_ids",
        "required_input_hashes",
    ):
        legacy_design_rule.pop(field_name)
    legacy_manifest["design_state_sha256"] = workspace_module._hash_json(
        legacy_design
    )
    _rewrite_json(legacy_manifest_path, legacy_manifest)
    _rewrite_json(legacy_root / "design" / "design-state.json", legacy_design)
    legacy_workspace = GeneratedEngineeringWorkspace.open(
        legacy_root,
        verify=False,
    )
    _rehash_workspace_without_semantic_validation(legacy_workspace)
    with pytest.raises(WorkspaceError, match="migration to draft"):
        GeneratedEngineeringWorkspace.open(legacy_root)
    interrupted_migration = GeneratedEngineeringWorkspace.open(
        legacy_root,
        verify=False,
    )
    original_migration_unlink = interrupted_migration._unlink_durable

    def interrupt_after_legacy_publication_unlink(
        path: Path,
        *,
        missing_ok: bool = False,
    ) -> None:
        original_migration_unlink(path, missing_ok=missing_ok)
        if path == legacy_path:
            raise RuntimeError("simulated interrupted legacy migration")

    monkeypatch.setattr(
        interrupted_migration,
        "_unlink_durable",
        interrupt_after_legacy_publication_unlink,
    )
    with pytest.raises(RuntimeError, match="interrupted legacy migration"):
        interrupted_migration.migrate_legacy_publication_to_draft(
            migrated_at="2026-07-25T12:04:00Z",
        )
    with pytest.raises(WorkspaceError, match="migration to draft"):
        GeneratedEngineeringWorkspace.open(legacy_root)

    migrated = GeneratedEngineeringWorkspace.open(
        legacy_root,
        verify=False,
    )
    migrated_root_hash = migrated.migrate_legacy_publication_to_draft(
        migrated_at="2026-07-25T12:04:00Z",
    )
    assert len(migrated_root_hash) == 64
    assert migrated.manifest.publication_status == "draft"
    assert migrated.manifest.reproducibility_status == "unverified"
    assert not legacy_path.exists()
    assert GeneratedEngineeringWorkspace.open(legacy_root).verify()

    forged_root = tmp_path / "forged-publication"
    shutil.copytree(workspace.root, forged_root)
    forged_publication_path = forged_root / "exports" / "publication.json"
    forged_publication = json.loads(forged_publication_path.read_text())
    forged_publication["decision"]["advisory_reasons"] = ["forged-advisory"]
    forged_body = dict(forged_publication)
    forged_body.pop("publication_sha256")
    forged_publication["publication_sha256"] = workspace_module._hash_json(
        forged_body
    )
    _rewrite_json(forged_publication_path, forged_publication)
    forged_workspace = GeneratedEngineeringWorkspace.open(
        forged_root,
        verify=False,
    )
    _rehash_workspace_without_semantic_validation(forged_workspace)
    with pytest.raises(WorkspaceError, match="decision does not recompute"):
        GeneratedEngineeringWorkspace.open(forged_root)

    missing_root = tmp_path / "missing-publication"
    shutil.copytree(workspace.root, missing_root)
    (missing_root / "exports" / "publication.json").unlink()
    missing_workspace = GeneratedEngineeringWorkspace.open(
        missing_root,
        verify=False,
    )
    _rehash_workspace_without_semantic_validation(missing_workspace)
    with pytest.raises(WorkspaceError, match="presence"):
        GeneratedEngineeringWorkspace.open(missing_root)

    next_revision = workspace.record_source_candidate(
        {"parts/profile.py": "VALUE = 2\n"},
        _passing_metadata(
            requirements_expected_to_change=(requirement_id,),
            artifact_hashes=artifact_hashes,
            timestamp="2026-07-25T12:04:00Z",
        ),
    )
    next_evidence = workspace.record_evidence(
        EvidenceRecord(
            evidence_type="contained-geometry-verification",
            producer="fixture-host",
            tool="fixture-verifier",
            tool_version="1.0.0",
            method="contained deterministic verification",
            requirement_ids=(requirement_id,),
            revision_id=next_revision.revision_id,
            status=EvidenceStatus.PASS,
            output_hashes={"artifact-step": step_hash},
            timestamp="2026-07-25T12:05:00Z",
        )
    )
    assert next_evidence.evidence_id is not None

    unlink_fault_root = tmp_path / "publication-unlink-fault"
    shutil.copytree(workspace.root, unlink_fault_root)
    unlink_fault_workspace = GeneratedEngineeringWorkspace.open(unlink_fault_root)
    pre_unlink_hash = unlink_fault_workspace.verify()
    original_unlink = unlink_fault_workspace._unlink_durable
    original_fsync = unlink_fault_workspace._fsync_directory
    synced_directories: list[Path] = []

    def tracking_fsync(path: Path) -> None:
        synced_directories.append(path)
        original_fsync(path)

    def crash_after_publication_unlink(
        path: Path,
        *,
        missing_ok: bool = False,
    ) -> None:
        original_unlink(path, missing_ok=missing_ok)
        if path == unlink_fault_root / "exports" / "publication.json":
            raise RuntimeError("simulated crash after publication unlink")

    monkeypatch.setattr(
        unlink_fault_workspace,
        "_fsync_directory",
        tracking_fsync,
    )
    monkeypatch.setattr(
        unlink_fault_workspace,
        "_unlink_durable",
        crash_after_publication_unlink,
    )
    with pytest.raises(RuntimeError, match="publication unlink"):
        unlink_fault_workspace.accept_source_candidate(
            next_revision.revision_id,
            evidence_ids=(next_evidence.evidence_id,),
            accepted_at="2026-07-25T12:06:00Z",
        )
    assert unlink_fault_root / "exports" in synced_directories
    recovered_publication = GeneratedEngineeringWorkspace.open(unlink_fault_root)
    assert recovered_publication.verify() == pre_unlink_hash
    assert recovered_publication.accepted_source_revision == accepted.revision_id
    assert (unlink_fault_root / "exports" / "publication.json").is_file()

    workspace.accept_source_candidate(
        next_revision.revision_id,
        evidence_ids=(next_evidence.evidence_id,),
        accepted_at="2026-07-25T12:06:00Z",
    )

    assert workspace.manifest.publication_status == "draft"
    assert workspace.manifest.reproducibility_status == "unverified"
    assert not (workspace.root / "exports" / "publication.json").exists()

    stale_publication_root = tmp_path / "draft-with-publication"
    shutil.copytree(workspace.root, stale_publication_root)
    _rewrite_json(
        stale_publication_root / "exports" / "publication.json",
        {
            "schema": workspace_module.PUBLICATION_SCHEMA,
            "candidate": {},
            "requested_status": "released",
            "decision": {},
            "published_at": CHECKPOINT_AT,
            "publication_sha256": "0" * 64,
        },
    )
    stale_workspace = GeneratedEngineeringWorkspace.open(
        stale_publication_root,
        verify=False,
    )
    _rehash_workspace_without_semantic_validation(stale_workspace)
    with pytest.raises(WorkspaceError, match="presence"):
        GeneratedEngineeringWorkspace.open(stale_publication_root)


def test_publication_refuses_a_candidate_that_omits_a_projected_requirement_rule(
    tmp_path: Path,
) -> None:
    """A DROPPED rule is a different failure from a modified one, and only one is covered.

    `test_workspace_publication_binds_rules_evidence_and_resets_on_new_acceptance`
    already pins two shapes: a rule whose accepted evidence types were CHANGED, and a
    rule ADDED for a not-verifiable requirement. Neither is omission, and the three are
    caught by different comparisons -- a changed or added rule is absent from the
    expected set under any test, while an omitted rule is still a SUBSET of it.

    Measured 2026-08-02: weakening `tuple(candidate.requirements) != tuple(expected_rules)`
    at generated_workspace.py:2797 to `not set(...) <= set(...)` left 247 passed, 1
    skipped, 0 failed. The equality ran on the happy path but nothing proved what it
    enforced, so a candidate that silently dropped a mandatory rule would publish as if
    complete. This is that missing case.

    It needs two supported requirements. A candidate carrying none is unconstructible --
    `PublicationCandidate` raises "candidate must declare at least one requirement rule"
    at publication.py:287 -- so total omission is already prevented by the contract and
    PARTIAL omission is the only reachable form.
    """

    kept_id = "requirement-envelope"
    dropped_id = "requirement-wall"
    kept_criterion = "criterion-envelope"
    dropped_criterion = "criterion-wall"
    evidence_type = "contained-geometry-verification"
    method = "contained deterministic verification"
    source_content = b"omission source artifact\n"
    source_hash = hashlib.sha256(source_content).hexdigest()

    def design_rule(criterion_id: str) -> dict[str, object]:
        return {
            "accepted_evidence_types": [evidence_type],
            "allow_human_review": False,
            "mandatory": True,
            "required_configuration_ids": [],
            "accepted_methods": [method],
            "required_criterion_ids": [criterion_id],
            "required_input_hashes": [source_hash],
        }

    workspace = GeneratedEngineeringWorkspace.create(
        tmp_path / "omission-workspace",
        workspace_id="workspace-omission-001",
        project_id="project-omission-001",
        design_state={
            "schema": "test-publication-design-state/v1",
            "configurations": [],
            "requirements": [
                {
                    "id": kept_id,
                    "statement": "The generated envelope must be verified.",
                    "evidence_rule": design_rule(kept_criterion),
                },
                {
                    "id": dropped_id,
                    "statement": "The minimum wall thickness must be verified.",
                    "evidence_rule": design_rule(dropped_criterion),
                },
            ],
        },
        toolchain={"revision": "tools-001"},
        prompt_versions={"initial": "1.0.0"},
        model_routes={"engineering_author": "gpt-oss-120b"},
        created_at=CREATED_AT,
    )
    recorded_source_hash = _record_fixture_artifact(
        workspace,
        "artifact-source",
        content=source_content,
        recorded_at=CREATED_AT,
    )
    assert recorded_source_hash == source_hash
    step_hash = _record_fixture_artifact(
        workspace,
        "artifact-step",
        content=b"omission STEP artifact\n",
        recorded_at=CREATED_AT,
    )
    artifact_hashes = {"artifact-source": source_hash, "artifact-step": step_hash}
    revision = workspace.record_source_candidate(
        {"parts/profile.py": "VALUE = 1\n"},
        _passing_metadata(
            requirements_expected_to_change=(kept_id, dropped_id),
            artifact_hashes=artifact_hashes,
        ),
    )
    checks = {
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
    }

    def record(requirement_id: str, criterion_id: str) -> EvidenceRecord:
        stored = workspace.record_evidence(
            EvidenceRecord(
                evidence_type=evidence_type,
                producer="fixture-host",
                tool="fixture-verifier",
                tool_version="1.0.0",
                method=method,
                requirement_ids=(requirement_id,),
                revision_id=revision.revision_id,
                status=EvidenceStatus.PASS,
                input_hashes={"source": source_hash},
                output_hashes={"artifact-step": step_hash},
                payload={
                    "configuration_ids": [],
                    "criterion_ids": [criterion_id],
                    "publication_checks": {
                        name: status.value for name, status in checks.items()
                    },
                },
                timestamp=EVIDENCE_AT,
            )
        )
        assert stored.evidence_id is not None
        return stored

    kept_evidence = record(kept_id, kept_criterion)
    dropped_evidence = record(dropped_id, dropped_criterion)
    accepted = workspace.accept_source_candidate(
        revision.revision_id,
        evidence_ids=(kept_evidence.evidence_id, dropped_evidence.evidence_id),
        accepted_at=ACCEPTED_AT,
    )

    def publication_evidence(
        stored: EvidenceRecord,
        requirement_id: str,
        criterion_id: str,
    ) -> PublicationEvidenceRecord:
        return PublicationEvidenceRecord(
            evidence_id=stored.evidence_id,
            evidence_type=stored.evidence_type,
            producer=stored.producer,
            producer_kind=EvidenceProducerKind.ENGINEERING_TOOL,
            tool_id=stored.tool,
            tool_version=stored.tool_version,
            input_hashes=(source_hash,),
            output_hashes=(step_hash,),
            units=None,
            method=stored.method,
            timestamp=stored.timestamp or "",
            requirement_ids=(requirement_id,),
            result=EvidenceResult.PASS,
            revision_id=accepted.revision_id,
            criterion_ids=(criterion_id,),
        )

    def rule(requirement_id: str, criterion_id: str) -> RequirementEvidenceRule:
        return RequirementEvidenceRule(
            requirement_id=requirement_id,
            accepted_evidence_types=(evidence_type,),
            accepted_methods=(method,),
            required_input_hashes=(source_hash,),
            required_criterion_ids=(criterion_id,),
        )

    candidate_id = "candidate-" + accepted.revision_id.removeprefix("revision-")

    # THE CASE UNDER TEST. Design state projects two credit-bearing rules; the
    # candidate carries one. The dropped requirement keeps its evidence out too, so
    # nothing here is internally inconsistent -- this is exactly the shape a host
    # produces when it decides mid-publication that a requirement earned no credit.
    with pytest.raises(WorkspaceError, match="persisted design state"):
        workspace.publish_candidate(
            PublicationCandidate(
                candidate_id=candidate_id,
                revision_id=accepted.revision_id,
                checks=checks,
                requirements=(rule(kept_id, kept_criterion),),
                evidence=(publication_evidence(kept_evidence, kept_id, kept_criterion),),
                artifact_hashes=artifact_hashes,
            ),
            requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
        )

    # Both rules present: the fixture itself must be capable of publishing, or the
    # refusal above would prove nothing about omission specifically.
    workspace.publish_candidate(
        PublicationCandidate(
            candidate_id=candidate_id,
            revision_id=accepted.revision_id,
            checks=checks,
            requirements=(rule(kept_id, kept_criterion), rule(dropped_id, dropped_criterion)),
            evidence=(
                publication_evidence(kept_evidence, kept_id, kept_criterion),
                publication_evidence(dropped_evidence, dropped_id, dropped_criterion),
            ),
            artifact_hashes=artifact_hashes,
        ),
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
    )
