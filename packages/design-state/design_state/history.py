"""Git-native, project-local design history.

This module deliberately uses a small allowlist of Git plumbing commands.  It
never discovers a repository from the current directory, checks out a worktree,
runs a merge driver, invokes a shell, or treats a Git object ID as an artifact
content hash.  Existing ``StateStore`` generations remain authoritative for
controller recovery; this layer adds durable named refs and graph semantics.
"""

from __future__ import annotations

import configparser
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .diff import diff_states
from .models import Artifact, Entity, InputArtifact, parse_entity


HISTORY_SCHEMA = "lattice.design-history/v1"
LAYOUT_SCHEMA = "lattice.design-history-layout/v1"
DEFAULT_BRANCH = "main"

_PROJECT_ID_RE = re.compile(r"prj-[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_BRANCH_RE = re.compile(
    r"[a-z0-9][a-z0-9-]{0,62}(?:/[a-z0-9][a-z0-9-]{0,62}){0,3}\Z"
)
_REMOTE_NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,31}\Z")
_ENTITY_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}\Z")
_GENERATION_RE = re.compile(r"ver-[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
_SHA256_RE = re.compile(r"(?:sha256:)?[0-9a-f]{64}\Z")

MAX_ENTITIES = 1024
MAX_ENTITY_BYTES = 1 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_COMMAND_OUTPUT = 8 * 1024 * 1024
MAX_REFS = 1024
MAX_REF_UPDATES = MAX_REFS * 2
MAX_LOG_COMMITS = 200
MAX_VERIFY_SECONDS = 60.0

MANIFEST_KEYS = frozenset(
    {
        "schema",
        "project_id",
        "git_object_format",
        "parents",
        "operation",
        "created_at",
        "actor",
        "engine_version",
        "source_generation",
        "source_state_hash",
        "state_hash_algorithm",
        "full_snapshot_sha256",
        "authored_state_sha256",
        "authored_entity_sha256",
        "entity_records",
        "artifact_pointers",
        "unsealed_artifact_ids",
        "input_artifact_pointers",
        "invalidated_entities",
        "metadata",
    }
)


# Explicitly reviewed authored semantics.  Unknown future entity types default
# to derived, which is conservative: they remain auditable in ordinary commits
# but cannot silently become mergeable design intent.
AUTHORED_ENTITY_TYPES = frozenset(
    {
        "project",
        "design_brief",
        "requirement",
        "component",
        "component_catalog_candidate",
        "interface",
        "frame",
        "transform",
        "assembly_node",
        "mate",
        "part_spec",
        "source_citation",
        "feature",
        "input_artifact",
        "assumption",
        "clarification_question",
        "user_answer",
    }
)


class DesignHistoryError(RuntimeError):
    """Base error for bounded history operations."""


class GitUnavailableError(DesignHistoryError):
    """Git is absent or cannot initialize a supported repository."""


class GitCommandError(DesignHistoryError):
    """An allowlisted Git command failed."""

    def __init__(self, command: str, returncode: int, detail: str = ""):
        self.command = command
        self.returncode = returncode
        self.detail = detail
        suffix = f": {detail}" if detail else ""
        super().__init__(f"Git {command} failed with exit {returncode}{suffix}")


class HistoryIntegrityError(DesignHistoryError):
    """Git or Lattice manifest integrity validation failed."""


class InvalidHistoryInput(DesignHistoryError, ValueError):
    """A caller supplied a non-canonical branch, OID, or snapshot value."""


class RefConflictError(DesignHistoryError):
    """A compare-and-swap ref update observed a different branch tip."""

    def __init__(
        self,
        *,
        branch: str,
        expected_oid: str | None,
        actual_oid: str | None,
        attempted_oid: str,
    ):
        self.branch = branch
        self.expected_oid = expected_oid
        self.actual_oid = actual_oid
        self.attempted_oid = attempted_oid
        super().__init__(
            f"design branch {branch!r} moved; expected {expected_oid!r}, "
            f"found {actual_oid!r}"
        )


class AmbiguousMergeBaseError(DesignHistoryError):
    """A criss-cross history has more than one best merge base."""


class MergeConflictError(DesignHistoryError):
    """A semantic merge has unresolved stable-ID conflicts."""

    def __init__(self, preview: "MergePreview"):
        self.preview = preview
        super().__init__(f"semantic merge has {len(preview.conflicts)} conflict(s)")


@dataclass(frozen=True)
class HistoryCapabilities:
    git_path: str
    git_version: str
    object_format: str
    oid_length: int
    sha256_enabled: bool


@dataclass(frozen=True)
class HistoryBranch:
    name: str
    tip: str


@dataclass(frozen=True)
class HistoryCommit:
    oid: str
    parents: tuple[str, ...]
    branch: str | None
    message: str
    committed_at: str
    source_run_id: str | None
    source_generation: str | None
    source_state_hash: str | None
    authored_state_sha256: str
    operation: str
    actor: Mapping[str, str]


@dataclass(frozen=True)
class HistorySnapshot:
    oid: str
    parents: tuple[str, ...]
    manifest: Mapping[str, Any]
    entities: tuple[Entity, ...]

    @property
    def authored_entities(self) -> tuple[Entity, ...]:
        return tuple(_normalized_authored_entities(self.entities))

    @property
    def derived_entities(self) -> tuple[Entity, ...]:
        authored_ids = {entity.id for entity in self.authored_entities}
        return tuple(entity for entity in self.entities if entity.id not in authored_ids)


@dataclass(frozen=True)
class MergeConflict:
    entity_id: str
    path: str
    reason: str
    base: Any
    ours: Any
    theirs: Any

    def as_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "path": self.path,
            "reason": self.reason,
            "base": self.base,
            "ours": self.ours,
            "theirs": self.theirs,
        }


@dataclass(frozen=True)
class MergePreview:
    base_oid: str
    ours_oid: str
    theirs_oid: str
    merged_entities: tuple[Entity, ...]
    conflicts: tuple[MergeConflict, ...]
    invalidated_entities: tuple[str, ...]
    authored_state_sha256: str | None

    @property
    def clean(self) -> bool:
        return not self.conflicts


_MISSING = object()


def _canonical_json_bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _validate_project_id(project_id: str) -> str:
    if not isinstance(project_id, str) or _PROJECT_ID_RE.fullmatch(project_id) is None:
        raise InvalidHistoryInput("project ID must be a canonical prj-* identifier")
    return project_id


def validate_branch_name(name: str) -> str:
    """Accept a deliberately narrower subset of Git branch names."""

    if not isinstance(name, str) or _BRANCH_RE.fullmatch(name) is None:
        raise InvalidHistoryInput(
            "design branch must use lowercase letters, digits, hyphens, and bounded slashes"
        )
    return name


def validate_remote_name(name: str) -> str:
    if not isinstance(name, str) or _REMOTE_NAME_RE.fullmatch(name) is None:
        raise InvalidHistoryInput(
            "remote name must be lowercase alphanumeric/hyphen text beginning with a letter"
        )
    return name


def _validate_entity_id(entity_id: str) -> str:
    if _ENTITY_ID_RE.fullmatch(entity_id) is None or entity_id in {".", ".."}:
        raise InvalidHistoryInput(f"entity ID {entity_id!r} is not path-safe")
    return entity_id


def _normalize_state_hash(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidHistoryInput("source state hash must be a full SHA-256 digest")
    normalized = value.lower()
    if _SHA256_RE.fullmatch(normalized) is None:
        raise InvalidHistoryInput("source state hash must be a full SHA-256 digest")
    return "sha256:" + normalized.removeprefix("sha256:")


def _is_authored(entity: Entity) -> bool:
    if entity.type not in AUTHORED_ENTITY_TYPES:
        return False
    return True


def _normalized_authored_payload(entity: Entity) -> dict[str, Any] | None:
    """Return mergeable intent with embedded derived bindings cleared."""

    if not _is_authored(entity):
        return None
    payload = entity.model_dump(mode="json")
    if entity.type == "project":
        payload["runs"] = []
        payload["head_version"] = None
    elif entity.type == "requirement":
        payload["generation"] = None
        payload["evaluation_status"] = "not_evaluated"
        payload["evidence_ids"] = []
    elif entity.type == "part_spec":
        payload["code_artifact"] = None
        payload["geometry_artifact"] = None
    elif entity.type == "component":
        geometry = payload.get("geometry")
        if isinstance(geometry, dict) and geometry.get("kind") == "generated":
            geometry["path"] = None
            geometry["bbox_mm"] = None
        payload["mass_g"] = None
        height = payload.get("height_evidence")
        if isinstance(height, dict) and height.get("provenance") == "derived":
            payload["height_evidence"] = None
    elif entity.type == "transform":
        if payload.get("derived_from") is not None or payload.get("solved"):
            payload["translation_mm"] = [0.0, 0.0, 0.0]
            payload["rotation_quat"] = [1.0, 0.0, 0.0, 0.0]
        payload["solved"] = False
    return payload


def _normalized_authored_entities(entities: Iterable[Entity]) -> list[Entity]:
    normalized = []
    for entity in entities:
        payload = _normalized_authored_payload(entity)
        if payload is not None:
            normalized.append(parse_entity(payload))
    return sorted(normalized, key=lambda entity: entity.id)


def _derived_bindings(entities: Iterable[Entity]) -> list[str]:
    invalidated: set[str] = set()
    for entity in entities:
        if not _is_authored(entity):
            invalidated.add(entity.id)
            continue
        payload = entity.model_dump(mode="json")
        if entity.type == "project" and (payload.get("runs") or payload.get("head_version")):
            invalidated.add(f"{entity.id}:linear-head")
        elif entity.type == "requirement" and (
            payload.get("generation") is not None
            or payload.get("evaluation_status") != "not_evaluated"
            or payload.get("evidence_ids")
        ):
            invalidated.add(f"{entity.id}:evaluation")
        elif entity.type == "part_spec":
            for field in ("code_artifact", "geometry_artifact"):
                if payload.get(field) is not None:
                    invalidated.add(f"{entity.id}:{field}")
        elif entity.type == "component":
            geometry = payload.get("geometry")
            if isinstance(geometry, dict) and (
                geometry.get("path") is not None or geometry.get("bbox_mm") is not None
            ):
                invalidated.add(f"{entity.id}:derived-geometry")
            if payload.get("mass_g") is not None:
                invalidated.add(f"{entity.id}:derived-mass")
            height = payload.get("height_evidence")
            if isinstance(height, dict) and height.get("provenance") == "derived":
                invalidated.add(f"{entity.id}:derived-height")
        elif entity.type == "transform" and (
            payload.get("derived_from") is not None or payload.get("solved")
        ):
            if (
                payload.get("solved")
                or payload.get("translation_mm") != [0.0, 0.0, 0.0]
                or payload.get("rotation_quat") != [1.0, 0.0, 0.0, 0.0]
            ):
                invalidated.add(f"{entity.id}:solver-pose")
    return sorted(invalidated)


def _record_digest(records: Sequence[tuple[str, bytes]]) -> str:
    digest = hashlib.sha256()
    for entity_id, payload in sorted(records):
        digest.update(entity_id.encode("utf-8"))
        digest.update(b"\0")
        digest.update(payload)
        digest.update(b"\0")
    return digest.hexdigest()


def _snapshot_records(
    entities: Iterable[Entity],
) -> tuple[list[tuple[Entity, bytes]], list[tuple[Entity, bytes]]]:
    by_id: dict[str, Entity] = {}
    total_bytes = 0
    full: list[tuple[Entity, bytes]] = []
    authored: list[tuple[Entity, bytes]] = []
    for supplied in entities:
        try:
            _validate_entity_id(supplied.id)
            raw_payload = supplied.model_dump(mode="json")
            entity = parse_entity(raw_payload)
        except InvalidHistoryInput:
            raise
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise InvalidHistoryInput("snapshot contains an invalid entity") from exc
        if entity.id in by_id:
            raise InvalidHistoryInput(f"snapshot contains duplicate entity {entity.id!r}")
        if len(by_id) >= MAX_ENTITIES:
            raise InvalidHistoryInput("snapshot exceeds the entity limit")
        by_id[entity.id] = entity
        payload = _canonical_json_bytes(entity.model_dump(mode="json"))
        if len(payload) > MAX_ENTITY_BYTES:
            raise InvalidHistoryInput(f"entity {entity.id!r} exceeds the byte limit")
        total_bytes += len(payload)
        if total_bytes > MAX_SNAPSHOT_BYTES:
            raise InvalidHistoryInput("snapshot exceeds the aggregate byte limit")
        full.append((entity, payload))
        authored_payload = _normalized_authored_payload(entity)
        if authored_payload is not None:
            authored.append((entity, _canonical_json_bytes(authored_payload)))
    full.sort(key=lambda item: item[0].id)
    authored.sort(key=lambda item: item[0].id)
    return full, authored


def _validate_project_entity_binding(
    entities: Iterable[Entity],
    *,
    project_id: str,
    error_class: type[DesignHistoryError],
) -> None:
    projects = [entity for entity in entities if entity.type == "project"]
    if len(projects) != 1:
        raise error_class("history snapshot must contain exactly one project entity")
    if projects[0].id != project_id:
        raise error_class("history project entity ID does not match its repository")


def _safe_actor(actor: Mapping[str, str] | None) -> dict[str, str]:
    if actor is None:
        return {"kind": "agent", "name": "Lattice"}
    result: dict[str, str] = {}
    if len(actor) > 16:
        raise InvalidHistoryInput("history actor has too many fields")
    for key, value in actor.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise InvalidHistoryInput("history actor fields must be strings")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key):
            raise InvalidHistoryInput("history actor key is invalid")
        if not value or len(value.encode("utf-8")) > 256 or any(
            ord(character) < 32 for character in value
        ):
            raise InvalidHistoryInput("history actor value is invalid")
        result[key] = value
    return dict(sorted(result.items()))


def _safe_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    value = dict(metadata or {})
    encoded = _canonical_json_bytes(value)
    if len(encoded) > 64 * 1024:
        raise InvalidHistoryInput("history metadata exceeds the byte limit")
    # Round-trip through strict JSON to reject custom objects and NaN.
    return json.loads(encoded)


def _recorded_source_run_id(metadata: Mapping[str, Any]) -> str | None:
    """Return only a path-safe recorded run attribution from opaque metadata."""

    value = metadata.get("source_run_id")
    if isinstance(value, str) and _RUN_ID_RE.fullmatch(value) is not None:
        return value
    return None


def _artifact_pointer(entity: Artifact) -> dict[str, Any] | None:
    if not entity.sha256 or re.fullmatch(r"[0-9a-f]{64}", entity.sha256) is None:
        return None
    return {
        "id": entity.id,
        "kind": entity.kind,
        "sha256": entity.sha256,
        "size_bytes": entity.size_bytes,
        "run": entity.run,
        "producer": entity.producer,
        "source_generation": entity.source_generation,
        "validation_status": entity.validation_status.value,
        "measured_evidence_ids": sorted(entity.measured_evidence_ids),
    }


def _input_artifact_pointer(entity: InputArtifact) -> dict[str, Any]:
    return {
        "id": entity.id,
        "kind": entity.kind,
        "sha256": entity.sha256,
        # InputArtifact v1 binds bytes by digest and has no declared size.
        "size_bytes": None,
        "path": entity.path,
        "provenance": entity.provenance,
    }


class DesignHistoryRepository:
    """One product-owned bare Git repository for one Lattice project."""

    def __init__(self, root: Path, *, timeout_seconds: float = 10.0):
        supplied_root = Path(root)
        absolute_root = (
            supplied_root if supplied_root.is_absolute() else Path.cwd() / supplied_root
        )
        try:
            supplied_info = absolute_root.lstat()
        except OSError as exc:
            raise HistoryIntegrityError("history repository is missing") from exc
        if stat.S_ISLNK(supplied_info.st_mode):
            raise HistoryIntegrityError("history root cannot be a symbolic link")
        self.root = absolute_root.resolve()
        self.git_dir = self.root / "repository.git"
        self.layout_path = self.root / "FORMAT.json"
        self.timeout_seconds = timeout_seconds
        if not (0.1 <= timeout_seconds <= 60.0):
            raise InvalidHistoryInput("Git timeout must be between 0.1 and 60 seconds")
        self.git_path = self._resolve_git()
        self._layout = self._read_layout()
        self.project_id = _validate_project_id(self._layout.get("project_id"))
        self.object_format = self._layout.get("object_format")
        if self.object_format not in {"sha1", "sha256"}:
            raise HistoryIntegrityError("history layout has an unsupported object format")
        self.oid_length = 64 if self.object_format == "sha256" else 40
        self._assert_safe_layout()
        detected = self._detect_object_format()
        if detected != self.object_format:
            raise HistoryIntegrityError("history layout and Git object format disagree")

    # --------------------------------------------------------------- lifecycle

    @classmethod
    def for_project(
        cls,
        storage_root: str | Path,
        project_id: str,
        *,
        create: bool = True,
        prefer_sha256: bool = True,
        timeout_seconds: float = 10.0,
    ) -> "DesignHistoryRepository":
        project_id = _validate_project_id(project_id)
        supplied_storage = Path(storage_root)
        absolute_storage = (
            supplied_storage if supplied_storage.is_absolute() else Path.cwd() / supplied_storage
        )
        storage = absolute_storage.parent.resolve() / absolute_storage.name
        try:
            storage_info = storage.lstat()
        except FileNotFoundError:
            if not create:
                raise FileNotFoundError(storage / project_id) from None
            try:
                storage.mkdir(parents=True, mode=0o700)
                storage_info = storage.lstat()
            except OSError as exc:
                raise HistoryIntegrityError(
                    "history storage root could not be created safely"
                ) from exc
        except OSError as exc:
            raise HistoryIntegrityError("history storage root is unreadable") from exc
        if stat.S_ISLNK(storage_info.st_mode) or not stat.S_ISDIR(storage_info.st_mode):
            raise HistoryIntegrityError("history storage root must be a real directory")
        root = storage / project_id
        if root.exists():
            history = cls(root, timeout_seconds=timeout_seconds)
            if history.project_id != project_id:
                raise HistoryIntegrityError("history directory belongs to another project")
            return history
        if not create:
            raise FileNotFoundError(root)
        return cls.initialize(
            root,
            project_id=project_id,
            prefer_sha256=prefer_sha256,
            timeout_seconds=timeout_seconds,
        )

    @classmethod
    def initialize(
        cls,
        root: str | Path,
        *,
        project_id: str,
        prefer_sha256: bool = True,
        timeout_seconds: float = 10.0,
    ) -> "DesignHistoryRepository":
        project_id = _validate_project_id(project_id)
        supplied_destination = Path(root)
        absolute_destination = (
            supplied_destination
            if supplied_destination.is_absolute()
            else Path.cwd() / supplied_destination
        )
        if absolute_destination.is_symlink():
            raise HistoryIntegrityError("history destination cannot be a symbolic link")
        destination = absolute_destination.resolve()
        if destination.exists():
            return cls(destination, timeout_seconds=timeout_seconds)
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        git_path = cls._resolve_git()
        staging = Path(
            tempfile.mkdtemp(prefix=f".{project_id}.history-", dir=destination.parent)
        )
        try:
            os.chmod(staging, 0o700)
            (staging / "empty-template").mkdir(mode=0o700)
            (staging / "no-hooks").mkdir(mode=0o700)
            repo = staging / "repository.git"
            object_format = "sha1"
            sha256_error: GitCommandError | None = None
            if prefer_sha256:
                try:
                    cls._run_external_git(
                        git_path,
                        [
                            "-c",
                            f"init.templateDir={staging / 'empty-template'}",
                            "init",
                            "--quiet",
                            "--bare",
                            "--object-format=sha256",
                            "--initial-branch=main",
                            str(repo),
                        ],
                        timeout_seconds=timeout_seconds,
                    )
                    object_format = "sha256"
                except GitCommandError as exc:
                    sha256_error = exc
                    if repo.exists():
                        shutil.rmtree(repo)
                    if not cls._sha256_is_unsupported(exc):
                        raise GitUnavailableError(
                            "Git failed while initializing SHA-256 design history"
                        ) from exc
            if object_format == "sha1":
                try:
                    cls._run_external_git(
                        git_path,
                        [
                            "-c",
                            f"init.templateDir={staging / 'empty-template'}",
                            "init",
                            "--quiet",
                            "--bare",
                            str(repo),
                        ],
                        timeout_seconds=timeout_seconds,
                    )
                except GitCommandError as exc:
                    detail = sha256_error.detail if sha256_error is not None else exc.detail
                    raise GitUnavailableError(
                        f"Git cannot initialize a product history repository: {detail}"
                    ) from exc
            os.chmod(repo, 0o700)
            version = cls._run_external_git(
                git_path, ["--version"], timeout_seconds=timeout_seconds
            ).strip()
            layout = {
                "schema": LAYOUT_SCHEMA,
                "project_id": project_id,
                "object_format": object_format,
                "git_version": version,
                "sha1_interoperability": (
                    "not-available" if object_format == "sha256" else "native-sha1"
                ),
            }
            (staging / "FORMAT.json").write_bytes(_canonical_json_bytes(layout))
            os.chmod(staging / "FORMAT.json", 0o600)
            os.replace(staging, destination)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        history = cls(destination, timeout_seconds=timeout_seconds)
        history._run(
            ["symbolic-ref", "HEAD", history._branch_ref(DEFAULT_BRANCH)],
            write=True,
        )
        return history

    @staticmethod
    def _sha256_is_unsupported(exc: GitCommandError) -> bool:
        detail = exc.detail.casefold()
        markers = (
            "unknown option",
            "unknown hash algorithm",
            "unsupported object format",
            "invalid object format",
            "sha256 is not supported",
        )
        return any(marker in detail for marker in markers)

    @staticmethod
    def _resolve_git() -> str:
        candidate = shutil.which("git")
        if candidate is None:
            raise GitUnavailableError("Git is required for design history")
        resolved = Path(candidate).resolve()
        if not resolved.is_file():
            raise GitUnavailableError("the detected Git executable is not a file")
        return str(resolved)

    def _read_layout(self) -> dict[str, Any]:
        try:
            info = self.layout_path.lstat()
            if (
                stat.S_ISLNK(info.st_mode)
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
            ):
                raise HistoryIntegrityError("history layout descriptor is not a regular file")
            if info.st_size > 64 * 1024:
                raise HistoryIntegrityError("history layout descriptor is too large")
            value = json.loads(self.layout_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HistoryIntegrityError("history layout descriptor is unreadable") from exc
        if not isinstance(value, dict) or value.get("schema") != LAYOUT_SCHEMA:
            raise HistoryIntegrityError("history layout descriptor has the wrong schema")
        return value

    def _assert_safe_layout(self, *, deadline: float | None = None) -> None:
        self._check_deadline(deadline)
        try:
            root_info = self.root.lstat()
            repo_info = self.git_dir.lstat()
        except OSError as exc:
            raise HistoryIntegrityError("history repository is missing") from exc
        if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
            raise HistoryIntegrityError("history root is not a real directory")
        if stat.S_ISLNK(repo_info.st_mode) or not stat.S_ISDIR(repo_info.st_mode):
            raise HistoryIntegrityError("history Git directory is not a real directory")
        self._assert_git_storage_directories(deadline=deadline)
        forbidden = (
            self.git_dir / "commondir",
            self.git_dir / "objects" / "info" / "alternates",
            self.git_dir / "info" / "grafts",
            self.git_dir / "shallow",
            self.git_dir / "worktrees",
            self.git_dir / "refs" / "replace",
        )
        if any(path.exists() or path.is_symlink() for path in forbidden):
            raise HistoryIntegrityError("history repository contains forbidden indirection")
        self._validate_local_config()
        self._assert_no_symbolic_design_refs(deadline=deadline)
        self._assert_no_symbolic_tracking_refs(deadline=deadline)
        common_dir = self._run(["rev-parse", "--git-common-dir"], deadline=deadline).strip()
        if Path(common_dir).resolve() != self.git_dir:
            raise HistoryIntegrityError("Git common directory escaped the project repository")

    def _assert_git_storage_directories(self, *, deadline: float | None = None) -> None:
        self._check_deadline(deadline)
        required = (
            self.git_dir / "objects",
            self.git_dir / "objects" / "info",
            self.git_dir / "objects" / "pack",
            self.git_dir / "refs",
            self.git_dir / "refs" / "heads",
        )
        for directory in required:
            self._check_deadline(deadline)
            try:
                info = directory.lstat()
            except OSError as exc:
                raise HistoryIntegrityError("history Git storage directory is missing") from exc
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise HistoryIntegrityError("history Git storage path is not a real directory")

        optional_chains = (
            (self.git_dir / "refs" / "heads" / "design",),
            (
                self.git_dir / "refs" / "remotes",
                self.git_dir / "refs" / "remotes" / "lattice",
            ),
            (
                self.git_dir / "logs",
                self.git_dir / "logs" / "refs",
                self.git_dir / "logs" / "refs" / "heads",
                self.git_dir / "logs" / "refs" / "heads" / "design",
            ),
            (
                self.git_dir / "logs",
                self.git_dir / "logs" / "refs",
                self.git_dir / "logs" / "refs" / "remotes",
                self.git_dir / "logs" / "refs" / "remotes" / "lattice",
            ),
        )
        for chain in optional_chains:
            for directory in chain:
                self._check_deadline(deadline)
                try:
                    info = directory.lstat()
                except FileNotFoundError:
                    break
                except OSError as exc:
                    raise HistoryIntegrityError(
                        "history Git storage directory is unreadable"
                    ) from exc
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                    raise HistoryIntegrityError("history Git storage path is not a real directory")

        try:
            with os.scandir(self.git_dir / "objects") as entries:
                for index, entry in enumerate(entries, start=1):
                    self._check_deadline(deadline)
                    if index > 512:
                        raise HistoryIntegrityError(
                            "history object directory exceeds its entry limit"
                        )
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        raise HistoryIntegrityError(
                            "history object directory is unreadable"
                        ) from exc
                    if stat.S_ISLNK(info.st_mode):
                        raise HistoryIntegrityError(
                            "history object storage cannot contain directory links"
                        )
                    if (
                        entry.name in {"info", "pack"}
                        or re.fullmatch(r"[0-9a-f]{2}", entry.name) is not None
                    ) and not stat.S_ISDIR(info.st_mode):
                        raise HistoryIntegrityError(
                            "history object storage path is not a real directory"
                        )
        except HistoryIntegrityError:
            raise
        except OSError as exc:
            raise HistoryIntegrityError("history object directory is unreadable") from exc

        packed_refs = self.git_dir / "packed-refs"
        try:
            packed_info = packed_refs.lstat()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise HistoryIntegrityError("history packed refs are unreadable") from exc
        else:
            if (
                stat.S_ISLNK(packed_info.st_mode)
                or not stat.S_ISREG(packed_info.st_mode)
                or packed_info.st_nlink != 1
            ):
                raise HistoryIntegrityError("history packed refs must be a regular file")

        reflog_root = self.git_dir / "logs" / "refs" / "heads" / "design"
        if reflog_root.exists():
            self._assert_regular_file_tree(
                reflog_root,
                label="design reflog",
                deadline=deadline,
            )
        tracking_reflog_root = self.git_dir / "logs" / "refs" / "remotes" / "lattice"
        if tracking_reflog_root.exists():
            self._assert_regular_file_tree(
                tracking_reflog_root,
                label="remote-tracking reflog",
                deadline=deadline,
            )

    def _assert_regular_file_tree(
        self,
        root: Path,
        *,
        label: str,
        deadline: float | None = None,
    ) -> None:
        pending = [root]
        inspected = 0
        while pending:
            self._check_deadline(deadline)
            directory = pending.pop()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        self._check_deadline(deadline)
                        inspected += 1
                        if inspected > MAX_REFS * 5:
                            raise HistoryIntegrityError(
                                f"history {label} namespace exceeds its scan limit"
                            )
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError as exc:
                            raise HistoryIntegrityError(
                                f"history {label} namespace is unreadable"
                            ) from exc
                        if stat.S_ISLNK(info.st_mode):
                            raise HistoryIntegrityError(
                                f"history {label} namespace cannot contain links"
                            )
                        if stat.S_ISDIR(info.st_mode):
                            pending.append(Path(entry.path))
                        elif not stat.S_ISREG(info.st_mode):
                            raise HistoryIntegrityError(
                                f"history {label} entries must be regular files"
                            )
                        elif info.st_nlink != 1:
                            raise HistoryIntegrityError(
                                f"history {label} entries cannot be hard links"
                            )
            except HistoryIntegrityError:
                raise
            except OSError as exc:
                raise HistoryIntegrityError(f"history {label} namespace is unreadable") from exc

    def _validate_local_config(self) -> None:
        config_path = self.git_dir / "config"
        try:
            info = config_path.lstat()
            if (
                stat.S_ISLNK(info.st_mode)
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
            ):
                raise HistoryIntegrityError("history Git config is not a regular file")
            if info.st_size > 64 * 1024:
                raise HistoryIntegrityError("history Git config is too large")
            parser = configparser.RawConfigParser(interpolation=None, strict=True)
            parser.read_string(config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, configparser.Error) as exc:
            raise HistoryIntegrityError("history Git config is unreadable") from exc
        allowed = {
            "core.repositoryformatversion",
            "core.filemode",
            "core.bare",
            "core.ignorecase",
            "core.precomposeunicode",
            "extensions.objectformat",
        }
        observed: dict[str, str] = {}
        for section in parser.sections():
            for key, value in parser.items(section):
                full = f"{section.lower()}.{key.lower()}"
                if full not in allowed:
                    raise HistoryIntegrityError(f"history Git config key {full!r} is forbidden")
                observed[full] = value
        if observed.get("core.bare", "").lower() != "true":
            raise HistoryIntegrityError("history repository is not bare")
        configured_format = observed.get("extensions.objectformat", "sha1").lower()
        if configured_format != self.object_format:
            raise HistoryIntegrityError("history Git config object format is inconsistent")

    @staticmethod
    def _check_deadline(deadline: float | None) -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise HistoryIntegrityError("history operation exceeded its overall deadline")

    def _command_timeout(self, deadline: float | None) -> float:
        if deadline is None:
            return self.timeout_seconds
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HistoryIntegrityError("history operation exceeded its overall deadline")
        return min(self.timeout_seconds, remaining)

    def _assert_no_symbolic_design_refs(self, *, deadline: float | None = None) -> None:
        """Reject loose symrefs, including dangling refs Git enumeration omits."""

        namespace = self.git_dir / "refs" / "heads" / "design"
        try:
            namespace_info = namespace.lstat()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise HistoryIntegrityError("design ref namespace is unreadable") from exc
        if stat.S_ISLNK(namespace_info.st_mode) or not stat.S_ISDIR(namespace_info.st_mode):
            raise HistoryIntegrityError(
                "symbolic design refs and ref-directory links are forbidden"
            )

        pending = [namespace]
        inspected = 0
        while pending:
            self._check_deadline(deadline)
            directory = pending.pop()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        self._check_deadline(deadline)
                        inspected += 1
                        if inspected > MAX_REFS * 5:
                            raise HistoryIntegrityError(
                                "history repository exceeds the loose-ref scan limit"
                            )
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError as exc:
                            raise HistoryIntegrityError(
                                "design ref namespace is unreadable"
                            ) from exc
                        if stat.S_ISLNK(info.st_mode):
                            raise HistoryIntegrityError(
                                "symbolic design refs and ref-directory links are forbidden"
                            )
                        if stat.S_ISDIR(info.st_mode):
                            pending.append(Path(entry.path))
                            continue
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                            raise HistoryIntegrityError("design refs must be regular files")
                        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
                        flags |= getattr(os, "O_NOFOLLOW", 0)
                        flags |= getattr(os, "O_NONBLOCK", 0)
                        try:
                            descriptor = os.open(entry.path, flags)
                            try:
                                current_info = os.fstat(descriptor)
                                if (
                                    not stat.S_ISREG(current_info.st_mode)
                                    or current_info.st_nlink != 1
                                    or current_info.st_dev != info.st_dev
                                    or current_info.st_ino != info.st_ino
                                ):
                                    raise HistoryIntegrityError("design refs must be regular files")
                                prefix = os.read(descriptor, 5)
                            finally:
                                os.close(descriptor)
                        except HistoryIntegrityError:
                            raise
                        except OSError as exc:
                            raise HistoryIntegrityError(
                                "design ref namespace is unreadable"
                            ) from exc
                        if prefix.startswith(b"ref:"):
                            raise HistoryIntegrityError("symbolic design refs are forbidden")
            except HistoryIntegrityError:
                raise
            except OSError as exc:
                raise HistoryIntegrityError("design ref namespace is unreadable") from exc

    def _assert_no_symbolic_tracking_refs(
        self, *, deadline: float | None = None
    ) -> None:
        """Reject loose links and symrefs below Lattice's tracking namespace."""

        namespace = self.git_dir / "refs" / "remotes" / "lattice"
        try:
            namespace_info = namespace.lstat()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise HistoryIntegrityError("remote-tracking ref namespace is unreadable") from exc
        if stat.S_ISLNK(namespace_info.st_mode) or not stat.S_ISDIR(namespace_info.st_mode):
            raise HistoryIntegrityError("symbolic remote-tracking refs are forbidden")

        pending = [namespace]
        inspected = 0
        while pending:
            self._check_deadline(deadline)
            directory = pending.pop()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        self._check_deadline(deadline)
                        inspected += 1
                        if inspected > MAX_REFS * 5:
                            raise HistoryIntegrityError(
                                "history repository exceeds the remote-tracking loose-ref limit"
                            )
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(info.st_mode):
                            raise HistoryIntegrityError(
                                "symbolic remote-tracking refs are forbidden"
                            )
                        if stat.S_ISDIR(info.st_mode):
                            pending.append(Path(entry.path))
                            continue
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                            raise HistoryIntegrityError(
                                "remote-tracking refs must be singly linked regular files"
                            )
                        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
                        flags |= getattr(os, "O_NOFOLLOW", 0)
                        flags |= getattr(os, "O_NONBLOCK", 0)
                        descriptor = os.open(entry.path, flags)
                        try:
                            current_info = os.fstat(descriptor)
                            if (
                                not stat.S_ISREG(current_info.st_mode)
                                or current_info.st_nlink != 1
                                or current_info.st_dev != info.st_dev
                                or current_info.st_ino != info.st_ino
                            ):
                                raise HistoryIntegrityError(
                                    "remote-tracking refs changed while being inspected"
                                )
                            if os.read(descriptor, 5).startswith(b"ref:"):
                                raise HistoryIntegrityError(
                                    "symbolic remote-tracking refs are forbidden"
                                )
                        finally:
                            os.close(descriptor)
            except HistoryIntegrityError:
                raise
            except OSError as exc:
                raise HistoryIntegrityError(
                    "remote-tracking ref namespace is unreadable"
                ) from exc

    # ------------------------------------------------------------ subprocesses

    @staticmethod
    def _base_environment(extra: Mapping[str, str] | None = None) -> dict[str, str]:
        environment = {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_PAGER": "cat",
            "GIT_EDITOR": ":",
            "LC_ALL": "C",
            "LANG": "C",
        }
        if extra:
            environment.update(extra)
        return environment

    @classmethod
    def _run_external_git(
        cls,
        git_path: str,
        arguments: Sequence[str],
        *,
        timeout_seconds: float,
        input_bytes: bytes | None = None,
        extra_environment: Mapping[str, str] | None = None,
        max_output: int = MAX_COMMAND_OUTPUT,
        binary: bool = False,
    ) -> str | bytes:
        if input_bytes is not None and len(input_bytes) > MAX_SNAPSHOT_BYTES + MAX_MANIFEST_BYTES:
            raise GitCommandError(arguments[0], -1, "input exceeded limit")
        command = [git_path, "--no-pager", "--no-replace-objects", *arguments]
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=cls._base_environment(extra_environment),
            start_new_session=True,
        )
        output = bytearray()
        error = bytearray()
        overflow = threading.Event()
        writer_error: list[OSError] = []

        def terminate() -> None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)

        def read_bounded(stream: Any, target: bytearray) -> None:
            try:
                while True:
                    chunk = stream.read(64 * 1024)
                    if not chunk:
                        return
                    remaining = max_output + 1 - len(target)
                    if remaining > 0:
                        target.extend(chunk[:remaining])
                    if len(target) > max_output or len(chunk) > remaining:
                        overflow.set()
                        terminate()
                        return
            finally:
                stream.close()

        def write_input() -> None:
            assert process.stdin is not None
            try:
                process.stdin.write(input_bytes or b"")
                process.stdin.flush()
            except BrokenPipeError:
                pass
            except OSError as exc:
                writer_error.append(exc)
                terminate()
            finally:
                process.stdin.close()

        assert process.stdout is not None and process.stderr is not None
        readers = [
            threading.Thread(
                target=read_bounded, args=(process.stdout, output), daemon=True
            ),
            threading.Thread(
                target=read_bounded, args=(process.stderr, error), daemon=True
            ),
        ]
        for reader in readers:
            reader.start()
        writer = None
        if input_bytes is not None:
            writer = threading.Thread(target=write_input, daemon=True)
            writer.start()
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            terminate()
            process.wait()
            raise GitCommandError(arguments[0], -1, "operation timed out") from exc
        finally:
            if writer is not None:
                writer.join(timeout=1.0)
            for reader in readers:
                reader.join(timeout=1.0)
        if overflow.is_set():
            raise GitCommandError(arguments[0], process.returncode, "output exceeded limit")
        if writer_error:
            raise GitCommandError(arguments[0], process.returncode, "input write failed")
        if process.returncode != 0:
            detail = bytes(error).decode("utf-8", errors="replace").strip()
            if len(detail) > 2048:
                detail = detail[:2048] + "…"
            raise GitCommandError(arguments[0], process.returncode, detail)
        if binary:
            return bytes(output)
        return bytes(output).decode("utf-8", errors="strict")

    def _git_prefix(self, *, write: bool) -> list[str]:
        values = [
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "core.useReplaceRefs=false",
            "-c",
            "gc.auto=0",
            "-c",
            "maintenance.auto=false",
            "-c",
            "protocol.allow=never",
        ]
        if write:
            values.extend(
                [
                    "-c",
                    "core.fsync=all",
                    "-c",
                    "core.fsyncMethod=fsync",
                ]
            )
        values.append(f"--git-dir={self.git_dir}")
        return values

    def _run(
        self,
        arguments: Sequence[str],
        *,
        write: bool = False,
        input_bytes: bytes | None = None,
        extra_environment: Mapping[str, str] | None = None,
        max_output: int = MAX_COMMAND_OUTPUT,
        deadline: float | None = None,
    ) -> str:
        environment = dict(extra_environment or {})
        environment["GIT_COMMON_DIR"] = str(self.git_dir)
        try:
            value = self._run_external_git(
                self.git_path,
                [*self._git_prefix(write=write), *arguments],
                timeout_seconds=self._command_timeout(deadline),
                input_bytes=input_bytes,
                extra_environment=environment,
                max_output=max_output,
            )
        except GitCommandError:
            self._check_deadline(deadline)
            raise
        self._check_deadline(deadline)
        assert isinstance(value, str)
        return value

    def _run_bytes(
        self,
        arguments: Sequence[str],
        *,
        input_bytes: bytes | None = None,
        max_output: int = MAX_COMMAND_OUTPUT,
        deadline: float | None = None,
    ) -> bytes:
        try:
            value = self._run_external_git(
                self.git_path,
                [*self._git_prefix(write=False), *arguments],
                timeout_seconds=self._command_timeout(deadline),
                input_bytes=input_bytes,
                extra_environment={"GIT_COMMON_DIR": str(self.git_dir)},
                max_output=max_output,
                binary=True,
            )
        except GitCommandError:
            self._check_deadline(deadline)
            raise
        self._check_deadline(deadline)
        assert isinstance(value, bytes)
        return value

    def _detect_object_format(self) -> str:
        try:
            value = self._run(["rev-parse", "--show-object-format=storage"]).strip()
        except GitCommandError:
            try:
                value = self._run(["rev-parse", "--show-object-format"]).strip()
            except GitCommandError as exc:
                if self.object_format != "sha1":
                    raise HistoryIntegrityError(
                        "Git cannot report the repository object format"
                    ) from exc
                # Pre-hash-transition Git only understands SHA-1. The local
                # config was already checked to contain no object-format
                # extension, so this compatibility result is not guesswork.
                value = "sha1"
        return value

    @property
    def capabilities(self) -> HistoryCapabilities:
        return HistoryCapabilities(
            git_path=self.git_path,
            git_version=self._layout.get("git_version", "unknown"),
            object_format=self.object_format,
            oid_length=self.oid_length,
            sha256_enabled=self.object_format == "sha256",
        )

    # ------------------------------------------------------------------ refs

    @staticmethod
    def _branch_ref(name: str) -> str:
        return f"refs/heads/design/{validate_branch_name(name)}"

    @staticmethod
    def _tracking_ref(remote: str, branch: str) -> str:
        return (
            f"refs/remotes/lattice/{validate_remote_name(remote)}/design/"
            f"{validate_branch_name(branch)}"
        )

    def _validate_oid(self, oid: str) -> str:
        if not isinstance(oid, str) or re.fullmatch(
            rf"[0-9a-f]{{{self.oid_length}}}", oid
        ) is None:
            raise InvalidHistoryInput(
                f"history object ID must be {self.oid_length} lowercase hexadecimal characters"
            )
        return oid

    def _validate_stored_oid(self, oid: str, *, source: str) -> str:
        try:
            return self._validate_oid(oid)
        except InvalidHistoryInput as exc:
            raise HistoryIntegrityError(f"{source} returned an invalid object ID") from exc

    @property
    def _zero_oid(self) -> str:
        return "0" * self.oid_length

    def _parse_ref_record(self, line: str) -> tuple[str, str]:
        try:
            ref, oid, object_type, symref = line.split("\0")
        except ValueError as exc:
            raise HistoryIntegrityError("Git returned a malformed design ref") from exc
        if symref:
            raise HistoryIntegrityError("symbolic design refs are forbidden")
        if object_type != "commit":
            raise HistoryIntegrityError("design refs must point directly to commits")
        return ref, self._validate_stored_oid(oid, source="Git ref enumeration")

    def tip(self, branch: str, *, _deadline: float | None = None) -> str | None:
        ref = self._branch_ref(branch)
        self._assert_safe_layout(deadline=_deadline)
        output = self._run(
            [
                "for-each-ref",
                "--count=2",
                "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)",
                ref,
            ],
            deadline=_deadline,
        )
        if not output:
            try:
                symbolic_target = self._run(
                    ["symbolic-ref", "-q", ref], deadline=_deadline
                ).strip()
            except GitCommandError as exc:
                if exc.returncode != 1:
                    raise HistoryIntegrityError(
                        "Git could not verify the design ref type"
                    ) from exc
            else:
                if symbolic_target:
                    raise HistoryIntegrityError("symbolic design refs are forbidden")
            return None
        lines = output.splitlines()
        if len(lines) != 1:
            raise HistoryIntegrityError("design branch resolved to multiple refs")
        actual_ref, value = self._parse_ref_record(lines[0])
        if actual_ref != ref:
            raise HistoryIntegrityError("design branch resolved outside its exact ref")
        return value

    def tracking_tip(
        self,
        remote: str,
        branch: str,
        *,
        _deadline: float | None = None,
    ) -> str | None:
        ref = self._tracking_ref(remote, branch)
        self._assert_safe_layout(deadline=_deadline)
        output = self._run(
            [
                "for-each-ref",
                "--count=2",
                "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)",
                ref,
            ],
            deadline=_deadline,
        )
        if not output:
            return None
        lines = output.splitlines()
        if len(lines) != 1:
            raise HistoryIntegrityError("remote-tracking branch resolved to multiple refs")
        actual_ref, value = self._parse_ref_record(lines[0])
        if actual_ref != ref:
            raise HistoryIntegrityError(
                "remote-tracking branch resolved outside its exact ref"
            )
        return value

    def tracking_branches(
        self,
        remote: str,
        *,
        _deadline: float | None = None,
    ) -> tuple[HistoryBranch, ...]:
        remote = validate_remote_name(remote)
        prefix = f"refs/remotes/lattice/{remote}/design/"
        self._assert_safe_layout(deadline=_deadline)
        output = self._run(
            [
                "for-each-ref",
                f"--count={MAX_REFS + 1}",
                "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)",
                prefix,
            ],
            deadline=_deadline,
        )
        result: list[HistoryBranch] = []
        for line in output.splitlines():
            if not line:
                continue
            ref, oid = self._parse_ref_record(line)
            if not ref.startswith(prefix):
                raise HistoryIntegrityError(
                    "Git returned an out-of-namespace remote-tracking ref"
                )
            try:
                branch = validate_branch_name(ref.removeprefix(prefix))
            except InvalidHistoryInput as exc:
                raise HistoryIntegrityError(
                    "history repository contains a non-canonical remote-tracking ref"
                ) from exc
            result.append(HistoryBranch(name=branch, tip=oid))
        if len(result) > MAX_REFS:
            raise HistoryIntegrityError(
                "history repository exceeds the remote-tracking branch limit"
            )
        return tuple(sorted(result, key=lambda value: value.name))

    def verify_tracking_projection(
        self,
        remote: str,
        *,
        updates: Mapping[str, str | None],
        _deadline: float | None = None,
    ) -> dict[str, int]:
        """Verify the exact combined graph before publishing tracking refs."""

        remote = validate_remote_name(remote)
        if not isinstance(updates, Mapping) or len(updates) > MAX_REF_UPDATES:
            raise InvalidHistoryInput("remote-tracking projection exceeds its update limit")
        self._assert_safe_layout(deadline=_deadline)
        output = self._run(
            [
                "for-each-ref",
                f"--count={MAX_REFS + 1}",
                "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)",
            ],
            deadline=_deadline,
        )
        refs: dict[str, str] = {}
        for line in output.splitlines():
            if not line:
                continue
            ref, oid = self._parse_ref_record(line)
            if ref.startswith("refs/heads/design/"):
                try:
                    validate_branch_name(ref.removeprefix("refs/heads/design/"))
                except InvalidHistoryInput as exc:
                    raise HistoryIntegrityError(
                        "history repository contains a non-canonical design ref"
                    ) from exc
            elif ref.startswith("refs/remotes/lattice/"):
                suffix = ref.removeprefix("refs/remotes/lattice/")
                try:
                    remote_name, marker, branch = suffix.split("/", 2)
                    validate_remote_name(remote_name)
                    if marker != "design":
                        raise InvalidHistoryInput(
                            "remote-tracking ref is outside its design namespace"
                        )
                    validate_branch_name(branch)
                except (InvalidHistoryInput, ValueError) as exc:
                    raise HistoryIntegrityError(
                        "history repository contains a non-canonical remote-tracking ref"
                    ) from exc
            else:
                raise HistoryIntegrityError(
                    "history repository contains an unexpected ref namespace"
                )
            refs[ref] = oid
        if len(refs) > MAX_REFS:
            raise HistoryIntegrityError("history repository exceeds the ref limit")

        for branch, new_oid in sorted(updates.items()):
            ref = self._tracking_ref(remote, validate_branch_name(branch))
            if new_oid is None:
                refs.pop(ref, None)
                continue
            oid = self._validate_oid(new_oid)
            self.checkout_oid(oid, _deadline=_deadline)
            refs[ref] = oid
        if len(refs) > MAX_REFS:
            raise HistoryIntegrityError("tracking projection exceeds the ref limit")
        tips = sorted(set(refs.values()))
        if not tips:
            return {"refs": 0, "commits": 0}
        revisions = self._run(
            ["rev-list", f"--max-count={MAX_LOG_COMMITS + 1}", *tips, "--"],
            deadline=_deadline,
        ).splitlines()
        if len(revisions) > MAX_LOG_COMMITS:
            raise HistoryIntegrityError(
                "tracking projection exceeds the verification commit limit"
            )
        return {"refs": len(refs), "commits": len(revisions)}

    def update_tracking_refs(
        self,
        remote: str,
        *,
        updates: Mapping[str, tuple[str | None, str | None]],
        reason: str,
        _deadline: float | None = None,
    ) -> None:
        """Atomically CAS exact Lattice remote-tracking refs.

        Each mapping value is ``(new_oid, expected_oid)``. ``new_oid=None``
        means deletion and still requires an existing expected object ID.
        """

        remote = validate_remote_name(remote)
        if not isinstance(reason, str) or not (1 <= len(reason) <= 200):
            raise InvalidHistoryInput("remote-tracking update reason is invalid")
        if not isinstance(updates, Mapping) or len(updates) > MAX_REF_UPDATES:
            raise InvalidHistoryInput("remote-tracking update set exceeds its limit")
        if not updates:
            return
        lines: list[str] = []
        desired: dict[str, str | None] = {}
        expected: dict[str, str | None] = {}
        for branch, pair in sorted(updates.items()):
            branch = validate_branch_name(branch)
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise InvalidHistoryInput("remote-tracking update is malformed")
            new_oid, expected_oid = pair
            if new_oid is not None:
                new_oid = self._validate_oid(new_oid)
                self.checkout_oid(new_oid, _deadline=_deadline)
            if expected_oid is not None:
                expected_oid = self._validate_oid(expected_oid)
            if new_oid is None and expected_oid is None:
                raise InvalidHistoryInput(
                    "remote-tracking deletion requires an expected object ID"
                )
            ref = self._tracking_ref(remote, branch)
            old = self._zero_oid if expected_oid is None else expected_oid
            if new_oid is None:
                lines.append(f"delete {ref} {old}\n")
            else:
                lines.append(f"update {ref} {new_oid} {old}\n")
            desired[branch] = new_oid
            expected[branch] = expected_oid
        self._assert_safe_layout(deadline=_deadline)
        try:
            self._run(
                [
                    "update-ref",
                    "--no-deref",
                    "--stdin",
                    "--create-reflog",
                    "-m",
                    reason,
                ],
                write=True,
                input_bytes="".join(lines).encode("ascii"),
                deadline=_deadline,
            )
        except (GitCommandError, HistoryIntegrityError) as exc:
            actual = {
                branch: self.tracking_tip(remote, branch, _deadline=_deadline)
                for branch in desired
            }
            if actual == desired:
                return
            moved = next(
                (
                    branch
                    for branch in desired
                    if actual[branch] != expected[branch]
                ),
                next(iter(desired)),
            )
            attempted = desired[moved] or self._zero_oid
            if actual[moved] != expected[moved]:
                raise RefConflictError(
                    branch=f"{remote}/{moved}",
                    expected_oid=expected[moved],
                    actual_oid=actual[moved],
                    attempted_oid=attempted,
                ) from exc
            raise

    def is_ancestor(
        self,
        ancestor_oid: str,
        descendant_oid: str,
        *,
        _deadline: float | None = None,
    ) -> bool:
        ancestor_oid = self._validate_oid(ancestor_oid)
        descendant_oid = self._validate_oid(descendant_oid)
        try:
            self._run(
                ["merge-base", "--is-ancestor", ancestor_oid, descendant_oid, "--"],
                deadline=_deadline,
            )
        except GitCommandError as exc:
            if exc.returncode == 1:
                return False
            raise HistoryIntegrityError("Git ancestry verification failed") from exc
        return True

    def ahead_behind(
        self,
        left_oid: str,
        right_oid: str,
        *,
        _deadline: float | None = None,
    ) -> tuple[int, int]:
        left_oid = self._validate_oid(left_oid)
        right_oid = self._validate_oid(right_oid)
        output = self._run(
            ["rev-list", "--left-right", "--count", f"{left_oid}...{right_oid}", "--"],
            max_output=128,
            deadline=_deadline,
        ).strip()
        try:
            left, right = (int(value) for value in output.split())
        except (TypeError, ValueError) as exc:
            raise HistoryIntegrityError("Git returned malformed ancestry counts") from exc
        if not (0 <= left <= MAX_LOG_COMMITS and 0 <= right <= MAX_LOG_COMMITS):
            raise HistoryIntegrityError("history ancestry counts exceed graph limits")
        return left, right

    def branches(
        self, *, _deadline: float | None = None
    ) -> tuple[HistoryBranch, ...]:
        self._assert_safe_layout(deadline=_deadline)
        output = self._run(
            [
                "for-each-ref",
                f"--count={MAX_REFS + 1}",
                "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)",
                "refs/heads/design/",
            ],
            deadline=_deadline,
        )
        result: list[HistoryBranch] = []
        prefix = "refs/heads/design/"
        for line in output.splitlines():
            if not line:
                continue
            ref, oid = self._parse_ref_record(line)
            if not ref.startswith(prefix):
                raise HistoryIntegrityError("Git returned an out-of-namespace ref")
            try:
                name = validate_branch_name(ref.removeprefix(prefix))
            except InvalidHistoryInput as exc:
                raise HistoryIntegrityError(
                    "history repository contains a non-canonical design ref"
                ) from exc
            result.append(HistoryBranch(name=name, tip=oid))
        if len(result) > MAX_REFS:
            raise HistoryIntegrityError("history repository exceeds the branch limit")
        return tuple(sorted(result, key=lambda branch: branch.name))

    def _managed_ref_count(self, *, _deadline: float | None = None) -> int:
        output = self._run(
            [
                "for-each-ref",
                f"--count={MAX_REFS + 1}",
                "--format=%(refname)",
            ],
            deadline=_deadline,
        )
        count = len(output.splitlines())
        if count > MAX_REFS:
            raise HistoryIntegrityError("history repository exceeds the ref limit")
        return count

    def create_branch(self, name: str, *, from_oid: str) -> HistoryBranch:
        name = validate_branch_name(name)
        from_oid = self._validate_oid(from_oid)
        deadline = time.monotonic() + MAX_VERIFY_SECONDS
        self.checkout_oid(from_oid, _deadline=deadline)
        self._update_branch_cas(
            name,
            new_oid=from_oid,
            expected_oid=None,
            reason=f"lattice history: create {name}",
            _deadline=deadline,
        )
        return HistoryBranch(name=name, tip=from_oid)

    @contextlib.contextmanager
    def _design_ref_creation_lock(self, *, deadline: float):
        """Serialize bounded ref-count admission across local API processes."""

        lock_path = self.root / ".design-ref-admission.lock"
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(lock_path, flags, 0o600)
        except OSError as exc:
            raise HistoryIntegrityError(
                "history design-ref admission lock is unavailable"
            ) from exc
        locked = False
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise HistoryIntegrityError(
                    "history design-ref admission lock must be a singly linked regular file"
                )
            while True:
                self._check_deadline(deadline)
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError:
                    time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
                except OSError as exc:
                    raise HistoryIntegrityError(
                        "history design-ref admission lock could not be acquired"
                    ) from exc
            try:
                path_info = lock_path.lstat()
            except OSError as exc:
                raise HistoryIntegrityError(
                    "history design-ref admission lock changed while held"
                ) from exc
            if (
                not stat.S_ISREG(path_info.st_mode)
                or path_info.st_nlink != 1
                or path_info.st_dev != info.st_dev
                or path_info.st_ino != info.st_ino
            ):
                raise HistoryIntegrityError(
                    "history design-ref admission lock changed while held"
                )
            yield
        finally:
            if locked:
                with contextlib.suppress(OSError):
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def _update_branch_cas(
        self,
        branch: str,
        *,
        new_oid: str,
        expected_oid: str | None,
        reason: str,
        _deadline: float | None = None,
    ) -> None:
        branch = validate_branch_name(branch)
        new_oid = self._validate_oid(new_oid)
        expected = self._zero_oid if expected_oid is None else self._validate_oid(expected_oid)
        self._assert_safe_layout(deadline=_deadline)
        deadline = _deadline
        if expected_oid is None and deadline is None:
            deadline = time.monotonic() + MAX_VERIFY_SECONDS
        admission = (
            self._design_ref_creation_lock(deadline=deadline)
            if expected_oid is None and deadline is not None
            else contextlib.nullcontext()
        )
        with admission:
            if expected_oid is None:
                actual = self.tip(branch, _deadline=deadline)
                if actual == new_oid:
                    return
                if actual is not None:
                    raise RefConflictError(
                        branch=branch,
                        expected_oid=None,
                        actual_oid=actual,
                        attempted_oid=new_oid,
                    )
                if self._managed_ref_count(_deadline=deadline) >= MAX_REFS:
                    raise HistoryIntegrityError(
                        "history repository has reached the design branch limit including remote-tracking refs"
                    )
            try:
                self._run(
                    [
                        "update-ref",
                        "--no-deref",
                        "--create-reflog",
                        "-m",
                        reason,
                        self._branch_ref(branch),
                        new_oid,
                        expected,
                    ],
                    write=True,
                    extra_environment=self._identity_environment(),
                    deadline=deadline,
                )
            except (GitCommandError, HistoryIntegrityError) as exc:
                reconciliation_deadline = time.monotonic() + MAX_VERIFY_SECONDS
                try:
                    actual = self.tip(branch, _deadline=reconciliation_deadline)
                except (DesignHistoryError, OSError, TimeoutError) as verify_exc:
                    raise HistoryIntegrityError(
                        "history ref publication outcome could not be verified"
                    ) from verify_exc
                if actual == new_oid:
                    return
                if actual != expected_oid:
                    raise RefConflictError(
                        branch=branch,
                        expected_oid=expected_oid,
                        actual_oid=actual,
                        attempted_oid=new_oid,
                    ) from exc
                raise

    # --------------------------------------------------------------- commits

    @staticmethod
    def _identity_environment(created_at: str | None = None) -> dict[str, str]:
        instant = created_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        return {
            "GIT_AUTHOR_NAME": "Lattice Design History",
            "GIT_AUTHOR_EMAIL": "history@lattice.local",
            "GIT_AUTHOR_DATE": instant,
            "GIT_COMMITTER_NAME": "Lattice Design History",
            "GIT_COMMITTER_EMAIL": "history@lattice.local",
            "GIT_COMMITTER_DATE": instant,
        }

    def _write_blob(self, payload: bytes) -> str:
        value = self._run(
            ["hash-object", "-w", "--stdin"], write=True, input_bytes=payload
        ).strip()
        return self._validate_stored_oid(value, source="Git hash-object")

    def _write_tree(self, entries: Sequence[tuple[str, str, str]]) -> str:
        content = bytearray()
        for mode, kind, oid, name in entries:
            if mode not in {"100644", "040000"} or kind not in {"blob", "tree"}:
                raise InvalidHistoryInput("history tree entry mode is not allowlisted")
            self._validate_oid(oid)
            if _ENTITY_ID_RE.fullmatch(name.removesuffix(".json")) is None and name not in {
                "MANIFEST.json",
                "entities",
            }:
                raise InvalidHistoryInput("history tree entry name is invalid")
            content.extend(f"{mode} {kind} {oid}\t{name}".encode("ascii"))
            content.append(0)
        value = self._run(
            ["mktree", "-z"], write=True, input_bytes=bytes(content)
        ).strip()
        return self._validate_stored_oid(value, source="Git mktree")

    def commit(
        self,
        *,
        branch: str,
        expected_tip: str | None,
        entities: Iterable[Entity],
        message: str,
        source_generation: str,
        source_state_hash: str,
        state_hash_algorithm: str = "canonical-json-v2",
        actor: Mapping[str, str] | None = None,
        metadata: Mapping[str, Any] | None = None,
        operation: str = "commit",
    ) -> HistoryCommit:
        branch = validate_branch_name(branch)
        if (
            not isinstance(source_generation, str)
            or _GENERATION_RE.fullmatch(source_generation) is None
        ):
            raise InvalidHistoryInput("source generation must be a canonical ver-* ID")
        source_state_hash = _normalize_state_hash(source_state_hash)
        parents = () if expected_tip is None else (self._validate_oid(expected_tip),)
        return self._commit_snapshot(
            branch=branch,
            expected_tip=expected_tip,
            parents=parents,
            entities=entities,
            message=message,
            source_generation=source_generation,
            source_state_hash=source_state_hash,
            state_hash_algorithm=state_hash_algorithm,
            actor=actor,
            metadata=metadata,
            operation=operation,
            invalidated_entities=(),
        )

    def _commit_snapshot(
        self,
        *,
        branch: str,
        expected_tip: str | None,
        parents: Sequence[str],
        entities: Iterable[Entity],
        message: str,
        source_generation: str | None,
        source_state_hash: str | None,
        state_hash_algorithm: str,
        actor: Mapping[str, str] | None,
        metadata: Mapping[str, Any] | None,
        operation: str,
        invalidated_entities: Sequence[str],
    ) -> HistoryCommit:
        self._assert_safe_layout()
        if not isinstance(message, str) or not message.strip() or "\0" in message:
            raise InvalidHistoryInput("history commit message must be non-empty")
        message = message.strip()
        if len(message.encode("utf-8")) > 4096:
            raise InvalidHistoryInput("history commit message exceeds the byte limit")
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", operation):
            raise InvalidHistoryInput("history operation is invalid")
        if state_hash_algorithm != "canonical-json-v2":
            raise InvalidHistoryInput("history state hash algorithm is unsupported")
        safe_actor = _safe_actor(actor)
        safe_metadata = _safe_metadata(metadata)
        parent_oids = tuple(self._validate_oid(parent) for parent in parents)
        if len(parent_oids) != len(set(parent_oids)):
            raise InvalidHistoryInput("history commits require distinct parents")
        if len(parent_oids) > 2:
            raise InvalidHistoryInput("history commits may have at most two parents")
        if operation == "merge":
            if len(parent_oids) != 2:
                raise InvalidHistoryInput("merge commits require exactly two parents")
            if source_generation is not None or source_state_hash is not None:
                raise InvalidHistoryInput("merge commits cannot bind a linear source generation")
        else:
            if len(parent_oids) == 2:
                raise InvalidHistoryInput("two-parent history commits must use the merge operation")
            if source_generation is None or source_state_hash is None:
                raise InvalidHistoryInput(
                    "non-merge history commits require a source generation and hash"
                )
        for parent in parent_oids:
            self._require_commit(parent)
        full_records, authored_records = _snapshot_records(entities)
        if not full_records:
            raise InvalidHistoryInput("history snapshot must contain at least one entity")
        _validate_project_entity_binding(
            (entity for entity, _payload in full_records),
            project_id=self.project_id,
            error_class=InvalidHistoryInput,
        )

        entity_entries: list[tuple[str, str, str]] = []
        manifest_records: list[dict[str, Any]] = []
        for entity, payload in full_records:
            blob_oid = self._write_blob(payload)
            filename = f"{entity.id}.json"
            entity_entries.append(("100644", "blob", blob_oid, filename))
            manifest_records.append(
                {
                    "id": entity.id,
                    "type": entity.type,
                    "path": f"entities/{filename}",
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "git_blob_oid": blob_oid,
                    "classification": "authored" if _is_authored(entity) else "derived",
                }
            )
        entities_tree = self._write_tree(entity_entries)

        authored_by_id = {
            entity.id: hashlib.sha256(payload).hexdigest()
            for entity, payload in authored_records
        }
        artifact_pointers = []
        unsealed_artifacts = []
        input_pointers = []
        for entity, _payload in full_records:
            if isinstance(entity, Artifact):
                pointer = _artifact_pointer(entity)
                if pointer is not None:
                    artifact_pointers.append(pointer)
                else:
                    unsealed_artifacts.append(entity.id)
            elif isinstance(entity, InputArtifact):
                input_pointers.append(_input_artifact_pointer(entity))
        artifact_pointers.sort(key=lambda item: item["id"])
        input_pointers.sort(key=lambda item: item["id"])

        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        manifest = {
            "schema": HISTORY_SCHEMA,
            "project_id": self.project_id,
            "git_object_format": self.object_format,
            "parents": list(parent_oids),
            "operation": operation,
            "created_at": created_at,
            "actor": safe_actor,
            "engine_version": self._engine_version(),
            "source_generation": source_generation,
            "source_state_hash": source_state_hash,
            "state_hash_algorithm": state_hash_algorithm,
            "full_snapshot_sha256": _record_digest(
                [(entity.id, payload) for entity, payload in full_records]
            ),
            "authored_state_sha256": _record_digest(
                [(entity.id, payload) for entity, payload in authored_records]
            ),
            "authored_entity_sha256": dict(sorted(authored_by_id.items())),
            "entity_records": manifest_records,
            "artifact_pointers": artifact_pointers,
            "unsealed_artifact_ids": sorted(unsealed_artifacts),
            "input_artifact_pointers": input_pointers,
            "invalidated_entities": sorted(set(invalidated_entities)),
            "metadata": safe_metadata,
        }
        manifest_bytes = _canonical_json_bytes(manifest)
        if len(manifest_bytes) > MAX_MANIFEST_BYTES:
            raise InvalidHistoryInput("history manifest exceeds the byte limit")
        manifest_blob = self._write_blob(manifest_bytes)
        root_tree = self._write_tree(
            [
                ("100644", "blob", manifest_blob, "MANIFEST.json"),
                ("040000", "tree", entities_tree, "entities"),
            ]
        )
        commit_arguments = ["commit-tree", root_tree]
        for parent in parent_oids:
            commit_arguments.extend(["-p", parent])
        commit_oid = self._run(
            commit_arguments,
            write=True,
            input_bytes=(message + "\n").encode("utf-8"),
            extra_environment=self._identity_environment(created_at),
        ).strip()
        commit_oid = self._validate_stored_oid(commit_oid, source="Git commit-tree")
        self._update_branch_cas(
            branch,
            new_oid=commit_oid,
            expected_oid=expected_tip,
            reason=f"lattice history: {operation} {branch}",
        )
        return HistoryCommit(
            oid=commit_oid,
            parents=parent_oids,
            branch=branch,
            message=message.splitlines()[0],
            committed_at=created_at,
            source_run_id=_recorded_source_run_id(safe_metadata),
            source_generation=source_generation,
            source_state_hash=source_state_hash,
            authored_state_sha256=manifest["authored_state_sha256"],
            operation=operation,
            actor=dict(safe_actor),
        )

    @staticmethod
    def _engine_version() -> str:
        from common.version import ENGINE_VERSION

        return ENGINE_VERSION

    # --------------------------------------------------------------- checkout

    def _require_commit(self, oid: str, *, deadline: float | None = None) -> None:
        oid = self._validate_oid(oid)
        try:
            kind = self._run(["cat-file", "-t", oid], deadline=deadline).strip()
        except GitCommandError as exc:
            raise HistoryIntegrityError(f"history commit {oid} is missing") from exc
        if kind != "commit":
            raise HistoryIntegrityError(f"history object {oid} is not a commit")

    def _cat_path(
        self,
        oid: str,
        path: str,
        *,
        limit: int,
        deadline: float | None = None,
    ) -> bytes:
        spec = f"{self._validate_oid(oid)}:{path}"
        try:
            size_text = self._run(
                ["cat-file", "-s", spec], max_output=128, deadline=deadline
            ).strip()
            size = int(size_text)
        except (GitCommandError, ValueError) as exc:
            raise HistoryIntegrityError(f"history path {path!r} is unreadable") from exc
        if size < 0 or size > limit:
            raise HistoryIntegrityError(f"history path {path!r} exceeds its byte limit")
        try:
            output = self._run(["cat-file", "blob", spec], max_output=limit, deadline=deadline)
        except (GitCommandError, UnicodeDecodeError) as exc:
            raise HistoryIntegrityError(f"history path {path!r} is unreadable") from exc
        data = output.encode("utf-8")
        if len(data) != size:
            raise HistoryIntegrityError(f"history path {path!r} changed size while reading")
        return data

    def _cat_paths_batch(
        self,
        oid: str,
        paths: Sequence[str],
        *,
        deadline: float | None = None,
    ) -> dict[str, bytes]:
        """Read bounded entity blobs through one non-filtering batch process."""

        oid = self._validate_oid(oid)
        if not paths or len(paths) > MAX_ENTITIES:
            raise HistoryIntegrityError("history batch path count is invalid")
        request = "".join(f"{oid}:{path}\n" for path in paths).encode("ascii")
        output = self._run_bytes(
            ["cat-file", "--batch"],
            input_bytes=request,
            max_output=MAX_SNAPSHOT_BYTES + (MAX_ENTITIES * 256),
            deadline=deadline,
        )
        cursor = 0
        result: dict[str, bytes] = {}
        for path in paths:
            self._check_deadline(deadline)
            header_end = output.find(b"\n", cursor)
            if header_end < 0:
                raise HistoryIntegrityError("Git returned a truncated batch header")
            try:
                object_oid, kind, size_text = (
                    output[cursor:header_end].decode("ascii").split(" ", 2)
                )
                size = int(size_text)
            except (UnicodeDecodeError, ValueError) as exc:
                raise HistoryIntegrityError("Git returned a malformed batch header") from exc
            if kind != "blob" or size < 0 or size > MAX_ENTITY_BYTES:
                raise HistoryIntegrityError("history entity blob is invalid or too large")
            self._validate_stored_oid(object_oid, source="Git batch checkout")
            start = header_end + 1
            end = start + size
            if end >= len(output) or output[end : end + 1] != b"\n":
                raise HistoryIntegrityError("Git returned a truncated batch blob")
            result[path] = output[start:end]
            cursor = end + 1
        if cursor != len(output):
            raise HistoryIntegrityError("Git returned extra batch output")
        return result

    def _ls_tree_direct(
        self,
        treeish: str,
        *,
        deadline: float | None = None,
    ) -> tuple[tuple[str, str, str, str], ...]:
        try:
            output = self._run_bytes(
                ["ls-tree", "-z", treeish, "--"],
                max_output=MAX_MANIFEST_BYTES,
                deadline=deadline,
            )
        except GitCommandError as exc:
            raise HistoryIntegrityError("history tree is unreadable") from exc
        if output and not output.endswith(b"\0"):
            raise HistoryIntegrityError("Git returned a truncated tree entry")
        raw_entries = output[:-1].split(b"\0") if output else []
        result: list[tuple[str, str, str, str]] = []
        for raw_entry in raw_entries:
            self._check_deadline(deadline)
            try:
                header, raw_name = raw_entry.split(b"\t", 1)
                mode, kind, raw_oid = header.decode("ascii").split(" ", 2)
                name = raw_name.decode("ascii")
            except (UnicodeDecodeError, ValueError) as exc:
                raise HistoryIntegrityError("Git returned a malformed tree entry") from exc
            oid = self._validate_stored_oid(raw_oid, source="Git tree enumeration")
            result.append((mode, kind, oid, name))
        return tuple(result)

    def checkout_branch(self, branch: str) -> HistorySnapshot:
        tip = self.tip(branch)
        if tip is None:
            raise KeyError(f"no design branch {branch!r}")
        return self.checkout_oid(tip)

    def checkout_oid(self, oid: str, *, _deadline: float | None = None) -> HistorySnapshot:
        oid = self._validate_oid(oid)
        self._check_deadline(_deadline)
        self._assert_safe_layout(deadline=_deadline)
        self._require_commit(oid, deadline=_deadline)
        parent_line = self._run(
            ["rev-list", "--parents", "-n", "1", oid, "--"],
            deadline=_deadline,
        ).strip()
        parts = parent_line.split()
        if not parts or parts[0] != oid:
            raise HistoryIntegrityError("Git returned malformed commit parentage")
        parents = tuple(
            self._validate_stored_oid(parent, source="Git commit parentage") for parent in parts[1:]
        )
        if len(parents) > 2:
            raise HistoryIntegrityError("history commits may have at most two parents")

        root_entries = self._ls_tree_direct(oid, deadline=_deadline)
        root_shape = tuple((mode, kind, name) for mode, kind, _entry_oid, name in root_entries)
        if root_shape != (
            ("100644", "blob", "MANIFEST.json"),
            ("040000", "tree", "entities"),
        ):
            raise HistoryIntegrityError("history root tree is not canonical")
        direct_entity_entries = self._ls_tree_direct(f"{oid}:entities", deadline=_deadline)
        tree_entries: list[tuple[str, str]] = []
        for mode, kind, blob_oid, name in direct_entity_entries:
            if mode != "100644" or kind != "blob":
                raise HistoryIntegrityError(
                    "history entities tree may contain only direct regular blobs"
                )
            tree_entries.append((f"entities/{name}", blob_oid))
        paths = ["MANIFEST.json", *(path for path, _blob_oid in tree_entries)]
        tree_oids = dict(tree_entries)
        if len(tree_oids) != len(tree_entries):
            raise HistoryIntegrityError("history tree repeats a path")
        manifest_bytes = self._cat_path(
            oid,
            "MANIFEST.json",
            limit=MAX_MANIFEST_BYTES,
            deadline=_deadline,
        )
        try:
            manifest = json.loads(manifest_bytes)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HistoryIntegrityError("history manifest is invalid JSON") from exc
        if manifest_bytes != _canonical_json_bytes(manifest):
            raise HistoryIntegrityError("history manifest is not canonical JSON")
        self._validate_manifest_header(manifest, parents)
        records = manifest.get("entity_records")
        if not isinstance(records, list) or not (1 <= len(records) <= MAX_ENTITIES):
            raise HistoryIntegrityError("history manifest has an invalid entity record set")
        expected_paths = ["MANIFEST.json"]
        seen_ids: set[str] = set()
        record_paths: list[str] = []
        for record in records:
            if not isinstance(record, dict):
                raise HistoryIntegrityError("history entity record is not an object")
            entity_id = record.get("id")
            if not isinstance(entity_id, str):
                raise HistoryIntegrityError("history entity record has no ID")
            try:
                _validate_entity_id(entity_id)
            except InvalidHistoryInput as exc:
                raise HistoryIntegrityError("history entity record ID is not path-safe") from exc
            if entity_id in seen_ids:
                raise HistoryIntegrityError("history manifest repeats an entity ID")
            seen_ids.add(entity_id)
            path = record.get("path")
            if path != f"entities/{entity_id}.json":
                raise HistoryIntegrityError("history entity path is not canonical")
            expected_paths.append(path)
            record_paths.append(path)
        if paths != expected_paths:
            raise HistoryIntegrityError("history tree contains missing, reordered, or extra paths")

        entity_payloads = self._cat_paths_batch(oid, record_paths, deadline=_deadline)
        entities: list[Entity] = []
        full_digest_records: list[tuple[str, bytes]] = []
        total_bytes = 0
        for record, path in zip(records, record_paths, strict=True):
            self._check_deadline(_deadline)
            entity_id = record["id"]
            data = entity_payloads[path]
            total_bytes += len(data)
            if total_bytes > MAX_SNAPSHOT_BYTES:
                raise HistoryIntegrityError("history snapshot exceeds the aggregate byte limit")
            if hashlib.sha256(data).hexdigest() != record.get("sha256"):
                raise HistoryIntegrityError(f"history entity {entity_id!r} failed SHA-256")
            try:
                entity = parse_entity(json.loads(data))
            except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                raise HistoryIntegrityError(
                    f"history entity {entity_id!r} failed schema validation"
                ) from exc
            if entity.id != entity_id or entity.type != record.get("type"):
                raise HistoryIntegrityError("history entity identity does not match its manifest")
            expected_class = "authored" if _is_authored(entity) else "derived"
            expected_record = {
                "id": entity.id,
                "type": entity.type,
                "path": path,
                "sha256": hashlib.sha256(data).hexdigest(),
                "git_blob_oid": tree_oids[path],
                "classification": expected_class,
            }
            if record != expected_record:
                raise HistoryIntegrityError("history entity record is inconsistent")
            if data != _canonical_json_bytes(entity.model_dump(mode="json")):
                raise HistoryIntegrityError(f"history entity {entity_id!r} is not canonical JSON")
            entities.append(entity)
            full_digest_records.append((entity.id, data))
        _validate_project_entity_binding(
            entities,
            project_id=self.project_id,
            error_class=HistoryIntegrityError,
        )
        if _record_digest(full_digest_records) != manifest.get("full_snapshot_sha256"):
            raise HistoryIntegrityError("history full snapshot digest does not match")
        authored_records = [
            (entity.id, _canonical_json_bytes(_normalized_authored_payload(entity)))
            for entity in entities
            if _normalized_authored_payload(entity) is not None
        ]
        if _record_digest(authored_records) != manifest.get("authored_state_sha256"):
            raise HistoryIntegrityError("history authored-state digest does not match")
        expected_authored = {
            entity_id: hashlib.sha256(data).hexdigest()
            for entity_id, data in authored_records
        }
        if manifest.get("authored_entity_sha256") != dict(sorted(expected_authored.items())):
            raise HistoryIntegrityError("history authored entity hashes do not match")
        self._validate_pointers(manifest, entities)
        self._check_deadline(_deadline)
        return HistorySnapshot(
            oid=oid,
            parents=parents,
            manifest=manifest,
            entities=tuple(entities),
        )

    def _validate_manifest_header(
        self, manifest: Any, parents: tuple[str, ...]
    ) -> None:
        if not isinstance(manifest, dict) or manifest.get("schema") != HISTORY_SCHEMA:
            raise HistoryIntegrityError("history manifest schema is unsupported")
        if set(manifest) != MANIFEST_KEYS:
            raise HistoryIntegrityError("history manifest fields are not canonical")
        if manifest.get("project_id") != self.project_id:
            raise HistoryIntegrityError("history manifest belongs to another project")
        if manifest.get("git_object_format") != self.object_format:
            raise HistoryIntegrityError("history manifest object format is inconsistent")
        if manifest.get("parents") != list(parents):
            raise HistoryIntegrityError("history manifest parentage differs from Git")
        source_generation = manifest.get("source_generation")
        if source_generation is not None and (
            not isinstance(source_generation, str)
            or _GENERATION_RE.fullmatch(source_generation) is None
        ):
            raise HistoryIntegrityError("history manifest source generation is invalid")
        try:
            source_state_hash = _normalize_state_hash(manifest.get("source_state_hash"))
        except InvalidHistoryInput as exc:
            raise HistoryIntegrityError("history manifest source hash is invalid") from exc
        if (source_generation is None) != (source_state_hash is None):
            raise HistoryIntegrityError("history source generation/hash binding is incomplete")
        operation = manifest.get("operation")
        if not isinstance(operation, str) or re.fullmatch(
            r"[a-z][a-z0-9_-]{0,31}", operation
        ) is None:
            raise HistoryIntegrityError("history manifest operation is invalid")
        if operation == "merge":
            if len(parents) != 2:
                raise HistoryIntegrityError("history merge commits require exactly two parents")
            if source_generation is not None:
                raise HistoryIntegrityError(
                    "history merge commits cannot bind a linear source generation"
                )
        else:
            if len(parents) == 2:
                raise HistoryIntegrityError(
                    "history two-parent commits must use the merge operation"
                )
            if source_generation is None:
                raise HistoryIntegrityError(
                    "history non-merge commits require a source generation and hash"
                )
        created_at = manifest.get("created_at")
        try:
            instant = datetime.fromisoformat(created_at)
        except (TypeError, ValueError) as exc:
            raise HistoryIntegrityError("history manifest timestamp is invalid") from exc
        if instant.tzinfo is None:
            raise HistoryIntegrityError("history manifest timestamp lacks a timezone")
        try:
            if _safe_actor(manifest.get("actor")) != manifest.get("actor"):
                raise HistoryIntegrityError("history manifest actor is not canonical")
            if _safe_metadata(manifest.get("metadata")) != manifest.get("metadata"):
                raise HistoryIntegrityError("history manifest metadata is not canonical")
        except (AttributeError, InvalidHistoryInput, TypeError, ValueError) as exc:
            raise HistoryIntegrityError("history manifest metadata is invalid") from exc
        if not isinstance(manifest.get("engine_version"), str) or not manifest[
            "engine_version"
        ]:
            raise HistoryIntegrityError("history manifest engine version is invalid")
        if manifest.get("state_hash_algorithm") != "canonical-json-v2":
            raise HistoryIntegrityError("history state hash algorithm is unsupported")
        invalidated = manifest.get("invalidated_entities")
        if (
            not isinstance(invalidated, list)
            or any(not isinstance(value, str) or not value for value in invalidated)
            or invalidated != sorted(set(invalidated))
        ):
            raise HistoryIntegrityError("history invalidation index is not canonical")
        for key in ("full_snapshot_sha256", "authored_state_sha256"):
            value = manifest.get(key)
            if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
                raise HistoryIntegrityError(f"history manifest {key} is invalid")

    @staticmethod
    def _validate_pointers(manifest: Mapping[str, Any], entities: Sequence[Entity]) -> None:
        artifacts = [entity for entity in entities if isinstance(entity, Artifact)]
        expected_artifacts = sorted(
            (
                pointer
                for entity in artifacts
                if (pointer := _artifact_pointer(entity)) is not None
            ),
            key=lambda pointer: pointer["id"],
        )
        if manifest.get("artifact_pointers") != expected_artifacts:
            raise HistoryIntegrityError("history artifact pointer index is inconsistent")
        expected_unsealed = sorted(
            entity.id for entity in artifacts if _artifact_pointer(entity) is None
        )
        if manifest.get("unsealed_artifact_ids") != expected_unsealed:
            raise HistoryIntegrityError("history unsealed artifact index is inconsistent")
        expected_inputs = sorted(
            (
                _input_artifact_pointer(entity)
                for entity in entities
                if isinstance(entity, InputArtifact)
            ),
            key=lambda pointer: pointer["id"],
        )
        if manifest.get("input_artifact_pointers") != expected_inputs:
            raise HistoryIntegrityError("history input pointer index is incomplete")

    # --------------------------------------------------------- compare and log

    def log(self, branch: str, *, limit: int = 50) -> tuple[HistoryCommit, ...]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 200):
            raise InvalidHistoryInput("history log limit must be between 1 and 200")
        deadline = time.monotonic() + MAX_VERIFY_SECONDS
        tip = self.tip(branch, _deadline=deadline)
        if tip is None:
            raise KeyError(f"no design branch {branch!r}")
        output = self._run(
            ["rev-list", "--topo-order", f"--max-count={limit}", tip, "--"],
            deadline=deadline,
        )
        commits = []
        for stored_oid in output.splitlines():
            self._check_deadline(deadline)
            oid = self._validate_stored_oid(stored_oid, source="Git log enumeration")
            snapshot = self.checkout_oid(oid, _deadline=deadline)
            details = self._run(
                ["show", "-s", "--format=%cI%x00%s", oid, "--"],
                max_output=8192,
                deadline=deadline,
            ).rstrip("\n")
            try:
                committed_at, message = details.split("\0", 1)
            except ValueError as exc:
                raise HistoryIntegrityError("Git returned malformed commit metadata") from exc
            try:
                parsed_committed_at = datetime.fromisoformat(
                    committed_at.replace("Z", "+00:00")
                )
            except ValueError as exc:
                raise HistoryIntegrityError(
                    "Git returned an invalid commit timestamp"
                ) from exc
            if (
                not (1 <= len(committed_at) <= 64)
                or parsed_committed_at.tzinfo is None
                or len(message.encode("utf-8")) > 4096
            ):
                raise HistoryIntegrityError("Git returned invalid commit metadata")
            commits.append(
                HistoryCommit(
                    oid=oid,
                    parents=snapshot.parents,
                    branch=branch if oid == tip else None,
                    message=message,
                    committed_at=committed_at,
                    source_run_id=_recorded_source_run_id(
                        snapshot.manifest.get("metadata", {})
                    ),
                    source_generation=snapshot.manifest.get("source_generation"),
                    source_state_hash=snapshot.manifest.get("source_state_hash"),
                    authored_state_sha256=snapshot.manifest["authored_state_sha256"],
                    operation=snapshot.manifest["operation"],
                    actor=dict(snapshot.manifest["actor"]),
                )
            )
        self._check_deadline(deadline)
        return tuple(commits)

    def merge_bases(
        self,
        left_oid: str,
        right_oid: str,
        *,
        _deadline: float | None = None,
    ) -> tuple[str, ...]:
        left_oid = self._validate_oid(left_oid)
        right_oid = self._validate_oid(right_oid)
        output = self._run(
            ["merge-base", "--all", left_oid, right_oid, "--"],
            deadline=_deadline,
        ).strip()
        if not output:
            raise HistoryIntegrityError("design histories have no common merge base")
        return tuple(
            self._validate_stored_oid(oid, source="Git merge-base")
            for oid in output.splitlines()
        )

    def compare_branches(self, base: str, head: str) -> dict[str, Any]:
        base_tip = self.tip(base)
        head_tip = self.tip(head)
        if base_tip is None or head_tip is None:
            raise KeyError("both design branches must exist")
        return self.compare_oids(base_tip, head_tip)

    def compare_oids(
        self,
        base_oid: str,
        head_oid: str,
        *,
        _deadline: float | None = None,
    ) -> dict[str, Any]:
        base = self.checkout_oid(base_oid, _deadline=_deadline)
        head = self.checkout_oid(head_oid, _deadline=_deadline)
        authored = diff_states(list(base.authored_entities), list(head.authored_entities))
        base_authored_ids = {entity.id for entity in base.authored_entities}
        head_authored_ids = {entity.id for entity in head.authored_entities}
        derived = diff_states(
            [entity for entity in base.entities if entity.id not in base_authored_ids],
            [entity for entity in head.entities if entity.id not in head_authored_ids],
        )
        base_artifacts = {
            item["id"]: item for item in base.manifest.get("artifact_pointers", [])
        }
        head_artifacts = {
            item["id"]: item for item in head.manifest.get("artifact_pointers", [])
        }
        artifact_changes = []
        for entity_id in sorted(set(base_artifacts) | set(head_artifacts)):
            before = base_artifacts.get(entity_id)
            after = head_artifacts.get(entity_id)
            if before != after:
                artifact_changes.append(
                    {"id": entity_id, "before": before, "after": after}
                )
        measurement_changes = []
        base_validations = {
            entity.id: entity.model_dump(mode="json")
            for entity in base.entities
            if entity.type in {"validation_result", "engineering_validation", "measured_evidence"}
        }
        head_validations = {
            entity.id: entity.model_dump(mode="json")
            for entity in head.entities
            if entity.type in {"validation_result", "engineering_validation", "measured_evidence"}
        }
        for entity_id in sorted(set(base_validations) | set(head_validations)):
            before = base_validations.get(entity_id)
            after = head_validations.get(entity_id)
            if before != after:
                measurement_changes.append(
                    {"id": entity_id, "before": before, "after": after}
                )
        return {
            "base_oid": base.oid,
            "head_oid": head.oid,
            "merge_bases": list(
                self.merge_bases(base.oid, head.oid, _deadline=_deadline)
            ),
            "authored_state_changed": (
                base.manifest["authored_state_sha256"]
                != head.manifest["authored_state_sha256"]
            ),
            "authored": authored,
            "derived": derived,
            "artifact_changes": artifact_changes,
            "measurement_changes": measurement_changes,
        }

    # --------------------------------------------------------------- merging

    def preview_merge(self, ours_branch: str, theirs_branch: str) -> MergePreview:
        if validate_branch_name(ours_branch) == validate_branch_name(theirs_branch):
            raise InvalidHistoryInput("semantic merge requires two distinct branches")
        ours_oid = self.tip(ours_branch)
        theirs_oid = self.tip(theirs_branch)
        if ours_oid is None or theirs_oid is None:
            raise KeyError("both design branches must exist")
        return self.preview_merge_oids(ours_oid, theirs_oid)

    def preview_merge_oids(
        self,
        ours_oid: str,
        theirs_oid: str,
        *,
        _deadline: float | None = None,
    ) -> MergePreview:
        ours_oid = self._validate_oid(ours_oid)
        theirs_oid = self._validate_oid(theirs_oid)
        if ours_oid == theirs_oid:
            raise InvalidHistoryInput("semantic merge requires two distinct commits")
        bases = self.merge_bases(ours_oid, theirs_oid, _deadline=_deadline)
        if len(bases) != 1:
            raise AmbiguousMergeBaseError(
                f"semantic merge requires one best merge base; found {len(bases)}"
            )
        base = self.checkout_oid(bases[0], _deadline=_deadline)
        ours = self.checkout_oid(ours_oid, _deadline=_deadline)
        theirs = self.checkout_oid(theirs_oid, _deadline=_deadline)
        merged, conflicts = _merge_authored_entities(
            base.authored_entities,
            ours.authored_entities,
            theirs.authored_entities,
        )
        invalidated = tuple(
            sorted(
                set(_derived_bindings(base.entities))
                | set(_derived_bindings(ours.entities))
                | set(_derived_bindings(theirs.entities))
            )
        )
        authored_hash = None
        if not conflicts:
            _full, authored_records = _snapshot_records(merged)
            authored_hash = _record_digest(
                [(entity.id, payload) for entity, payload in authored_records]
            )
        return MergePreview(
            base_oid=base.oid,
            ours_oid=ours.oid,
            theirs_oid=theirs.oid,
            merged_entities=tuple(merged),
            conflicts=tuple(conflicts),
            invalidated_entities=invalidated,
            authored_state_sha256=authored_hash,
        )

    def merge(
        self,
        *,
        ours_branch: str,
        theirs_branch: str,
        expected_ours_tip: str,
        message: str,
        actor: Mapping[str, str] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> HistoryCommit:
        expected_ours_tip = self._validate_oid(expected_ours_tip)
        preview = self.preview_merge(ours_branch, theirs_branch)
        if preview.ours_oid != expected_ours_tip:
            raise RefConflictError(
                branch=ours_branch,
                expected_oid=expected_ours_tip,
                actual_oid=preview.ours_oid,
                attempted_oid=preview.ours_oid,
            )
        if preview.conflicts:
            raise MergeConflictError(preview)
        return self._commit_snapshot(
            branch=ours_branch,
            expected_tip=expected_ours_tip,
            parents=(preview.ours_oid, preview.theirs_oid),
            entities=preview.merged_entities,
            message=message,
            source_generation=None,
            source_state_hash=None,
            state_hash_algorithm="canonical-json-v2",
            actor=actor,
            metadata=metadata,
            operation="merge",
            invalidated_entities=preview.invalidated_entities,
        )

    # ------------------------------------------------------------- restoration

    def restore_authored_to_store(self, *, oid: str, store: Any) -> dict[str, Any]:
        """Verified checkout of authored state into a mutable ``StateStore`` head.

        The caller must create a new generation/run and recompute downstream
        geometry and evidence before treating this head as current product
        truth.  Historical generations and the selected Git commit are never
        mutated.
        """

        snapshot = self.checkout_oid(oid)
        entities = list(snapshot.authored_entities)
        invalidated = _derived_bindings(snapshot.entities)
        with store.lock():
            store.replace_entities_atomically(entities)
        return {
            "commit_oid": snapshot.oid,
            "restored_entity_ids": [entity.id for entity in entities],
            "invalidated_entities": invalidated,
            "requires_regeneration": True,
        }

    # --------------------------------------------------------------- integrity

    def verify_integrity(self, *, _deadline: float | None = None) -> dict[str, Any]:
        local_deadline = time.monotonic() + MAX_VERIFY_SECONDS
        deadline = local_deadline if _deadline is None else min(local_deadline, _deadline)
        self._assert_safe_layout(deadline=deadline)
        try:
            self._run(
                ["fsck", "--strict", "--full", "--no-dangling"],
                deadline=deadline,
            )
        except GitCommandError as exc:
            raise HistoryIntegrityError("Git object integrity verification failed") from exc
        ref_output = self._run(
            [
                "for-each-ref",
                f"--count={MAX_REFS + 1}",
                "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)",
            ],
            deadline=deadline,
        )
        all_refs: list[str] = []
        for line in ref_output.splitlines():
            ref, _oid = self._parse_ref_record(line)
            if ref.startswith("refs/heads/design/"):
                try:
                    validate_branch_name(ref.removeprefix("refs/heads/design/"))
                except InvalidHistoryInput as exc:
                    raise HistoryIntegrityError(
                        "history repository contains a non-canonical design ref"
                    ) from exc
            elif ref.startswith("refs/remotes/lattice/"):
                suffix = ref.removeprefix("refs/remotes/lattice/")
                try:
                    remote, marker, branch = suffix.split("/", 2)
                    validate_remote_name(remote)
                    if marker != "design":
                        raise InvalidHistoryInput(
                            "remote-tracking ref is outside its design namespace"
                        )
                    validate_branch_name(branch)
                except (InvalidHistoryInput, ValueError) as exc:
                    raise HistoryIntegrityError(
                        "history repository contains a non-canonical remote-tracking ref"
                    ) from exc
            else:
                raise HistoryIntegrityError(
                    "history repository contains an unexpected ref namespace"
                )
            all_refs.append(ref)
        if len(all_refs) > MAX_REFS:
            raise HistoryIntegrityError("history repository exceeds the ref limit")
        revs = self._run(
            ["rev-list", f"--max-count={MAX_LOG_COMMITS + 1}", "--all", "--"],
            deadline=deadline,
        ).splitlines()
        if len(revs) > MAX_LOG_COMMITS:
            raise HistoryIntegrityError("history repository exceeds the verification commit limit")
        for stored_oid in revs:
            self._check_deadline(deadline)
            oid = self._validate_stored_oid(stored_oid, source="Git revision enumeration")
            self.checkout_oid(oid, _deadline=deadline)
        self._check_deadline(deadline)
        return {
            "object_format": self.object_format,
            "refs": len(all_refs),
            "commits": len(revs),
            "status": "ok",
        }


def _conflict_value(value: Any) -> Any:
    return None if value is _MISSING else value


def _merge_value(
    *,
    entity_id: str,
    path: tuple[str, ...],
    base: Any,
    ours: Any,
    theirs: Any,
    conflicts: list[MergeConflict],
) -> Any:
    if ours == theirs:
        return ours
    if ours == base:
        return theirs
    if theirs == base:
        return ours
    if isinstance(base, dict) and isinstance(ours, dict) and isinstance(theirs, dict):
        merged: dict[str, Any] = {}
        for key in sorted(set(base) | set(ours) | set(theirs)):
            value = _merge_value(
                entity_id=entity_id,
                path=(*path, key),
                base=base.get(key, _MISSING),
                ours=ours.get(key, _MISSING),
                theirs=theirs.get(key, _MISSING),
                conflicts=conflicts,
            )
            if value is not _MISSING:
                merged[key] = value
        return merged
    if base is _MISSING and isinstance(ours, dict) and isinstance(theirs, dict):
        merged = {}
        for key in sorted(set(ours) | set(theirs)):
            value = _merge_value(
                entity_id=entity_id,
                path=(*path, key),
                base=_MISSING,
                ours=ours.get(key, _MISSING),
                theirs=theirs.get(key, _MISSING),
                conflicts=conflicts,
            )
            if value is not _MISSING:
                merged[key] = value
        return merged
    reason = "both_modified"
    if (ours is _MISSING) != (theirs is _MISSING):
        reason = "deleted_vs_modified"
    conflicts.append(
        MergeConflict(
            entity_id=entity_id,
            path=".".join(path) or "<entity>",
            reason=reason,
            base=_conflict_value(base),
            ours=_conflict_value(ours),
            theirs=_conflict_value(theirs),
        )
    )
    return ours


def _merge_authored_entities(
    base_entities: Iterable[Entity],
    ours_entities: Iterable[Entity],
    theirs_entities: Iterable[Entity],
) -> tuple[list[Entity], list[MergeConflict]]:
    base = {entity.id: entity.model_dump(mode="json") for entity in base_entities}
    ours = {entity.id: entity.model_dump(mode="json") for entity in ours_entities}
    theirs = {entity.id: entity.model_dump(mode="json") for entity in theirs_entities}
    conflicts: list[MergeConflict] = []
    merged_entities: list[Entity] = []
    for entity_id in sorted(set(base) | set(ours) | set(theirs)):
        before = len(conflicts)
        merged = _merge_value(
            entity_id=entity_id,
            path=(),
            base=base.get(entity_id, _MISSING),
            ours=ours.get(entity_id, _MISSING),
            theirs=theirs.get(entity_id, _MISSING),
            conflicts=conflicts,
        )
        if merged is _MISSING or len(conflicts) != before:
            continue
        try:
            parsed = parse_entity(merged)
        except (KeyError, TypeError, ValueError):
            conflicts.append(
                MergeConflict(
                    entity_id=entity_id,
                    path="<entity>",
                    reason="merged_schema_invalid",
                    base=base.get(entity_id),
                    ours=ours.get(entity_id),
                    theirs=theirs.get(entity_id),
                )
            )
            continue
        merged_entities.append(parsed)
    return merged_entities, conflicts


__all__ = [
    "AUTHORED_ENTITY_TYPES",
    "AmbiguousMergeBaseError",
    "DEFAULT_BRANCH",
    "DesignHistoryError",
    "DesignHistoryRepository",
    "GitCommandError",
    "GitUnavailableError",
    "HistoryBranch",
    "HistoryCapabilities",
    "HistoryCommit",
    "HistoryIntegrityError",
    "HistorySnapshot",
    "InvalidHistoryInput",
    "MergeConflict",
    "MergeConflictError",
    "MergePreview",
    "RefConflictError",
    "validate_branch_name",
]
