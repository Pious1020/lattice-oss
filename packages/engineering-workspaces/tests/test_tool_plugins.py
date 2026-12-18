from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType

import pytest

from engineering_workspaces.tool_plugins import (
    ToolPluginCandidate,
    ToolPluginEvidenceAuthority,
    ToolPluginEvidenceLedger,
    ToolPluginEvidenceWriter,
    ToolPluginError,
    ToolPluginManifest,
    ToolPluginRegistry,
    ToolPluginState,
)

_EVIDENCE_KEY = b"tool-plugin-test-evidence-key-v1"
_EVIDENCE_STAGES = (
    "source_policy",
    "compile",
    "adversarial_tests",
    "acceptance_tests",
)


def _hash(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"


def _canonical(value: object) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
        + b"\n"
    )


def _authority(
    *,
    gate_fingerprints: dict[str, str] | None = None,
) -> ToolPluginEvidenceAuthority:
    fingerprints = gate_fingerprints or {
        stage: _hash(f"fixture-gate:{stage}:v1".encode()) for stage in _EVIDENCE_STAGES
    }
    return ToolPluginEvidenceAuthority(
        _EVIDENCE_KEY,
        fingerprints,
        {
            stage: (
                f"{stage}.contract",
                f"{stage}.regression",
            )
            for stage in _EVIDENCE_STAGES
        },
    )


def _registry(
    root: Path,
    workspace_id: str = "workspace-one",
    run_id: str = "run-one",
    *,
    authority: ToolPluginEvidenceAuthority | None = None,
) -> ToolPluginRegistry:
    return ToolPluginRegistry(
        root,
        workspace_id,
        run_id,
        evidence_verifier=(authority or _authority()).verifier(),
    )


def _manifest_mapping(
    source: bytes,
    *,
    plugin_id: str = "project.measurement",
    version: str = "1.0.0",
) -> dict[str, object]:
    mapping: dict[str, object] = {
        "manifest_version": "1.0.0",
        "plugin_id": plugin_id,
        "version": version,
        "content_hash": "sha256:" + "0" * 64,
        "sdk_version": "1.0.0",
        "entry_points": {
            "measure": "source/plugins/measurement.py:measure",
        },
        "input_schemas": {
            "measure": {
                "type": "object",
                "properties": {"value": {"type": "number"}},
                "required": ["value"],
                "additionalProperties": False,
            }
        },
        "output_schemas": {
            "measure": {
                "type": "object",
                "properties": {"measurement": {"type": "number"}},
                "required": ["measurement"],
                "additionalProperties": False,
            }
        },
        "capabilities": ["inspection.measurement"],
        "permissions": ["workspace:read", "artifacts:write", "logs:write"],
        "resources": {
            "wall_time_seconds": 10,
            "cpu_time_seconds": 5,
            "memory_bytes": 64 * 1024 * 1024,
            "max_output_bytes": 1024 * 1024,
            "max_files": 16,
            "max_processes": 1,
        },
        "filesystem": {
            "read": ["source/plugins/**", "parameters/schema.json"],
            "write": ["artifacts/plugin-results/**", "logs/plugins/**"],
        },
        "network": {"required": False, "endpoints": []},
        "executables": [],
        "risks": ["The adapter is limited to the declared scalar measurement schema."],
        "determinism": {"deterministic": True, "seed_inputs": []},
        "artifact_types": ["measurement_report"],
        "tests": ["plugin.measurement.unit", "plugin.measurement.adversarial"],
        "limitations": ["No uncertainty propagation beyond supplied input precision."],
        "provenance": {
            "origin": "generated_project_local",
            "authoring_prompt": "prompt.initial.valid",
            "source": "model-proposed and host-verified",
        },
        "source_hashes": {"source/plugins/measurement.py": _hash(source)},
    }
    mapping["content_hash"] = ToolPluginManifest.compute_content_hash(mapping)
    return mapping


def _manifest(
    source: bytes,
    *,
    plugin_id: str = "project.measurement",
    version: str = "1.0.0",
    mutate: Callable[[dict[str, object]], None] | None = None,
) -> ToolPluginManifest:
    mapping = _manifest_mapping(source, plugin_id=plugin_id, version=version)
    if mutate is not None:
        mutate(mapping)
        mapping["content_hash"] = ToolPluginManifest.compute_content_hash(mapping)
    return ToolPluginManifest.from_mapping(mapping)


def _evidence(
    registry: ToolPluginRegistry,
    candidate: ToolPluginCandidate,
    *,
    failing: str | None = None,
) -> dict[str, object]:
    writer = _authority().writer(
        registry.root / "evidence",
        registry.workspace_id,
        registry.run_id,
    )
    evidence: dict[str, object] = {}
    predecessor_id: str | None = None
    for stage in _EVIDENCE_STAGES:
        failed = stage == failing
        checks = writer.expected_checks(candidate, stage)
        if stage == "source_policy":
            record = writer.record_source_policy(
                candidate,
                exit_code=1 if failed else 0,
                checks_run=checks,
                checks_failed=(checks[0],) if failed else (),
                diagnostics=(f"{stage} fixture failed",) if failed else (),
            )
        else:
            assert predecessor_id is not None
            record = writer.record_contained_run(
                candidate,
                stage,
                predecessor_id=predecessor_id,
                containment_backend="fixture-strong-containment",
                strong_untrusted=True,
                exit_code=1 if failed else 0,
                timed_out=False,
                checks_run=checks,
                checks_failed=(checks[0],) if failed else (),
                diagnostics=(f"{stage} fixture failed",) if failed else (),
            )
        evidence[stage] = record.record_id
        predecessor_id = record.record_id
        if failed:
            break
    return evidence


def _source_policy_record(
    writer: ToolPluginEvidenceWriter,
    candidate: ToolPluginCandidate,
) -> str:
    return writer.record_source_policy(
        candidate,
        exit_code=0,
        checks_run=("source_policy.contract", "source_policy.regression"),
    ).record_id


def test_plugin_acceptance_is_hash_workspace_and_run_scoped_and_persistent(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return {'measurement': payload['value']}\n"
    manifest = _manifest(source)
    root = tmp_path / "plugins"
    registry = _registry(root)

    proposed = registry.propose(manifest, {"source/plugins/measurement.py": source})
    assert proposed.state is ToolPluginState.PROPOSED
    evidence = _evidence(registry, proposed)
    accepted = registry.accept(manifest.content_hash, evidence)
    assert accepted.state is ToolPluginState.ACCEPTED_PROJECT
    adversarial_id = evidence["adversarial_tests"]
    assert isinstance(adversarial_id, str)
    expected_manifest_checks = tuple(
        f"manifest-test.{hashlib.sha256(test.encode()).hexdigest()}" for test in manifest.tests
    )
    assert registry.evidence_report(adversarial_id).expected_checks[-2:] == expected_manifest_checks
    assert registry.resolve(manifest.plugin_id, manifest.content_hash) == accepted

    restarted = _registry(root)
    assert restarted.resolve(manifest.plugin_id, manifest.content_hash).plugin_hash == (
        manifest.content_hash
    )
    other_workspace = _registry(root, "workspace-two")
    with pytest.raises(ToolPluginError, match="not registered in this scope"):
        other_workspace.resolve(manifest.plugin_id, manifest.content_hash)
    other_run = _registry(root, run_id="run-two")
    with pytest.raises(ToolPluginError, match="not registered in this scope"):
        other_run.resolve(manifest.plugin_id, manifest.content_hash)


def test_plugin_candidate_specific_plan_supports_manifest_maxima(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"

    def maximize_plan(mapping: dict[str, object]) -> None:
        mapping["tests"] = [f"plugin.boundary.test_{index}" for index in range(256)]
        mapping["capabilities"] = [f"inspection.boundary_{index}" for index in range(256)]

    manifest = _manifest(source, mutate=maximize_plan)
    registry = _registry(tmp_path / "plugins")
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    writer = _authority().writer(
        registry.root / "evidence",
        registry.workspace_id,
        registry.run_id,
    )

    assert len(writer.expected_checks(proposed, "acceptance_tests")) == 514
    accepted = registry.accept(
        manifest.content_hash,
        _evidence(registry, proposed),
    )
    assert accepted.state is ToolPluginState.ACCEPTED_PROJECT


def test_plugin_failed_evidence_is_retained_and_never_registered(tmp_path: Path) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    registry = _registry(tmp_path / "plugins")
    proposed = registry.propose(manifest, {"source/plugins/measurement.py": source})

    failed_evidence = _evidence(registry, proposed, failing="compile")
    failed = registry.accept(manifest.content_hash, failed_evidence)

    assert failed.state is ToolPluginState.COMPILE_FAILED
    assert len(failed.history) == 2
    assert list((tmp_path / "plugins").rglob("record.json"))
    assert list((tmp_path / "plugins").rglob("measurement.py"))
    with pytest.raises(ToolPluginError, match="not accepted"):
        registry.resolve(manifest.plugin_id, manifest.content_hash)
    with pytest.raises(ToolPluginError, match="only a proposed"):
        registry.accept(manifest.content_hash, failed_evidence)


def test_plugin_unavailable_containment_is_recorded_without_claiming_execution(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    authority = _authority()
    registry = _registry(tmp_path / "plugins", authority=authority)
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    writer = authority.writer(
        registry.root / "evidence",
        registry.workspace_id,
        registry.run_id,
    )
    source_policy_id = _source_policy_record(writer, proposed)
    compile_failure = writer.record_containment_failure(
        proposed,
        "compile",
        predecessor_id=source_policy_id,
        diagnostics=("strong containment was unavailable",),
    )

    failed = registry.accept(
        manifest.content_hash,
        {
            "source_policy": source_policy_id,
            "compile": compile_failure.record_id,
        },
    )

    assert failed.state is ToolPluginState.COMPILE_FAILED
    report = registry.evidence_report(compile_failure.record_id)
    assert not report.contained
    assert report.containment_backend is None
    assert not report.strong_untrusted


@pytest.mark.parametrize(
    "mutate, expected_reason",
    [
        (
            lambda value: value.update(
                {"permissions": [*value["permissions"], "package:install"]}  # type: ignore[index]
            ),
            "forbidden permissions",
        ),
        (
            lambda value: value.update(
                {"network": {"required": True, "endpoints": ["https://example.invalid"]}}
            ),
            "network access is forbidden",
        ),
        (
            lambda value: value.update(
                {
                    "executables": [
                        {
                            "name": "unapproved-tool",
                            "version": "1.0.0",
                            "sha256": _hash(b"unapproved"),
                        }
                    ]
                }
            ),
            "executable is not host-approved",
        ),
        (
            lambda value: value.update(
                {
                    "filesystem": {
                        "read": ["source/plugins/**"],
                        "write": ["source/plugins/**"],
                    }
                }
            ),
            "filesystem write scope is forbidden",
        ),
        (
            lambda value: value.update(
                {"determinism": {"deterministic": False, "seed_inputs": []}}
            ),
            "deterministic behavior",
        ),
        (
            lambda value: value.update(
                {
                    "provenance": {
                        "origin": "generated_project_local",
                        "authoring_prompt": "prompt.initial.valid",
                        "source": "self-approved trusted adapter",
                    }
                }
            ),
            "may not self-certify trust",
        ),
    ],
)
def test_plugin_forbidden_policy_is_rejected_and_persisted(
    tmp_path: Path,
    mutate: Callable[[dict[str, object]], None],
    expected_reason: str,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source, mutate=mutate)
    registry = _registry(tmp_path / "plugins")

    rejected = registry.propose(manifest, {"source/plugins/measurement.py": source})

    assert rejected.state is ToolPluginState.POLICY_REJECTED
    assert expected_reason in rejected.reason
    assert list((tmp_path / "plugins").rglob("record.json"))
    with pytest.raises(ToolPluginError, match="not accepted"):
        registry.resolve(manifest.plugin_id, manifest.content_hash)


def test_plugin_rejects_source_hash_mismatch_and_manifest_hash_mutation(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest_mapping = _manifest_mapping(source)
    mutated_mapping = deepcopy(manifest_mapping)
    mutated_mapping["version"] = "1.0.1"
    with pytest.raises(ToolPluginError, match="content hash mismatch"):
        ToolPluginManifest.from_mapping(mutated_mapping)

    manifest = ToolPluginManifest.from_mapping(manifest_mapping)
    registry = _registry(tmp_path / "plugins")
    rejected = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source + b"# changed\n"},
    )
    assert rejected.state is ToolPluginState.POLICY_REJECTED
    assert "source hashes" in rejected.reason


def test_plugin_registration_rechecks_persisted_source_hash(tmp_path: Path) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    registry = _registry(tmp_path / "plugins")
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    registry.accept(manifest.content_hash, _evidence(registry, proposed))
    stored_source = next((tmp_path / "plugins").rglob("measurement.py"))
    stored_source.write_bytes(source + b"# post-accept mutation\n")

    with pytest.raises(ToolPluginError, match="source hash binding failed"):
        registry.resolve(manifest.plugin_id, manifest.content_hash)


def test_plugin_acceptance_rejects_caller_authored_pass_maps_and_unknown_records(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    registry = _registry(tmp_path / "plugins")
    registry.propose(manifest, {"source/plugins/measurement.py": source})
    forged = {
        stage: {
            "passed": True,
            "producer": producer,
            "subject_hash": manifest.content_hash,
            "report_hash": _hash(f"forged:{stage}".encode()),
        }
        for stage, producer in {
            "source_policy": "lattice-source-policy",
            "compile": "lattice-contained-compiler",
            "adversarial_tests": "lattice-adversarial-runner",
            "acceptance_tests": "lattice-acceptance-runner",
        }.items()
    }
    with pytest.raises(ToolPluginError, match="record_id is invalid"):
        registry.accept(manifest.content_hash, forged)

    missing_id = "evidence-" + "0" * 64
    with pytest.raises(ToolPluginError, match="not registered in this evidence ledger"):
        registry.accept(
            manifest.content_hash,
            {stage: missing_id for stage in forged},
        )
    assert (
        registry.propose(manifest, {"source/plugins/measurement.py": source}).state
        is ToolPluginState.PROPOSED
    )


def test_plugin_evidence_rejects_cross_stage_plugin_and_mutated_candidate_replay(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    other = _manifest(source, plugin_id="project.other")
    registry = _registry(tmp_path / "plugins")
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    evidence = _evidence(registry, proposed)
    evidence["compile"] = evidence["source_policy"]
    with pytest.raises(ToolPluginError, match="another acceptance stage"):
        registry.accept(manifest.content_hash, evidence)

    writer = _authority().writer(
        registry.root / "evidence",
        registry.workspace_id,
        registry.run_id,
    )
    alternate_source_policy = writer.record_source_policy(
        proposed,
        exit_code=0,
        checks_run=("source_policy.contract", "source_policy.regression"),
        diagnostics=("non-failing policy warning",),
    )
    evidence = _evidence(registry, proposed)
    evidence["source_policy"] = alternate_source_policy.record_id
    with pytest.raises(ToolPluginError, match="does not continue"):
        registry.accept(manifest.content_hash, evidence)

    other_proposed = registry.propose(
        other,
        {"source/plugins/measurement.py": source},
    )
    with pytest.raises(ToolPluginError, match="another plugin hash"):
        registry.accept(manifest.content_hash, _evidence(registry, other_proposed))

    wrong_version = replace(
        proposed,
        manifest=replace(proposed.manifest, version="9.9.9"),
    )
    with pytest.raises(ToolPluginError, match="intact proposed candidate snapshot"):
        writer.record_contained_run(
            wrong_version,
            "compile",
            predecessor_id="evidence-" + "0" * 64,
            containment_backend="fixture-strong-containment",
            strong_untrusted=True,
            exit_code=0,
            timed_out=False,
            checks_run=("compile.contract", "compile.regression"),
        )

    wrong_source = {"source/plugins/measurement.py": _hash(b"other source")}
    with pytest.raises(ToolPluginError, match="intact proposed candidate snapshot"):
        writer.record_contained_run(
            replace(
                proposed,
                actual_source_hashes=MappingProxyType(wrong_source),
            ),
            "compile",
            predecessor_id="evidence-" + "0" * 64,
            containment_backend="fixture-strong-containment",
            strong_untrusted=True,
            exit_code=0,
            timed_out=False,
            checks_run=("compile.contract", "compile.regression"),
        )


def test_plugin_evidence_ledger_rejects_unsigned_and_cross_scope_report_bytes(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    authority = _authority()
    root = tmp_path / "plugins"
    registry = _registry(root, authority=authority)
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    writer = authority.writer(root / "evidence", "workspace-one", "run-one")
    predecessor_id = _source_policy_record(writer, proposed)
    valid = writer.record_contained_run(
        proposed,
        "compile",
        predecessor_id=predecessor_id,
        containment_backend="fixture-strong-containment",
        strong_untrusted=True,
        exit_code=0,
        timed_out=False,
        checks_run=("compile.contract", "compile.regression"),
    )
    ledger = ToolPluginEvidenceLedger(
        root / "evidence",
        "workspace-one",
        "run-one",
        verifier=authority.verifier(),
    )
    assert not hasattr(ledger, "record_contained_run")

    valid_path = (
        root
        / "evidence"
        / "workspace-one"
        / "run-one"
        / "reports"
        / f"{valid.record_id.removeprefix('evidence-')}.json"
    )
    forged = json.loads(valid_path.read_bytes())
    forged["execution"]["exit_code"] = 1
    forged_bytes = _canonical(forged)
    forged_id = f"evidence-{_hash(forged_bytes).removeprefix('sha256:')}"
    forged_path = valid_path.with_name(f"{forged_id.removeprefix('evidence-')}.json")
    forged_path.write_bytes(forged_bytes)
    os.chmod(forged_path, 0o400)
    with pytest.raises(ToolPluginError, match="attestation is invalid"):
        ledger.resolve(forged_id, candidate=proposed)

    other_registry = _registry(root, "workspace-two", authority=authority)
    other_proposed = other_registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    other_writer = authority.writer(
        root / "evidence",
        "workspace-two",
        "run-one",
    )
    other_predecessor_id = _source_policy_record(other_writer, other_proposed)
    cross_scope = other_writer.record_contained_run(
        other_proposed,
        "compile",
        predecessor_id=other_predecessor_id,
        containment_backend="fixture-strong-containment",
        strong_untrusted=True,
        exit_code=0,
        timed_out=False,
        checks_run=("compile.contract", "compile.regression"),
    )
    cross_scope_source = (
        root
        / "evidence"
        / "workspace-two"
        / "run-one"
        / "reports"
        / f"{cross_scope.record_id.removeprefix('evidence-')}.json"
    )
    cross_scope_target = valid_path.with_name(
        f"{cross_scope.record_id.removeprefix('evidence-')}.json"
    )
    cross_scope_target.write_bytes(cross_scope_source.read_bytes())
    os.chmod(cross_scope_target, 0o400)
    with pytest.raises(ToolPluginError, match="scope binding is invalid"):
        ledger.resolve(cross_scope.record_id, candidate=proposed)


def test_plugin_failed_policy_evidence_stops_before_downstream_gates(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    registry = _registry(tmp_path / "plugins")
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    evidence = _evidence(registry, proposed, failing="source_policy")

    assert set(evidence) == {"source_policy"}
    rejected = registry.accept(manifest.content_hash, evidence)
    assert rejected.state is ToolPluginState.POLICY_REJECTED
    assert set(rejected.evidence) == {"source_policy"}


def test_plugin_evidence_writer_recovers_an_interrupted_partial_report(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    authority = _authority()
    root = tmp_path / "plugins"
    registry = _registry(root, authority=authority)
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    writer = authority.writer(root / "evidence", "workspace-one", "run-one")
    predecessor_id = _source_policy_record(writer, proposed)
    record = writer.record_contained_run(
        proposed,
        "compile",
        predecessor_id=predecessor_id,
        containment_backend="fixture-strong-containment",
        strong_untrusted=True,
        exit_code=0,
        timed_out=False,
        checks_run=("compile.contract", "compile.regression"),
    )
    report_path = (
        root
        / "evidence"
        / "workspace-one"
        / "run-one"
        / "reports"
        / f"{record.record_id.removeprefix('evidence-')}.json"
    )
    complete = report_path.read_bytes()
    os.chmod(report_path, 0o600)
    report_path.write_bytes(b"")
    os.chmod(report_path, 0o400)

    recovered = writer.record_contained_run(
        proposed,
        "compile",
        predecessor_id=predecessor_id,
        containment_backend="fixture-strong-containment",
        strong_untrusted=True,
        exit_code=0,
        timed_out=False,
        checks_run=("compile.contract", "compile.regression"),
    )

    assert recovered.record_id == record.record_id
    assert report_path.read_bytes() == complete
    assert registry.evidence_report(record.record_id).passed


def test_plugin_evidence_first_write_syncs_new_ledger_ancestors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    authority = _authority()
    registry = _registry(tmp_path / "plugins", authority=authority)
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    synced_modes: list[int] = []
    real_fsync = os.fsync

    def track_fsync(descriptor: int) -> None:
        synced_modes.append(os.fstat(descriptor).st_mode)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", track_fsync)
    writer = authority.writer(
        tmp_path / "fresh-evidence",
        "workspace-one",
        "run-one",
    )
    _source_policy_record(writer, proposed)

    assert sum(stat.S_ISDIR(mode) for mode in synced_modes) >= 8
    assert any(stat.S_ISREG(mode) for mode in synced_modes)
    assert not list((tmp_path / "fresh-evidence").rglob(".evidence-*.tmp"))


def test_plugin_source_and_record_writes_are_atomic_and_sync_parent_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    root = tmp_path / "plugins"
    registry = _registry(root)
    links: list[tuple[Path, Path]] = []
    replacements: list[tuple[Path, Path]] = []
    synced_modes: list[int] = []
    real_link = os.link
    real_replace = os.replace
    real_fsync = os.fsync

    def track_link(source_path: str | Path, target_path: str | Path) -> None:
        links.append((Path(source_path), Path(target_path)))
        real_link(source_path, target_path)

    def track_replace(source_path: str | Path, target_path: str | Path) -> None:
        replacements.append((Path(source_path), Path(target_path)))
        real_replace(source_path, target_path)

    def track_fsync(descriptor: int) -> None:
        synced_modes.append(os.fstat(descriptor).st_mode)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "link", track_link)
    monkeypatch.setattr(os, "replace", track_replace)
    monkeypatch.setattr(os, "fsync", track_fsync)

    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )

    assert proposed.state is ToolPluginState.PROPOSED
    assert len(links) == 1
    source_temporary, source_target = links[0]
    assert source_temporary.parent == source_target.parent
    assert source_temporary.name.startswith(".source-")
    assert source_target.name == "measurement.py"
    assert any(
        temporary.parent == target.parent
        and temporary.name.startswith(".record-")
        and target.name == "record.json"
        for temporary, target in replacements
    )
    assert any(stat.S_ISREG(mode) for mode in synced_modes)
    assert sum(stat.S_ISDIR(mode) for mode in synced_modes) >= 6
    assert not list(root.rglob(".source-*.tmp"))
    assert not list(root.rglob(".record-*.tmp"))


def test_plugin_source_write_can_retry_after_atomic_create_boundary_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    root = tmp_path / "plugins"
    registry = _registry(root)
    real_link = os.link
    failed = False

    def create_then_fail(
        source_path: str | Path,
        target_path: str | Path,
    ) -> None:
        nonlocal failed
        real_link(source_path, target_path)
        if not failed:
            failed = True
            raise OSError("simulated failure after atomic source create")

    monkeypatch.setattr(os, "link", create_then_fail)
    with pytest.raises(ToolPluginError, match="source could not be persisted") as caught:
        registry.propose(
            manifest,
            {"source/plugins/measurement.py": source},
        )
    assert isinstance(caught.value.__cause__, OSError)
    assert not list(root.rglob("record.json"))

    monkeypatch.setattr(os, "link", real_link)
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )

    assert proposed.state is ToolPluginState.PROPOSED
    assert next(root.rglob("measurement.py")).read_bytes() == source
    assert not list(root.rglob(".source-*.tmp"))


def test_plugin_registry_cleanup_failure_does_not_mask_source_write_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    registry = _registry(tmp_path / "plugins")
    real_link = os.link
    real_unlink = os.unlink

    def fail_link(source_path: str | Path, target_path: str | Path) -> None:
        del source_path, target_path
        raise OSError("primary source persistence failure")

    def fail_cleanup(path: str | Path) -> None:
        del path
        raise OSError("secondary temporary cleanup failure")

    monkeypatch.setattr(os, "link", fail_link)
    monkeypatch.setattr(os, "unlink", fail_cleanup)
    with pytest.warns(RuntimeWarning, match="registry temporary-file cleanup failed"):
        with pytest.raises(ToolPluginError) as caught:
            registry.propose(
                manifest,
                {"source/plugins/measurement.py": source},
            )

    assert isinstance(caught.value.__cause__, OSError)
    assert str(caught.value.__cause__) == "primary source persistence failure"

    monkeypatch.setattr(os, "link", real_link)
    monkeypatch.setattr(os, "unlink", real_unlink)
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    accepted = registry.accept(
        manifest.content_hash,
        _evidence(registry, proposed),
    )

    assert accepted.state is ToolPluginState.ACCEPTED_PROJECT
    assert list((tmp_path / "plugins").rglob(".source-*.tmp"))


def test_plugin_evidence_cleanup_failure_does_not_mask_primary_persist_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    authority = _authority()
    root = tmp_path / "plugins"
    registry = _registry(root, authority=authority)
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    writer = authority.writer(
        root / "evidence",
        registry.workspace_id,
        registry.run_id,
    )

    def fail_replace(source_path: str | Path, target_path: str | Path) -> None:
        del source_path, target_path
        raise OSError("primary evidence persistence failure")

    def fail_cleanup(path: str | Path) -> None:
        del path
        raise OSError("secondary evidence cleanup failure")

    monkeypatch.setattr(os, "replace", fail_replace)
    monkeypatch.setattr(os, "unlink", fail_cleanup)
    with pytest.warns(RuntimeWarning, match="evidence temporary-file cleanup failed"):
        with pytest.raises(ToolPluginError) as caught:
            _source_policy_record(writer, proposed)

    assert isinstance(caught.value.__cause__, OSError)
    assert str(caught.value.__cause__) == "primary evidence persistence failure"


def test_plugin_acceptance_rejects_incomplete_passing_stage_prefix(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    registry = _registry(tmp_path / "plugins")
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    evidence = _evidence(registry, proposed)

    with pytest.raises(ToolPluginError, match="next required stage: compile"):
        registry.accept(
            manifest.content_hash,
            {"source_policy": evidence["source_policy"]},
        )
    assert (
        registry.propose(
            manifest,
            {"source/plugins/measurement.py": source},
        ).state
        is ToolPluginState.PROPOSED
    )


def test_plugin_resolution_rejects_coordinated_unsigned_report_rewrite(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    root = tmp_path / "plugins"
    registry = _registry(root)
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    evidence = _evidence(registry, proposed)
    accepted = registry.accept(manifest.content_hash, evidence)
    assert accepted.state is ToolPluginState.ACCEPTED_PROJECT

    compile_id = evidence["compile"]
    assert isinstance(compile_id, str)
    report_path = (
        root
        / "evidence"
        / "workspace-one"
        / "run-one"
        / "reports"
        / f"{compile_id.removeprefix('evidence-')}.json"
    )
    tampered = json.loads(report_path.read_bytes())
    tampered["execution"]["exit_code"] = 1
    tampered["execution"]["checks_failed"] = ["compile.contract"]
    tampered["execution"]["diagnostics"] = ["caller-authored rewrite"]
    tampered_bytes = _canonical(tampered)
    tampered_id = f"evidence-{_hash(tampered_bytes).removeprefix('sha256:')}"
    tampered_path = report_path.with_name(f"{tampered_id.removeprefix('evidence-')}.json")
    tampered_path.write_bytes(tampered_bytes)
    os.chmod(tampered_path, 0o400)

    candidate_record = next((root / "candidates").rglob("record.json"))
    candidate_json = json.loads(candidate_record.read_bytes())
    candidate_json["evidence"]["compile"] = tampered_id
    body = {key: value for key, value in candidate_json.items() if key != "record_hash"}
    candidate_json["record_hash"] = _hash(_canonical(body).removesuffix(b"\n"))
    candidate_record.write_bytes(_canonical(candidate_json))

    restarted = _registry(root)
    with pytest.raises(ToolPluginError, match="attestation is invalid"):
        restarted.resolve(manifest.plugin_id, manifest.content_hash)


def test_plugin_evidence_binds_current_gate_contract_and_exposes_diagnostics(
    tmp_path: Path,
) -> None:
    source = b"def measure(payload):\n    return payload\n"
    manifest = _manifest(source)
    root = tmp_path / "plugins"
    registry = _registry(root)
    proposed = registry.propose(
        manifest,
        {"source/plugins/measurement.py": source},
    )
    evidence = _evidence(registry, proposed, failing="compile")
    failed = registry.accept(manifest.content_hash, evidence)
    assert failed.state is ToolPluginState.COMPILE_FAILED

    compile_id = evidence["compile"]
    assert isinstance(compile_id, str)
    report = _registry(root).evidence_report(compile_id)
    assert report.diagnostics == ("compile fixture failed",)
    assert report.expected_checks == ("compile.contract", "compile.regression")

    changed_fingerprints = {
        stage: _hash(f"fixture-gate:{stage}:v1".encode()) for stage in _EVIDENCE_STAGES
    }
    changed_fingerprints["compile"] = _hash(b"fixture-gate:compile:v2")
    changed_authority = _authority(gate_fingerprints=changed_fingerprints)
    changed_registry = _registry(
        root,
        authority=changed_authority,
    )
    assert changed_registry.evidence_report(compile_id).diagnostics == ("compile fixture failed",)
    changed_ledger = ToolPluginEvidenceLedger(
        root / "evidence",
        "workspace-one",
        "run-one",
        verifier=changed_authority.verifier(),
    )
    with pytest.raises(ToolPluginError, match="stale or unexpected compile gate"):
        changed_ledger.resolve(compile_id, candidate=proposed)


def test_plugin_reject_revoke_and_supersede_remove_resolution(tmp_path: Path) -> None:
    root = tmp_path / "plugins"
    registry = _registry(root)
    rejected_source = b"def measure(payload):\n    raise ValueError('invalid')\n"
    rejected_manifest = _manifest(
        rejected_source,
        plugin_id="project.rejected",
    )
    registry.propose(
        rejected_manifest,
        {"source/plugins/measurement.py": rejected_source},
    )
    rejected = registry.reject(
        rejected_manifest.content_hash,
        "capability-specific acceptance fixture failed",
        state=ToolPluginState.TEST_FAILED,
    )
    assert rejected.state is ToolPluginState.TEST_FAILED

    first_source = b"def measure(payload):\n    return {'measurement': 1}\n"
    first = _manifest(first_source, version="1.0.0")
    proposed_first = registry.propose(
        first,
        {"source/plugins/measurement.py": first_source},
    )
    registry.accept(first.content_hash, _evidence(registry, proposed_first))
    revoked = registry.revoke(first.content_hash, "upstream defect discovered")
    assert revoked.state is ToolPluginState.REVOKED
    with pytest.raises(ToolPluginError, match="not accepted"):
        registry.resolve(first.plugin_id, first.content_hash)

    old_source = b"def measure(payload):\n    return {'measurement': 2}\n"
    new_source = b"def measure(payload):\n    return {'measurement': 3}\n"
    old = _manifest(old_source, plugin_id="project.superseded", version="1.0.0")
    new = _manifest(new_source, plugin_id="project.superseded", version="1.0.1")
    for manifest, source in ((old, old_source), (new, new_source)):
        proposed = registry.propose(
            manifest,
            {"source/plugins/measurement.py": source},
        )
        registry.accept(manifest.content_hash, _evidence(registry, proposed))
    superseded = registry.supersede(old.content_hash, new.content_hash)
    assert superseded.state is ToolPluginState.SUPERSEDED
    with pytest.raises(ToolPluginError, match="not accepted"):
        registry.resolve(old.plugin_id, old.content_hash)
    assert registry.resolve(new.plugin_id, new.content_hash).state is (
        ToolPluginState.ACCEPTED_PROJECT
    )
