"""Opt-in, dry-run-first retention for bounded local API run directories.

The deletion protocol deliberately separates planning from mutation:

1. inspect one direct child of an explicitly configured root through file
   descriptors and derive a content-bound deletion identifier;
2. durably append a path-free ``planned`` ledger event;
3. atomically rename the directory to its exact tombstone name;
4. re-inspect the renamed tree and verify the ledger hashes;
5. pin the tombstone inode and recursively remove its contents through file
   descriptors; and
6. append ``deleted`` after removing the matching terminal JobStore record.

An interrupted process can resume before or after any one of those steps.  A
disabled policy is a true no-scan no-op: it does not read the JobStore, inspect
roots, create ledger directories, or attempt interrupted cleanup.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from api.jobs import TERMINAL_STATUSES, JobStore


_JOBSTORE_OPTION_KEYS = frozenset(
    {
        "max_index_bytes",
        "max_records",
        "max_record_bytes",
        "max_record_depth",
        "max_record_nodes",
        "max_key_bytes",
        "max_string_bytes",
        "max_list_limit",
    }
)


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


@dataclass(frozen=True)
class RetentionPolicy:
    enabled: bool = False
    dry_run: bool = True
    max_age_seconds: float | None = None
    max_terminal_runs: int | None = None
    max_bytes: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool) or not isinstance(self.dry_run, bool):
            raise ValueError("retention enabled and dry_run must be booleans")
        if self.max_age_seconds is not None and (
            not _is_finite_number(self.max_age_seconds)
            or self.max_age_seconds <= 0
        ):
            raise ValueError("max_age_seconds must be positive and finite when configured")
        for name, value in (
            ("max_terminal_runs", self.max_terminal_runs),
            ("max_bytes", self.max_bytes),
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative integer when configured")
        if self.enabled and not any(
            value is not None
            for value in (
                self.max_age_seconds,
                self.max_terminal_runs,
                self.max_bytes,
            )
        ):
            raise ValueError("enabled retention requires at least one finite maximum")


@dataclass(frozen=True)
class RetentionCandidate:
    run_id: str
    run_id_hash: str
    deletion_id: str
    content_hash: str
    tree_identity_hash: str
    bytes: int
    modified_at: float
    reasons: tuple[str, ...]
    run_dir: Path

    def public(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "run_id_hash": self.run_id_hash,
            "deletion_id": self.deletion_id,
            "content_hash": self.content_hash,
            "tree_identity_hash": self.tree_identity_hash,
            "bytes": self.bytes,
            "modified_at": self.modified_at,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class RetentionPlan:
    enabled: bool
    dry_run: bool
    total_terminal_runs: int
    total_bytes: int
    protected_run_ids: tuple[str, ...]
    candidates: tuple[RetentionCandidate, ...]

    def public(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "dry_run": self.dry_run,
            "total_terminal_runs": self.total_terminal_runs,
            "total_bytes": self.total_bytes,
            "protected_run_ids": list(self.protected_run_ids),
            "candidates": [candidate.public() for candidate in self.candidates],
        }


class RetentionSafetyError(RuntimeError):
    """A candidate could not be proved safe for local recursive deletion."""


@dataclass
class _ScanState:
    digest: Any
    bytes_total: int
    entries_total: int
    latest_mtime: float


@dataclass
class _DeleteState:
    bytes_total: int = 0
    entries_total: int = 0


class RetentionEngine:
    """Plan and optionally execute bounded whole-run retention."""

    LEDGER_SCHEMA = "lattice.retention-deletion.v1"
    MAX_LEDGER_BYTES = 8 * 1024 * 1024
    MAX_CANDIDATE_ENTRIES = 100_000
    MAX_CANDIDATE_BYTES = 2 * 1024 * 1024 * 1024
    MAX_CANDIDATE_DEPTH = 64
    MAX_RUN_ID_BYTES = 4 * 1024
    _LEDGER_KEYS = frozenset(
        {
            "schema",
            "state",
            "deletion_id",
            "run_id",
            "run_id_hash",
            "content_hash",
            "tree_identity_hash",
            "bytes",
            "recorded_at",
        }
    )

    def __init__(
        self,
        *,
        store: JobStore,
        allowed_roots: tuple[Path, ...],
        ledger_path: Path,
        clock=time.time,
    ):
        if not allowed_roots:
            raise ValueError("retention requires at least one explicit allowed root")
        # Path.absolute() is lexical and intentionally performs no filesystem
        # access.  Root validation is deferred until an enabled policy plans or
        # executes work, preserving the disabled no-scan contract.
        roots = tuple(Path(root).absolute() for root in allowed_roots)
        if len(set(roots)) != len(roots):
            raise ValueError("retention allowed roots must be unique")
        self.store = store
        self.allowed_roots = roots
        self.ledger_path = Path(ledger_path).absolute()
        self._clock = clock
        self._root_identities: dict[Path, tuple[int, int]] | None = None

    @staticmethod
    def _empty_plan(policy: RetentionPolicy) -> RetentionPlan:
        return RetentionPlan(
            enabled=policy.enabled,
            dry_run=policy.dry_run,
            total_terminal_runs=0,
            total_bytes=0,
            protected_run_ids=(),
            candidates=(),
        )

    def plan(self, policy: RetentionPolicy) -> RetentionPlan:
        if not policy.enabled:
            return self._empty_plan(policy)
        self._ensure_roots()
        records = self.store.all_records()
        protected = self._protected_run_ids(records)
        eligible: list[RetentionCandidate] = []
        terminal_count = 0
        total_bytes = 0
        now = float(self._clock())
        for record in records:
            if record.get("status") not in TERMINAL_STATUSES:
                continue
            terminal_count += 1
            run_id = record["id"]
            record_is_protected = (
                run_id in protected or self._record_is_protected(record)
            )
            if record_is_protected:
                protected.add(run_id)
            raw_run_dir = record.get("run_dir")
            if not isinstance(raw_run_dir, str) or not raw_run_dir:
                protected.add(run_id)
                continue
            try:
                candidate = self._inspect_candidate(run_id, Path(raw_run_dir))
            except RetentionSafetyError:
                protected.add(run_id)
                continue
            total_bytes += candidate.bytes
            if record_is_protected:
                continue
            reasons: list[str] = []
            if (
                policy.max_age_seconds is not None
                and now - candidate.modified_at > policy.max_age_seconds
            ):
                reasons.append("maximum_age")
            eligible.append(
                RetentionCandidate(
                    **{
                        **candidate.__dict__,
                        "reasons": tuple(reasons),
                    }
                )
            )

        # Oldest first gives deterministic count/byte pressure and preserves
        # the newest terminal evidence whenever a count/size limit is active.
        eligible.sort(key=lambda item: (item.modified_at, item.run_id_hash))
        selected: dict[str, set[str]] = {
            candidate.run_id: set(candidate.reasons)
            for candidate in eligible
            if candidate.reasons
        }
        if policy.max_terminal_runs is not None:
            excess = max(0, terminal_count - policy.max_terminal_runs)
            for candidate in eligible[:excess]:
                selected.setdefault(candidate.run_id, set()).add(
                    "maximum_terminal_runs"
                )
        if policy.max_bytes is not None and total_bytes > policy.max_bytes:
            remaining = total_bytes
            for candidate in eligible:
                if remaining <= policy.max_bytes:
                    break
                selected.setdefault(candidate.run_id, set()).add("maximum_bytes")
                remaining -= candidate.bytes

        candidates = tuple(
            RetentionCandidate(
                **{
                    **candidate.__dict__,
                    "reasons": tuple(sorted(selected[candidate.run_id])),
                }
            )
            for candidate in eligible
            if candidate.run_id in selected
        )
        return RetentionPlan(
            enabled=policy.enabled,
            dry_run=policy.dry_run,
            total_terminal_runs=terminal_count,
            total_bytes=total_bytes,
            protected_run_ids=tuple(sorted(protected)),
            candidates=candidates,
        )

    @staticmethod
    def _record_is_protected(record: dict[str, Any]) -> bool:
        if record.get("pinned") is True:
            return True
        for field in (
            "approval",
            "approvals",
            "pending_approval",
            "child_generations",
            "referenced_artifacts",
        ):
            value = record.get(field)
            if value not in (None, False, (), [], {}):
                return True
        return False

    @staticmethod
    def _relationship_targets(record: dict[str, Any]) -> set[str]:
        targets = {
            value
            for field in ("parent", "parent_run", "pinned_parent")
            if isinstance((value := record.get(field)), str)
        }
        for field in ("parents", "children", "referenced_runs"):
            value = record.get(field)
            if isinstance(value, list):
                targets.update(item for item in value if isinstance(item, str))
        return targets

    @classmethod
    def _protected_run_ids(cls, records: list[dict[str, Any]]) -> set[str]:
        protected = {
            record["id"]
            for record in records
            if record.get("status") not in TERMINAL_STATUSES
        }
        known = {record["id"] for record in records}
        for record in records:
            protected.update(cls._relationship_targets(record) & known)
        return protected

    def _require_run_unprotected(
        self,
        run_id: str,
        *,
        allow_missing: bool = False,
    ) -> dict[str, Any] | None:
        """Re-read all bounded records and fail closed on current protections."""

        records = self.store.all_records()
        record = next((item for item in records if item.get("id") == run_id), None)
        relationship_protected = any(
            run_id in self._relationship_targets(item) for item in records
        )
        if record is None:
            if relationship_protected:
                raise RetentionSafetyError("retention run is currently protected")
            if allow_missing:
                return None
            raise RetentionSafetyError("retention run record is unavailable")
        if (
            record.get("status") not in TERMINAL_STATUSES
            or self._record_is_protected(record)
            or relationship_protected
        ):
            raise RetentionSafetyError("retention run is currently protected")
        return record

    def _ensure_roots(self) -> None:
        if self._root_identities is not None:
            return
        identities: dict[Path, tuple[int, int]] = {}
        for configured in self.allowed_roots:
            try:
                configured_metadata = configured.lstat()
                resolved = configured.resolve(strict=True)
                metadata = resolved.stat()
            except (OSError, RuntimeError) as exc:
                raise RetentionSafetyError("configured retention root is unavailable") from exc
            if stat.S_ISLNK(configured_metadata.st_mode):
                raise RetentionSafetyError("configured retention root is a symbolic link")
            if not stat.S_ISDIR(metadata.st_mode):
                raise RetentionSafetyError("configured retention root is not a directory")
            if resolved in identities:
                raise RetentionSafetyError("configured retention roots resolve ambiguously")
            identities[resolved] = (metadata.st_dev, metadata.st_ino)
        self.allowed_roots = tuple(identities)
        self._root_identities = identities

    @staticmethod
    def _directory_open_flags() -> int:
        if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
            raise RetentionSafetyError("platform lacks no-follow directory inspection")
        return os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY

    def _open_verified_root(self, root: Path) -> int:
        self._ensure_roots()
        assert self._root_identities is not None
        expected = self._root_identities[root]
        try:
            descriptor = os.open(root, self._directory_open_flags())
        except OSError as exc:
            raise RetentionSafetyError("configured retention root cannot be opened") from exc
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISDIR(metadata.st_mode)
            or (metadata.st_dev, metadata.st_ino) != expected
        ):
            os.close(descriptor)
            raise RetentionSafetyError("configured retention root changed during use")
        return descriptor

    @staticmethod
    def _same_entry(first: os.stat_result, second: os.stat_result) -> bool:
        return (
            first.st_dev == second.st_dev
            and first.st_ino == second.st_ino
            and stat.S_IFMT(first.st_mode) == stat.S_IFMT(second.st_mode)
            and first.st_size == second.st_size
            and first.st_mtime_ns == second.st_mtime_ns
        )

    @staticmethod
    def _same_identity(first: os.stat_result, second: os.stat_result) -> bool:
        return (
            first.st_dev == second.st_dev
            and first.st_ino == second.st_ino
            and stat.S_IFMT(first.st_mode) == stat.S_IFMT(second.st_mode)
        )

    def _inspect_candidate(self, run_id: str, run_dir: Path) -> RetentionCandidate:
        if not isinstance(run_id, str) or not run_id:
            raise RetentionSafetyError("run id is invalid")
        try:
            encoded_run_id = run_id.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise RetentionSafetyError("run id is invalid") from exc
        if len(encoded_run_id) > self.MAX_RUN_ID_BYTES:
            raise RetentionSafetyError("run id exceeds the retention bound")
        raw_path = Path(run_dir)
        if not raw_path.is_absolute():
            raise RetentionSafetyError("run directory path must be absolute")
        if ".." in raw_path.parts:
            raise RetentionSafetyError("run directory path contains parent traversal")
        try:
            raw_parent = raw_path.parent.resolve(strict=True)
            resolved = raw_path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise RetentionSafetyError("run directory does not resolve") from exc
        self._ensure_roots()
        if raw_parent not in self.allowed_roots or not raw_path.name:
            raise RetentionSafetyError("retention candidates must be direct children of a root")
        root = raw_parent
        if resolved != root / raw_path.name:
            raise RetentionSafetyError("run directory path traverses a symbolic link")

        root_descriptor = self._open_verified_root(root)
        candidate_descriptor: int | None = None
        try:
            root_metadata = os.fstat(root_descriptor)
            try:
                path_metadata = os.stat(
                    resolved.name,
                    dir_fd=root_descriptor,
                    follow_symlinks=False,
                )
                candidate_descriptor = os.open(
                    resolved.name,
                    self._directory_open_flags(),
                    dir_fd=root_descriptor,
                )
            except OSError as exc:
                raise RetentionSafetyError("run directory is not one real directory") from exc
            candidate_metadata = os.fstat(candidate_descriptor)
            if (
                not self._same_entry(path_metadata, candidate_metadata)
                or not stat.S_ISDIR(candidate_metadata.st_mode)
                or candidate_metadata.st_dev != root_metadata.st_dev
            ):
                raise RetentionSafetyError(
                    "run directory changed or crosses a filesystem boundary"
                )

            state = _ScanState(
                digest=hashlib.sha256(),
                bytes_total=0,
                entries_total=0,
                latest_mtime=candidate_metadata.st_mtime,
            )
            self._scan_directory(
                candidate_descriptor,
                relative=(),
                depth=0,
                root_device=root_metadata.st_dev,
                state=state,
            )
            final_candidate = os.fstat(candidate_descriptor)
            final_path = os.stat(
                resolved.name,
                dir_fd=root_descriptor,
                follow_symlinks=False,
            )
            if (
                not self._same_entry(candidate_metadata, final_candidate)
                or not self._same_entry(final_candidate, final_path)
            ):
                raise RetentionSafetyError("candidate changed during inspection")
        except OSError as exc:
            raise RetentionSafetyError("candidate changed during inspection") from exc
        finally:
            if candidate_descriptor is not None:
                os.close(candidate_descriptor)
            os.close(root_descriptor)

        content_hash = state.digest.hexdigest()
        run_id_hash = hashlib.sha256(encoded_run_id).hexdigest()
        deletion_id = self._deletion_id(run_id_hash, content_hash)
        return RetentionCandidate(
            run_id=run_id,
            run_id_hash=run_id_hash,
            deletion_id=deletion_id,
            content_hash=content_hash,
            tree_identity_hash=self._tree_identity_hash(candidate_metadata),
            bytes=state.bytes_total,
            modified_at=state.latest_mtime,
            reasons=(),
            run_dir=resolved,
        )

    def _scan_directory(
        self,
        descriptor: int,
        *,
        relative: tuple[str, ...],
        depth: int,
        root_device: int,
        state: _ScanState,
    ) -> None:
        if depth > self.MAX_CANDIDATE_DEPTH:
            raise RetentionSafetyError("candidate tree exceeds the depth bound")
        names: list[str] = []
        try:
            with os.scandir(descriptor) as entries:
                for entry in entries:
                    state.entries_total += 1
                    if state.entries_total > self.MAX_CANDIDATE_ENTRIES:
                        raise RetentionSafetyError(
                            "candidate tree exceeds the entry bound"
                        )
                    names.append(entry.name)
        except OSError as exc:
            raise RetentionSafetyError("candidate directory cannot be enumerated") from exc

        for name in sorted(names):
            try:
                name_bytes = name.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise RetentionSafetyError("candidate contains an invalid path name") from exc
            if not name or name in {".", ".."} or b"\x00" in name_bytes:
                raise RetentionSafetyError("candidate contains an invalid path name")
            item_relative = (*relative, name)
            relative_bytes = "/".join(item_relative).encode("utf-8")
            try:
                metadata = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            except OSError as exc:
                raise RetentionSafetyError("candidate changed during inspection") from exc
            if stat.S_ISLNK(metadata.st_mode):
                raise RetentionSafetyError("candidate contains a symbolic link")
            if metadata.st_dev != root_device:
                raise RetentionSafetyError(
                    "candidate crosses a filesystem or mount boundary"
                )
            state.latest_mtime = max(state.latest_mtime, metadata.st_mtime)
            state.digest.update(relative_bytes)
            state.digest.update(b"\x00")

            if stat.S_ISREG(metadata.st_mode):
                if metadata.st_nlink != 1:
                    raise RetentionSafetyError("candidate contains ambiguous hardlinks")
                state.bytes_total += metadata.st_size
                if state.bytes_total > self.MAX_CANDIDATE_BYTES:
                    raise RetentionSafetyError("candidate tree exceeds the byte bound")
                state.digest.update(b"file\x00")
                state.digest.update(str(metadata.st_size).encode("ascii"))
                state.digest.update(b"\x00")
                self._hash_regular_file(descriptor, name, metadata, state)
            elif stat.S_ISDIR(metadata.st_mode):
                if depth >= self.MAX_CANDIDATE_DEPTH:
                    raise RetentionSafetyError("candidate tree exceeds the depth bound")
                state.digest.update(b"directory\x00")
                self._scan_child_directory(
                    descriptor,
                    name,
                    metadata,
                    relative=item_relative,
                    depth=depth + 1,
                    root_device=root_device,
                    state=state,
                )
            else:
                raise RetentionSafetyError("candidate contains a special file")
            state.digest.update(b"\x00")

    def _hash_regular_file(
        self,
        parent_descriptor: int,
        name: str,
        metadata: os.stat_result,
        state: _ScanState,
    ) -> None:
        if not hasattr(os, "O_NOFOLLOW"):
            raise RetentionSafetyError("platform lacks no-follow file inspection")
        try:
            descriptor = os.open(
                name,
                os.O_RDONLY | os.O_NOFOLLOW,
                dir_fd=parent_descriptor,
            )
        except OSError as exc:
            raise RetentionSafetyError("candidate file cannot be opened safely") from exc
        try:
            opened = os.fstat(descriptor)
            if (
                not self._same_entry(metadata, opened)
                or not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
            ):
                raise RetentionSafetyError("candidate changed during inspection")
            remaining = opened.st_size
            while remaining:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    raise RetentionSafetyError("candidate changed during inspection")
                state.digest.update(chunk)
                remaining -= len(chunk)
            if os.read(descriptor, 1):
                raise RetentionSafetyError("candidate changed during inspection")
            final_opened = os.fstat(descriptor)
            final_path = os.stat(
                name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
            if (
                not self._same_entry(opened, final_opened)
                or not self._same_entry(final_opened, final_path)
                or final_opened.st_nlink != 1
            ):
                raise RetentionSafetyError("candidate changed during inspection")
        except OSError as exc:
            raise RetentionSafetyError("candidate changed during inspection") from exc
        finally:
            os.close(descriptor)

    def _scan_child_directory(
        self,
        parent_descriptor: int,
        name: str,
        metadata: os.stat_result,
        *,
        relative: tuple[str, ...],
        depth: int,
        root_device: int,
        state: _ScanState,
    ) -> None:
        try:
            descriptor = os.open(
                name,
                self._directory_open_flags(),
                dir_fd=parent_descriptor,
            )
        except OSError as exc:
            raise RetentionSafetyError("candidate directory cannot be opened safely") from exc
        try:
            opened = os.fstat(descriptor)
            if (
                not self._same_entry(metadata, opened)
                or not stat.S_ISDIR(opened.st_mode)
                or opened.st_dev != root_device
            ):
                raise RetentionSafetyError("candidate changed during inspection")
            self._scan_directory(
                descriptor,
                relative=relative,
                depth=depth,
                root_device=root_device,
                state=state,
            )
            final_opened = os.fstat(descriptor)
            final_path = os.stat(
                name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
            if (
                not self._same_entry(opened, final_opened)
                or not self._same_entry(final_opened, final_path)
            ):
                raise RetentionSafetyError("candidate changed during inspection")
        except OSError as exc:
            raise RetentionSafetyError("candidate changed during inspection") from exc
        finally:
            os.close(descriptor)

    def execute(self, policy: RetentionPolicy) -> RetentionPlan:
        if not policy.enabled:
            return self._empty_plan(policy)
        if policy.dry_run:
            return self.plan(policy)
        self._require_safe_recursive_delete()
        # Complete any prior hash-bound transaction before selecting new work.
        self.resume_interrupted()
        plan = self.plan(policy)
        for candidate in plan.candidates:
            self._delete_candidate(candidate)
        return plan

    @staticmethod
    def _require_safe_recursive_delete() -> None:
        required_dir_fd = (os.open, os.stat, os.unlink, os.rmdir)
        if (
            not hasattr(os, "O_NOFOLLOW")
            or not hasattr(os, "O_DIRECTORY")
            or any(function not in os.supports_dir_fd for function in required_dir_fd)
            or os.stat not in os.supports_follow_symlinks
            or os.scandir not in os.supports_fd
        ):
            raise RetentionSafetyError("platform lacks fd-safe recursive deletion")

    def _delete_candidate(self, candidate: RetentionCandidate) -> None:
        current = self._current_record_candidate(candidate.run_id)
        self._require_same_candidate(candidate, current, "candidate changed after planning")
        tombstone = candidate.run_dir.with_name(
            f".lattice-delete-{candidate.deletion_id}"
        )
        if self._entry_exists(tombstone):
            raise RetentionSafetyError("retention tombstone already exists")
        self._require_run_unprotected(candidate.run_id)
        self._append_ledger("planned", candidate)
        self._require_run_unprotected(candidate.run_id)
        self._rename_direct(candidate.run_dir, tombstone)

        # The rename closes the path-swap window between the preflight scan and
        # recursive deletion.  Any substituted tree is quarantined but never
        # recursively removed unless its complete content hash still matches.
        quarantined = self._inspect_candidate(candidate.run_id, tombstone)
        self._require_same_candidate(
            candidate,
            quarantined,
            "candidate changed while entering retention tombstone",
        )
        if self._entry_exists(candidate.run_dir):
            raise RetentionSafetyError("run directory was recreated during retention")
        # ``deleting`` is appended only after the full post-rename hash check.
        # A killed recursive removal may then leave a partial tree; resume can safely
        # continue it by verifying the tombstone directory's pinned identity.
        self._require_run_unprotected(candidate.run_id)
        self._append_ledger("deleting", candidate)
        self._require_run_unprotected(candidate.run_id)
        self._remove_verified_tombstone(candidate, tombstone)

    def resume_interrupted(self) -> None:
        """Finish planned tombstones idempotently before selecting new work."""

        self._require_safe_recursive_delete()
        self._ensure_roots()
        states = self._ledger_states()
        for deletion_id, record in sorted(states.items()):
            if record["state"] == "deleted":
                continue
            self._resume_record(deletion_id, record)

    def _resume_record(self, deletion_id: str, record: dict[str, Any]) -> None:
        run_id = record["run_id"]
        tombstone_name = f".lattice-delete-{deletion_id}"
        matches = [
            root / tombstone_name
            for root in self.allowed_roots
            if self._entry_exists(root / tombstone_name)
        ]
        if len(matches) > 1:
            raise RetentionSafetyError("ambiguous interrupted retention tombstone")

        existing = self._require_run_unprotected(run_id, allow_missing=True)

        if not matches:
            if existing is None:
                if record["state"] != "deleting":
                    raise RetentionSafetyError(
                        "planned retention tree disappeared before quarantine"
                    )
                self._require_run_unprotected(run_id, allow_missing=True)
                self._append_deleted_record(record)
                return
            raw_run_dir = existing.get("run_dir")
            if not isinstance(raw_run_dir, str) or not raw_run_dir:
                raise RetentionSafetyError("planned retention run path is unavailable")
            original = Path(raw_run_dir)
            if not self._entry_exists(original):
                if record["state"] != "deleting":
                    raise RetentionSafetyError(
                        "planned retention tree disappeared before quarantine"
                    )
                # Crash after recursive removal and before metadata/ledger completion.
                self._require_run_unprotected(run_id)
                self.store.delete(run_id, reason="resume completed retention deletion")
                self._require_run_unprotected(run_id, allow_missing=True)
                self._append_deleted_record(record)
                return
            if record["state"] == "deleting":
                raise RetentionSafetyError(
                    "original run path was recreated after deletion began"
                )
            current = self._inspect_candidate(run_id, original)
            self._require_ledger_candidate(record, current)
            tombstone = current.run_dir.with_name(tombstone_name)
            if self._entry_exists(tombstone):
                raise RetentionSafetyError("retention tombstone appeared ambiguously")
            self._require_run_unprotected(run_id)
            self._rename_direct(current.run_dir, tombstone)
        else:
            tombstone = matches[0]

        current = self._inspect_candidate(run_id, tombstone)
        self._require_ledger_candidate(
            record,
            current,
            allow_partial_tombstone=record["state"] == "deleting",
        )
        existing = self._require_run_unprotected(run_id, allow_missing=True)
        if existing is not None:
            original = self._validated_record_path(existing)
            if self._entry_exists(original):
                raise RetentionSafetyError(
                    "original run path is occupied beside retention tombstone"
                )
        if record["state"] == "planned":
            record = self._record_with_state(record, "deleting")
            self._require_run_unprotected(run_id, allow_missing=True)
            self._append_raw_ledger(record)
        self._require_run_unprotected(run_id, allow_missing=True)
        self._remove_verified_tombstone(current, tombstone, ledger_record=record)

    def _remove_verified_tombstone(
        self,
        candidate: RetentionCandidate,
        tombstone: Path,
        *,
        ledger_record: dict[str, Any] | None = None,
    ) -> None:
        self._require_safe_recursive_delete()
        deletion_id = (
            candidate.deletion_id
            if ledger_record is None
            else ledger_record["deletion_id"]
        )
        expected_name = f".lattice-delete-{deletion_id}"
        if (
            tombstone.parent not in self.allowed_roots
            or tombstone.name != expected_name
            or ".." in tombstone.parts
        ):
            raise RetentionSafetyError("retention tombstone path is invalid")
        self._require_run_unprotected(candidate.run_id, allow_missing=True)

        root_descriptor = self._open_verified_root(tombstone.parent)
        tombstone_descriptor: int | None = None
        try:
            root_metadata = os.fstat(root_descriptor)
            try:
                path_metadata = os.stat(
                    tombstone.name,
                    dir_fd=root_descriptor,
                    follow_symlinks=False,
                )
                tombstone_descriptor = os.open(
                    tombstone.name,
                    self._directory_open_flags(),
                    dir_fd=root_descriptor,
                )
            except OSError as exc:
                raise RetentionSafetyError(
                    "retention tombstone cannot be pinned safely"
                ) from exc
            pinned_metadata = os.fstat(tombstone_descriptor)
            if (
                not self._same_entry(path_metadata, pinned_metadata)
                or not stat.S_ISDIR(pinned_metadata.st_mode)
                or pinned_metadata.st_dev != root_metadata.st_dev
                or self._tree_identity_hash(pinned_metadata)
                != candidate.tree_identity_hash
            ):
                raise RetentionSafetyError("retention tombstone identity changed")

            self._require_run_unprotected(candidate.run_id, allow_missing=True)
            self._remove_directory_contents(
                tombstone_descriptor,
                depth=0,
                root_device=root_metadata.st_dev,
                state=_DeleteState(),
            )
            final_pinned = os.fstat(tombstone_descriptor)
            try:
                final_path = os.stat(
                    tombstone.name,
                    dir_fd=root_descriptor,
                    follow_symlinks=False,
                )
            except OSError as exc:
                raise RetentionSafetyError(
                    "retention tombstone changed during deletion"
                ) from exc
            if (
                not self._same_identity(final_pinned, final_path)
                or self._tree_identity_hash(final_pinned)
                != candidate.tree_identity_hash
            ):
                raise RetentionSafetyError(
                    "retention tombstone changed during deletion"
                )
            self._require_run_unprotected(candidate.run_id, allow_missing=True)
            pinned_path = self._descriptor_path(tombstone_descriptor)
            try:
                self._rmdir_entry(tombstone.name, root_descriptor)
            except OSError as exc:
                raise RetentionSafetyError(
                    "retention tombstone could not be removed safely"
                ) from exc
            self._require_pinned_directory_unlinked(
                tombstone_descriptor,
                parent_descriptor=root_descriptor,
                name=tombstone.name,
                prior_descriptor_path=pinned_path,
            )
            os.fsync(root_descriptor)
        finally:
            if tombstone_descriptor is not None:
                os.close(tombstone_descriptor)
            os.close(root_descriptor)

        existing = self._require_run_unprotected(
            candidate.run_id,
            allow_missing=True,
        )
        if existing is not None:
            original = self._validated_record_path(existing)
            if self._entry_exists(original):
                raise RetentionSafetyError("run path was recreated before metadata deletion")
            self._require_run_unprotected(candidate.run_id)
            self.store.delete(
                candidate.run_id,
                reason="retention deletion completed",
            )
        self._require_run_unprotected(candidate.run_id, allow_missing=True)
        if ledger_record is None:
            self._append_ledger("deleted", candidate)
        else:
            self._append_deleted_record(ledger_record)

    def _remove_directory_contents(
        self,
        descriptor: int,
        *,
        depth: int,
        root_device: int,
        state: _DeleteState,
    ) -> None:
        """Remove one pinned directory tree without resolving child paths."""

        if depth > self.MAX_CANDIDATE_DEPTH:
            raise RetentionSafetyError("tombstone tree exceeds the depth bound")
        names: list[str] = []
        try:
            with os.scandir(descriptor) as entries:
                for entry in entries:
                    state.entries_total += 1
                    if state.entries_total > self.MAX_CANDIDATE_ENTRIES:
                        raise RetentionSafetyError(
                            "tombstone tree exceeds the entry bound"
                        )
                    names.append(entry.name)
        except OSError as exc:
            raise RetentionSafetyError(
                "retention tombstone cannot be enumerated"
            ) from exc

        for name in sorted(names):
            self._validate_entry_name(name)
            try:
                metadata = os.stat(
                    name,
                    dir_fd=descriptor,
                    follow_symlinks=False,
                )
            except OSError as exc:
                raise RetentionSafetyError(
                    "retention tombstone changed during deletion"
                ) from exc
            if stat.S_ISLNK(metadata.st_mode):
                raise RetentionSafetyError("retention tombstone contains a symbolic link")
            if metadata.st_dev != root_device:
                raise RetentionSafetyError(
                    "retention tombstone crosses a filesystem or mount boundary"
                )
            if stat.S_ISREG(metadata.st_mode):
                if metadata.st_nlink != 1:
                    raise RetentionSafetyError(
                        "retention tombstone contains ambiguous hardlinks"
                    )
                state.bytes_total += metadata.st_size
                if state.bytes_total > self.MAX_CANDIDATE_BYTES:
                    raise RetentionSafetyError(
                        "retention tombstone exceeds the byte bound"
                    )
                self._remove_pinned_regular_file(descriptor, name, metadata)
            elif stat.S_ISDIR(metadata.st_mode):
                if depth >= self.MAX_CANDIDATE_DEPTH:
                    raise RetentionSafetyError(
                        "retention tombstone exceeds the depth bound"
                    )
                self._remove_pinned_child_directory(
                    descriptor,
                    name,
                    metadata,
                    depth=depth + 1,
                    root_device=root_device,
                    state=state,
                )
            else:
                raise RetentionSafetyError("retention tombstone contains a special file")

    @staticmethod
    def _validate_entry_name(name: str) -> None:
        try:
            encoded = name.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise RetentionSafetyError(
                "retention tombstone contains an invalid path name"
            ) from exc
        if not name or name in {".", ".."} or b"\x00" in encoded:
            raise RetentionSafetyError(
                "retention tombstone contains an invalid path name"
            )

    def _remove_pinned_regular_file(
        self,
        parent_descriptor: int,
        name: str,
        metadata: os.stat_result,
    ) -> None:
        flags = os.O_RDONLY | os.O_NOFOLLOW
        if hasattr(os, "O_NONBLOCK"):
            flags |= os.O_NONBLOCK
        try:
            descriptor = os.open(name, flags, dir_fd=parent_descriptor)
        except OSError as exc:
            raise RetentionSafetyError(
                "retention tombstone file cannot be pinned safely"
            ) from exc
        try:
            pinned = os.fstat(descriptor)
            if (
                not self._same_entry(metadata, pinned)
                or not stat.S_ISREG(pinned.st_mode)
                or pinned.st_nlink != 1
            ):
                raise RetentionSafetyError(
                    "retention tombstone changed during deletion"
                )
            final_path = os.stat(
                name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
            if not self._same_entry(pinned, final_path):
                raise RetentionSafetyError(
                    "retention tombstone changed during deletion"
                )
            os.unlink(name, dir_fd=parent_descriptor)
            if os.fstat(descriptor).st_nlink != 0:
                raise RetentionSafetyError(
                    "retention tombstone file unlink was not inode-bound"
                )
        except OSError as exc:
            raise RetentionSafetyError(
                "retention tombstone file could not be removed safely"
            ) from exc
        finally:
            os.close(descriptor)

    def _remove_pinned_child_directory(
        self,
        parent_descriptor: int,
        name: str,
        metadata: os.stat_result,
        *,
        depth: int,
        root_device: int,
        state: _DeleteState,
    ) -> None:
        try:
            descriptor = os.open(
                name,
                self._directory_open_flags(),
                dir_fd=parent_descriptor,
            )
        except OSError as exc:
            raise RetentionSafetyError(
                "retention tombstone directory cannot be pinned safely"
            ) from exc
        try:
            pinned = os.fstat(descriptor)
            if (
                not self._same_entry(metadata, pinned)
                or not stat.S_ISDIR(pinned.st_mode)
                or pinned.st_dev != root_device
            ):
                raise RetentionSafetyError(
                    "retention tombstone changed during deletion"
                )
            self._remove_directory_contents(
                descriptor,
                depth=depth,
                root_device=root_device,
                state=state,
            )
            final_pinned = os.fstat(descriptor)
            final_path = os.stat(
                name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
            if not self._same_identity(final_pinned, final_path):
                raise RetentionSafetyError(
                    "retention tombstone changed during deletion"
                )
            pinned_path = self._descriptor_path(descriptor)
            self._rmdir_entry(name, parent_descriptor)
            self._require_pinned_directory_unlinked(
                descriptor,
                parent_descriptor=parent_descriptor,
                name=name,
                prior_descriptor_path=pinned_path,
            )
        except OSError as exc:
            raise RetentionSafetyError(
                "retention tombstone directory could not be removed safely"
            ) from exc
        finally:
            os.close(descriptor)

    @staticmethod
    def _rmdir_entry(name: str, parent_descriptor: int) -> None:
        os.rmdir(name, dir_fd=parent_descriptor)

    @staticmethod
    def _descriptor_path(descriptor: int) -> bytes | None:
        """Return macOS's kernel path for an open descriptor when available."""

        try:
            import fcntl
        except ImportError:  # pragma: no cover - release hosts are POSIX
            return None
        command = getattr(fcntl, "F_GETPATH", None)
        if command is None:
            return None
        try:
            raw = fcntl.fcntl(descriptor, command, b"\x00" * 1024)
        except (OSError, ValueError):
            return None
        if not isinstance(raw, bytes):
            return None
        path = raw.split(b"\x00", 1)[0]
        return path or None

    def _require_pinned_directory_unlinked(
        self,
        descriptor: int,
        *,
        parent_descriptor: int,
        name: str,
        prior_descriptor_path: bytes | None,
    ) -> None:
        """Fail unless the rmdir just performed removed the pinned directory."""

        try:
            os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise RetentionSafetyError(
                "retention directory unlink could not be verified"
            ) from exc
        else:
            raise RetentionSafetyError(
                "retention directory name was recreated during deletion"
            )

        # Linux reports zero links for an open, removed directory. APFS keeps
        # st_nlink unchanged, so on macOS also require F_GETPATH to retain the
        # exact pre-rmdir path; a renamed pinned inode exposes a different path.
        if os.fstat(descriptor).st_nlink == 0:
            return
        current_descriptor_path = self._descriptor_path(descriptor)
        if (
            prior_descriptor_path is None
            or current_descriptor_path is None
            or current_descriptor_path != prior_descriptor_path
        ):
            raise RetentionSafetyError(
                "retention directory unlink was not inode-bound"
            )

    def _current_record_candidate(self, run_id: str) -> RetentionCandidate:
        record = self._require_run_unprotected(run_id)
        assert record is not None
        raw_run_dir = record.get("run_dir")
        if not isinstance(raw_run_dir, str) or not raw_run_dir:
            raise RetentionSafetyError("retention candidate path is unavailable")
        return self._inspect_candidate(run_id, Path(raw_run_dir))

    def _validated_record_path(self, record: dict[str, Any]) -> Path:
        raw_run_dir = record.get("run_dir")
        if not isinstance(raw_run_dir, str) or not raw_run_dir:
            raise RetentionSafetyError("retention record path is unavailable")
        path = Path(raw_run_dir)
        if not path.is_absolute():
            raise RetentionSafetyError("retention record path must be absolute")
        if ".." in path.parts:
            raise RetentionSafetyError("retention record path contains parent traversal")
        try:
            parent = path.parent.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise RetentionSafetyError("retention record parent is unavailable") from exc
        if parent not in self.allowed_roots or not path.name:
            raise RetentionSafetyError("retention record path is not a direct root child")
        return parent / path.name

    def _rename_direct(self, source: Path, destination: Path) -> None:
        if source.parent != destination.parent or source.parent not in self.allowed_roots:
            raise RetentionSafetyError("retention rename is not confined to one root")
        root_descriptor = self._open_verified_root(source.parent)
        try:
            try:
                os.replace(
                    source.name,
                    destination.name,
                    src_dir_fd=root_descriptor,
                    dst_dir_fd=root_descriptor,
                )
                os.fsync(root_descriptor)
            except OSError as exc:
                raise RetentionSafetyError("retention tombstone rename failed") from exc
        finally:
            os.close(root_descriptor)

    @staticmethod
    def _require_same_candidate(
        expected: RetentionCandidate,
        current: RetentionCandidate,
        message: str,
    ) -> None:
        if (
            expected.run_id_hash != current.run_id_hash
            or expected.content_hash != current.content_hash
            or expected.tree_identity_hash != current.tree_identity_hash
            or expected.deletion_id != current.deletion_id
            or expected.bytes != current.bytes
        ):
            raise RetentionSafetyError(message)

    def _require_ledger_candidate(
        self,
        record: dict[str, Any],
        current: RetentionCandidate,
        *,
        allow_partial_tombstone: bool = False,
    ) -> None:
        identity_mismatch = (
            current.run_id != record["run_id"]
            or current.run_id_hash != record["run_id_hash"]
            or current.tree_identity_hash != record["tree_identity_hash"]
        )
        content_mismatch = (
            current.content_hash != record["content_hash"]
            or current.deletion_id != record["deletion_id"]
            or current.bytes != record["bytes"]
        )
        if identity_mismatch or (content_mismatch and not allow_partial_tombstone):
            raise RetentionSafetyError("interrupted retention tombstone changed")

    def _entry_exists(self, path: Path) -> bool:
        try:
            root = path.parent.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise RetentionSafetyError("retention entry parent is unavailable") from exc
        if root not in self.allowed_roots or not path.name:
            raise RetentionSafetyError("retention entry is not a direct root child")
        descriptor = self._open_verified_root(root)
        try:
            try:
                os.stat(path.name, dir_fd=descriptor, follow_symlinks=False)
            except FileNotFoundError:
                return False
            except OSError as exc:
                raise RetentionSafetyError("retention entry cannot be inspected") from exc
            return True
        finally:
            os.close(descriptor)

    @staticmethod
    def _deletion_id(run_id_hash: str, content_hash: str) -> str:
        return hashlib.sha256(
            f"{run_id_hash}:{content_hash}".encode("ascii")
        ).hexdigest()[:32]

    @staticmethod
    def _tree_identity_hash(metadata: os.stat_result) -> str:
        return hashlib.sha256(
            f"{metadata.st_dev}:{metadata.st_ino}".encode("ascii")
        ).hexdigest()

    def _append_ledger(self, state: str, candidate: RetentionCandidate) -> None:
        self._append_raw_ledger(
            {
                "schema": self.LEDGER_SCHEMA,
                "state": state,
                "deletion_id": candidate.deletion_id,
                "run_id": candidate.run_id,
                "run_id_hash": candidate.run_id_hash,
                "content_hash": candidate.content_hash,
                "tree_identity_hash": candidate.tree_identity_hash,
                "bytes": candidate.bytes,
                "recorded_at": float(self._clock()),
            }
        )

    def _append_deleted_record(self, record: dict[str, Any]) -> None:
        self._append_raw_ledger(self._record_with_state(record, "deleted"))

    def _record_with_state(
        self,
        record: dict[str, Any],
        state: str,
    ) -> dict[str, Any]:
        return {
            **record,
            "state": state,
            "recorded_at": float(self._clock()),
        }

    def _append_raw_ledger(self, record: dict[str, Any]) -> None:
        self._validate_ledger_record(record)
        encoded = (
            json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        if self.ledger_path.is_symlink():
            raise RetentionSafetyError("retention ledger is a symbolic link")
        if not hasattr(os, "O_NOFOLLOW"):
            raise RetentionSafetyError("platform lacks no-follow ledger access")
        existed = self.ledger_path.exists()
        try:
            descriptor = os.open(
                self.ledger_path,
                os.O_APPEND | os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                0o600,
            )
        except OSError as exc:
            raise RetentionSafetyError("retention ledger cannot be opened safely") from exc
        try:
            self._lock_ledger(descriptor, exclusive=True)
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise RetentionSafetyError("retention ledger is not one regular file")
            if metadata.st_size + len(encoded) > self.MAX_LEDGER_BYTES:
                raise RetentionSafetyError("retention ledger reached its byte limit")
            os.lseek(descriptor, 0, os.SEEK_SET)
            existing_content = self._read_exact_file(
                descriptor,
                metadata.st_size,
                changed_message="retention ledger changed while appending",
            )
            states = self._parse_ledger_bytes(existing_content)
            self._validate_ledger_transition(states, record)
            view = memoryview(encoded)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise RetentionSafetyError("retention ledger write was incomplete")
                view = view[written:]
            os.fsync(descriptor)
        finally:
            self._unlock_ledger(descriptor)
            os.close(descriptor)
        if not existed:
            self._fsync_directory(self.ledger_path.parent)

    @staticmethod
    def _lock_ledger(descriptor: int, *, exclusive: bool) -> None:
        try:
            import fcntl
        except ImportError as exc:  # pragma: no cover - release hosts are POSIX
            raise RetentionSafetyError("retention ledger requires POSIX locking") from exc
        fcntl.flock(descriptor, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)

    @staticmethod
    def _unlock_ledger(descriptor: int) -> None:
        try:
            import fcntl
        except ImportError:  # pragma: no cover - paired lock already failed
            return
        fcntl.flock(descriptor, fcntl.LOCK_UN)

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        if not hasattr(os, "O_DIRECTORY"):
            return
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            return
        try:
            os.fsync(descriptor)
        except OSError:
            # Some supported filesystems do not implement directory fsync; the
            # content file itself has already been fsynced.
            pass
        finally:
            os.close(descriptor)

    def _ledger_states(self) -> dict[str, dict[str, Any]]:
        if not os.path.lexists(self.ledger_path):
            return {}
        if self.ledger_path.is_symlink() or not hasattr(os, "O_NOFOLLOW"):
            raise RetentionSafetyError("retention ledger cannot be read safely")
        try:
            descriptor = os.open(self.ledger_path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as exc:
            raise RetentionSafetyError("retention ledger cannot be opened safely") from exc
        try:
            self._lock_ledger(descriptor, exclusive=False)
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_size > self.MAX_LEDGER_BYTES
            ):
                raise RetentionSafetyError("retention ledger exceeds its safety bounds")
            content = self._read_exact_file(
                descriptor,
                before.st_size,
                changed_message="retention ledger changed while reading",
            )
            after = os.fstat(descriptor)
            if not self._same_entry(before, after):
                raise RetentionSafetyError("retention ledger changed while reading")
        finally:
            self._unlock_ledger(descriptor)
            os.close(descriptor)
        return self._parse_ledger_bytes(content)

    @staticmethod
    def _read_exact_file(
        descriptor: int,
        size: int,
        *,
        changed_message: str,
    ) -> bytes:
        chunks: list[bytes] = []
        remaining = size
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                raise RetentionSafetyError(changed_message)
            chunks.append(chunk)
            remaining -= len(chunk)
        if os.read(descriptor, 1):
            raise RetentionSafetyError(changed_message)
        return b"".join(chunks)

    def _parse_ledger_bytes(self, content: bytes) -> dict[str, dict[str, Any]]:
        try:
            lines = content.decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise RetentionSafetyError("retention ledger is malformed") from exc
        states: dict[str, dict[str, Any]] = {}
        for line in lines:
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, RecursionError) as exc:
                raise RetentionSafetyError("retention ledger is malformed") from exc
            self._validate_ledger_record(record)
            deletion_id = record["deletion_id"]
            previous = states.get(deletion_id)
            if previous is None:
                if record["state"] != "planned":
                    raise RetentionSafetyError(
                        "retention ledger deletion lacks a planned event"
                    )
            else:
                immutable = self._LEDGER_KEYS - {"state", "recorded_at"}
                expected_state = {
                    "planned": "deleting",
                    "deleting": "deleted",
                }.get(previous["state"])
                if record["state"] != expected_state:
                    raise RetentionSafetyError("retention ledger transition is invalid")
                if any(previous[key] != record[key] for key in immutable):
                    raise RetentionSafetyError("retention ledger hashes changed across states")
            states[deletion_id] = record
        return states

    def _validate_ledger_transition(
        self,
        states: dict[str, dict[str, Any]],
        record: dict[str, Any],
    ) -> None:
        previous = states.get(record["deletion_id"])
        if previous is None:
            if record["state"] != "planned":
                raise RetentionSafetyError(
                    "retention ledger deletion lacks a planned event"
                )
            return
        immutable = self._LEDGER_KEYS - {"state", "recorded_at"}
        expected_state = {
            "planned": "deleting",
            "deleting": "deleted",
        }.get(previous["state"])
        if record["state"] != expected_state:
            raise RetentionSafetyError("retention ledger transition is invalid")
        if any(previous[key] != record[key] for key in immutable):
            raise RetentionSafetyError("retention ledger hashes changed across states")

    def _validate_ledger_record(self, record: Any) -> None:
        if not isinstance(record, dict) or set(record) != self._LEDGER_KEYS:
            raise RetentionSafetyError("retention ledger record is malformed")
        if (
            record.get("schema") != self.LEDGER_SCHEMA
            or record.get("state") not in {"planned", "deleting", "deleted"}
        ):
            raise RetentionSafetyError("retention ledger record is malformed")
        run_id = record.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise RetentionSafetyError("retention ledger run id is malformed")
        try:
            run_id_bytes = run_id.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise RetentionSafetyError("retention ledger run id is malformed") from exc
        if len(run_id_bytes) > self.MAX_RUN_ID_BYTES:
            raise RetentionSafetyError("retention ledger run id is malformed")
        run_id_hash = record.get("run_id_hash")
        content_hash = record.get("content_hash")
        tree_identity_hash = record.get("tree_identity_hash")
        deletion_id = record.get("deletion_id")
        if (
            not self._is_lower_hex(run_id_hash, 64)
            or not self._is_lower_hex(content_hash, 64)
            or not self._is_lower_hex(tree_identity_hash, 64)
            or not self._is_lower_hex(deletion_id, 32)
        ):
            raise RetentionSafetyError("retention ledger hashes are malformed")
        if run_id_hash != hashlib.sha256(run_id_bytes).hexdigest():
            raise RetentionSafetyError("retention ledger run hash does not match")
        if deletion_id != self._deletion_id(run_id_hash, content_hash):
            raise RetentionSafetyError("retention ledger deletion hash does not match")
        byte_count = record.get("bytes")
        if (
            isinstance(byte_count, bool)
            or not isinstance(byte_count, int)
            or not 0 <= byte_count <= self.MAX_CANDIDATE_BYTES
        ):
            raise RetentionSafetyError("retention ledger byte count is malformed")
        recorded_at = record.get("recorded_at")
        if (
            not _is_finite_number(recorded_at)
            or recorded_at < 0
        ):
            raise RetentionSafetyError("retention ledger timestamp is malformed")

    @staticmethod
    def _is_lower_hex(value: Any, length: int) -> bool:
        return (
            isinstance(value, str)
            and len(value) == length
            and all(character in "0123456789abcdef" for character in value)
        )


def execute_retention_job(
    store_path: str,
    allowed_roots: tuple[str, ...],
    ledger_path: str,
    policy: RetentionPolicy,
    store_options: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Spawn-safe one-shot retention target for a lifecycle supervisor.

    The caller owns the process deadline and may terminate this function at any
    point; the ledger/tombstone protocol makes a later invocation resumable.
    The disabled guard intentionally precedes JobStore construction so it is a
    true no-filesystem-scan no-op even in a fresh child process.
    """

    if not policy.enabled:
        return RetentionEngine._empty_plan(policy).public()
    options = {} if store_options is None else store_options
    if (
        not isinstance(options, dict)
        or len(options) > len(_JOBSTORE_OPTION_KEYS)
        or not set(options).issubset(_JOBSTORE_OPTION_KEYS)
        or any(
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
            for value in options.values()
        )
    ):
        raise ValueError("retention JobStore options are malformed or unbounded")
    store = JobStore(Path(store_path), **options)
    engine = RetentionEngine(
        store=store,
        allowed_roots=tuple(Path(root) for root in allowed_roots),
        ledger_path=Path(ledger_path),
    )
    return engine.execute(policy).public()
