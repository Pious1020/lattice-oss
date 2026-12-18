"""Opaque, hash-bound artifacts backed by a host-owned content store."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Protocol

import fcntl

_ID = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_MEDIA_TYPE = re.compile(r"^[a-z0-9.+-]+/[a-z0-9.+-]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SUFFIX = re.compile(r"^\.[a-z0-9]{1,12}$")
_METADATA_TEMP = re.compile(r"^\.artifact-[a-f0-9]{24}\.[a-f0-9]{32}\.tmp$")
_TRANSACTION_ID = re.compile(r"^batch-[a-f0-9]{64}$")
_TRANSACTION_FILE = re.compile(r"^(batch-[a-f0-9]{64})\.json$")
_TRANSACTION_TEMP = re.compile(r"^\.(batch-[a-f0-9]{64})\.([a-f0-9]{32})\.tmp$")
_PAYLOAD_FILE = re.compile(r"^artifact-[a-f0-9]{24}-[a-f0-9]{64}\.[a-z0-9]{1,12}$")
MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
MAX_ARTIFACT_REFERENCES = 10_000
MAX_REFERENCE_METADATA_BYTES = 4 * 1024
MAX_ARTIFACT_BATCH_ITEMS = 16
MAX_ARTIFACT_BATCH_BYTES = 4 * MAX_ARTIFACT_BYTES
MAX_BATCH_METADATA_BYTES = MAX_ARTIFACT_BATCH_ITEMS * MAX_REFERENCE_METADATA_BYTES
_METADATA_DIRECTORY = ".artifact-references-v1"
_METADATA_SCHEMA = "lattice-artifact-reference/v1"
_TRANSACTION_DIRECTORY = ".artifact-transactions-v1"
_TRANSACTION_SCHEMA = "lattice-artifact-batch/v1"
_LOCK_FILE = ".artifact-store.lock"
_STABLE_STAT_FIELDS = (
    "st_dev",
    "st_ino",
    "st_mode",
    "st_nlink",
    "st_uid",
    "st_gid",
    "st_rdev",
    "st_size",
    "st_mtime",
    "st_mtime_ns",
    "st_ctime",
    "st_ctime_ns",
    "st_blksize",
    "st_blocks",
    "st_flags",
    "st_gen",
    "st_birthtime_ns",
    "st_birthtime",
    "st_file_attributes",
    "st_reparse_tag",
    "st_fstype",
)


class ArtifactError(RuntimeError):
    """An artifact cannot be resolved, verified, or durably published."""


def _stable_stat_identity(value: os.stat_result) -> tuple[tuple[str, object], ...]:
    """Capture descriptor identity without read-induced access-time changes."""

    return tuple(
        (field, getattr(value, field)) for field in _STABLE_STAT_FIELDS if hasattr(value, field)
    )


def _bounded_text(value: str, *, field: str, limit: int = 128) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ArtifactError(f"artifact {field} is invalid")
    return value


@dataclass(frozen=True)
class ArtifactRef:
    id: str
    kind: str
    media_type: str
    sha256: str
    size_bytes: int
    generation: str

    def __post_init__(self) -> None:
        if not _ID.fullmatch(self.id):
            raise ArtifactError("artifact id is invalid")
        _bounded_text(self.kind, field="kind")
        if not _MEDIA_TYPE.fullmatch(self.media_type):
            raise ArtifactError("artifact media type is invalid")
        if not _SHA256.fullmatch(self.sha256):
            raise ArtifactError("artifact SHA-256 is invalid")
        if (
            isinstance(self.size_bytes, bool)
            or not isinstance(self.size_bytes, int)
            or not 0 <= self.size_bytes <= MAX_ARTIFACT_BYTES
        ):
            raise ArtifactError("artifact size is invalid")
        _bounded_text(self.generation, field="generation", limit=256)

    def to_mapping(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kind": self.kind,
            "media_type": self.media_type,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "generation": self.generation,
        }


@dataclass(frozen=True)
class ArtifactBatchItem:
    """One exact, immutable input to an atomic artifact publication."""

    kind: str
    media_type: str
    content: bytes
    generation: str
    suffix: str

    def __post_init__(self) -> None:
        _bounded_text(self.kind, field="kind")
        if not isinstance(self.media_type, str) or not _MEDIA_TYPE.fullmatch(self.media_type):
            raise ArtifactError("artifact media type is invalid")
        if not isinstance(self.content, bytes):
            raise ArtifactError("artifact batch content must be bytes")
        if len(self.content) > MAX_ARTIFACT_BYTES:
            raise ArtifactError("artifact content exceeded the byte bound")
        _bounded_text(self.generation, field="generation", limit=256)
        if not isinstance(self.suffix, str) or not _SUFFIX.fullmatch(self.suffix):
            raise ArtifactError("artifact suffix is invalid")


@dataclass(frozen=True)
class ResolvedArtifact:
    ref: ArtifactRef
    path: Path


class ArtifactResolver(Protocol):
    def resolve(
        self,
        artifact_id: str,
        *,
        expected_sha256: str,
        generation: str,
    ) -> ResolvedArtifact: ...

    def read_bytes(self, ref: ArtifactRef) -> bytes:
        """Read and hash-verify content through one non-following descriptor."""
        ...


class ArtifactPublisher(Protocol):
    def publish_bytes(
        self,
        *,
        kind: str,
        media_type: str,
        content: bytes,
        generation: str,
        suffix: str,
    ) -> ArtifactRef: ...


class ArtifactBatchPublisher(Protocol):
    def publish_batch(
        self,
        items: tuple[ArtifactBatchItem, ...],
        *,
        cancelled: Callable[[], bool] | None = None,
    ) -> tuple[ArtifactRef, ...]: ...


@dataclass(frozen=True)
class _PreparedBatchItem:
    request: ArtifactBatchItem
    ref: ArtifactRef
    path: Path


@dataclass(frozen=True)
class _CreatedFile:
    path: Path
    device: int
    inode: int


class ContentAddressedArtifactStore:
    """A bounded local store whose paths are never part of public references."""

    def __init__(
        self,
        root: str | Path,
        *,
        max_artifact_bytes: int = MAX_ARTIFACT_BYTES,
        max_references: int = MAX_ARTIFACT_REFERENCES,
        max_batch_items: int = MAX_ARTIFACT_BATCH_ITEMS,
        max_batch_bytes: int = MAX_ARTIFACT_BATCH_BYTES,
    ) -> None:
        self.root = Path(root).expanduser()
        if not self.root.is_absolute():
            raise ArtifactError("artifact store root must be absolute")
        if (
            isinstance(max_artifact_bytes, bool)
            or not isinstance(max_artifact_bytes, int)
            or not 1 <= max_artifact_bytes <= MAX_ARTIFACT_BYTES
        ):
            raise ArtifactError("artifact store byte bound is invalid")
        if (
            isinstance(max_references, bool)
            or not isinstance(max_references, int)
            or not 1 <= max_references <= MAX_ARTIFACT_REFERENCES
        ):
            raise ArtifactError("artifact reference bound is invalid")
        if (
            isinstance(max_batch_items, bool)
            or not isinstance(max_batch_items, int)
            or not 1 <= max_batch_items <= MAX_ARTIFACT_BATCH_ITEMS
        ):
            raise ArtifactError("artifact batch item bound is invalid")
        if (
            isinstance(max_batch_bytes, bool)
            or not isinstance(max_batch_bytes, int)
            or not 1 <= max_batch_bytes <= MAX_ARTIFACT_BATCH_BYTES
        ):
            raise ArtifactError("artifact batch byte bound is invalid")
        self.max_artifact_bytes = max_artifact_bytes
        self.max_references = max_references
        self.max_batch_items = max_batch_items
        self.max_batch_bytes = max_batch_bytes
        self._refs: dict[str, tuple[ArtifactRef, Path]] = {}
        self._transactions: dict[str, tuple[ArtifactRef, ...]] = {}
        self._prepare_root()
        self._metadata_root = self.root / _METADATA_DIRECTORY
        self._transaction_root = self.root / _TRANSACTION_DIRECTORY
        self._lock_path = self.root / _LOCK_FILE
        with self._store_lock():
            self._prepare_metadata_root()
            self._prepare_transaction_root()
            self._recover_references()
            self._recover_transactions()
            self._recover_orphaned_payloads()

    def _prepare_root(self) -> None:
        try:
            self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        except OSError as exc:
            raise ArtifactError("artifact store root is unavailable") from exc
        try:
            root_stat = os.lstat(self.root)
        except OSError as exc:
            raise ArtifactError("artifact store root is unavailable") from exc
        if not stat.S_ISDIR(root_stat.st_mode):
            raise ArtifactError("artifact store root must be a real directory")
        if root_stat.st_uid != os.geteuid():
            raise ArtifactError("artifact store root must be owned by the current user")
        if root_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise ArtifactError("artifact store root must be owner-only, not group/world writable")

    @staticmethod
    def _fsync_directory(path: Path, *, error: str) -> None:
        descriptor = -1
        try:
            descriptor = os.open(path, os.O_RDONLY)
            os.fsync(descriptor)
        except OSError as exc:
            raise ArtifactError(error) from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    @contextmanager
    def _store_lock(self) -> Iterator[None]:
        nofollow = getattr(os, "O_NOFOLLOW", None)
        if nofollow is None:
            raise ArtifactError("artifact platform lacks non-following file opens")
        descriptor = -1
        try:
            descriptor = os.open(
                self._lock_path,
                os.O_CREAT | os.O_RDWR | nofollow,
                0o600,
            )
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            descriptor_stat = os.fstat(descriptor)
            path_stat = os.stat(self._lock_path, follow_symlinks=False)
            if (
                not stat.S_ISREG(descriptor_stat.st_mode)
                or descriptor_stat.st_nlink != 1
                or descriptor_stat.st_uid != os.geteuid()
                or descriptor_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
                or descriptor_stat.st_dev != path_stat.st_dev
                or descriptor_stat.st_ino != path_stat.st_ino
            ):
                raise ArtifactError("artifact store lock identity is unsafe")
            self._fsync_directory(
                self.root,
                error="artifact store lock could not be made durable",
            )
            yield
        except ArtifactError:
            raise
        except OSError as exc:
            raise ArtifactError("artifact store lock is unavailable") from exc
        finally:
            if descriptor >= 0:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                finally:
                    os.close(descriptor)

    def _prepare_metadata_root(self) -> None:
        try:
            self._metadata_root.mkdir(mode=0o700, exist_ok=True)
            metadata_stat = os.lstat(self._metadata_root)
        except OSError as exc:
            raise ArtifactError("artifact metadata directory is unavailable") from exc
        if not stat.S_ISDIR(metadata_stat.st_mode):
            raise ArtifactError("artifact metadata must be a real directory")
        if metadata_stat.st_uid != os.geteuid():
            raise ArtifactError("artifact metadata must be owned by the current user")
        if metadata_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise ArtifactError("artifact metadata must be owner-only")
        self._fsync_directory(
            self.root,
            error="artifact metadata directory could not be made durable",
        )

    def _prepare_transaction_root(self) -> None:
        try:
            self._transaction_root.mkdir(mode=0o700, exist_ok=True)
            transaction_stat = os.lstat(self._transaction_root)
        except OSError as exc:
            raise ArtifactError("artifact transaction directory is unavailable") from exc
        if not stat.S_ISDIR(transaction_stat.st_mode):
            raise ArtifactError("artifact transactions must be a real directory")
        if transaction_stat.st_uid != os.geteuid():
            raise ArtifactError("artifact transactions must be owned by the current user")
        if transaction_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise ArtifactError("artifact transactions must be owner-only")
        self._fsync_directory(
            self.root,
            error="artifact transaction directory could not be made durable",
        )

    @staticmethod
    def _canonical_json(value: object) -> bytes:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")

    @classmethod
    def _metadata_bytes(cls, ref: ArtifactRef, suffix: str) -> bytes:
        body = {
            "ref": ref.to_mapping(),
            "schema": _METADATA_SCHEMA,
            "suffix": suffix,
        }
        record = {
            **body,
            "record_sha256": hashlib.sha256(cls._canonical_json(body)).hexdigest(),
        }
        encoded = cls._canonical_json(record) + b"\n"
        if len(encoded) > MAX_REFERENCE_METADATA_BYTES:
            raise ArtifactError("artifact metadata exceeded the byte bound")
        return encoded

    @staticmethod
    def _strict_json_object(data: bytes) -> object:
        def object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
            value: dict[str, object] = {}
            for key, item in pairs:
                if key in value:
                    raise ArtifactError("artifact metadata contains duplicate keys")
                value[key] = item
            return value

        try:
            return json.loads(data, object_pairs_hook=object_pairs)
        except (ArtifactError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            if isinstance(exc, ArtifactError):
                raise
            raise ArtifactError("artifact metadata is malformed") from exc

    @classmethod
    def _transaction_bytes(
        cls,
        prepared: tuple[_PreparedBatchItem, ...],
    ) -> tuple[str, bytes]:
        items = [
            {
                "ref": item.ref.to_mapping(),
                "suffix": item.request.suffix,
            }
            for item in prepared
        ]
        identity = {
            "items": items,
            "schema": _TRANSACTION_SCHEMA,
        }
        transaction_id = f"batch-{hashlib.sha256(cls._canonical_json(identity)).hexdigest()}"
        body = {
            **identity,
            "transaction_id": transaction_id,
        }
        record = {
            **body,
            "record_sha256": hashlib.sha256(cls._canonical_json(body)).hexdigest(),
        }
        encoded = cls._canonical_json(record) + b"\n"
        if len(encoded) > MAX_BATCH_METADATA_BYTES:
            raise ArtifactError("artifact batch metadata exceeded the byte bound")
        return transaction_id, encoded

    def _metadata_path(self, artifact_id: str) -> Path:
        if not _ID.fullmatch(artifact_id):
            raise ArtifactError("artifact id is invalid")
        return self._metadata_root / f"{artifact_id}.json"

    def _transaction_path(self, transaction_id: str) -> Path:
        if not _TRANSACTION_ID.fullmatch(transaction_id):
            raise ArtifactError("artifact transaction id is invalid")
        return self._transaction_root / f"{transaction_id}.json"

    def _artifact_path(self, ref: ArtifactRef, suffix: str) -> Path:
        if not _SUFFIX.fullmatch(suffix):
            raise ArtifactError("artifact suffix is invalid")
        return self.root / f"{ref.id}-{ref.sha256}{suffix}"

    def _read_transaction(
        self,
        path: Path,
        *,
        expected_id: str,
    ) -> tuple[tuple[ArtifactRef, Path], ...]:
        nofollow = getattr(os, "O_NOFOLLOW", None)
        if nofollow is None:
            raise ArtifactError("artifact platform lacks non-following file opens")
        try:
            descriptor = os.open(path, os.O_RDONLY | nofollow)
        except OSError as exc:
            raise ArtifactError("artifact transaction is unavailable") from exc
        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_uid != os.geteuid()
                or before.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
            ):
                raise ArtifactError("artifact transaction identity is unsafe")
            chunks: list[bytes] = []
            remaining = MAX_BATCH_METADATA_BYTES + 1
            while remaining:
                chunk = os.read(descriptor, remaining)
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        if _stable_stat_identity(before) != _stable_stat_identity(after):
            raise ArtifactError("artifact transaction changed while being read")
        if len(data) > MAX_BATCH_METADATA_BYTES:
            raise ArtifactError("artifact batch metadata exceeded the byte bound")
        decoded = self._strict_json_object(data)
        if not isinstance(decoded, dict) or set(decoded) != {
            "items",
            "record_sha256",
            "schema",
            "transaction_id",
        }:
            raise ArtifactError("artifact transaction shape is invalid")
        body = {key: decoded[key] for key in ("items", "schema", "transaction_id")}
        record_hash = decoded["record_sha256"]
        if (
            not isinstance(record_hash, str)
            or not _SHA256.fullmatch(record_hash)
            or hashlib.sha256(self._canonical_json(body)).hexdigest() != record_hash
        ):
            raise ArtifactError("artifact transaction digest is invalid")
        if decoded["schema"] != _TRANSACTION_SCHEMA:
            raise ArtifactError("artifact transaction schema is unsupported")
        transaction_id = decoded["transaction_id"]
        items = decoded["items"]
        if (
            not isinstance(transaction_id, str)
            or transaction_id != expected_id
            or not _TRANSACTION_ID.fullmatch(transaction_id)
        ):
            raise ArtifactError("artifact transaction identifier binding is invalid")
        identity = {
            "items": items,
            "schema": decoded["schema"],
        }
        expected_transaction_id = (
            f"batch-{hashlib.sha256(self._canonical_json(identity)).hexdigest()}"
        )
        if transaction_id != expected_transaction_id:
            raise ArtifactError("artifact transaction identifier binding is invalid")
        if not isinstance(items, list) or not items or len(items) > self.max_batch_items:
            raise ArtifactError("artifact transaction item bound is invalid")
        recovered: list[tuple[ArtifactRef, Path]] = []
        identifiers: set[str] = set()
        total_bytes = 0
        for item in items:
            if not isinstance(item, dict) or set(item) != {"ref", "suffix"}:
                raise ArtifactError("artifact transaction item shape is invalid")
            ref_value = item["ref"]
            if not isinstance(ref_value, dict) or set(ref_value) != {
                "generation",
                "id",
                "kind",
                "media_type",
                "sha256",
                "size_bytes",
            }:
                raise ArtifactError("artifact transaction reference shape is invalid")
            try:
                ref = ArtifactRef(**ref_value)
            except TypeError as exc:
                raise ArtifactError("artifact transaction reference shape is invalid") from exc
            if ref.id != self._artifact_id(
                kind=ref.kind,
                media_type=ref.media_type,
                sha256=ref.sha256,
                size_bytes=ref.size_bytes,
                generation=ref.generation,
            ):
                raise ArtifactError("artifact transaction reference binding is invalid")
            if ref.id in identifiers:
                raise ArtifactError("artifact transaction contains duplicate references")
            identifiers.add(ref.id)
            suffix = item["suffix"]
            if not isinstance(suffix, str) or not _SUFFIX.fullmatch(suffix):
                raise ArtifactError("artifact transaction suffix is invalid")
            total_bytes += ref.size_bytes
            if total_bytes > self.max_batch_bytes:
                raise ArtifactError("artifact transaction byte bound is invalid")
            recovered.append((ref, self._artifact_path(ref, suffix)))
        return tuple(recovered)

    def _recover_references(self) -> None:
        try:
            entries: list[os.DirEntry[str]] = []
            entry_bound = self.max_references * 2 + 16
            with os.scandir(self._metadata_root) as iterator:
                for entry in iterator:
                    entries.append(entry)
                    if len(entries) > entry_bound:
                        raise ArtifactError("artifact metadata directory exceeded its entry bound")
        except OSError as exc:
            raise ArtifactError("artifact metadata could not be enumerated") from exc
        active: list[os.DirEntry[str]] = []
        for entry in entries:
            if _METADATA_TEMP.fullmatch(entry.name):
                try:
                    entry_stat = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    raise ArtifactError("interrupted artifact metadata is unsafe") from exc
                if (
                    not stat.S_ISREG(entry_stat.st_mode)
                    or entry_stat.st_nlink != 1
                    or entry_stat.st_uid != os.geteuid()
                    or entry_stat.st_size > MAX_REFERENCE_METADATA_BYTES
                    or entry_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
                ):
                    raise ArtifactError("interrupted artifact metadata is unsafe")
                continue
            active.append(entry)
        if len(active) > self.max_references:
            raise ArtifactError("artifact reference index is exhausted")
        recovered: dict[str, tuple[ArtifactRef, Path]] = {}
        for entry in sorted(active, key=lambda item: item.name):
            if not entry.name.endswith(".json"):
                raise ArtifactError("artifact metadata contains an unexpected entry")
            artifact_id = entry.name[:-5]
            if not _ID.fullmatch(artifact_id):
                raise ArtifactError("artifact metadata filename is invalid")
            ref, path = self._read_metadata(Path(entry.path), expected_id=artifact_id)
            if ref.id in recovered:
                raise ArtifactError("artifact metadata contains a duplicate identifier")
            self._verify_path(path, ref)
            recovered[ref.id] = (ref, path)
        prospective = dict(self._refs)
        for artifact_id, binding in recovered.items():
            previous = prospective.setdefault(artifact_id, binding)
            if previous != binding:
                raise ArtifactError("artifact reference changed during recovery")
        if len(prospective) > self.max_references:
            raise ArtifactError("artifact reference index is exhausted")
        self._refs = prospective

    def _transaction_entries(self) -> list[os.DirEntry[str]]:
        try:
            transaction_stat = os.lstat(self._transaction_root)
            if (
                not stat.S_ISDIR(transaction_stat.st_mode)
                or transaction_stat.st_uid != os.geteuid()
                or transaction_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
            ):
                raise ArtifactError("artifact transaction directory is unsafe")
            entries: list[os.DirEntry[str]] = []
            entry_bound = self.max_references * 2 + 16
            with os.scandir(self._transaction_root) as iterator:
                for entry in iterator:
                    entries.append(entry)
                    if len(entries) > entry_bound:
                        raise ArtifactError(
                            "artifact transaction directory exceeded its entry bound"
                        )
        except ArtifactError:
            raise
        except OSError as exc:
            raise ArtifactError("artifact transactions could not be enumerated") from exc
        return entries

    def _unlink_transaction_temp(
        self,
        path: Path,
        *,
        expected: os.stat_result,
    ) -> None:
        try:
            current = os.lstat(path)
            if (
                current.st_dev != expected.st_dev
                or current.st_ino != expected.st_ino
                or current.st_mode != expected.st_mode
                or current.st_nlink != expected.st_nlink
                or current.st_uid != expected.st_uid
            ):
                raise ArtifactError("interrupted artifact transaction changed during recovery")
            os.unlink(path)
            self._fsync_directory(
                self._transaction_root,
                error=("interrupted artifact transaction cleanup could not be made durable"),
            )
        except ArtifactError:
            raise
        except OSError as exc:
            raise ArtifactError("interrupted artifact transaction could not be recovered") from exc

    def _recover_transaction_temp(self, entry: os.DirEntry[str]) -> None:
        match = _TRANSACTION_TEMP.fullmatch(entry.name)
        if match is None:
            raise ArtifactError("artifact transaction contains an unexpected entry")
        try:
            entry_stat = entry.stat(follow_symlinks=False)
        except OSError as exc:
            raise ArtifactError("interrupted artifact transaction is unsafe") from exc
        if (
            not stat.S_ISREG(entry_stat.st_mode)
            or entry_stat.st_nlink not in (1, 2)
            or entry_stat.st_uid != os.geteuid()
            or entry_stat.st_size > MAX_BATCH_METADATA_BYTES
            or entry_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
        ):
            raise ArtifactError("interrupted artifact transaction is unsafe")
        transaction_id = match.group(1)
        final = self._transaction_path(transaction_id)
        try:
            final_stat = os.lstat(final)
        except FileNotFoundError:
            final_stat = None
        except OSError as exc:
            raise ArtifactError("interrupted artifact transaction is unsafe") from exc
        if entry_stat.st_nlink == 2:
            if (
                final_stat is None
                or not stat.S_ISREG(final_stat.st_mode)
                or final_stat.st_dev != entry_stat.st_dev
                or final_stat.st_ino != entry_stat.st_ino
                or final_stat.st_nlink != 2
                or final_stat.st_uid != os.geteuid()
                or final_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
            ):
                raise ArtifactError("interrupted artifact transaction hardlink is unsafe")
        self._unlink_transaction_temp(Path(entry.path), expected=entry_stat)

    def _recover_transactions(self) -> None:
        entries = self._transaction_entries()
        for entry in entries:
            if _TRANSACTION_TEMP.fullmatch(entry.name):
                self._recover_transaction_temp(entry)
        active = self._transaction_entries()
        if len(active) > self.max_references:
            raise ArtifactError("artifact transaction index is exhausted")
        recovered_transactions: dict[str, tuple[ArtifactRef, ...]] = {}
        prospective = dict(self._refs)
        for entry in sorted(active, key=lambda item: item.name):
            match = _TRANSACTION_FILE.fullmatch(entry.name)
            if match is None:
                raise ArtifactError("artifact transaction contains an unexpected entry")
            transaction_id = match.group(1)
            bindings = self._read_transaction(
                Path(entry.path),
                expected_id=transaction_id,
            )
            for ref, path in bindings:
                self._verify_path(path, ref)
            references = tuple(ref for ref, _path in bindings)
            previous_transaction = recovered_transactions.setdefault(
                transaction_id,
                references,
            )
            if previous_transaction != references:
                raise ArtifactError("artifact transaction changed during recovery")
            for ref, path in bindings:
                binding = (ref, path)
                previous = prospective.setdefault(ref.id, binding)
                if previous != binding:
                    raise ArtifactError("artifact transaction conflicts with a reference")
        if len(prospective) > self.max_references:
            raise ArtifactError("artifact reference index is exhausted")
        for transaction_id, references in recovered_transactions.items():
            previous = self._transactions.setdefault(
                transaction_id,
                references,
            )
            if previous != references:
                raise ArtifactError("artifact transaction changed during recovery")
        self._refs = prospective

    def _recover_orphaned_payloads(self) -> None:
        active_paths = {path for _ref, path in self._refs.values()}
        try:
            orphaned: list[tuple[Path, os.stat_result]] = []
            entry_bound = self.max_references * 2 + self.max_batch_items + 32
            payload_entries = 0
            with os.scandir(self.root) as iterator:
                for entry in iterator:
                    if not _PAYLOAD_FILE.fullmatch(entry.name):
                        continue
                    payload_entries += 1
                    if payload_entries > entry_bound:
                        raise ArtifactError("artifact payload directory exceeded its entry bound")
                    path = Path(entry.path)
                    if path in active_paths:
                        continue
                    entry_stat = entry.stat(follow_symlinks=False)
                    if (
                        not stat.S_ISREG(entry_stat.st_mode)
                        or entry_stat.st_nlink != 1
                        or entry_stat.st_uid != os.geteuid()
                        or entry_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
                    ):
                        raise ArtifactError("orphaned artifact payload identity is unsafe")
                    orphaned.append((path, entry_stat))
        except ArtifactError:
            raise
        except OSError as exc:
            raise ArtifactError("orphaned artifact payloads could not be recovered") from exc
        for path, entry_stat in orphaned:
            self._unlink_created_file(
                _CreatedFile(
                    path=path,
                    device=entry_stat.st_dev,
                    inode=entry_stat.st_ino,
                )
            )

    def _read_metadata(self, path: Path, *, expected_id: str) -> tuple[ArtifactRef, Path]:
        nofollow = getattr(os, "O_NOFOLLOW", None)
        if nofollow is None:
            raise ArtifactError("artifact platform lacks non-following file opens")
        try:
            descriptor = os.open(path, os.O_RDONLY | nofollow)
        except OSError as exc:
            raise ArtifactError("artifact metadata is unavailable") from exc
        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_uid != os.geteuid()
                or before.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
            ):
                raise ArtifactError("artifact metadata identity is unsafe")
            chunks: list[bytes] = []
            remaining = MAX_REFERENCE_METADATA_BYTES + 1
            while remaining:
                chunk = os.read(descriptor, remaining)
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        if _stable_stat_identity(before) != _stable_stat_identity(after):
            raise ArtifactError("artifact metadata changed while being read")
        if len(data) > MAX_REFERENCE_METADATA_BYTES:
            raise ArtifactError("artifact metadata exceeded the byte bound")
        decoded = self._strict_json_object(data)
        if not isinstance(decoded, dict) or set(decoded) != {
            "record_sha256",
            "ref",
            "schema",
            "suffix",
        }:
            raise ArtifactError("artifact metadata shape is invalid")
        record_hash = decoded["record_sha256"]
        body = {key: decoded[key] for key in ("ref", "schema", "suffix")}
        if (
            not isinstance(record_hash, str)
            or not _SHA256.fullmatch(record_hash)
            or hashlib.sha256(self._canonical_json(body)).hexdigest() != record_hash
        ):
            raise ArtifactError("artifact metadata digest is invalid")
        if decoded["schema"] != _METADATA_SCHEMA:
            raise ArtifactError("artifact metadata schema is unsupported")
        ref_value = decoded["ref"]
        if not isinstance(ref_value, dict) or set(ref_value) != {
            "generation",
            "id",
            "kind",
            "media_type",
            "sha256",
            "size_bytes",
        }:
            raise ArtifactError("artifact metadata reference shape is invalid")
        try:
            ref = ArtifactRef(**ref_value)
        except TypeError as exc:
            raise ArtifactError("artifact metadata reference shape is invalid") from exc
        if ref.id != expected_id or ref.id != self._artifact_id(
            kind=ref.kind,
            media_type=ref.media_type,
            sha256=ref.sha256,
            size_bytes=ref.size_bytes,
            generation=ref.generation,
        ):
            raise ArtifactError("artifact metadata identifier binding is invalid")
        suffix = decoded["suffix"]
        if not isinstance(suffix, str):
            raise ArtifactError("artifact metadata suffix is invalid")
        return ref, self._artifact_path(ref, suffix)

    @staticmethod
    def _artifact_id(
        *, kind: str, media_type: str, sha256: str, size_bytes: int, generation: str
    ) -> str:
        payload = json.dumps(
            {
                "generation": generation,
                "kind": kind,
                "media_type": media_type,
                "sha256": sha256,
                "size_bytes": size_bytes,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return f"artifact-{hashlib.sha256(payload.encode()).hexdigest()[:24]}"

    def _prepare_batch(
        self,
        items: tuple[ArtifactBatchItem, ...],
    ) -> tuple[_PreparedBatchItem, ...]:
        if not isinstance(items, tuple):
            raise ArtifactError("artifact batch must be an exact tuple")
        if not items or len(items) > self.max_batch_items:
            raise ArtifactError("artifact batch item bound is invalid")
        prepared: list[_PreparedBatchItem] = []
        identifiers: set[str] = set()
        total_bytes = 0
        for request in items:
            if not isinstance(request, ArtifactBatchItem):
                raise ArtifactError("artifact batch items must be ArtifactBatchItem values")
            if len(request.content) > self.max_artifact_bytes:
                raise ArtifactError("artifact content exceeded the byte bound")
            total_bytes += len(request.content)
            if total_bytes > self.max_batch_bytes:
                raise ArtifactError("artifact batch content exceeded the byte bound")
            digest = hashlib.sha256(request.content).hexdigest()
            artifact_id = self._artifact_id(
                kind=request.kind,
                media_type=request.media_type,
                sha256=digest,
                size_bytes=len(request.content),
                generation=request.generation,
            )
            if artifact_id in identifiers:
                raise ArtifactError("artifact batch contains duplicate references")
            identifiers.add(artifact_id)
            ref = ArtifactRef(
                artifact_id,
                request.kind,
                request.media_type,
                digest,
                len(request.content),
                request.generation,
            )
            prepared.append(
                _PreparedBatchItem(
                    request=request,
                    ref=ref,
                    path=self._artifact_path(ref, request.suffix),
                )
            )
        result = tuple(prepared)
        self._transaction_bytes(result)
        return result

    @staticmethod
    def _check_batch_cancelled(
        cancelled: Callable[[], bool] | None,
    ) -> None:
        if cancelled is None:
            return
        value = cancelled()
        if not isinstance(value, bool):
            raise ArtifactError("artifact batch cancellation callback returned an invalid value")
        if value:
            raise ArtifactError("artifact batch publication was cancelled")

    @staticmethod
    def _write_all(descriptor: int, content: bytes) -> None:
        view = memoryview(content)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short artifact write")
            view = view[written:]

    def _unlink_created_file(self, created: _CreatedFile) -> None:
        try:
            current = os.lstat(created.path)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ArtifactError("staged artifact cleanup could not inspect its target") from exc
        if (
            not stat.S_ISREG(current.st_mode)
            or current.st_dev != created.device
            or current.st_ino != created.inode
            or current.st_nlink != 1
            or current.st_uid != os.geteuid()
            or current.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
        ):
            raise ArtifactError("staged artifact changed before cleanup")
        try:
            os.unlink(created.path)
            self._fsync_directory(
                self.root,
                error="staged artifact cleanup could not be made durable",
            )
        except OSError as exc:
            raise ArtifactError("staged artifact could not be cleaned up") from exc

    def _cleanup_created_files(
        self,
        created: list[_CreatedFile],
        *,
        primary: BaseException,
    ) -> None:
        cleanup_errors: list[str] = []
        for item in reversed(created):
            try:
                self._unlink_created_file(item)
            except BaseException as exc:
                cleanup_errors.append(str(exc))
        if cleanup_errors:
            primary.add_note("artifact batch cleanup also failed: " + "; ".join(cleanup_errors))

    def _stage_batch_payload(
        self,
        item: _PreparedBatchItem,
    ) -> _CreatedFile | None:
        try:
            os.lstat(item.path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ArtifactError("staged artifact path is unavailable") from exc
        else:
            self._verify_path(item.path, item.ref)
            return None

        nofollow = getattr(os, "O_NOFOLLOW", None)
        if nofollow is None:
            raise ArtifactError("artifact platform lacks non-following file opens")
        descriptor = -1
        created: _CreatedFile | None = None
        try:
            try:
                descriptor = os.open(
                    item.path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY | nofollow,
                    0o600,
                )
            except FileExistsError:
                self._verify_path(item.path, item.ref)
                return None
            opened = os.fstat(descriptor)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or opened.st_uid != os.geteuid()
                or opened.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
            ):
                raise ArtifactError("staged artifact identity is unsafe")
            created = _CreatedFile(
                path=item.path,
                device=opened.st_dev,
                inode=opened.st_ino,
            )
            self._write_all(descriptor, item.request.content)
            os.fsync(descriptor)
            completed = os.fstat(descriptor)
            path_stat = os.stat(item.path, follow_symlinks=False)
            if (
                completed.st_dev != created.device
                or completed.st_ino != created.inode
                or completed.st_nlink != 1
                or completed.st_uid != os.geteuid()
                or completed.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
                or completed.st_size != len(item.request.content)
                or path_stat.st_dev != completed.st_dev
                or path_stat.st_ino != completed.st_ino
                or path_stat.st_mode != completed.st_mode
                or path_stat.st_nlink != completed.st_nlink
                or path_stat.st_uid != completed.st_uid
                or path_stat.st_size != completed.st_size
            ):
                raise ArtifactError("staged artifact changed while being written")
            os.close(descriptor)
            descriptor = -1
            self._fsync_directory(
                self.root,
                error="staged artifact create could not be made durable",
            )
            self._verify_path(item.path, item.ref)
            return created
        except BaseException as exc:
            if descriptor >= 0:
                os.close(descriptor)
                descriptor = -1
            if created is not None:
                self._cleanup_created_files([created], primary=exc)
            if isinstance(exc, ArtifactError):
                raise
            if isinstance(exc, OSError):
                raise ArtifactError("artifact batch payload could not be staged") from exc
            raise
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def _transaction_matches(
        self,
        path: Path,
        *,
        transaction_id: str,
        prepared: tuple[_PreparedBatchItem, ...],
    ) -> None:
        recovered = self._read_transaction(
            path,
            expected_id=transaction_id,
        )
        expected = tuple((item.ref, item.path) for item in prepared)
        if recovered != expected:
            raise ArtifactError("artifact transaction conflicts with its content binding")
        for ref, artifact_path in recovered:
            self._verify_path(artifact_path, ref)

    def _cleanup_transaction_temp(
        self,
        temporary: Path,
        *,
        expected: _CreatedFile,
    ) -> None:
        try:
            current = os.lstat(temporary)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ArtifactError(
                "artifact transaction cleanup could not inspect its target"
            ) from exc
        if (
            not stat.S_ISREG(current.st_mode)
            or current.st_dev != expected.device
            or current.st_ino != expected.inode
            or current.st_nlink not in (1, 2)
            or current.st_uid != os.geteuid()
            or current.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
        ):
            raise ArtifactError("artifact transaction changed before cleanup")
        try:
            os.unlink(temporary)
            self._fsync_directory(
                self._transaction_root,
                error="artifact transaction cleanup could not be made durable",
            )
        except OSError as exc:
            raise ArtifactError("artifact transaction temporary could not be cleaned up") from exc

    def _rollback_transaction_commit(
        self,
        *,
        final: Path,
        temporary: Path,
        expected: _CreatedFile,
        final_linked: bool,
        primary: BaseException,
    ) -> None:
        cleanup_errors: list[str] = []
        if final_linked:
            try:
                current = os.lstat(final)
                if (
                    not stat.S_ISREG(current.st_mode)
                    or current.st_dev != expected.device
                    or current.st_ino != expected.inode
                    or current.st_nlink != 2
                    or current.st_uid != os.geteuid()
                    or current.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
                ):
                    raise ArtifactError("artifact transaction commit changed before rollback")
                os.unlink(final)
                self._fsync_directory(
                    self._transaction_root,
                    error=("artifact transaction rollback could not be made durable"),
                )
            except BaseException as exc:
                cleanup_errors.append(str(exc))
        try:
            self._cleanup_transaction_temp(
                temporary,
                expected=expected,
            )
        except BaseException as exc:
            cleanup_errors.append(str(exc))
        if cleanup_errors:
            primary.add_note(
                "artifact transaction rollback also failed: " + "; ".join(cleanup_errors)
            )

    def _commit_transaction(
        self,
        *,
        transaction_id: str,
        content: bytes,
        prepared: tuple[_PreparedBatchItem, ...],
    ) -> None:
        final = self._transaction_path(transaction_id)
        try:
            os.lstat(final)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise ArtifactError("artifact transaction path is unavailable") from exc
        else:
            self._transaction_matches(
                final,
                transaction_id=transaction_id,
                prepared=prepared,
            )
            return

        temporary = self._transaction_root / (f".{transaction_id}.{uuid.uuid4().hex}.tmp")
        nofollow = getattr(os, "O_NOFOLLOW", None)
        if nofollow is None:
            raise ArtifactError("artifact platform lacks non-following file opens")
        descriptor = -1
        created: _CreatedFile | None = None
        final_linked = False
        durably_committed = False
        try:
            descriptor = os.open(
                temporary,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | nofollow,
                0o600,
            )
            opened = os.fstat(descriptor)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or opened.st_uid != os.geteuid()
                or opened.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
            ):
                raise ArtifactError("artifact transaction staging is unsafe")
            created = _CreatedFile(
                path=temporary,
                device=opened.st_dev,
                inode=opened.st_ino,
            )
            self._write_all(descriptor, content)
            os.fsync(descriptor)
            completed = os.fstat(descriptor)
            path_stat = os.stat(temporary, follow_symlinks=False)
            if (
                completed.st_dev != created.device
                or completed.st_ino != created.inode
                or completed.st_nlink != 1
                or completed.st_uid != os.geteuid()
                or completed.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
                or completed.st_size != len(content)
                or path_stat.st_dev != completed.st_dev
                or path_stat.st_ino != completed.st_ino
                or path_stat.st_mode != completed.st_mode
                or path_stat.st_nlink != completed.st_nlink
                or path_stat.st_uid != completed.st_uid
                or path_stat.st_size != completed.st_size
            ):
                raise ArtifactError("artifact transaction changed while being staged")
            os.close(descriptor)
            descriptor = -1
            self._fsync_directory(
                self._transaction_root,
                error="artifact transaction staging could not be made durable",
            )
            for item in prepared:
                self._verify_path(item.path, item.ref)
            try:
                os.link(temporary, final, follow_symlinks=False)
                final_linked = True
            except FileExistsError:
                self._transaction_matches(
                    final,
                    transaction_id=transaction_id,
                    prepared=prepared,
                )
                self._cleanup_transaction_temp(
                    temporary,
                    expected=created,
                )
                return
            final_stat = os.lstat(final)
            temporary_stat = os.lstat(temporary)
            if (
                final_stat.st_dev != created.device
                or final_stat.st_ino != created.inode
                or final_stat.st_nlink != 2
                or final_stat.st_uid != os.geteuid()
                or final_stat.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
                or temporary_stat.st_dev != final_stat.st_dev
                or temporary_stat.st_ino != final_stat.st_ino
                or temporary_stat.st_mode != final_stat.st_mode
                or temporary_stat.st_nlink != final_stat.st_nlink
                or temporary_stat.st_uid != final_stat.st_uid
            ):
                raise ArtifactError("artifact transaction commit link is unsafe")
            for item in prepared:
                self._verify_path(item.path, item.ref)
            self._fsync_directory(
                self._transaction_root,
                error="artifact transaction commit could not be made durable",
            )
            durably_committed = True
            try:
                self._cleanup_transaction_temp(
                    temporary,
                    expected=created,
                )
            except BaseException:
                # The commit link is already durable. Recovery recognizes this
                # exact two-link state and finishes the unlink on restart.
                pass
        except BaseException as exc:
            if descriptor >= 0:
                os.close(descriptor)
                descriptor = -1
            if created is not None and not durably_committed:
                self._rollback_transaction_commit(
                    final=final,
                    temporary=temporary,
                    expected=created,
                    final_linked=final_linked,
                    primary=exc,
                )
            if durably_committed:
                return
            if isinstance(exc, ArtifactError):
                raise
            if isinstance(exc, OSError):
                raise ArtifactError("artifact transaction could not be durably committed") from exc
            raise
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def publish_batch(
        self,
        items: tuple[ArtifactBatchItem, ...],
        *,
        cancelled: Callable[[], bool] | None = None,
    ) -> tuple[ArtifactRef, ...]:
        """Publish a bounded set behind one durable, content-bound commit."""

        if cancelled is not None and not callable(cancelled):
            raise ArtifactError("artifact batch cancellation callback is invalid")
        prepared = self._prepare_batch(items)
        transaction_id, transaction_content = self._transaction_bytes(prepared)
        with self._store_lock():
            self._recover_references()
            self._recover_transactions()
            new_items: list[_PreparedBatchItem] = []
            for item in prepared:
                previous = self._refs.get(item.ref.id)
                if previous is None:
                    new_items.append(item)
                    continue
                if previous[0] != item.ref:
                    raise ArtifactError("artifact identifier collision")
                if previous[1] != item.path:
                    raise ArtifactError("artifact suffix conflicts with its durable binding")
                self._verify_path(item.path, item.ref)
            if len(self._refs) + len(new_items) > self.max_references:
                raise ArtifactError("artifact reference index is exhausted")
            references = tuple(item.ref for item in prepared)
            if not new_items:
                return references

            created: list[_CreatedFile] = []
            try:
                self._check_batch_cancelled(cancelled)
                for item in new_items:
                    staged = self._stage_batch_payload(item)
                    if staged is not None:
                        created.append(staged)
                    self._check_batch_cancelled(cancelled)
                # This is the last cancellation point. Once the commit link is
                # durable, the complete tuple is returned even if cancellation
                # becomes true concurrently.
                self._check_batch_cancelled(cancelled)
                self._commit_transaction(
                    transaction_id=transaction_id,
                    content=transaction_content,
                    prepared=prepared,
                )
            except BaseException as exc:
                self._cleanup_created_files(created, primary=exc)
                raise
            for item in prepared:
                self._refs[item.ref.id] = (item.ref, item.path)
            self._transactions[transaction_id] = references
            return references

    def publish_bytes(
        self,
        *,
        kind: str,
        media_type: str,
        content: bytes,
        generation: str,
        suffix: str,
    ) -> ArtifactRef:
        if not isinstance(content, bytes) or len(content) > self.max_artifact_bytes:
            raise ArtifactError("artifact content exceeded the byte bound")
        _bounded_text(kind, field="kind")
        if not _MEDIA_TYPE.fullmatch(media_type):
            raise ArtifactError("artifact media type is invalid")
        _bounded_text(generation, field="generation", limit=256)
        if not _SUFFIX.fullmatch(suffix):
            raise ArtifactError("artifact suffix is invalid")
        digest = hashlib.sha256(content).hexdigest()
        artifact_id = self._artifact_id(
            kind=kind,
            media_type=media_type,
            sha256=digest,
            size_bytes=len(content),
            generation=generation,
        )
        ref = ArtifactRef(artifact_id, kind, media_type, digest, len(content), generation)
        path = self._artifact_path(ref, suffix)
        with self._store_lock():
            self._recover_references()
            self._recover_transactions()
            previous = self._refs.get(artifact_id)
            if previous is not None:
                if previous[0] != ref:
                    raise ArtifactError("artifact identifier collision")
                if previous[1] != path:
                    raise ArtifactError("artifact suffix conflicts with its durable binding")
                self._verify_path(previous[1], ref)
                return ref
            if len(self._refs) >= self.max_references:
                raise ArtifactError("artifact reference index is exhausted")
            self._write_once(path, content)
            self._verify_path(path, ref)
            self._write_metadata(ref, suffix)
            self._refs[artifact_id] = (ref, path)
            return ref

    def publish_json(
        self,
        *,
        kind: str,
        value: object,
        generation: str,
    ) -> ArtifactRef:
        try:
            content = (
                json.dumps(
                    value,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                + "\n"
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise ArtifactError("artifact JSON must be strict and serializable") from exc
        return self.publish_bytes(
            kind=kind,
            media_type="application/json",
            content=content,
            generation=generation,
            suffix=".json",
        )

    def import_file(
        self,
        path: str | Path,
        *,
        kind: str,
        media_type: str,
        generation: str,
        expected_sha256: str,
        suffix: str,
    ) -> ArtifactRef:
        source = Path(path)
        try:
            if source.is_symlink():
                raise ArtifactError("artifact source must not be a symlink")
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(source, flags)
        except OSError as exc:
            raise ArtifactError("artifact source is unavailable") from exc
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ArtifactError("artifact source must be a unique regular file")
            if before.st_size > self.max_artifact_bytes:
                raise ArtifactError("artifact source exceeded the byte bound")
            chunks: list[bytes] = []
            remaining = self.max_artifact_bytes + 1
            while remaining:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            content = b"".join(chunks)
            after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        if (
            _stable_stat_identity(before) != _stable_stat_identity(after)
            or len(content) != before.st_size
        ):
            raise ArtifactError("artifact source changed while being imported")
        if hashlib.sha256(content).hexdigest() != expected_sha256:
            raise ArtifactError("artifact source hash does not match its binding")
        return self.publish_bytes(
            kind=kind,
            media_type=media_type,
            content=content,
            generation=generation,
            suffix=suffix,
        )

    def resolve(
        self,
        artifact_id: str,
        *,
        expected_sha256: str,
        generation: str,
    ) -> ResolvedArtifact:
        ref, path = self._resolve_registered_reference(artifact_id)
        if ref.sha256 != expected_sha256 or ref.generation != generation:
            raise ArtifactError("artifact binding does not match hash or generation")
        self._verify_path(path, ref)
        return ResolvedArtifact(ref, path)

    def read_bytes(self, ref: ArtifactRef) -> bytes:
        registered_ref, path = self._resolve_registered_reference(ref.id)
        if registered_ref != ref:
            raise ArtifactError("artifact binding does not match hash or generation")
        return self._read_verified(path, ref, include_content=True)

    def _resolve_registered_reference(self, artifact_id: str) -> tuple[ArtifactRef, Path]:
        """Resolve a cached or newly durable reference without trusting its caller.

        Producer and consumer components may hold separate store instances for the
        same root.  A reference published after this instance was constructed must
        therefore be recovered from its write-once metadata before it can be read.
        Recovery repeats every identifier, metadata, path, ownership, and payload
        check used at startup; an absent record remains an unknown reference.
        """

        registered = self._refs.get(artifact_id)
        if registered is not None:
            return registered
        self._metadata_path(artifact_id)
        with self._store_lock():
            self._recover_references()
            self._recover_transactions()
            registered = self._refs.get(artifact_id)
            if registered is None:
                raise ArtifactError("unknown artifact reference")
            return registered

    @staticmethod
    def _write_once(path: Path, content: bytes) -> None:
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        descriptor = -1
        try:
            descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            view = memoryview(content)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short artifact write")
                view = view[written:]
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError as exc:
            raise ArtifactError("artifact could not be durably published") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def _write_metadata(self, ref: ArtifactRef, suffix: str) -> None:
        content = self._metadata_bytes(ref, suffix)
        path = self._metadata_path(ref.id)
        temporary = path.with_name(f".{ref.id}.{uuid.uuid4().hex}.tmp")
        descriptor = -1
        try:
            descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            view = memoryview(content)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short artifact metadata write")
                view = view[written:]
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            os.replace(temporary, path)
            directory = os.open(self._metadata_root, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            recovered_ref, recovered_path = self._read_metadata(path, expected_id=ref.id)
            if recovered_ref != ref or recovered_path != self._artifact_path(ref, suffix):
                raise ArtifactError("artifact metadata publication did not preserve its binding")
        except OSError as exc:
            raise ArtifactError("artifact metadata could not be durably published") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _verify_path(path: Path, ref: ArtifactRef) -> None:
        ContentAddressedArtifactStore._read_verified(path, ref, include_content=False)

    @staticmethod
    def _read_verified(path: Path, ref: ArtifactRef, *, include_content: bool) -> bytes:
        """Read and verify one artifact through a single non-following descriptor."""

        nofollow = getattr(os, "O_NOFOLLOW", None)
        if nofollow is None:
            raise ArtifactError("artifact platform lacks non-following file opens")
        try:
            descriptor = os.open(path, os.O_RDONLY | nofollow)
        except OSError as exc:
            raise ArtifactError("published artifact is unavailable") from exc
        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_uid != os.geteuid()
                or before.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
            ):
                raise ArtifactError("published artifact identity is unsafe")
            digest = hashlib.sha256()
            size = 0
            chunks: list[bytes] = []
            while chunk := os.read(descriptor, 1024 * 1024):
                size += len(chunk)
                digest.update(chunk)
                if include_content:
                    chunks.append(chunk)
            after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        if (
            _stable_stat_identity(before) != _stable_stat_identity(after)
            or size != ref.size_bytes
            or digest.hexdigest() != ref.sha256
        ):
            raise ArtifactError("published artifact failed identity verification")
        return b"".join(chunks)
