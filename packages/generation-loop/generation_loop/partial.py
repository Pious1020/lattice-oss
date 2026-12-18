"""Verified selective execution for arbitrary engineering tool DAGs.

The engine reuses a node only when its complete input fingerprint and every
sealed artifact byte verify.  It never hardlinks outputs: reused bytes are
copied into the child generation and rehashed before publication.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import shutil
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence


class ExecutionStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    WARNING = "warning"
    NOT_APPLICABLE = "not_applicable"
    NOT_EVALUATED = "not_evaluated"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    EXECUTION_ERROR = "execution_error"


DEPENDENCY_KINDS = frozenset(
    {"feature", "interface", "assembly", "evidence", "policy", "tool_version"}
)


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")


def _content_hash(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _valid_digest(value: str) -> bool:
    return len(value) == 64 and all(char in "0123456789abcdef" for char in value)


@dataclass(frozen=True)
class NodeSpec:
    node_id: str
    executor_id: str
    executor_version: str
    verifier_id: str
    verifier_version: str
    validation_policy_version: str
    dependencies: tuple[str, ...] = ()
    dependency_inputs: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    input_payload: Mapping[str, Any] = field(default_factory=dict)
    expected_artifact_types: tuple[str, ...] = ()
    max_attempts: int = 1

    def __post_init__(self) -> None:
        if not self.node_id.startswith("node-"):
            raise ValueError("node ids must start with 'node-'")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        unknown = set(self.dependency_inputs) - DEPENDENCY_KINDS
        if unknown:
            raise ValueError(f"unknown dependency kinds: {sorted(unknown)}")
        for values in self.dependency_inputs.values():
            for digest in values.values():
                if not _valid_digest(digest):
                    raise ValueError("dependency input hashes must be full SHA-256 digests")

    def specification_hash(self) -> str:
        return _content_hash(
            {
                "node_id": self.node_id,
                "executor": [self.executor_id, self.executor_version],
                "verifier": [self.verifier_id, self.verifier_version],
                "validation_policy_version": self.validation_policy_version,
                "dependencies": list(self.dependencies),
                "dependency_inputs": {
                    kind: dict(sorted(values.items()))
                    for kind, values in sorted(self.dependency_inputs.items())
                },
                "input_payload": self.input_payload,
                "expected_artifact_types": list(self.expected_artifact_types),
            }
        )


@dataclass(frozen=True)
class ExecutionLease:
    generation: str
    node_id: str
    epoch: int
    worker_token: str
    input_fingerprint: str


@dataclass(frozen=True)
class ProducedArtifact:
    artifact_id: str
    artifact_type: str
    path: Path


@dataclass(frozen=True)
class NodeExecutionResult:
    status: ExecutionStatus
    artifacts: tuple[ProducedArtifact, ...] = ()
    evidence_hashes: Mapping[str, str] = field(default_factory=dict)
    lease_epoch: int = 0
    worker_token: str = ""
    message: str = ""


class NodeExecutor(Protocol):
    def execute(
        self,
        node: NodeSpec,
        *,
        upstream_artifacts: Mapping[str, tuple["ArtifactRecord", ...]],
        attempt_dir: Path,
        lease: ExecutionLease,
        cancellation: "CancellationView",
    ) -> NodeExecutionResult: ...


@dataclass(frozen=True)
class ArtifactRecord:
    artifact_id: str
    artifact_type: str
    relative_path: str
    sha256: str
    size_bytes: int
    source_generation: str
    producing_node: str
    input_fingerprint: str
    executor_id: str
    executor_version: str
    verifier_id: str
    verifier_version: str
    validation_policy_version: str
    source_hashes: Mapping[str, str]
    reference_hashes: Mapping[str, str]
    evidence_hashes: Mapping[str, str]
    validation_status: str

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ArtifactRecord":
        return cls(**value)


@dataclass(frozen=True)
class NodeRecord:
    node_id: str
    node_specification_hash: str
    input_fingerprint: str
    status: str
    artifacts: tuple[ArtifactRecord, ...]
    attempts: int
    lease_epoch: int
    worker_token_hash: str
    reused_from_generation: str | None = None

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "NodeRecord":
        data = dict(value)
        data["artifacts"] = tuple(
            ArtifactRecord.from_dict(artifact) for artifact in data.get("artifacts", ())
        )
        return cls(**data)


@dataclass(frozen=True)
class PartialRunResult:
    generation: str
    status: str
    manifest_path: Path
    reran_nodes: tuple[str, ...]
    reused_nodes: tuple[str, ...]
    records: Mapping[str, NodeRecord]


class CancellationView:
    def __init__(self, marker: Path):
        self._marker = marker

    @property
    def requested(self) -> bool:
        return self._marker.exists()


class PartialRegenerationEngine:
    MANIFEST_SCHEMA = 1

    def __init__(self, root: str | Path, executor: NodeExecutor):
        self.root = Path(root)
        self.executor = executor
        self.generations_root = self.root / "generations"
        self.blobs_root = self.root / "blobs" / "sha256"
        self.control_root = self.root / "control"
        self.generations_root.mkdir(parents=True, exist_ok=True)
        self.blobs_root.mkdir(parents=True, exist_ok=True)
        self.control_root.mkdir(parents=True, exist_ok=True)

    def request_cancel(self, generation: str) -> None:
        marker = self._cancel_marker(generation)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch(exist_ok=True)

    def run(
        self,
        nodes: Sequence[NodeSpec],
        *,
        generation: str,
        parent_generation: str | None = None,
        changed_dependencies: set[str] | None = None,
    ) -> PartialRunResult:
        ordered = self._validate_plan(nodes)
        plan_hash = _content_hash([asdict(node) for node in ordered])
        final = self.generations_root / generation
        if final.exists():
            manifest = self._load_manifest(final)
            if manifest.get("plan_hash") != plan_hash:
                raise ValueError(f"generation {generation!r} already has a different plan")
            self._verify_complete_generation(final, manifest)
            return self._result(final, manifest)

        partial = self.generations_root / f".{generation}.partial"
        progress_path = partial / "MANIFEST.json"
        if progress_path.exists():
            manifest = self._load_manifest(partial)
            if manifest.get("plan_hash") != plan_hash:
                raise ValueError("partial generation plan changed across resume")
        else:
            if partial.exists():
                shutil.rmtree(partial)
            (partial / "artifacts").mkdir(parents=True)
            manifest = {
                "schema_version": self.MANIFEST_SCHEMA,
                "generation": generation,
                "parent_generation": parent_generation,
                "plan_hash": plan_hash,
                "status": "running",
                "complete": False,
                "records": {},
                "reran_nodes": [],
                "reused_nodes": [],
                "lease_epochs": {},
            }
            self._write_manifest(progress_path, manifest)

        parent_dir, parent_manifest = self._parent(parent_generation)
        parent_records = self._records(parent_manifest)
        records = self._records(manifest)
        dirty = self._dirty_closure(
            ordered,
            parent_records,
            changed_dependencies or set(),
        )
        cancel = CancellationView(self._cancel_marker(generation))

        try:
            for node in ordered:
                upstream = {dependency: records[dependency] for dependency in node.dependencies}
                fingerprint = self._input_fingerprint(node, upstream)
                existing = records.get(node.node_id)
                if existing is not None:
                    if (
                        existing.input_fingerprint == fingerprint
                        and self._verify_record(partial, existing)
                    ):
                        continue
                    self._remove_record_outputs(partial, existing)
                    records.pop(node.node_id)
                    manifest["records"].pop(node.node_id, None)

                if cancel.requested:
                    return self._finish(partial, final, manifest, "canceled")

                parent_record = parent_records.get(node.node_id)
                if (
                    node.node_id not in dirty
                    and parent_dir is not None
                    and parent_record is not None
                    and parent_record.input_fingerprint == fingerprint
                    and self._record_matches_node(parent_record, node)
                    and self._verify_record(parent_dir, parent_record)
                ):
                    record = self._copy_reused_record(
                        parent_dir,
                        partial,
                        generation,
                        parent_record,
                    )
                    records[node.node_id] = record
                    manifest["records"][node.node_id] = self._record_dict(record)
                    if node.node_id not in manifest["reused_nodes"]:
                        manifest["reused_nodes"].append(node.node_id)
                    self._write_manifest(progress_path, manifest)
                    continue

                record = self._execute_node(
                    node,
                    partial,
                    generation,
                    fingerprint,
                    records,
                    manifest,
                    cancel,
                )
                if record is None:
                    if cancel.requested:
                        return self._finish(partial, final, manifest, "canceled")
                    return self._finish(partial, final, manifest, "failed")
                records[node.node_id] = record
                manifest["records"][node.node_id] = self._record_dict(record)
                if node.node_id not in manifest["reran_nodes"]:
                    manifest["reran_nodes"].append(node.node_id)
                self._write_manifest(progress_path, manifest)
        except BaseException:
            # A process-loss simulation or actual interruption deliberately
            # leaves the atomic progress manifest for idempotent resume.
            raise

        return self._finish(partial, final, manifest, "completed")

    def _execute_node(
        self,
        node: NodeSpec,
        partial: Path,
        generation: str,
        fingerprint: str,
        records: Mapping[str, NodeRecord],
        manifest: dict[str, Any],
        cancellation: CancellationView,
    ) -> NodeRecord | None:
        upstream_artifacts = {
            dependency: records[dependency].artifacts for dependency in node.dependencies
        }
        start_epoch = int(manifest["lease_epochs"].get(node.node_id, 0))
        last_status = ExecutionStatus.EXECUTION_ERROR
        for attempt in range(1, node.max_attempts + 1):
            if cancellation.requested:
                return None
            epoch = start_epoch + attempt
            token = secrets.token_hex(16)
            manifest["lease_epochs"][node.node_id] = epoch
            self._write_manifest(partial / "MANIFEST.json", manifest)
            attempt_dir = partial / ".attempts" / node.node_id / f"{epoch:04d}"
            if attempt_dir.exists():
                shutil.rmtree(attempt_dir)
            attempt_dir.mkdir(parents=True)
            lease = ExecutionLease(generation, node.node_id, epoch, token, fingerprint)
            try:
                result = self.executor.execute(
                    node,
                    upstream_artifacts=upstream_artifacts,
                    attempt_dir=attempt_dir,
                    lease=lease,
                    cancellation=cancellation,
                )
            except Exception:
                shutil.rmtree(attempt_dir, ignore_errors=True)
                last_status = ExecutionStatus.EXECUTION_ERROR
                continue
            if cancellation.requested:
                shutil.rmtree(attempt_dir, ignore_errors=True)
                return None
            if result.lease_epoch != epoch or not secrets.compare_digest(
                result.worker_token,
                token,
            ):
                # Late/stale workers may finish, but their bytes are never
                # adopted into controller-owned generation state.
                shutil.rmtree(attempt_dir, ignore_errors=True)
                last_status = ExecutionStatus.EXECUTION_ERROR
                continue
            last_status = result.status
            if result.status != ExecutionStatus.PASS:
                shutil.rmtree(attempt_dir, ignore_errors=True)
                continue
            try:
                artifacts = self._adopt_outputs(
                    node,
                    result,
                    attempt_dir,
                    partial,
                    generation,
                    fingerprint,
                )
            except (OSError, ValueError):
                shutil.rmtree(attempt_dir, ignore_errors=True)
                last_status = ExecutionStatus.EXECUTION_ERROR
                continue
            shutil.rmtree(attempt_dir, ignore_errors=True)
            return NodeRecord(
                node_id=node.node_id,
                node_specification_hash=node.specification_hash(),
                input_fingerprint=fingerprint,
                status=ExecutionStatus.PASS.value,
                artifacts=artifacts,
                attempts=attempt,
                lease_epoch=epoch,
                worker_token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            )
        manifest.setdefault("errors", {})[node.node_id] = last_status.value
        return None

    def _adopt_outputs(
        self,
        node: NodeSpec,
        result: NodeExecutionResult,
        attempt_dir: Path,
        partial: Path,
        generation: str,
        fingerprint: str,
    ) -> tuple[ArtifactRecord, ...]:
        actual_types = tuple(artifact.artifact_type for artifact in result.artifacts)
        missing_types = set(node.expected_artifact_types) - set(actual_types)
        if missing_types:
            raise ValueError(f"node omitted expected artifact types: {sorted(missing_types)}")
        if len({artifact.artifact_id for artifact in result.artifacts}) != len(result.artifacts):
            raise ValueError("node returned duplicate artifact ids")
        for digest in result.evidence_hashes.values():
            if not _valid_digest(digest):
                raise ValueError("evidence hashes must be full SHA-256 digests")

        source_hashes = dict(node.dependency_inputs.get("feature", {}))
        source_hashes.update(node.dependency_inputs.get("assembly", {}))
        reference_hashes = dict(node.dependency_inputs.get("interface", {}))
        records: list[ArtifactRecord] = []
        for produced in result.artifacts:
            if produced.path.is_symlink():
                raise ValueError("tool artifacts cannot be symlinks")
            source = produced.path.resolve()
            attempt_root = attempt_dir.resolve()
            if not source.is_file() or not source.is_relative_to(attempt_root):
                raise ValueError("tool artifacts must be regular files inside the attempt directory")
            digest, size = self._hash_file(source)
            self._freeze_blob(source, digest)
            destination = (
                partial
                / "artifacts"
                / node.node_id
                / f"{produced.artifact_id}-{produced.path.name}"
            )
            self._copy_verified(source, destination, digest, size)
            records.append(
                ArtifactRecord(
                    artifact_id=produced.artifact_id,
                    artifact_type=produced.artifact_type,
                    relative_path=destination.relative_to(partial).as_posix(),
                    sha256=digest,
                    size_bytes=size,
                    source_generation=generation,
                    producing_node=node.node_id,
                    input_fingerprint=fingerprint,
                    executor_id=node.executor_id,
                    executor_version=node.executor_version,
                    verifier_id=node.verifier_id,
                    verifier_version=node.verifier_version,
                    validation_policy_version=node.validation_policy_version,
                    source_hashes=source_hashes,
                    reference_hashes=reference_hashes,
                    evidence_hashes={
                        **dict(node.dependency_inputs.get("evidence", {})),
                        **dict(result.evidence_hashes),
                    },
                    validation_status=ExecutionStatus.PASS.value,
                )
            )
        return tuple(records)

    def _copy_reused_record(
        self,
        parent_dir: Path,
        partial: Path,
        generation: str,
        parent: NodeRecord,
    ) -> NodeRecord:
        artifacts: list[ArtifactRecord] = []
        for artifact in parent.artifacts:
            source = parent_dir / artifact.relative_path
            destination = (
                partial
                / "artifacts"
                / parent.node_id
                / f"{artifact.artifact_id}-{Path(artifact.relative_path).name}"
            )
            self._copy_verified(source, destination, artifact.sha256, artifact.size_bytes)
            artifacts.append(
                ArtifactRecord(
                    **{
                        **asdict(artifact),
                        "relative_path": destination.relative_to(partial).as_posix(),
                        "source_generation": generation,
                    }
                )
            )
        return NodeRecord(
            node_id=parent.node_id,
            node_specification_hash=parent.node_specification_hash,
            input_fingerprint=parent.input_fingerprint,
            status=parent.status,
            artifacts=tuple(artifacts),
            attempts=0,
            lease_epoch=parent.lease_epoch,
            worker_token_hash=parent.worker_token_hash,
            reused_from_generation=parent.artifacts[0].source_generation if parent.artifacts else None,
        )

    def _dirty_closure(
        self,
        nodes: Sequence[NodeSpec],
        parent_records: Mapping[str, NodeRecord],
        changed: set[str],
    ) -> set[str]:
        if not parent_records:
            return {node.node_id for node in nodes}
        dirty = {
            node.node_id
            for node in nodes
            if node.node_id not in parent_records
            or parent_records[node.node_id].node_specification_hash
            != node.specification_hash()
            or any(
                dependency_id in changed
                for values in node.dependency_inputs.values()
                for dependency_id in values
            )
        }
        reverse: dict[str, set[str]] = {node.node_id: set() for node in nodes}
        for node in nodes:
            for dependency in node.dependencies:
                reverse[dependency].add(node.node_id)
        pending = list(dirty)
        while pending:
            current = pending.pop()
            for downstream in reverse[current]:
                if downstream not in dirty:
                    dirty.add(downstream)
                    pending.append(downstream)
        return dirty

    def _input_fingerprint(
        self,
        node: NodeSpec,
        upstream: Mapping[str, NodeRecord],
    ) -> str:
        return _content_hash(
            {
                "node_specification_hash": node.specification_hash(),
                "upstream": {
                    node_id: {
                        "fingerprint": record.input_fingerprint,
                        "artifacts": [artifact.sha256 for artifact in record.artifacts],
                    }
                    for node_id, record in sorted(upstream.items())
                },
            }
        )

    def _record_matches_node(self, record: NodeRecord, node: NodeSpec) -> bool:
        if record.status != ExecutionStatus.PASS.value:
            return False
        if record.node_specification_hash != node.specification_hash():
            return False
        for artifact in record.artifacts:
            expected_sources = {
                **dict(node.dependency_inputs.get("feature", {})),
                **dict(node.dependency_inputs.get("assembly", {})),
            }
            expected_references = dict(node.dependency_inputs.get("interface", {}))
            expected_evidence = dict(node.dependency_inputs.get("evidence", {}))
            if (
                artifact.input_fingerprint != record.input_fingerprint
                or artifact.executor_id != node.executor_id
                or artifact.executor_version != node.executor_version
                or artifact.verifier_id != node.verifier_id
                or artifact.verifier_version != node.verifier_version
                or artifact.validation_policy_version != node.validation_policy_version
                or artifact.validation_status != ExecutionStatus.PASS.value
                or dict(artifact.source_hashes) != expected_sources
                or dict(artifact.reference_hashes) != expected_references
                or any(
                    artifact.evidence_hashes.get(key) != digest
                    for key, digest in expected_evidence.items()
                )
            ):
                return False
        return True

    def _verify_record(self, generation_dir: Path, record: NodeRecord) -> bool:
        if record.status != ExecutionStatus.PASS.value or not record.artifacts:
            return False
        root = generation_dir.resolve()
        for artifact in record.artifacts:
            path = generation_dir / artifact.relative_path
            resolved = path.resolve()
            if (
                path.is_symlink()
                or not path.is_file()
                or not resolved.is_relative_to(root)
                or artifact.validation_status != ExecutionStatus.PASS.value
            ):
                return False
            digest, size = self._hash_file(path)
            if digest != artifact.sha256 or size != artifact.size_bytes:
                return False
        return True

    def _verify_complete_generation(
        self,
        generation_dir: Path,
        manifest: Mapping[str, Any],
    ) -> None:
        if manifest.get("schema_version") != self.MANIFEST_SCHEMA:
            raise ValueError("unsupported partial-regeneration manifest schema")
        if manifest.get("complete") is not True:
            raise ValueError("generation is not complete")
        records = self._records(manifest)
        if manifest.get("status") == "completed":
            for node_id, record in records.items():
                if not self._verify_record(generation_dir, record):
                    raise ValueError(f"generation artifact verification failed for {node_id}")

    def _finish(
        self,
        partial: Path,
        final: Path,
        manifest: dict[str, Any],
        status: str,
    ) -> PartialRunResult:
        manifest["status"] = status
        manifest["complete"] = True
        self._write_manifest(partial / "MANIFEST.json", manifest)
        if final.exists():
            raise ValueError(f"generation {final.name!r} was published concurrently")
        os.replace(partial, final)
        self._fsync_dir(final.parent)
        return self._result(final, manifest)

    def _result(self, generation_dir: Path, manifest: Mapping[str, Any]) -> PartialRunResult:
        return PartialRunResult(
            generation=str(manifest["generation"]),
            status=str(manifest["status"]),
            manifest_path=generation_dir / "MANIFEST.json",
            reran_nodes=tuple(manifest.get("reran_nodes", ())),
            reused_nodes=tuple(manifest.get("reused_nodes", ())),
            records=self._records(manifest),
        )

    def _parent(
        self,
        generation: str | None,
    ) -> tuple[Path | None, Mapping[str, Any] | None]:
        if generation is None:
            return None, None
        path = self.generations_root / generation
        if not path.exists():
            return None, None
        try:
            manifest = self._load_manifest(path)
        except ValueError:
            return None, None
        if manifest.get("status") != "completed" or manifest.get("complete") is not True:
            return None, None
        return path, manifest

    @staticmethod
    def _records(manifest: Mapping[str, Any] | None) -> dict[str, NodeRecord]:
        if manifest is None:
            return {}
        return {
            node_id: NodeRecord.from_dict(value)
            for node_id, value in manifest.get("records", {}).items()
        }

    @staticmethod
    def _record_dict(record: NodeRecord) -> dict[str, Any]:
        return asdict(record)

    def _load_manifest(self, root: Path) -> dict[str, Any]:
        try:
            value = json.loads((root / "MANIFEST.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"unreadable generation manifest at {root}") from exc
        if not isinstance(value, dict):
            raise ValueError("generation manifest must be an object")
        return value

    def _write_manifest(self, path: Path, manifest: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.tmp")
        try:
            with temp.open("wb") as file:
                file.write(json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8"))
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, path)
            self._fsync_dir(path.parent)
        finally:
            temp.unlink(missing_ok=True)

    def _freeze_blob(self, source: Path, digest: str) -> None:
        blob = self.blobs_root / digest[:2] / digest
        if blob.exists():
            actual, _size = self._hash_file(blob)
            if actual != digest:
                raise ValueError("content-addressed blob was tampered")
            return
        blob.parent.mkdir(parents=True, exist_ok=True)
        self._copy_verified(source, blob, digest, source.stat().st_size)

    def _copy_verified(
        self,
        source: Path,
        destination: Path,
        expected_hash: str,
        expected_size: int,
    ) -> None:
        digest, size = self._hash_file(source)
        if digest != expected_hash or size != expected_size:
            raise ValueError("source artifact bytes do not match sealed provenance")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temp = destination.with_name(f".{destination.name}.copy.tmp")
        try:
            shutil.copyfile(source, temp, follow_symlinks=False)
            with temp.open("rb") as file:
                os.fsync(file.fileno())
            copied_hash, copied_size = self._hash_file(temp)
            if copied_hash != expected_hash or copied_size != expected_size:
                raise ValueError("copied artifact bytes changed during reuse")
            os.replace(temp, destination)
            self._fsync_dir(destination.parent)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def _hash_file(path: Path) -> tuple[str, int]:
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                size += len(chunk)
                digest.update(chunk)
        return digest.hexdigest(), size

    @staticmethod
    def _fsync_dir(path: Path) -> None:
        with contextlib.suppress(OSError):
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def _remove_record_outputs(self, root: Path, record: NodeRecord) -> None:
        for artifact in record.artifacts:
            with contextlib.suppress(OSError):
                (root / artifact.relative_path).unlink()

    @staticmethod
    def _validate_plan(nodes: Sequence[NodeSpec]) -> tuple[NodeSpec, ...]:
        ordered = tuple(nodes)
        ids = [node.node_id for node in ordered]
        if len(ids) != len(set(ids)):
            raise ValueError("execution plan contains duplicate node ids")
        known: set[str] = set()
        for node in ordered:
            unknown = set(node.dependencies) - set(ids)
            if unknown:
                raise ValueError(f"unknown node dependencies: {sorted(unknown)}")
            if not set(node.dependencies).issubset(known):
                raise ValueError("execution plan must be in deterministic topological order")
            known.add(node.node_id)
        return ordered

    def _cancel_marker(self, generation: str) -> Path:
        return self.control_root / f"{generation}.cancel"
