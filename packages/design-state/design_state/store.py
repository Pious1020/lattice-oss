"""File-based design-state store with content-hash versioning (ADR-004).

Layout:  <root>/entities/<id>.json   one file per entity
         <root>/versions.jsonl       append-only version log
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import math
import os
import shutil
import stat
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

from .models import Entity, Version, parse_entity


_EXPECTED_PARENT_UNSET: Final = object()
_COMMIT_LOCK_TIMEOUT_SECONDS: Final = 30.0
_LOCK_POLL_INTERVAL_SECONDS: Final = 0.01
_PROCESS_LOCK_OWNERS: dict[str, tuple[int, int]] = {}
_PROCESS_LOCK_OWNERS_GUARD = threading.Lock()


class StoreLockedError(Exception):
    """Raised when the safe exclusive store lock cannot be acquired."""

    pass


class _StoreLockContendedError(StoreLockedError):
    """Internal distinction for safe best-effort startup recovery."""


class StoreHeadChangedError(RuntimeError):
    """Raised when a commit's compare-and-swap parent is no longer current."""

    def __init__(self, *, expected_parent: str | None, actual_parent: str | None):
        self.expected_parent = expected_parent
        self.actual_parent = actual_parent
        super().__init__(
            "Store head changed before commit: "
            f"expected {expected_parent!r}, found {actual_parent!r}"
        )


def _generation_sort_key(version_id: str) -> tuple[int, str]:
    """Order generations by their numeric Version suffix (``ver-0007`` -> 7)."""
    tail = version_id.rsplit("-", 1)[-1]
    return (int(tail), version_id) if tail.isdigit() else (-1, version_id)


class StateStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._restored_head_version: str | None = None
        self._restored_latest_generation: str | None = None
        self._lock_owner: tuple[int, int] | None = None
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock_namespace = str(self.root.resolve())
        self._type_index: dict[str, list[Entity]] | None = None
        # Startup recovery mutates store paths and therefore shares the same lock
        # as commit/publication. A reader that opens during another mutation may
        # defer recovery, but it must never remove that mutation's staging paths.
        try:
            with self.lock():
                self._recover_interrupted_head_restore()
                (self.root / "entities").mkdir(parents=True, exist_ok=True)
                self._recover_interrupted_staged_publication()
                self._cleanup_partial_generations()
        except _StoreLockContendedError:
            if not (self.root / "entities").is_dir():
                raise

    @property
    def _head_restore_stage(self) -> Path:
        return self.root / ".head-restore.partial"

    @property
    def _head_restore_backup(self) -> Path:
        return self.root / ".entities.restore-backup"

    @property
    def _staged_publication_marker(self) -> Path:
        return self.root / ".staged-publication.pending"

    @property
    def _staged_publication_marker_temp(self) -> Path:
        return self.root / ".staged-publication.pending.tmp"

    @property
    def _staged_publication_previous_head(self) -> Path:
        return self.root / ".staged-publication.previous-head"

    @property
    def _staged_publication_previous_head_temp(self) -> Path:
        return self.root / ".staged-publication.previous-head.tmp"

    def _recover_interrupted_head_restore(self) -> None:
        """Roll forward or back the only two crash windows in a head swap.

        Recovery is intentionally conservative.  If the staged directory never
        became visible, retain the prior head.  If the staged head is already
        visible, retain it and discard the backup.  The immutable generation is
        never touched in either case, so a controller recovery can repeat the
        restore idempotently.
        """

        head = self.root / "entities"
        stage = self._head_restore_stage
        backup = self._head_restore_backup
        if not head.exists() and backup.exists():
            os.replace(backup, head)
        elif head.exists() and backup.exists():
            shutil.rmtree(backup)
        if stage.exists():
            shutil.rmtree(stage)

    def _write_staged_publication_marker(
        self,
        *,
        candidate_version: str,
        expected_parent: str | None,
    ) -> None:
        marker = self._staged_publication_marker
        temp = self._staged_publication_marker_temp
        previous_head_hashes = self._capture_staged_publication_previous_head()
        payload = {
            "schema": 2,
            "candidate_version": candidate_version,
            "expected_parent": expected_parent,
            "previous_head_sha256": previous_head_hashes,
        }
        try:
            with temp.open("w", encoding="utf-8") as file:
                file.write(json.dumps(payload, sort_keys=True))
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, marker)
            self._fsync_dir(self.root)
        except BaseException:
            # If marker publication reached rename but its durability barrier
            # failed, retain both marker and previous-head snapshot. Recovery
            # can then safely roll back; deleting either would strand a
            # schema-2 journal after a real I/O failure.
            raise
        finally:
            temp.unlink(missing_ok=True)

    def _capture_staged_publication_previous_head(self) -> dict[str, str]:
        """Durably snapshot mutable head before a staged CAS replaces it."""

        previous_head = self._staged_publication_previous_head
        temp = self._staged_publication_previous_head_temp
        if previous_head.exists():
            shutil.rmtree(previous_head)
        if temp.exists():
            shutil.rmtree(temp)
        temp.mkdir()
        hashes: dict[str, str] = {}
        try:
            mutable_head = self.root / "entities"
            if mutable_head.is_symlink() or not mutable_head.is_dir():
                raise ValueError(
                    "mutable entity head must be a regular directory"
                )
            for source in sorted(mutable_head.glob("*.json")):
                if source.is_symlink() or not source.is_file():
                    raise ValueError(
                        "mutable entity head contains a non-regular JSON file"
                    )
                data = source.read_bytes()
                entity = parse_entity(json.loads(data))
                if source.name != f"{entity.id}.json":
                    raise ValueError(
                        "mutable entity filename does not match entity identity"
                    )
                hashes[source.name] = hashlib.sha256(data).hexdigest()
                with (temp / source.name).open("wb") as file:
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
            self._fsync_dir(temp)
            os.replace(temp, previous_head)
            self._fsync_dir(self.root)
            return hashes
        except BaseException:
            if temp.exists():
                shutil.rmtree(temp)
            if previous_head.exists():
                shutil.rmtree(previous_head)
            self._fsync_dir(self.root)
            raise

    def _verified_staged_publication_previous_head(
        self,
        declared_hashes: object,
    ) -> dict[str, bytes]:
        """Load an exact, hash-bound pre-transaction mutable-head snapshot."""

        if not isinstance(declared_hashes, dict) or any(
            not isinstance(name, str) or not isinstance(digest, str)
            for name, digest in declared_hashes.items()
        ):
            raise ValueError(
                "staged publication marker has invalid previous-head hashes"
            )
        previous_head = self._staged_publication_previous_head
        if not previous_head.is_dir() or previous_head.is_symlink():
            raise ValueError(
                "staged publication previous-head snapshot is unavailable"
            )
        paths = sorted(previous_head.glob("*.json"))
        actual_names = {path.name for path in paths}
        if actual_names != set(declared_hashes):
            raise ValueError(
                "staged publication previous-head snapshot is incomplete"
            )
        source_bytes: dict[str, bytes] = {}
        for path in paths:
            if (
                path.is_symlink()
                or not path.is_file()
                or Path(path.name).name != path.name
            ):
                raise ValueError(
                    "staged publication previous-head snapshot is unsafe"
                )
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != declared_hashes[path.name]:
                raise ValueError(
                    "staged publication previous-head snapshot hash mismatch"
                )
            entity = parse_entity(json.loads(data))
            if path.name != f"{entity.id}.json":
                raise ValueError(
                    "staged publication previous-head entity identity mismatch"
                )
            source_bytes[path.name] = data
        return source_bytes

    def _clear_staged_publication_marker(self) -> None:
        self._staged_publication_marker.unlink(missing_ok=True)
        self._staged_publication_marker_temp.unlink(missing_ok=True)
        for path in (
            self._staged_publication_previous_head,
            self._staged_publication_previous_head_temp,
        ):
            if path.exists():
                shutil.rmtree(path)
        self._fsync_dir(self.root)

    def _recover_interrupted_staged_publication(self) -> None:
        """Roll a staged CAS forward only after its generation became immutable."""

        marker = self._staged_publication_marker
        temp = self._staged_publication_marker_temp
        if not marker.exists():
            temp.unlink(missing_ok=True)
            for path in (
                self._staged_publication_previous_head,
                self._staged_publication_previous_head_temp,
            ):
                if path.exists():
                    shutil.rmtree(path)
            self._fsync_dir(self.root)
            return
        try:
            payload = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("staged publication marker is unreadable") from exc
        if (
            not isinstance(payload, dict)
            or payload.get("schema") not in {1, 2}
            or not isinstance(payload.get("candidate_version"), str)
            or not (
                payload.get("expected_parent") is None
                or isinstance(payload.get("expected_parent"), str)
            )
        ):
            raise ValueError("staged publication marker is invalid")

        candidate_version = payload["candidate_version"]
        expected_parent = payload["expected_parent"]
        version_ids = [candidate_version]
        if expected_parent is not None:
            version_ids.append(expected_parent)
        if any(
            not version_id.startswith("ver-")
            or Path(version_id).name != version_id
            or "/" in version_id
            or "\\" in version_id
            for version_id in version_ids
        ):
            raise ValueError("staged publication marker contains an unsafe version ID")
        candidate_complete = (
            self.generation_manifest(candidate_version) is not None
        )
        if candidate_complete:
            # A prior generation-directory fsync may have failed after the
            # atomic rename. Re-establish that durability barrier before the
            # mutable head can roll forward and before clearing the journal.
            self._fsync_dir(self._generations_root)
            _restored, source_bytes = self._verified_generation_payload(
                candidate_version
            )
        elif payload["schema"] == 2:
            source_bytes = self._verified_staged_publication_previous_head(
                payload.get("previous_head_sha256")
            )
        elif expected_parent is None:
            # Compatibility recovery for a schema-1 journal written before
            # exact mutable-head rollback was introduced.
            source_bytes = {}
        else:
            _restored, source_bytes = self._verified_generation_payload(
                expected_parent
            )
        self._replace_head_bytes(source_bytes)

        partial = self._generations_root / f".{candidate_version}.partial"
        if partial.exists():
            shutil.rmtree(partial)
        self._clear_staged_publication_marker()

    @staticmethod
    def _lock_identity() -> tuple[int, int]:
        return (os.getpid(), threading.get_ident())

    def _lock_owned_by_current_execution(self) -> bool:
        identity = self._lock_identity()
        if self._lock_owner == identity:
            return True
        with _PROCESS_LOCK_OWNERS_GUARD:
            return _PROCESS_LOCK_OWNERS.get(self._lock_namespace) == identity

    @staticmethod
    def _open_lock_file(lock_path: Path) -> int:
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            descriptor = os.open(lock_path, flags, 0o600)
        except OSError as exc:
            raise StoreLockedError(f"Cannot safely open store lock {lock_path}") from exc
        try:
            try:
                opened = os.fstat(descriptor)
                current = os.stat(lock_path, follow_symlinks=False)
            except OSError as exc:
                raise StoreLockedError(
                    f"Cannot verify store lock identity: {lock_path}"
                ) from exc
            if (
                not stat.S_ISREG(opened.st_mode)
                or not stat.S_ISREG(current.st_mode)
                or opened.st_dev != current.st_dev
                or opened.st_ino != current.st_ino
                or opened.st_nlink != 1
            ):
                raise StoreLockedError(
                    f"Store lock must be one persistent regular file: {lock_path}"
                )
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    @contextlib.contextmanager
    def lock(self, *, timeout_seconds: float = 0.0) -> Iterator[None]:
        """Hold the store's kernel-released interprocess mutation lock.

        The lock file intentionally persists. Unlinking it would let concurrent
        processes lock different inodes, while closing this descriptor (including
        at process exit or SIGKILL) releases the kernel lock automatically.
        Deployments must not mix this protocol with legacy clients that treat
        mere lock-file existence as ownership and unlink it on release.
        """

        if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
            raise ValueError("timeout_seconds must be finite and non-negative")
        identity = self._lock_identity()
        if self._lock_owner == identity:
            raise StoreLockedError("Store lock is not re-entrant")
        lock_path = self.root / ".lock"
        descriptor = self._open_lock_file(lock_path)
        deadline = time.monotonic() + timeout_seconds
        acquired = False
        registered = False
        try:
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError as exc:
                    if exc.errno == errno.EINTR:
                        if time.monotonic() >= deadline:
                            raise StoreLockedError(
                                "Store lock acquisition was interrupted before timeout"
                            ) from exc
                        continue
                    if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                        raise StoreLockedError("Cannot acquire store lock") from exc
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _StoreLockContendedError("Store is locked") from exc
                    time.sleep(min(_LOCK_POLL_INTERVAL_SECONDS, remaining))

            try:
                current = os.stat(lock_path, follow_symlinks=False)
                opened = os.fstat(descriptor)
            except OSError as exc:
                raise StoreLockedError(
                    f"Cannot verify acquired store lock identity: {lock_path}"
                ) from exc
            if (
                not stat.S_ISREG(current.st_mode)
                or current.st_dev != opened.st_dev
                or current.st_ino != opened.st_ino
                or opened.st_nlink != 1
            ):
                raise StoreLockedError(
                    f"Store lock changed while it was being acquired: {lock_path}"
                )
            self._lock_owner = identity
            with _PROCESS_LOCK_OWNERS_GUARD:
                prior_owner = _PROCESS_LOCK_OWNERS.get(self._lock_namespace)
                if prior_owner is not None and prior_owner != identity:
                    raise StoreLockedError("Store lock ownership registry is inconsistent")
                _PROCESS_LOCK_OWNERS[self._lock_namespace] = identity
                registered = True
            # A contender may have been instantiated before the prior owner
            # crashed. Recover journals on every newly acquired kernel lock,
            # not only in ``__init__``, before exposing mutable state.
            self._recover_interrupted_head_restore()
            if (self.root / "entities").is_dir():
                self._recover_interrupted_staged_publication()
            yield
        finally:
            releasing_pid = os.getpid()
            if self._lock_owner == identity or releasing_pid != identity[0]:
                self._lock_owner = None
            if registered:
                with _PROCESS_LOCK_OWNERS_GUARD:
                    if _PROCESS_LOCK_OWNERS.get(self._lock_namespace) == identity:
                        _PROCESS_LOCK_OWNERS.pop(self._lock_namespace)
            try:
                # ``flock`` is attached to an open-file description shared across
                # ``fork``. A child leaving an inherited context must close only
                # its descriptor copy; LOCK_UN would also unlock the live parent.
                if acquired and releasing_pid == identity[0]:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    # ------------------------------------------------------------- basic io

    def _build_index(self):
        if self._type_index is None:
            self._type_index = {}
            for e in self.all_entities():
                self._type_index.setdefault(e.type, []).append(e)

    def by_type(self, entity_type: str) -> list[Entity]:
        if self._lock_owned_by_current_execution():
            self._type_index = None
            self._build_index()
            return self._type_index.get(entity_type, [])
        with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
            self._type_index = None
            self._build_index()
            return self._type_index.get(entity_type, [])

    def save(self, entity: Entity) -> None:
        if self._lock_owned_by_current_execution():
            self._save_locked(entity)
            return
        with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
            self._save_locked(entity)

    def _save_locked(self, entity: Entity) -> None:
        self._type_index = None
        path = self.root / "entities" / f"{entity.id}.json"
        temp_path = path.with_name(f".{path.name}.tmp")
        try:
            with open(temp_path, "w", encoding="utf-8") as f:
                f.write(entity.model_dump_json(indent=2))
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_path, path)
            self._fsync_dir(path.parent)
        finally:
            if temp_path.exists():
                with contextlib.suppress(OSError):
                    temp_path.unlink()

    def save_many(self, entities: list[Entity]) -> None:
        if not entities:
            return
        if self._lock_owned_by_current_execution():
            self._save_many_locked(entities)
            return
        with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
            self._save_many_locked(entities)

    def _save_many_locked(self, entities: list[Entity]) -> None:
        self._type_index = None
        written_temps: dict[Path, Path] = {}
        try:
            for entity in entities:
                path = self.root / "entities" / f"{entity.id}.json"
                temp_path = path.with_name(f".{path.name}.tmp")
                with open(temp_path, "w", encoding="utf-8") as f:
                    f.write(entity.model_dump_json(indent=2))
                    f.flush()
                    os.fsync(f.fileno())
                written_temps[path] = temp_path

            for path, temp_path in written_temps.items():
                os.replace(temp_path, path)
            self._fsync_dir(self.root / "entities")
        finally:
            for temp_path in written_temps.values():
                if temp_path.exists():
                    with contextlib.suppress(OSError):
                        temp_path.unlink()

    def load(self, entity_id: str) -> Entity:
        if not self._lock_owned_by_current_execution():
            with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
                return self.load(entity_id)
        path = self.root / "entities" / f"{entity_id}.json"
        return parse_entity(json.loads(path.read_text()))

    def exists(self, entity_id: str) -> bool:
        if not self._lock_owned_by_current_execution():
            with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
                return self.exists(entity_id)
        return (self.root / "entities" / f"{entity_id}.json").exists()

    def all_entities(self) -> list[Entity]:
        if not self._lock_owned_by_current_execution():
            with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
                return self.all_entities()
        return [
            parse_entity(json.loads(p.read_text()))
            for p in sorted((self.root / "entities").glob("*.json"))
        ]

    # ------------------------------------------------------------- versioning

    def _read_version_log(self, *, repair_torn_tail: bool) -> list[Version]:
        log = self.root / "versions.jsonl"
        if not log.exists():
            return []
        try:
            lines = log.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError("version log is unreadable") from exc
        versions: list[Version] = []
        for index, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                parsed = parse_entity(json.loads(line))
                if not isinstance(parsed, Version):
                    raise ValueError("version log contains a non-version entity")
                versions.append(parsed)
            except ValueError as exc:
                if index != len(lines) - 1:
                    raise ValueError("version log is corrupt before its final record") from exc
                if not repair_torn_tail:
                    break
                temp = log.with_name(f".{log.name}.repair.tmp")
                try:
                    with temp.open("w", encoding="utf-8") as file:
                        for version in versions:
                            file.write(version.model_dump_json() + "\n")
                        file.flush()
                        os.fsync(file.fileno())
                    os.replace(temp, log)
                    self._fsync_dir(log.parent)
                finally:
                    temp.unlink(missing_ok=True)
                break
        return versions

    def next_version_id(self) -> str:
        """Allocate beyond both durable log records and generation directories."""
        numbers = []
        for version in self._read_version_log(repair_torn_tail=True):
            suffix = version.id.rsplit("-", 1)[-1]
            if suffix.isdigit():
                numbers.append(int(suffix))
        for generation in self.generations():
            suffix = generation.rsplit("-", 1)[-1]
            if suffix.isdigit():
                numbers.append(int(suffix))
        return f"ver-{max(numbers, default=-1) + 1:04d}"

    def state_hash(self) -> str:
        """Hash canonical design semantics, independent of JSON formatting."""

        if not self._lock_owned_by_current_execution():
            with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
                return self.state_hash()
        source_bytes = {
            path.name: path.read_bytes()
            for path in sorted((self.root / "entities").glob("*.json"))
        }
        return self._state_hash_from_source_bytes(source_bytes)

    @staticmethod
    def _state_hash_from_source_bytes(
        source_bytes: dict[str, bytes],
    ) -> str:
        """Hash canonical design semantics from one isolated entity set."""

        h = hashlib.sha256()
        for name, data in sorted(source_bytes.items()):
            stem = Path(name).stem
            if stem.startswith(("ver-", "dirty-", "vr-", "run-")):
                continue  # hash design content, not bookkeeping
            entity = parse_entity(json.loads(data))
            if name != f"{entity.id}.json":
                raise ValueError(
                    "entity source filename does not match entity identity"
                )
            payload = json.dumps(
                entity.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
            h.update(name.encode("utf-8"))
            h.update(b"\0")
            h.update(payload)
            h.update(b"\0")
        return "sha256:" + h.hexdigest()

    def _staged_candidate_source_bytes(
        self,
        *,
        expected_parent: str | None,
        staged_entities: list[Entity],
    ) -> dict[str, bytes]:
        if expected_parent is None:
            source_bytes: dict[str, bytes] = {}
        else:
            _restored, source_bytes = self._verified_generation_payload(expected_parent)
            source_bytes = dict(source_bytes)

        staged_ids: set[str] = set()
        for entity in staged_entities:
            if (
                not entity.id
                or Path(entity.id).name != entity.id
                or entity.id in {".", ".."}
                or "/" in entity.id
                or "\\" in entity.id
            ):
                raise ValueError(f"entity ID {entity.id!r} is not safe for publication")
            if entity.id in staged_ids:
                raise ValueError(f"duplicate staged entity ID {entity.id!r}")
            staged_ids.add(entity.id)
            data = entity.model_dump_json(indent=2).encode("utf-8")
            parsed = parse_entity(json.loads(data))
            if parsed.id != entity.id or parsed.type != entity.type:
                raise ValueError(
                    f"staged entity {entity.id!r} changed identity during publication"
                )
            source_bytes[f"{entity.id}.json"] = data
        return source_bytes

    def commit(
        self,
        message: str,
        changed: list[str],
        author: dict[str, str] | None = None,
        *,
        expected_parent: str | None | object = _EXPECTED_PARENT_UNSET,
        staged_entities: list[Entity] | None = None,
    ) -> Version:
        """Publish one immutable generation, optionally comparing its parent.

        Passing ``expected_parent`` enables compare-and-swap publication. Use a
        version ID to require that exact current head, or ``None`` to require an
        empty store. Omitting it retains unconditional commit behavior. The
        comparison and all publication writes share one interprocess lock.
        ``staged_entities`` are applied only after that comparison succeeds, so
        a losing CAS candidate cannot leak its authored records into mutable
        head or the winner's generation. Writes made through ``save`` before
        this call are already shared and cannot receive that isolation.
        """

        if expected_parent is not _EXPECTED_PARENT_UNSET and not (
            expected_parent is None or isinstance(expected_parent, str)
        ):
            raise TypeError("expected_parent must be a version ID or None")
        if staged_entities is not None and expected_parent is _EXPECTED_PARENT_UNSET:
            raise ValueError("staged_entities require an explicit expected_parent CAS")
        if self._lock_owned_by_current_execution():
            return self._commit_locked(
                message=message,
                changed=changed,
                author=author,
                expected_parent=expected_parent,
                staged_entities=staged_entities,
            )
        with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
            return self._commit_locked(
                message=message,
                changed=changed,
                author=author,
                expected_parent=expected_parent,
                staged_entities=staged_entities,
            )

    def _commit_locked(
        self,
        *,
        message: str,
        changed: list[str],
        author: dict[str, str] | None,
        expected_parent: str | None | object,
        staged_entities: list[Entity] | None,
    ) -> Version:
        log = self.root / "versions.jsonl"
        # A process can disappear after appending the log record but before the
        # immutable generation rename.  Parentage must therefore follow the
        # newest *complete generation*, never an unproven log tail.  IDs remain
        # monotonic across incomplete records so a retry cannot collide.
        latest_complete = self.latest_generation()
        latest_complete_id = (
            latest_complete["version"] if latest_complete is not None else None
        )
        prev = self._restored_head_version or (
            latest_complete_id
        )
        if (
            expected_parent is not _EXPECTED_PARENT_UNSET
            and self._restored_head_version is not None
            and self._restored_latest_generation != latest_complete_id
        ):
            raise StoreHeadChangedError(
                expected_parent=expected_parent,
                actual_parent=latest_complete_id,
            )
        if expected_parent is not _EXPECTED_PARENT_UNSET and expected_parent != prev:
            raise StoreHeadChangedError(
                expected_parent=expected_parent,
                actual_parent=prev,
            )
        next_id = self.next_version_id()
        staged_transaction = staged_entities is not None
        if staged_transaction:
            if not (expected_parent is None or isinstance(expected_parent, str)):
                raise AssertionError("validated staged CAS parent is missing")
            candidate_source = self._staged_candidate_source_bytes(
                expected_parent=expected_parent,
                staged_entities=staged_entities,
            )
            self._write_staged_publication_marker(
                candidate_version=next_id,
                expected_parent=expected_parent,
            )

        try:
            ver = Version(
                id=next_id,
                parent=prev,
                created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                author=author or {"kind": "agent", "name": "unknown"},
                message=message,
                changed_entities=changed,
                state_hash=(
                    self._state_hash_from_source_bytes(candidate_source)
                    if staged_transaction
                    else self.state_hash()
                ),
                generation_ancestry=(
                    [*self._version_ancestry(prev), prev] if prev is not None else []
                ),
            )
            with log.open("a", encoding="utf-8") as f:
                f.write(ver.model_dump_json() + "\n")
                f.flush()
                os.fsync(f.fileno())
            self._fsync_dir(log.parent)
            if staged_transaction:
                version_data = ver.model_dump_json(indent=2).encode(
                    "utf-8"
                )
                candidate_source[f"{ver.id}.json"] = version_data
                self._publish_generation_from_source_locked(
                    ver,
                    candidate_source,
                )
                # The candidate becomes visible through mutable-head readers
                # only after its immutable generation is complete.
                self._replace_head_bytes(candidate_source)
                self._clear_staged_publication_marker()
            else:
                self.save(ver)
                # Publish the immutable generation for this commit. The
                # mutable ``entities/`` remain the canonical working head.
                self.publish_generation(ver)
            self._restored_head_version = None
            self._restored_latest_generation = None
            return ver
        except BaseException:
            if staged_transaction:
                self._recover_interrupted_staged_publication()
            raise

    def _version_ancestry(self, version_id: str) -> list[str]:
        versions = {version.id: version for version in self._read_version_log(repair_torn_tail=False)}
        version = versions.get(version_id)
        if version is None:
            return []
        if version.generation_ancestry:
            return list(version.generation_ancestry)
        chain: list[str] = []
        cursor = version.parent
        seen: set[str] = set()
        while cursor is not None and cursor not in seen:
            seen.add(cursor)
            chain.append(cursor)
            parent = versions.get(cursor)
            cursor = parent.parent if parent is not None else None
        chain.reverse()
        return chain

    def log_head(self) -> Version | None:
        """Return the newest durable log record, even if publication was interrupted."""

        versions = self._read_version_log(repair_torn_tail=False)
        return versions[-1] if versions else None

    def head(self) -> Version | None:
        """Return the newest completely published immutable generation version."""

        latest = self.latest_generation()
        if latest is None:
            return None
        version_id = latest["version"]
        versions = self._read_version_log(repair_torn_tail=False)
        for version in reversed(versions):
            if version.id == version_id:
                return version

        version_path = self._generations_root / version_id / "entities" / f"{version_id}.json"
        try:
            version = parse_entity(json.loads(version_path.read_text(encoding="utf-8")))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"published generation {version_id} has no readable Version entity"
            ) from exc
        if not isinstance(version, Version) or version.id != version_id:
            raise ValueError(
                f"published generation {version_id} has no matching Version entity"
            )
        return version

    # ------------------------------------------------------------- generations
    #
    # An immutable *generation* is a full, crash-safe snapshot of the entity set
    # at a commit, keyed by the committing Version id. Publication is a single
    # atomic directory rename: the snapshot is assembled under a
    # ``.<id>.partial`` working dir (every file fsynced, MANIFEST written last),
    # then ``os.replace``'d onto its final path. A crash before that rename
    # leaves only a ``.partial`` dir, which no reader consults — so a generation
    # is visible in full or not at all, never mixed. Prior generations live in
    # their own directories and are never touched by ``save``/``save_many``.

    GENERATION_SCHEMA = 2

    @property
    def _generations_root(self) -> Path:
        return self.root / "generations"

    def _cleanup_partial_generations(self) -> None:
        gens = self._generations_root
        if not gens.exists():
            return
        for p in gens.glob(".*.partial"):
            if p.is_dir():
                with contextlib.suppress(OSError):
                    shutil.rmtree(p)

    @staticmethod
    def _fsync_dir(path: Path) -> None:
        fd = os.open(path, os.O_RDONLY)
        try:
            try:
                os.fsync(fd)
            except OSError as exc:
                unsupported = {
                    errno.EINVAL,
                    getattr(errno, "ENOTSUP", errno.EINVAL),
                    getattr(errno, "EOPNOTSUPP", errno.EINVAL),
                }
                if exc.errno not in unsupported:
                    raise
        finally:
            os.close(fd)

    def publish_generation(self, version: Version) -> Path:
        """Atomically publish the current entity set as an immutable generation."""

        if self._lock_owned_by_current_execution():
            return self._publish_generation_locked(version)
        with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
            return self._publish_generation_locked(version)

    def _publish_generation_locked(self, version: Version) -> Path:
        source_bytes = {
            path.name: path.read_bytes()
            for path in sorted((self.root / "entities").glob("*.json"))
        }
        return self._publish_generation_from_source_locked(
            version,
            source_bytes,
        )

    def _publish_generation_from_source_locked(
        self,
        version: Version,
        source_bytes: dict[str, bytes],
    ) -> Path:
        """Publish a validated isolated entity set as one generation."""

        parsed_sources: dict[str, Entity] = {}
        for name, data in sorted(source_bytes.items()):
            if (
                not name.endswith(".json")
                or Path(name).name != name
                or "/" in name
                or "\\" in name
            ):
                raise ValueError(
                    f"generation source filename {name!r} is unsafe"
                )
            entity = parse_entity(json.loads(data))
            if name != f"{entity.id}.json":
                raise ValueError(
                    "generation source filename does not match entity identity"
                )
            if entity.id in parsed_sources:
                raise ValueError(
                    f"generation source contains duplicate ID {entity.id!r}"
                )
            parsed_sources[entity.id] = entity
        source_version = parsed_sources.get(version.id)
        if source_version != version:
            raise ValueError(
                "generation source does not contain its exact Version record"
            )

        gens = self._generations_root
        gens.mkdir(parents=True, exist_ok=True)
        self._fsync_dir(self.root)
        final = gens / version.id
        if final.exists():
            manifest = self.generation_manifest(version.id)
            current = {
                Path(name).stem: hashlib.sha256(data).hexdigest()
                for name, data in sorted(source_bytes.items())
            }
            if (
                manifest is not None
                and manifest.get("version") == version.id
                and manifest.get("state_hash") == version.state_hash
                and manifest.get("entity_sha256") == current
            ):
                return final
            raise ValueError(
                f"immutable generation {version.id} already exists with different content"
            )

        partial = gens / f".{version.id}.partial"
        if partial.exists():
            shutil.rmtree(partial)
        (partial / "entities").mkdir(parents=True)

        entity_ids: list[str] = []
        entity_sha256: dict[str, str] = {}
        for name, data in sorted(source_bytes.items()):
            entity_id = Path(name).stem
            entity_ids.append(entity_id)
            entity_sha256[entity_id] = hashlib.sha256(data).hexdigest()
            with open(partial / "entities" / name, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())

        from common.version import ENGINE_VERSION

        manifest = {
            "schema": self.GENERATION_SCHEMA,
            "version": version.id,
            "parent": version.parent,
            "created_at": version.created_at,
            "state_hash": version.state_hash,
            "engine_version": ENGINE_VERSION,
            "entity_ids": sorted(entity_ids),
            "entity_sha256": entity_sha256,
            "complete": True,
        }
        with open(partial / "MANIFEST.json", "w", encoding="utf-8") as f:
            f.write(json.dumps(manifest, indent=2, sort_keys=True))
            f.flush()
            os.fsync(f.fileno())

        self._fsync_dir(partial / "entities")
        self._fsync_dir(partial)
        os.replace(partial, final)  # atomic publish — visible in full or not at all
        self._fsync_dir(gens)
        return final

    def generation_manifest(self, version_id: str) -> dict | None:
        """Return the manifest for a *complete* generation, else ``None``."""
        mpath = self._generations_root / version_id / "MANIFEST.json"
        if not mpath.exists():
            return None
        try:
            manifest = json.loads(mpath.read_text())
        except (OSError, json.JSONDecodeError):
            return None
        return manifest if manifest.get("complete") is True else None

    def generations(self) -> list[str]:
        """Version ids of every complete, published generation, oldest first."""
        gens = self._generations_root
        if not gens.exists():
            return []
        ids = [
            p.name
            for p in gens.iterdir()
            if p.is_dir()
            and not p.name.startswith(".")
            and self.generation_manifest(p.name) is not None
        ]
        return sorted(ids, key=_generation_sort_key)

    def latest_generation(self, engine_version: str | None = None) -> dict | None:
        """Manifest of the newest complete generation compatible with ``engine_version``."""
        for version_id in reversed(self.generations()):
            manifest = self.generation_manifest(version_id)
            if manifest is None:
                continue
            if engine_version is not None and manifest.get("engine_version") != engine_version:
                continue
            return manifest
        return None

    def restore_generation(self, version_id: str) -> list[Entity]:
        """Load the immutable entity snapshot of a complete generation."""
        if self.generation_manifest(version_id) is None:
            raise KeyError(f"no complete generation {version_id!r}")
        edir = self._generations_root / version_id / "entities"
        return [parse_entity(json.loads(p.read_text())) for p in sorted(edir.glob("*.json"))]

    def _verified_generation_payload(
        self, version_id: str
    ) -> tuple[list[Entity], dict[str, bytes]]:
        manifest = self.generation_manifest(version_id)
        if manifest is None:
            raise KeyError(f"no complete generation {version_id!r}")

        from common.version import ENGINE_VERSION

        if manifest.get("schema") != self.GENERATION_SCHEMA:
            raise ValueError(
                f"generation schema mismatch for {version_id}: "
                f"{manifest.get('schema')!r} != {self.GENERATION_SCHEMA}"
            )
        if manifest.get("version") != version_id:
            raise ValueError(f"generation version mismatch for {version_id}")
        if manifest.get("engine_version") != ENGINE_VERSION:
            raise ValueError(
                f"generation engine mismatch for {version_id}: "
                f"{manifest.get('engine_version')!r} != {ENGINE_VERSION!r}"
            )

        source = self._generations_root / version_id / "entities"
        actual_paths = sorted(source.glob("*.json"))
        actual_ids = [path.stem for path in actual_paths]
        declared_ids = manifest.get("entity_ids")
        # Which entities exist, not what order they list in. The manifest orders bare
        # ids; this side orders file names, and the two disagree whenever one id is a
        # strict prefix of another followed by a character below `.` -- `-` is 0x2D
        # against `.` at 0x2E, so `xf-a` and `xf-a-2` are enough to split them. The
        # hash manifest below already compares as a set, which is the evidence that
        # ordering was never the invariant here. Length is compared too, so a manifest
        # that declares the same id twice is still rejected.
        if (
            not isinstance(declared_ids, list)
            or len(declared_ids) != len(actual_ids)
            or set(declared_ids) != set(actual_ids)
        ):
            raise ValueError(f"generation entity manifest mismatch for {version_id}")
        declared_hashes = manifest.get("entity_sha256")
        if not isinstance(declared_hashes, dict) or set(declared_hashes) != set(actual_ids):
            raise ValueError(f"generation entity hash manifest mismatch for {version_id}")

        restored: list[Entity] = []
        source_bytes: dict[str, bytes] = {}
        for path in actual_paths:
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if declared_hashes.get(path.stem) != digest:
                raise ValueError(
                    f"generation entity hash mismatch for {version_id}/{path.stem}"
                )
            try:
                restored.append(parse_entity(json.loads(data)))
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError(
                    f"generation entity {path.stem!r} is invalid in {version_id}"
                ) from exc
            source_bytes[path.name] = data
        return restored, source_bytes

    def verify_generation(self, version_id: str) -> list[Entity]:
        """Verify immutable manifest/entity hashes without mutating head."""
        restored, _source_bytes = self._verified_generation_payload(version_id)
        return restored

    def _replace_head_bytes(self, source_bytes: dict[str, bytes]) -> None:
        """Atomically replace the mutable entity head with validated bytes."""

        stage = self._head_restore_stage
        backup = self._head_restore_backup
        head = self.root / "entities"
        if stage.exists():
            shutil.rmtree(stage)
        if backup.exists():
            shutil.rmtree(backup)
        staged_entities = stage / "entities"
        staged_entities.mkdir(parents=True)
        try:
            for name, data in source_bytes.items():
                with open(staged_entities / name, "wb") as file:
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
            self._fsync_dir(staged_entities)
            self._fsync_dir(stage)

            os.replace(head, backup)
            try:
                os.replace(staged_entities, head)
            except BaseException:
                os.replace(backup, head)
                raise
            self._fsync_dir(self.root)
            shutil.rmtree(backup)
            shutil.rmtree(stage)
        except BaseException:
            if not head.exists() and backup.exists():
                os.replace(backup, head)
            if stage.exists():
                shutil.rmtree(stage)
            raise

        self._type_index = None

    def replace_entities_atomically(self, entities: list[Entity]) -> list[Entity]:
        """Replace mutable head with a caller-verified authored entity set.

        Unlike :meth:`restore_head`, this is not controller crash recovery and
        does not claim an existing linear generation.  Git-history restore uses
        it only after validating the commit tree, Lattice manifest, per-entity
        hashes, and schemas.  The caller must publish a new generation and
        recompute derived geometry/evidence before presenting the state as
        current product truth.
        """

        if self._lock_owned_by_current_execution():
            return self._replace_entities_atomically_locked(entities)
        with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
            return self._replace_entities_atomically_locked(entities)

    def _replace_entities_atomically_locked(self, entities: list[Entity]) -> list[Entity]:
        source_bytes: dict[str, bytes] = {}
        restored: list[Entity] = []
        for entity in sorted(entities, key=lambda value: value.id):
            if (
                not entity.id
                or Path(entity.id).name != entity.id
                or entity.id in {".", ".."}
                or "/" in entity.id
                or "\\" in entity.id
            ):
                raise ValueError(f"entity ID {entity.id!r} is not safe for restoration")
            filename = f"{entity.id}.json"
            if filename in source_bytes:
                raise ValueError(f"duplicate entity ID {entity.id!r}")
            # Re-parse the serialized record before touching mutable state so a
            # caller cannot bypass the canonical entity registry.
            data = entity.model_dump_json(indent=2).encode("utf-8")
            parsed = parse_entity(json.loads(data))
            if parsed.id != entity.id or parsed.type != entity.type:
                raise ValueError(f"entity {entity.id!r} changed identity during restoration")
            source_bytes[filename] = data
            restored.append(parsed)
        self._replace_head_bytes(source_bytes)
        self._restored_head_version = None
        self._restored_latest_generation = None
        return restored

    def restore_head(self, version_id: str) -> list[Entity]:
        """Atomically replace mutable head with one verified immutable generation.

        This operation is reserved for restart recovery.  It validates the
        complete manifest, engine compatibility, exact entity set, per-entity
        hashes, and parseability before touching mutable state.  A failed swap
        rolls the prior head back; a process crash is repaired on the next
        ``StateStore`` open.
        """

        if self._lock_owned_by_current_execution():
            return self._restore_head_locked(version_id)
        with self.lock(timeout_seconds=_COMMIT_LOCK_TIMEOUT_SECONDS):
            return self._restore_head_locked(version_id)

    def _restore_head_locked(self, version_id: str) -> list[Entity]:
        restored, source_bytes = self._verified_generation_payload(version_id)

        self._replace_head_bytes(source_bytes)
        self._restored_head_version = version_id
        latest = self.latest_generation()
        self._restored_latest_generation = (
            latest["version"] if latest is not None else None
        )
        return restored
