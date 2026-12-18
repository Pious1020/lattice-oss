"""Deterministic, hash-verified, no-alias on-disk recipe store."""

from __future__ import annotations

import os
import secrets
import stat
import unicodedata
from pathlib import Path

from .admission import AdmissionDecision
from .hashing import canonical_json_bytes, decode_canonical_json, sha256_bytes
from .proofs import MeasuredArtifactBundle, MeasuredPassClaim, verify_measured_pass
from .schema import RecipeRecord, is_canonical_recipe_id


MAX_RECORD_BYTES = 2 * 1024 * 1024


class RecipeStoreError(RuntimeError):
    pass


class RecipeNotFound(RecipeStoreError):
    pass


class DuplicateRecipe(RecipeStoreError):
    pass


class RecipeStore:
    """One canonical ``records/<recipe-id>.json`` path per recipe, with exact bytes."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        if self.root.exists() and self.root.is_symlink():
            raise RecipeStoreError("recipe store root must not be a symlink")
        self.root.mkdir(parents=True, exist_ok=True)
        if not self.root.is_dir():
            raise RecipeStoreError("recipe store root must be a directory")
        self.records_dir = self.root / "records"
        if self.records_dir.exists() and self.records_dir.is_symlink():
            raise RecipeStoreError("recipe records directory must not be a symlink")
        self.records_dir.mkdir(exist_ok=True)
        if not self.records_dir.is_dir():
            raise RecipeStoreError("recipe records path must be a directory")

    @staticmethod
    def _collision_key(value: str) -> str:
        return unicodedata.normalize("NFKC", value).casefold()

    def _entries(self) -> list[Path]:
        entries = sorted(self.records_dir.iterdir(), key=lambda path: path.name)
        collision_keys: dict[str, str] = {}
        for entry in entries:
            if entry.is_symlink():
                raise RecipeStoreError(f"symlink entry is forbidden: {entry.name!r}")
            try:
                mode = entry.stat(follow_symlinks=False).st_mode
            except OSError as exc:
                raise RecipeStoreError(f"cannot stat recipe entry {entry.name!r}") from exc
            if not stat.S_ISREG(mode) or entry.suffix != ".json":
                raise RecipeStoreError(f"unexpected recipe store entry: {entry.name!r}")
            stem = entry.stem
            key = self._collision_key(stem)
            if key in collision_keys:
                raise RecipeStoreError(
                    f"case-folded/Unicode recipe alias collision: {collision_keys[key]!r}, {stem!r}"
                )
            collision_keys[key] = stem
            if not is_canonical_recipe_id(stem):
                raise RecipeStoreError(f"non-canonical recipe filename: {entry.name!r}")
        return entries

    def _path(self, recipe_id: str) -> Path:
        if not is_canonical_recipe_id(recipe_id):
            raise RecipeStoreError("recipe ID is not a canonical safe store key")
        candidate = self.records_dir / f"{recipe_id}.json"
        if candidate.parent != self.records_dir:
            raise RecipeStoreError("recipe path escaped the records directory")
        return candidate

    @staticmethod
    def _read_exact(path: Path) -> bytes:
        flags = os.O_RDONLY
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise RecipeStoreError(f"cannot open recipe record {path.name!r}") from exc
        try:
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_RECORD_BYTES:
                raise RecipeStoreError("recipe record is not a bounded regular file")
            chunks: list[bytes] = []
            read = 0
            while chunk := os.read(descriptor, 64 * 1024):
                read += len(chunk)
                if read > MAX_RECORD_BYTES:
                    raise RecipeStoreError("recipe record exceeds the byte bound")
                chunks.append(chunk)
            after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        if (before.st_dev, before.st_ino, before.st_size) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
        ):
            raise RecipeStoreError("recipe record changed while it was read")
        return b"".join(chunks)

    @staticmethod
    def _envelope(record: RecipeRecord) -> bytes:
        record_value = record.model_dump(mode="json")
        record_bytes = canonical_json_bytes(record_value)
        return canonical_json_bytes(
            {
                "record": record_value,
                "record_sha256": sha256_bytes(record_bytes),
                "store_schema": "lattice.recipe-store.v1",
            }
        ) + b"\n"

    def _decode(self, path: Path, payload: bytes) -> RecipeRecord:
        if not payload.endswith(b"\n"):
            raise RecipeStoreError("recipe record lacks its exact newline terminator")
        try:
            envelope = decode_canonical_json(payload[:-1])
        except ValueError as exc:
            raise RecipeStoreError("recipe record is not canonical JSON") from exc
        if set(envelope) != {"record", "record_sha256", "store_schema"}:
            raise RecipeStoreError("recipe envelope has an invalid exact shape")
        if envelope["store_schema"] != "lattice.recipe-store.v1":
            raise RecipeStoreError("recipe store schema is unsupported")
        record_value = envelope["record"]
        if envelope["record_sha256"] != sha256_bytes(canonical_json_bytes(record_value)):
            raise RecipeStoreError("recipe record hash mismatch")
        try:
            record = RecipeRecord.model_validate_json(canonical_json_bytes(record_value))
        except ValueError as exc:
            raise RecipeStoreError("recipe record failed bounded schema validation") from exc
        if record.recipe_id != path.stem or self._path(record.recipe_id) != path:
            raise RecipeStoreError("recipe record ID does not own its exact canonical path")
        if self._envelope(record) != payload:
            raise RecipeStoreError("recipe record does not round-trip to canonical bytes")
        return record

    def list(self) -> tuple[RecipeRecord, ...]:
        return tuple(self._decode(path, self._read_exact(path)) for path in self._entries())

    def get(self, recipe_id: str) -> RecipeRecord:
        path = self._path(recipe_id)
        self._entries()
        if not path.exists():
            raise RecipeNotFound(recipe_id)
        return self._decode(path, self._read_exact(path))

    def _atomic_write(self, path: Path, payload: bytes) -> None:
        if len(payload) > MAX_RECORD_BYTES:
            raise RecipeStoreError("recipe record exceeds the byte bound")
        if path.is_symlink():
            raise RecipeStoreError("refusing to replace a symlink recipe path")
        temp = self.records_dir / f".{path.stem}.{secrets.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(temp, flags, 0o600)
        try:
            view = memoryview(payload)
            written = 0
            while written < len(payload):
                written += os.write(descriptor, view[written:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            os.replace(temp, path)
            directory = os.open(self.records_dir, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if temp.exists():
                temp.unlink()

    def put_quarantined(self, record: RecipeRecord) -> None:
        if record.admission_status != "quarantined":
            raise RecipeStoreError("new records must enter through quarantine")
        path = self._path(record.recipe_id)
        self._entries()
        if path.exists():
            raise DuplicateRecipe(record.recipe_id)
        self._atomic_write(path, self._envelope(record))

    def record_rejection(self, recipe_id: str, decision: AdmissionDecision) -> RecipeRecord:
        if decision.admitted or not decision.reasons:
            raise RecipeStoreError("only a rejected gate decision can be persisted")
        current = self.get(recipe_id)
        updated = RecipeRecord.model_validate(
            {
                **current.model_dump(mode="python"),
                "admission_status": "rejected",
                "rejection_reasons": tuple(sorted(set(decision.reasons))),
            }
        )
        self._atomic_write(self._path(recipe_id), self._envelope(updated))
        return updated

    def persist_measured_pass(
        self,
        recipe_id: str,
        *,
        decision: AdmissionDecision,
        claim: MeasuredPassClaim,
        bundle: MeasuredArtifactBundle,
    ) -> RecipeRecord:
        """Learning-loop write: accept only exact bytes plus an eligible gate decision."""

        if not decision.admitted or decision.reasons:
            raise RecipeStoreError("recipe gate did not authorize measured admission")
        current = self.get(recipe_id)
        if current.admission_status != "quarantined":
            raise RecipeStoreError("measured admission requires a quarantined current record")
        measured = verify_measured_pass(current, claim, bundle)
        if any(item.validation_id == measured.validation_id for item in current.validation_history):
            raise RecipeStoreError("measured validation ID was already used")
        history = tuple(
            sorted((*current.validation_history, measured), key=lambda item: item.validation_id)
        )
        updated = RecipeRecord.model_validate(
            {
                **current.model_dump(mode="python"),
                "admission_status": "admitted",
                "rejection_reasons": (),
                "validation_history": history,
            }
        )
        self._atomic_write(self._path(recipe_id), self._envelope(updated))
        return updated
