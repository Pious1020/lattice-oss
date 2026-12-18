from __future__ import annotations

import ast
import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from engineering_workspaces.generated_workspace import (
    CandidateDisposition,
    CheckpointRecord,
    EvidenceRecord,
    GeneratedEngineeringWorkspace,
    SourceCandidateMetadata,
    SourceRevision,
    canonical_json_bytes,
)

REPOSITORY = Path(__file__).resolve().parents[3]
SAMPLES_ROOT = REPOSITORY / "examples" / "generated-engineering-workspaces"
SAMPLE_SCHEMA = "lattice.generated-engineering-sample/v1"
ARTIFACT_SCHEMA = "lattice.generated-engineering-sample-artifact/v1"
SAMPLE_PATHS = tuple(sorted(SAMPLES_ROOT.glob("*/sample.json")))


@dataclass(frozen=True, slots=True)
class MaterializedSample:
    workspace: GeneratedEngineeringWorkspace
    revisions: dict[str, SourceRevision]
    evidence_ids: dict[str, str]
    checkpoint_ids: dict[str, str]
    artifact_hashes: dict[str, str]


def _strict_json(path: Path) -> dict[str, Any]:
    def object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise AssertionError(f"{path} contains duplicate JSON key {key!r}")
            result[key] = value
        return result

    value = json.loads(path.read_bytes(), object_pairs_hook=object_pairs)
    assert isinstance(value, dict)
    assert value["schema"] == SAMPLE_SCHEMA
    return value


def _artifact_hashes(definition: dict[str, Any]) -> dict[str, str]:
    hashes: dict[str, str] = {}
    artifacts = definition["artifacts"]
    assert isinstance(artifacts, dict)
    for artifact_id, record in sorted(artifacts.items()):
        assert isinstance(artifact_id, str)
        assert isinstance(record, dict)
        assert record["schema"] == ARTIFACT_SCHEMA
        hashes[artifact_id] = hashlib.sha256(canonical_json_bytes(record)).hexdigest()
    return hashes


def _persist_artifacts(
    workspace: GeneratedEngineeringWorkspace,
    definition: dict[str, Any],
    *,
    recorded_at: str,
) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for artifact_id, record in sorted(definition["artifacts"].items()):
        persisted = workspace.record_artifact(
            artifact_id,
            canonical_json_bytes(record),
            artifact_type=record["kind"],
            media_type=record["media_type"],
            metadata={"sample_schema": record["schema"]},
            recorded_at=recorded_at,
        )
        hashes[artifact_id] = persisted.sha256
    assert hashes == _artifact_hashes(definition)
    return hashes


def _select_hashes(
    artifact_hashes: dict[str, str],
    artifact_ids: list[str],
) -> dict[str, str]:
    assert len(artifact_ids) == len(set(artifact_ids))
    return {artifact_id: artifact_hashes[artifact_id] for artifact_id in artifact_ids}


def _candidate_metadata(
    specification: dict[str, Any],
    *,
    artifact_hashes: dict[str, str],
    revisions: dict[str, SourceRevision],
) -> SourceCandidateMetadata:
    metadata = specification["metadata"]
    assert isinstance(metadata, dict)
    parent_name = metadata.get("parent_candidate")
    parent_revision_id = None
    if parent_name is not None:
        assert isinstance(parent_name, str)
        parent_revision_id = revisions[parent_name].revision_id
    return SourceCandidateMetadata(
        prompt_identity=metadata["prompt_identity"],
        prompt_version=metadata["prompt_version"],
        model_identity=metadata["model_identity"],
        purpose=metadata["purpose"],
        source_policy=metadata["source_policy"],
        compile=metadata["compile"],
        execution=metadata["execution"],
        tests=metadata["tests"],
        artifacts=metadata["artifacts"],
        evidence=metadata["evidence"],
        diagnostics=tuple(metadata.get("diagnostics", ())),
        requirements_expected_to_change=tuple(
            metadata.get("requirements_expected_to_change", ())
        ),
        preserve_requirements=tuple(metadata.get("preserve_requirements", ())),
        artifact_hashes=_select_hashes(
            artifact_hashes,
            metadata.get("artifact_ids", []),
        ),
        failure_classification=metadata.get("failure_classification"),
        cancelled=metadata.get("cancelled", False),
        parent_revision_id=parent_revision_id,
        timestamp=metadata["timestamp"],
    )


def _record_evidence(
    workspace: GeneratedEngineeringWorkspace,
    specification: dict[str, Any],
    *,
    revision: SourceRevision,
    artifact_hashes: dict[str, str],
) -> EvidenceRecord:
    input_hashes = {"source-revision": revision.source_content_hash}
    input_hashes.update(
        _select_hashes(artifact_hashes, specification.get("input_artifact_ids", []))
    )
    record = EvidenceRecord(
        evidence_type=specification["evidence_type"],
        producer=specification["producer"],
        tool=specification["tool"],
        tool_version=specification["tool_version"],
        method=specification["method"],
        requirement_ids=tuple(specification["requirement_ids"]),
        revision_id=revision.revision_id,
        status=specification["status"],
        input_hashes=input_hashes,
        output_hashes=_select_hashes(
            artifact_hashes,
            specification.get("output_artifact_ids", []),
        ),
        units=specification.get("units"),
        limitations=tuple(specification.get("limitations", ())),
        human_reviewed=specification.get("human_reviewed", False),
        payload=specification.get("payload", {}),
        timestamp=specification["timestamp"],
    )
    return workspace.record_evidence(record)


def _plugin_registrations(
    specifications: list[dict[str, Any]],
    *,
    artifact_hashes: dict[str, str],
) -> tuple[dict[str, Any], ...]:
    registrations: list[dict[str, Any]] = []
    for specification in specifications:
        registration = {
            key: value
            for key, value in specification.items()
            if key != "content_artifact_id"
        }
        registration["content_hash"] = artifact_hashes[
            specification["content_artifact_id"]
        ]
        registrations.append(registration)
    return tuple(registrations)


def materialize_sample(
    definition: dict[str, Any],
    root: Path,
) -> MaterializedSample:
    """Materialize one definition without a provider or generated-code execution."""

    workspace_specification = definition["workspace"]
    workspace = GeneratedEngineeringWorkspace.create(
        root,
        workspace_id=workspace_specification["workspace_id"],
        project_id=workspace_specification["project_id"],
        design_state=workspace_specification["design_state"],
        toolchain=workspace_specification["toolchain"],
        prompt_versions=workspace_specification["prompt_versions"],
        model_routes=workspace_specification["model_routes"],
        created_at=workspace_specification["created_at"],
    )
    artifact_hashes = _persist_artifacts(
        workspace,
        definition,
        recorded_at=workspace_specification["created_at"],
    )
    revisions: dict[str, SourceRevision] = {}
    evidence_ids: dict[str, str] = {}

    for candidate_specification in definition["candidates"]:
        candidate_name = candidate_specification["candidate_id"]
        revision = workspace.record_source_candidate(
            candidate_specification["files"],
            _candidate_metadata(
                candidate_specification,
                artifact_hashes=artifact_hashes,
                revisions=revisions,
            ),
        )
        revisions[candidate_name] = revision
        candidate_evidence: list[str] = []
        for evidence_specification in candidate_specification.get("evidence_records", []):
            evidence = _record_evidence(
                workspace,
                evidence_specification,
                revision=revision,
                artifact_hashes=artifact_hashes,
            )
            assert evidence.evidence_id is not None
            logical_id = evidence_specification["record_id"]
            evidence_ids[logical_id] = evidence.evidence_id
            candidate_evidence.append(evidence.evidence_id)
        if candidate_specification.get("accept", False):
            revisions[candidate_name] = workspace.accept_source_candidate(
                revision.revision_id,
                evidence_ids=tuple(candidate_evidence),
                accepted_at=candidate_specification["accepted_at"],
            )

    checkpoint_ids: dict[str, str] = {}
    for checkpoint_specification in definition.get("checkpoints", []):
        source_revision = revisions[checkpoint_specification["source_candidate"]]
        checkpoint = workspace.write_checkpoint(
            CheckpointRecord(
                completed_nodes=tuple(checkpoint_specification["completed_nodes"]),
                source_revision_id=source_revision.revision_id,
                artifact_hashes=_select_hashes(
                    artifact_hashes,
                    checkpoint_specification.get("artifact_ids", []),
                ),
                cache_state=checkpoint_specification.get("cache_state", {}),
                pending_nodes=tuple(checkpoint_specification.get("pending_nodes", ())),
                blocked_nodes=tuple(checkpoint_specification.get("blocked_nodes", ())),
                open_diagnostics=tuple(
                    checkpoint_specification.get("open_diagnostics", ())
                ),
                remaining_budgets=checkpoint_specification.get(
                    "remaining_budgets", {}
                ),
                requirement_status=checkpoint_specification.get(
                    "requirement_status", {}
                ),
                plugin_registrations=_plugin_registrations(
                    checkpoint_specification.get("plugin_registrations", []),
                    artifact_hashes=artifact_hashes,
                ),
                cancelled=checkpoint_specification.get("cancelled", False),
                timestamp=checkpoint_specification["timestamp"],
            )
        )
        assert checkpoint.checkpoint_id is not None
        checkpoint_ids[checkpoint_specification["checkpoint_name"]] = (
            checkpoint.checkpoint_id
        )

    root_hash = workspace.verify()
    reopened = GeneratedEngineeringWorkspace.open(root)
    assert reopened.verify() == root_hash
    for checkpoint_id in checkpoint_ids.values():
        assert reopened.load_checkpoint(checkpoint_id).checkpoint_id == checkpoint_id
    reopened.export_manifest()
    return MaterializedSample(
        workspace=reopened,
        revisions=revisions,
        evidence_ids=evidence_ids,
        checkpoint_ids=checkpoint_ids,
        artifact_hashes=artifact_hashes,
    )


@pytest.mark.parametrize("sample_path", SAMPLE_PATHS, ids=lambda path: path.parent.name)
def test_sample_materializes_twice_with_exact_expected_hashes(
    sample_path: Path,
    tmp_path: Path,
) -> None:
    definition = _strict_json(sample_path)
    expected = definition["expected"]
    first = materialize_sample(definition, tmp_path / "first")
    second = materialize_sample(definition, tmp_path / "second")

    accepted_name = definition["accepted_candidate"]
    first_accepted = first.revisions[accepted_name]
    second_accepted = second.revisions[accepted_name]
    first_export = first.workspace.export_manifest()
    second_export = second.workspace.export_manifest()

    assert first.workspace.verify() == second.workspace.verify()
    assert (
        first.workspace.manifest.root_content_hash
        == second.workspace.manifest.root_content_hash
        == expected["root_content_hash"]
    )
    assert first_accepted.revision_id == expected["accepted_source_revision"]
    assert second_accepted.revision_id == expected["accepted_source_revision"]
    assert (
        first_accepted.source_content_hash
        == second_accepted.source_content_hash
        == expected["accepted_source_content_hash"]
    )
    assert first.artifact_hashes == second.artifact_hashes
    assert set(first.artifact_hashes) == set(expected["important_artifact_hashes"])
    assert {
        artifact_id: first.artifact_hashes[artifact_id]
        for artifact_id in expected["important_artifact_hashes"]
    } == expected["important_artifact_hashes"]
    assert first.checkpoint_ids == second.checkpoint_ids == expected["checkpoint_ids"]
    first_failed = sorted(
        revision.revision_id
        for revision in first.revisions.values()
        if revision.disposition is CandidateDisposition.FAILED
    )
    second_failed = sorted(
        revision.revision_id
        for revision in second.revisions.values()
        if revision.disposition is CandidateDisposition.FAILED
    )
    assert first_failed == second_failed == expected["failed_source_revisions"]
    assert first_export == second_export
    assert (
        first_export["export_sha256"]
        == second_export["export_sha256"]
        == expected["export_sha256"]
    )
    assert (
        first_export["root_content_hash"]
        == first.workspace.manifest.root_content_hash
    )


def test_samples_are_compositional_inspectable_and_collectively_complete(
    tmp_path: Path,
) -> None:
    assert len(SAMPLE_PATHS) == 3
    definitions = {
        path.parent.name: _strict_json(path)
        for path in SAMPLE_PATHS
    }
    demonstrated = {
        capability
        for definition in definitions.values()
        for capability in definition["demonstrated_capabilities"]
    }
    assert {
        "multi-module-source",
        "pure-calculations",
        "multiple-named-bodies",
        "hierarchical-assembly",
        "named-interfaces",
        "import-provenance",
        "manufacturing-process",
        "dimensional-assertion",
        "visual-assertion",
        "interference-check",
        "project-local-plugin",
        "retained-failed-candidate",
        "minimal-successful-repair",
        "checkpoint-resume",
        "deterministic-export",
    } <= demonstrated

    calculations = definitions["multi-body-calculations"]["candidates"][0]["files"]
    calculation_modules = {
        path: source
        for path, source in calculations.items()
        if path.startswith("source/calculations/")
    }
    assert len(calculation_modules) >= 2
    for path, source in calculation_modules.items():
        tree = ast.parse(source, filename=path)
        assert any(isinstance(node, ast.FunctionDef) for node in ast.walk(tree))
        assert not any(
            isinstance(node, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal))
            for node in ast.walk(tree)
        )
    multi_body_state = definitions["multi-body-calculations"]["workspace"]["design_state"]
    assert len(multi_body_state["bodies"]) >= 2

    hierarchy_state = definitions["hierarchy-and-verification"]["workspace"][
        "design_state"
    ]
    assert hierarchy_state["assembly"]["children"][0]["children"]
    assert hierarchy_state["interfaces"]
    assert hierarchy_state["imported_references"]
    assert hierarchy_state["manufacturing_processes"]
    assertion_kinds = {
        assertion["kind"] for assertion in hierarchy_state["assertions"]
    }
    assert {"dimensional", "visual", "interference"} <= assertion_kinds

    plugin_definition = definitions["plugin-repair-and-resume"]
    plugin_sample = materialize_sample(plugin_definition, tmp_path / "plugin")
    failed = plugin_sample.revisions["policy-rejected"]
    repaired = plugin_sample.revisions["minimal-repair"]
    assert failed.disposition is CandidateDisposition.FAILED
    assert repaired.disposition is CandidateDisposition.ACCEPTED
    assert repaired.parent_revision_id == failed.revision_id
    assert set(repaired.changed_file_hashes) == {
        "source/plugins/profile_offset.py"
    }
    assert (
        plugin_sample.workspace.root
        / "candidates"
        / "failed"
        / failed.revision_id
    ).is_dir()
    assert (
        plugin_sample.workspace.root / "source" / "plugins" / "profile_offset.py"
    ).is_file()
    checkpoint_id = plugin_sample.checkpoint_ids["post-plugin-acceptance"]
    restored = GeneratedEngineeringWorkspace.open(
        plugin_sample.workspace.root
    ).load_checkpoint(checkpoint_id)
    assert restored.plugin_registrations
    assert restored.plugin_registrations[0]["scope"] == "workspace"
    assert plugin_sample.workspace.export_manifest()["export_sha256"]
    for artifact_id, artifact_definition in plugin_definition["artifacts"].items():
        assert plugin_sample.workspace.artifact_bytes(artifact_id) == canonical_json_bytes(
            artifact_definition
        )
        record = plugin_sample.workspace.artifact_record(artifact_id)
        assert record.sha256 == plugin_sample.artifact_hashes[artifact_id]
        assert record.media_type == artifact_definition["media_type"]

    copied_root = tmp_path / "plugin-portable-copy"
    shutil.copytree(plugin_sample.workspace.root, copied_root)
    copied = GeneratedEngineeringWorkspace.open(copied_root)
    assert copied.verify() == plugin_sample.workspace.verify()
    assert {
        record.artifact_id: copied.artifact_bytes(record.artifact_id)
        for record in copied.artifacts
    } == {
        artifact_id: canonical_json_bytes(artifact_definition)
        for artifact_id, artifact_definition in plugin_definition["artifacts"].items()
    }


def test_committed_samples_contain_no_binary_or_host_specific_content() -> None:
    for path in SAMPLES_ROOT.rglob("*"):
        if not path.is_file():
            continue
        assert path.suffix in {".json", ".md"}
        data = path.read_bytes()
        data.decode("utf-8")
        assert b"/Users/" not in data
        assert b"file://" not in data
