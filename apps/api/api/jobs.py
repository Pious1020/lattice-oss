"""Bounded, single-host persistence for API work records.

The job index is deliberately a local file store, not a distributed database.
Every mutation reloads the latest generation while holding an OS file lock,
validates the complete bounded index, and publishes with fsync + atomic replace.
Worker leases remain the durable stale-writer fence across process restart.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from api.reproducibility import validate_identity, validate_seal


TERMINAL_STATUSES = frozenset({"finished", "error", "canceled"})
PENDING_STATUSES = frozenset({"queued"})
ACTIVE_STATUSES = frozenset({"running", "recovering"})
RECOVERABLE_STATUSES = ACTIVE_STATUSES
OUTSTANDING_STATUSES = PENDING_STATUSES | ACTIVE_STATUSES
JOB_STATUSES = TERMINAL_STATUSES | OUTSTANDING_STATUSES

DEFAULT_MAX_INDEX_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_RECORDS = 10_000
DEFAULT_MAX_RECORD_BYTES = 256 * 1024
DEFAULT_MAX_RECORD_DEPTH = 12
DEFAULT_MAX_RECORD_NODES = 4_096
DEFAULT_MAX_KEY_BYTES = 256
DEFAULT_MAX_STRING_BYTES = 64 * 1024
DEFAULT_MAX_LIST_LIMIT = 1_000
MAX_JOB_ID_BYTES = 256
JOB_RECORD_SCHEMA_VERSION = 1
EXAMPLE_EXECUTION_CONTRACT_VERSION = 1
EXAMPLE_EXECUTION_CONTRACT_FIELDS = frozenset(
    {
        "example_contract_required",
        "example_contract_version",
        "example_contract_digest",
        "example_source_root",
        "example_source_dir",
        "example_source_sha256",
        "example_run_root",
    }
)


def example_execution_contract_digest(record: Mapping[str, Any]) -> str:
    """Digest every identity/path input that defines one example execution."""

    payload = {
        "example_contract_required": record.get("example_contract_required"),
        "example_contract_version": record.get("example_contract_version"),
        "example_run_root": record.get("example_run_root"),
        "example_source_dir": record.get("example_source_dir"),
        "example_source_root": record.get("example_source_root"),
        "example_source_sha256": record.get("example_source_sha256"),
        "id": record.get("id"),
        "inject_break": record.get("inject_break"),
        "intake_kind": record.get("intake_kind"),
        "example": record.get("example"),
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def is_canonical_job_id(value: object) -> bool:
    """Return whether *value* is an exact stable store/scheduler identity."""

    return bool(
        isinstance(value, str)
        and value
        and value == value.strip()
        and value.isprintable()
        and len(value.encode("utf-8")) <= MAX_JOB_ID_BYTES
    )


class JobStoreError(Exception):
    """Raised for operational errors or malformed/bounds-violating data."""


@dataclass(frozen=True)
class WorkerLease:
    """Durable fencing token for exactly one run worker."""

    run_id: str
    owner: str
    epoch: int


class JobStore:
    """A bounded, cross-process-safe projection over one JSON index file."""

    _ADMIN_IMMUTABLE_FIELDS = frozenset(
        {
            "id",
            "seq",
            "worker_active",
            "worker_epoch",
            "worker_owner",
            "record_schema_version",
            "reproducibility_identity",
            "reproducibility_identity_sha256",
            *EXAMPLE_EXECUTION_CONTRACT_FIELDS,
        }
    )

    def __init__(
        self,
        path: Path | str,
        *,
        max_index_bytes: int = DEFAULT_MAX_INDEX_BYTES,
        max_records: int = DEFAULT_MAX_RECORDS,
        max_record_bytes: int = DEFAULT_MAX_RECORD_BYTES,
        max_record_depth: int = DEFAULT_MAX_RECORD_DEPTH,
        max_record_nodes: int = DEFAULT_MAX_RECORD_NODES,
        max_key_bytes: int = DEFAULT_MAX_KEY_BYTES,
        max_string_bytes: int = DEFAULT_MAX_STRING_BYTES,
        max_list_limit: int = DEFAULT_MAX_LIST_LIMIT,
    ):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.path.with_name(f"{self.path.name}.mutation.lock")
        self._thread_lock = threading.RLock()
        self._worker_updates = threading.local()
        self._data: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self.max_index_bytes = self._positive_bound(
            "max_index_bytes", max_index_bytes, upper=1024 * 1024 * 1024
        )
        self.max_records = self._positive_bound(
            "max_records", max_records, upper=1_000_000
        )
        self.max_record_bytes = self._positive_bound(
            "max_record_bytes", max_record_bytes, upper=self.max_index_bytes
        )
        self.max_record_depth = self._positive_bound(
            "max_record_depth", max_record_depth, upper=128
        )
        self.max_record_nodes = self._positive_bound(
            "max_record_nodes", max_record_nodes, upper=1_000_000
        )
        self.max_key_bytes = self._positive_bound(
            "max_key_bytes", max_key_bytes, upper=16 * 1024
        )
        self.max_string_bytes = self._positive_bound(
            "max_string_bytes", max_string_bytes, upper=self.max_record_bytes
        )
        self.max_list_limit = self._positive_bound(
            "max_list_limit", max_list_limit, upper=100_000
        )
        with self._locked(exclusive=False):
            pass

    @staticmethod
    def _positive_bound(name: str, value: int, *, upper: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= upper:
            raise ValueError(f"{name} must be an integer between 1 and {upper}")
        return value

    @contextmanager
    def _locked(self, *, exclusive: bool) -> Iterator[None]:
        """Reload under a real process lock; save only exclusive mutations."""

        try:
            import fcntl
        except ImportError as exc:  # pragma: no cover - release hosts are POSIX
            raise JobStoreError("JobStore requires POSIX file locking") from exc

        with self._thread_lock:
            descriptor = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            operation = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            try:
                fcntl.flock(descriptor, operation)
                self._reload_locked()
                yield
                if exclusive:
                    self._save_locked()
            finally:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                finally:
                    os.close(descriptor)

    def _reload_locked(self) -> None:
        if not self.path.exists():
            self._data = {}
            self._seq = 0
            return
        try:
            stat = self.path.stat()
        except OSError as exc:
            raise JobStoreError("Failed to inspect index file") from exc
        if stat.st_size > self.max_index_bytes:
            raise JobStoreError(
                f"Malformed index file exceeds {self.max_index_bytes} byte limit"
            )
        try:
            content = self.path.read_bytes()
        except OSError as exc:
            raise JobStoreError("Failed to read index file") from exc
        if len(content) > self.max_index_bytes:
            raise JobStoreError(
                f"Malformed index file exceeds {self.max_index_bytes} byte limit"
            )
        if not content.strip():
            self._data = {}
            self._seq = 0
            return
        try:
            decoded = json.loads(content)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
            raise JobStoreError("Malformed index file (invalid JSON)") from exc
        self._validate_index(decoded)
        self._data = decoded
        self._seq = max((record["seq"] for record in decoded.values()), default=0)

    def _validate_index(self, value: Any) -> None:
        if not isinstance(value, dict):
            raise JobStoreError(
                "Malformed index file (root is not a dictionary): "
                f"got {type(value).__name__}"
            )
        if len(value) > self.max_records:
            raise JobStoreError(
                f"Malformed index file exceeds {self.max_records} record limit"
            )
        for key, record in value.items():
            if (
                not is_canonical_job_id(key)
                or len(key.encode("utf-8")) > self.max_key_bytes
            ):
                raise JobStoreError("Malformed index file contains an invalid record key")
            if not isinstance(record, dict):
                raise JobStoreError(
                    f"Malformed index file (value for key {key!r} must be a dictionary): "
                    f"got {type(record).__name__}"
                )
            self._validate_record(key, record)

    def _validate_record(self, key: str, record: dict[str, Any]) -> None:
        try:
            encoded = json.dumps(
                record, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as exc:
            raise JobStoreError(f"record {key!r} is not bounded JSON data") from exc
        if len(encoded) > self.max_record_bytes:
            raise JobStoreError(
                f"record {key!r} exceeds {self.max_record_bytes} byte limit"
            )
        if record.get("id") != key:
            raise JobStoreError(f"record {key!r} id does not match its index key")
        status = record.get("status")
        if status not in JOB_STATUSES:
            raise JobStoreError(f"record {key!r} has invalid status {status!r}")
        seq = record.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            raise JobStoreError(f"record {key!r} has invalid sequence")
        epoch = record.get("worker_epoch", 0)
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise JobStoreError(f"record {key!r} has invalid worker_epoch")
        active = record.get("worker_active", False)
        if not isinstance(active, bool):
            raise JobStoreError(f"record {key!r} has invalid worker_active")
        owner = record.get("worker_owner")
        if owner is not None and (
            not isinstance(owner, str)
            or not owner.strip()
            or len(owner.encode("utf-8")) > self.max_key_bytes
        ):
            raise JobStoreError(f"record {key!r} has invalid worker_owner")
        if active and (status not in ACTIVE_STATUSES or owner is None):
            raise JobStoreError(f"record {key!r} has inconsistent active worker state")
        record_schema = record.get("record_schema_version")
        if record_schema is not None and record_schema != JOB_RECORD_SCHEMA_VERSION:
            raise JobStoreError(f"record {key!r} has an unsupported record schema")
        reproducibility_fields = {
            "reproducibility_identity",
            "reproducibility_identity_sha256",
        }.intersection(record)
        if reproducibility_fields:
            if reproducibility_fields != {
                "reproducibility_identity",
                "reproducibility_identity_sha256",
            }:
                raise JobStoreError(
                    f"record {key!r} has an incomplete reproducibility identity"
                )
            try:
                identity = validate_identity(record["reproducibility_identity"])
            except ValueError as exc:
                raise JobStoreError(
                    f"record {key!r} has an invalid reproducibility identity"
                ) from exc
            if (
                record["reproducibility_identity_sha256"]
                != identity["identity_sha256"]
            ):
                raise JobStoreError(
                    f"record {key!r} reproducibility identity digest does not match"
                )
            replay_count = record.get("reproducibility_replay_count", 0)
            if (
                isinstance(replay_count, bool)
                or not isinstance(replay_count, int)
                or replay_count < 0
            ):
                raise JobStoreError(
                    f"record {key!r} has an invalid reproducibility replay count"
                )
            if "reproducibility_seal" in record:
                try:
                    seal = validate_seal(
                        record["reproducibility_seal"],
                        identity_sha256=identity["identity_sha256"],
                    )
                except ValueError as exc:
                    raise JobStoreError(
                        f"record {key!r} has an invalid reproducibility seal"
                    ) from exc
                if record.get("reproducibility_seal_sha256") != seal["seal_sha256"]:
                    raise JobStoreError(
                        f"record {key!r} reproducibility seal digest does not match"
                    )
                if record.get("reproducibility_output_sha256") != seal[
                    "reproducibility_output_sha256"
                ]:
                    raise JobStoreError(
                        f"record {key!r} reproducibility output digest does not match"
                    )
                if record.get("reproducibility_limits") != identity["contract"]["limits"]:
                    raise JobStoreError(
                        f"record {key!r} reproducibility limits do not match"
                    )
        elif any(
            field in record
            for field in (
                "reproducibility_replay_count",
                "reproducibility_seal",
                "reproducibility_seal_sha256",
                "reproducibility_output_sha256",
                "reproducibility_limits",
            )
        ):
            raise JobStoreError(
                f"record {key!r} has reproducibility state without an identity"
            )

        present_contract_fields = EXAMPLE_EXECUTION_CONTRACT_FIELDS.intersection(record)
        if (
            record_schema == JOB_RECORD_SCHEMA_VERSION
            and record.get("intake_kind") == "example"
            and not present_contract_fields
        ):
            raise JobStoreError(
                f"record {key!r} is missing its required example execution contract"
            )
        if present_contract_fields:
            if present_contract_fields != EXAMPLE_EXECUTION_CONTRACT_FIELDS:
                raise JobStoreError(
                    f"record {key!r} has an incomplete example execution contract"
                )
            if (
                record.get("example_contract_required") is not True
                or record.get("example_contract_version")
                != EXAMPLE_EXECUTION_CONTRACT_VERSION
                or record.get("intake_kind") != "example"
                or record.get("run_dir") != record.get("example_run_root")
                or not isinstance(record.get("example"), str)
                or not isinstance(record.get("inject_break"), bool)
            ):
                raise JobStoreError(
                    f"record {key!r} has an invalid example execution contract"
                )
            source_root = record.get("example_source_root")
            source_dir = record.get("example_source_dir")
            run_root = record.get("example_run_root")
            if any(
                not isinstance(path, str)
                or not path
                or "\x00" in path
                or not Path(path).is_absolute()
                or ".." in Path(path).parts
                for path in (source_root, source_dir, run_root)
            ):
                raise JobStoreError(
                    f"record {key!r} has invalid example execution paths"
                )
            if (
                Path(source_dir).parent != Path(source_root)
                or Path(source_dir).name != record.get("example")
                or Path(run_root).name != f"api-{key}"
            ):
                raise JobStoreError(
                    f"record {key!r} has inconsistent example execution paths"
                )
            source_hash = record.get("example_source_sha256")
            if (
                not isinstance(source_hash, str)
                or len(source_hash) != 64
                or any(character not in "0123456789abcdef" for character in source_hash)
            ):
                raise JobStoreError(
                    f"record {key!r} has an invalid example source hash"
                )
            digest = record.get("example_contract_digest")
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(character not in "0123456789abcdef" for character in digest)
                or digest != example_execution_contract_digest(record)
            ):
                raise JobStoreError(
                    f"record {key!r} has an invalid example execution contract digest"
                )
        self._validate_json_shape(record, label=f"record {key!r}")

    def _validate_json_shape(self, value: Any, *, label: str) -> None:
        nodes = 0

        def visit(node: Any, depth: int) -> None:
            nonlocal nodes
            nodes += 1
            if nodes > self.max_record_nodes:
                raise JobStoreError(
                    f"{label} exceeds {self.max_record_nodes} JSON-node limit"
                )
            if isinstance(node, dict):
                if depth > self.max_record_depth:
                    raise JobStoreError(
                        f"{label} exceeds depth {self.max_record_depth}"
                    )
                for child_key, child in node.items():
                    if (
                        not isinstance(child_key, str)
                        or not child_key
                        or len(child_key.encode("utf-8")) > self.max_key_bytes
                    ):
                        raise JobStoreError(f"{label} contains an invalid field name")
                    visit(child, depth + 1)
                return
            if isinstance(node, list):
                if depth > self.max_record_depth:
                    raise JobStoreError(
                        f"{label} exceeds depth {self.max_record_depth}"
                    )
                for child in node:
                    visit(child, depth + 1)
                return
            if isinstance(node, str):
                if len(node.encode("utf-8")) > self.max_string_bytes:
                    raise JobStoreError(
                        f"{label} contains a string larger than {self.max_string_bytes} bytes"
                    )
                return
            if node is None or isinstance(node, (bool, int)):
                return
            if isinstance(node, float):
                if not math.isfinite(node):
                    raise JobStoreError(f"{label} contains a non-finite number")
                return
            raise JobStoreError(f"{label} contains non-JSON data")

        visit(value, 1)

    def _save_locked(self) -> None:
        self._validate_index(self._data)
        try:
            content = json.dumps(
                self._data,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as exc:
            raise JobStoreError("job index is not serializable") from exc
        if len(content) > self.max_index_bytes:
            raise JobStoreError(
                f"job index exceeds {self.max_index_bytes} byte limit"
            )
        temporary = self.path.with_name(
            f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            descriptor = os.open(
                temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
            )
            try:
                with os.fdopen(descriptor, "wb") as file:
                    file.write(content)
                    file.flush()
                    os.fsync(file.fileno())
            except BaseException:
                # fdopen owns the descriptor once constructed.
                raise
            os.replace(temporary, self.path)
            try:
                directory_fd = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                pass
        finally:
            temporary.unlink(missing_ok=True)

    def get(self, key: str) -> dict[str, Any] | None:
        with self._locked(exclusive=False):
            value = self._data.get(key)
            return copy.deepcopy(value) if value is not None else None

    def put(self, key: str, value: dict[str, Any]) -> None:
        if not is_canonical_job_id(key):
            raise JobStoreError(
                "job key must be a canonical printable string of at most "
                f"{MAX_JOB_ID_BYTES} UTF-8 bytes"
            )
        with self._locked(exclusive=True):
            if key in self._data:
                raise JobStoreError(f"job {key!r} already exists")
            if len(self._data) >= self.max_records:
                raise JobStoreError(f"job index reached {self.max_records} record limit")
            self._seq += 1
            stored = copy.deepcopy(value)
            stored["seq"] = self._seq
            stored.setdefault("record_schema_version", JOB_RECORD_SCHEMA_VERSION)
            stored.setdefault("worker_epoch", 0)
            stored.setdefault("worker_owner", None)
            stored.setdefault("worker_active", False)
            self._validate_record(key, stored)
            self._data[key] = stored

    def delete(self, key: str, *, reason: str) -> bool:
        """Delete one queued or terminal projection for rollback/retention only."""

        if not isinstance(reason, str) or not reason.strip():
            raise JobStoreError("delete requires a non-empty reason")
        with self._locked(exclusive=True):
            job = self._data.get(key)
            if job is None:
                return False
            if job.get("worker_active") or job.get("status") in ACTIVE_STATUSES:
                raise JobStoreError("cannot delete active work")
            del self._data[key]
            return True

    def admin_update(self, key: str, *, reason: str, **kwargs: Any) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise JobStoreError("admin update requires a non-empty reason")
        if not kwargs:
            raise JobStoreError("admin update requires at least one field")
        protected = self._ADMIN_IMMUTABLE_FIELDS.intersection(kwargs)
        if protected:
            names = ", ".join(sorted(protected))
            raise JobStoreError(f"admin update cannot mutate protected fields: {names}")
        with self._locked(exclusive=True):
            job = self._data.get(key)
            if job is None:
                raise JobStoreError(f"cannot admin-update unknown run {key!r}")
            if job.get("worker_active") is True:
                raise JobStoreError(
                    "cannot admin-update an active worker; use update_owned with its lease"
                )
            updated = copy.deepcopy(job)
            updated.update(copy.deepcopy(kwargs))
            self._validate_record(key, updated)
            self._data[key] = updated

    def admin_update_if(
        self,
        key: str,
        *,
        reason: str,
        expected: Mapping[str, Any],
        **kwargs: Any,
    ) -> bool:
        """Atomically apply an administrative update if fields still match."""

        if not isinstance(reason, str) or not reason.strip():
            raise JobStoreError("conditional admin update requires a non-empty reason")
        if not isinstance(expected, Mapping) or not expected:
            raise JobStoreError(
                "conditional admin update requires expected fields"
            )
        if not kwargs:
            raise JobStoreError(
                "conditional admin update requires at least one field"
            )
        protected = self._ADMIN_IMMUTABLE_FIELDS.intersection(kwargs)
        if protected:
            names = ", ".join(sorted(protected))
            raise JobStoreError(
                "conditional admin update cannot mutate protected fields: "
                f"{names}"
            )
        expected_values = copy.deepcopy(dict(expected))
        self._validate_json_shape(
            expected_values,
            label="conditional admin update expected fields",
        )
        with self._locked(exclusive=True):
            job = self._data.get(key)
            if job is None:
                raise JobStoreError(
                    f"cannot conditionally admin-update unknown run {key!r}"
                )
            if job.get("worker_active") is True:
                raise JobStoreError(
                    "cannot conditionally admin-update an active worker; "
                    "use update_owned with its lease"
                )
            if any(
                job.get(field_name) != expected_value
                for field_name, expected_value in expected_values.items()
            ):
                return False
            updated = copy.deepcopy(job)
            updated.update(copy.deepcopy(kwargs))
            self._validate_record(key, updated)
            self._data[key] = updated
            return True

    def update(self, key: str, **kwargs: Any) -> None:
        lease = getattr(self._worker_updates, "lease", None)
        if not isinstance(lease, WorkerLease) or lease.run_id != key:
            raise JobStoreError(
                "JobStore.update requires an active worker context for this run; "
                "use update_owned for workers or admin_update with an explicit reason"
            )
        if not self.update_owned(lease, **kwargs):
            raise JobStoreError("worker update rejected because its lease was superseded")

    @contextmanager
    def worker_update_context(self, lease: WorkerLease) -> Iterator[None]:
        if not self.owns_worker(lease):
            raise JobStoreError("cannot bind a worker update context for a stale lease")
        previous = getattr(self._worker_updates, "lease", None)
        self._worker_updates.lease = lease
        try:
            yield
        finally:
            if previous is None:
                del self._worker_updates.lease
            else:
                self._worker_updates.lease = previous

    @staticmethod
    def _next_worker_epoch(job: dict[str, Any]) -> int:
        raw_epoch = job.get("worker_epoch", 0)
        if isinstance(raw_epoch, bool) or not isinstance(raw_epoch, int) or raw_epoch < 0:
            raise JobStoreError("Malformed worker_epoch; expected a non-negative integer")
        return raw_epoch + 1

    @staticmethod
    def _apply_worker_claim(
        run_id: str, job: dict[str, Any], owner: str
    ) -> WorkerLease:
        if not isinstance(owner, str) or not owner.strip():
            raise JobStoreError("worker owner must be a non-empty string")
        epoch = JobStore._next_worker_epoch(job)
        normalized_owner = owner.strip()
        job.update(
            {
                "status": "running" if job.get("status") == "queued" else job["status"],
                "worker_owner": normalized_owner,
                "worker_epoch": epoch,
                "worker_active": True,
            }
        )
        return WorkerLease(run_id=run_id, owner=normalized_owner, epoch=epoch)

    def claim_worker(self, key: str, owner: str) -> WorkerLease:
        with self._locked(exclusive=True):
            job = self._data.get(key)
            if job is None:
                raise JobStoreError(f"cannot claim unknown run {key!r}")
            if job.get("status") not in PENDING_STATUSES | RECOVERABLE_STATUSES:
                raise JobStoreError(
                    f"cannot claim terminal run {key!r} with status {job.get('status')!r}"
                )
            lease = self._apply_worker_claim(key, job, owner)
            self._validate_record(key, job)
            return lease

    def owns_worker(self, lease: WorkerLease) -> bool:
        with self._locked(exclusive=False):
            job = self._data.get(lease.run_id)
            return bool(
                job is not None
                and job.get("worker_active") is True
                and job.get("worker_owner") == lease.owner
                and job.get("worker_epoch") == lease.epoch
            )

    def update_owned(self, lease: WorkerLease, **kwargs: Any) -> bool:
        protected = self._ADMIN_IMMUTABLE_FIELDS.intersection(kwargs)
        if protected:
            names = ", ".join(sorted(protected))
            raise JobStoreError(f"worker update cannot mutate protected fields: {names}")
        with self._locked(exclusive=True):
            job = self._data.get(lease.run_id)
            if not self._lease_matches(job, lease):
                return False
            updated = copy.deepcopy(job)
            updated.update(copy.deepcopy(kwargs))
            if kwargs.get("status") in TERMINAL_STATUSES:
                updated["worker_active"] = False
            self._validate_record(lease.run_id, updated)
            self._data[lease.run_id] = updated
            return True

    @staticmethod
    def _lease_matches(job: dict[str, Any] | None, lease: WorkerLease) -> bool:
        return bool(
            job is not None
            and job.get("worker_active") is True
            and job.get("worker_owner") == lease.owner
            and job.get("worker_epoch") == lease.epoch
        )

    def release_worker(self, lease: WorkerLease) -> bool:
        with self._locked(exclusive=True):
            job = self._data.get(lease.run_id)
            if not self._lease_matches(job, lease):
                return False
            job["worker_active"] = False
            self._validate_record(lease.run_id, job)
            return True

    def fail_worker_launch(self, lease: WorkerLease, *, reason: str) -> bool:
        """Fence a worker that never became ready and make the failure terminal."""

        bounded = self._bounded_reason(reason)
        with self._locked(exclusive=True):
            job = self._data.get(lease.run_id)
            if not self._lease_matches(job, lease):
                return False
            job.update(
                {
                    "status": "error",
                    "error": bounded,
                    "worker_epoch": self._next_worker_epoch(job),
                    "worker_owner": None,
                    "worker_active": False,
                }
            )
            self._validate_record(lease.run_id, job)
            return True

    def fence_worker_for_shutdown(self, lease: WorkerLease, *, reason: str) -> bool:
        """Invalidate a live lease before terminating its complete process tree."""

        bounded = self._bounded_reason(reason)
        with self._locked(exclusive=True):
            job = self._data.get(lease.run_id)
            if not self._lease_matches(job, lease):
                return False
            recovering = bool(job.get("run_dir"))
            job.update(
                {
                    "status": "recovering" if recovering else "error",
                    "previous_status": job.get("status"),
                    "recovery_reason": bounded,
                    "error": None if recovering else bounded,
                    "worker_epoch": self._next_worker_epoch(job),
                    "worker_owner": None,
                    "worker_active": False,
                }
            )
            self._validate_record(lease.run_id, job)
            return True

    @staticmethod
    def _bounded_reason(reason: str) -> str:
        if not isinstance(reason, str) or not reason.strip():
            raise JobStoreError("worker transition requires a non-empty reason")
        encoded = reason.strip().encode("utf-8")
        if len(encoded) > 1024:
            raise JobStoreError("worker transition reason exceeds 1024 UTF-8 bytes")
        return reason.strip()

    def cancel_queued(self, key: str, *, reason: str) -> bool:
        bounded = self._bounded_reason(reason)
        with self._locked(exclusive=True):
            job = self._data.get(key)
            if job is None or job.get("status") != "queued" or job.get("worker_active"):
                return False
            job.update({"status": "canceled", "error": bounded})
            self._validate_record(key, job)
            return True

    def cancel_all_queued(self, *, reason: str) -> tuple[str, ...]:
        """Resolve request-local queue entries that cannot survive API loss."""

        bounded = self._bounded_reason(reason)
        with self._locked(exclusive=True):
            canceled = []
            for key, job in self._data.items():
                if job.get("status") != "queued" or job.get("worker_active"):
                    continue
                job.update({"status": "canceled", "error": bounded})
                self._validate_record(key, job)
                canceled.append(key)
            return tuple(sorted(canceled))

    def claim_recoverable(
        self, owner: str, *, limit: int | None = None
    ) -> list[WorkerLease]:
        claims = self._recover_running(owner=owner, limit=limit)
        return [claim for claim in claims if isinstance(claim, WorkerLease)]

    def recover_running(self) -> list[str]:
        recovered = self._recover_running(owner=None, limit=None)
        return [run_id for run_id in recovered if isinstance(run_id, str)]

    def _recover_running(
        self, *, owner: str | None, limit: int | None
    ) -> list[str | WorkerLease]:
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 0
        ):
            raise JobStoreError("recovery limit must be a non-negative integer")
        missing_reason = (
            "API restarted before this job recorded a durable run directory; "
            "no canonical checkpoint can be recovered. Start a new run to retry."
        )
        with self._locked(exclusive=True):
            recovered: list[str | WorkerLease] = []
            for key, job in sorted(
                self._data.items(), key=lambda item: item[1].get("seq", 0)
            ):
                status = job.get("status")
                if status not in RECOVERABLE_STATUSES:
                    continue
                if limit is not None and len(recovered) >= limit:
                    break
                if job.get("run_dir"):
                    job.update(
                        {
                            "status": "recovering",
                            "previous_status": status,
                            "recovery_reason": (
                                "API restart claimed this job for immutable checkpoint recovery"
                            ),
                        }
                    )
                    if owner is None:
                        job["worker_epoch"] = self._next_worker_epoch(job)
                        job["worker_owner"] = None
                        job["worker_active"] = False
                        recovered.append(key)
                    else:
                        recovered.append(self._apply_worker_claim(key, job, owner))
                else:
                    job["worker_epoch"] = self._next_worker_epoch(job)
                    job.update(
                        {
                            "status": "error",
                            "previous_status": status,
                            "recovery_reason": missing_reason,
                            "error": missing_reason,
                            "worker_owner": None,
                            "worker_active": False,
                        }
                    )
                self._validate_record(key, job)
            return recovered

    def list(
        self, status: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        if status is not None and status not in JOB_STATUSES:
            raise JobStoreError(f"invalid status filter {status!r}")
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 0
            or limit > self.max_list_limit
        ):
            raise JobStoreError(
                f"limit must be an integer between 0 and {self.max_list_limit}"
            )
        with self._locked(exclusive=False):
            items = [copy.deepcopy(item) for item in self._data.values()]
        if status is not None:
            items = [item for item in items if item.get("status") == status]
        items.sort(key=lambda item: item.get("seq", 0), reverse=True)
        return items[:limit]

    def outstanding_count(self) -> int:
        with self._locked(exclusive=False):
            return sum(
                record.get("status") in OUTSTANDING_STATUSES
                for record in self._data.values()
            )

    def all_records(self) -> list[dict[str, Any]]:
        """Return the complete already-bounded local index for maintenance."""

        with self._locked(exclusive=False):
            items = [copy.deepcopy(item) for item in self._data.values()]
        items.sort(key=lambda item: item.get("seq", 0), reverse=True)
        return items

    def outstanding_ids(self) -> tuple[str, ...]:
        with self._locked(exclusive=False):
            return tuple(
                key
                for key, record in sorted(
                    self._data.items(), key=lambda item: item[1].get("seq", 0)
                )
                if record.get("status") in OUTSTANDING_STATUSES
            )

    def constructor_options(self) -> dict[str, int]:
        """Return bounded non-secret settings needed by a spawned child store."""

        return {
            "max_index_bytes": self.max_index_bytes,
            "max_records": self.max_records,
            "max_record_bytes": self.max_record_bytes,
            "max_record_depth": self.max_record_depth,
            "max_record_nodes": self.max_record_nodes,
            "max_key_bytes": self.max_key_bytes,
            "max_string_bytes": self.max_string_bytes,
            "max_list_limit": self.max_list_limit,
        }
