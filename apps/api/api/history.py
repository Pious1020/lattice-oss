"""Product API for verified, project-local Git design history.

The API job index remains an operational projection and ``StateStore``
generations remain controller recovery truth.  This module binds a finished,
already-reconciled generation into the project's separate bare Git repository
and exposes only bounded semantic operations over that repository.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from design_state import (
    DesignHistoryError,
    DesignHistoryRepository,
    DesignRun,
    GitUnavailableError,
    HistoryIntegrityError,
    InvalidHistoryInput,
    Project,
    RefConflictError,
    StateStore,
    validate_branch_name,
)


router = APIRouter(tags=["design-history"])
_HISTORY_IMPORT_LOCK = threading.RLock()


HistorySelectorKind = Literal["branch", "commit"]


class _ClosedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateHistoryBranchRequest(_ClosedRequest):
    name: str = Field(min_length=1, max_length=255)
    from_commit: str | None = Field(default=None, min_length=40, max_length=64)


class MergePreviewRequest(_ClosedRequest):
    ours: str = Field(min_length=1, max_length=255)
    theirs: str = Field(min_length=1, max_length=255)
    ours_kind: HistorySelectorKind = "branch"
    theirs_kind: HistorySelectorKind = "branch"


class RestoreHistoryRequest(_ClosedRequest):
    commit: str = Field(min_length=40, max_length=64)
    branch: str = Field(min_length=1, max_length=255)


class _ParentHistoryUnavailable(DesignHistoryError):
    """A child cannot publish truthful Git lineage until its parent is recorded."""


def _history_root(store: Any) -> Path:
    """Return a non-run storage root that retention cannot mistake for a run."""

    root = store.path.parent / "design-history"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    return root


def _project_from_entities(entities: Iterable[Any]) -> Project:
    projects = [entity for entity in entities if isinstance(entity, Project)]
    if len(projects) != 1:
        raise HistoryIntegrityError("terminal generation has no unique Project entity")
    return projects[0]


def _require_terminal_run_binding(
    entities: Iterable[Any],
    *,
    run_id: str,
    project_id: str,
    generation: str,
) -> None:
    """Require one terminal DesignRun owned by the durable API run ID."""

    runs = [entity for entity in entities if isinstance(entity, DesignRun)]
    if (
        len(runs) != 1
        or runs[0].id != f"run-{run_id}"
        or runs[0].project != project_id
        or runs[0].final_version != generation
        or runs[0].result not in {"success", "failed"}
    ):
        raise HistoryIntegrityError(
            "terminal generation does not bind its canonical API run identity"
        )


def _repository(store: Any, project_id: str) -> DesignHistoryRepository:
    return DesignHistoryRepository.for_project(_history_root(store), project_id)


def _recorded_projection(
    repository: DesignHistoryRepository,
    *,
    branch: str,
    commit_oid: str,
    generation: str,
    state_hash: str,
    run_id: str,
) -> dict[str, Any]:
    snapshot = repository.checkout_oid(commit_oid)
    if not _snapshot_binds_terminal(
        snapshot,
        generation=generation,
        state_hash=state_hash,
        run_id=run_id,
    ):
        raise HistoryIntegrityError("recorded history commit does not bind this run generation")
    return _snapshot_projection(repository, branch=branch, snapshot=snapshot)


def _snapshot_binds_terminal(
    snapshot: Any,
    *,
    generation: str,
    state_hash: str,
    run_id: str,
) -> bool:
    """Return whether one verified snapshot is the exact terminal run boundary."""

    manifest = snapshot.manifest
    metadata = manifest.get("metadata", {})
    return not (
        manifest.get("source_generation") != generation
        or manifest.get("source_state_hash") != state_hash
        or not isinstance(metadata, Mapping)
        or metadata.get("source_run_id") != run_id
    )


def _snapshot_projection(
    repository: DesignHistoryRepository,
    *,
    branch: str,
    snapshot: Any,
) -> dict[str, Any]:
    """Project a snapshot that was already checked out and identity-verified."""

    manifest = snapshot.manifest
    return {
        "history_status": "recorded",
        "history_project": repository.project_id,
        "history_branch": branch,
        "history_commit": snapshot.oid,
        "history_object_format": repository.object_format,
        "history_authored_state_sha256": manifest["authored_state_sha256"],
        "history_requires_regeneration": False,
        "history_error_code": None,
    }


def _matching_tip_projection(
    repository: DesignHistoryRepository,
    *,
    branch: str,
    expected_tip: str | None,
    generation: str,
    state_hash: str,
    run_id: str,
) -> dict[str, Any] | None:
    """Adopt a CAS-published tip when only the job projection was lost."""

    tip = repository.tip(branch)
    if tip is None:
        return None
    snapshot = repository.checkout_oid(tip)
    expected_parents = () if expected_tip is None else (expected_tip,)
    if snapshot.parents != expected_parents:
        return None
    if not _snapshot_binds_terminal(
        snapshot,
        generation=generation,
        state_hash=state_hash,
        run_id=run_id,
    ):
        return None
    return _snapshot_projection(repository, branch=branch, snapshot=snapshot)


def _require_parent_lineage_binding(
    repository: DesignHistoryRepository,
    *,
    record: Mapping[str, Any],
    parent: Mapping[str, Any] | None,
    expected_tip: str,
) -> None:
    """Prove that the Git parent is the exact durable parent generation."""

    parent_id = record.get("parent")
    parent_generation = record.get("parent_generation")
    if (
        not isinstance(parent_id, str)
        or not isinstance(parent_generation, str)
        or parent is None
        or parent.get("status") != "finished"
        or parent.get("generation") != parent_generation
        or parent.get("history_status") != "recorded"
        or parent.get("history_project") != repository.project_id
        or parent.get("history_commit") != expected_tip
    ):
        raise _ParentHistoryUnavailable(
            "child history parent does not bind its selected generation"
        )
    snapshot = repository.checkout_oid(expected_tip)
    metadata = snapshot.manifest.get("metadata", {})
    if (
        snapshot.manifest.get("project_id") != repository.project_id
        or snapshot.manifest.get("source_generation") != parent_generation
        or not isinstance(metadata, Mapping)
        or metadata.get("source_run_id") != parent_id
    ):
        raise _ParentHistoryUnavailable(
            "child history parent commit does not bind its selected generation"
        )


def _require_restore_lineage_binding(
    repository: DesignHistoryRepository,
    *,
    record: Mapping[str, Any],
    expected_tip: str,
) -> None:
    """Bind a restore child directly to its verified selected commit.

    A fetched commit can name an authoring run that is not present in this
    process's operational job index.  Its immutable snapshot still carries the
    exact source run and generation boundary.  Restore lineage therefore uses
    that verified Git boundary instead of inventing an ambient local parent.
    """

    source_run_id = record.get("history_source_run")
    source_generation = record.get("parent_generation")
    if (
        not isinstance(source_run_id, str)
        or record.get("parent") != source_run_id
        or record.get("history_restore_from") != expected_tip
        or not isinstance(source_generation, str)
        or _restore_context_run_id(record) is None
    ):
        raise HistoryIntegrityError("restore lineage is incomplete")
    snapshot = repository.checkout_oid(expected_tip)
    metadata = snapshot.manifest.get("metadata", {})
    if (
        snapshot.manifest.get("project_id") != repository.project_id
        or snapshot.manifest.get("source_generation") != source_generation
        or not isinstance(metadata, Mapping)
        or metadata.get("source_run_id") != source_run_id
    ):
        raise HistoryIntegrityError("restore lineage does not bind its selected commit")
    _require_terminal_run_binding(
        snapshot.entities,
        run_id=source_run_id,
        project_id=repository.project_id,
        generation=source_generation,
    )


def record_terminal_history(
    *,
    store: Any,
    run_id: str,
    run_dir: Path,
    generation: str,
    entities: list[Any],
) -> dict[str, Any]:
    """Commit one verified terminal generation without changing run authority."""

    record = store.get(run_id)
    if record is None:
        raise HistoryIntegrityError("terminal run has no durable job projection")
    state = StateStore(run_dir / "state")
    generation_manifest = state.generation_manifest(generation)
    if generation_manifest is None:
        raise HistoryIntegrityError("terminal generation manifest disappeared")
    state_hash = generation_manifest.get("state_hash")
    if not isinstance(state_hash, str):
        raise HistoryIntegrityError("terminal generation has no canonical state hash")
    project = _project_from_entities(entities)
    _require_terminal_run_binding(
        entities,
        run_id=run_id,
        project_id=project.id,
        generation=generation,
    )
    parent = store.get(record.get("parent")) if record.get("parent") else None
    inherited_branch = parent.get("history_branch") if parent else None
    branch = validate_branch_name(
        record.get("history_branch", inherited_branch or "main")
    )
    repository = _repository(store, project.id)

    recorded_oid = record.get("history_commit")
    if record.get("history_status") == "recorded" and isinstance(recorded_oid, str):
        return _recorded_projection(
            repository,
            branch=branch,
            commit_oid=recorded_oid,
            generation=generation,
            state_hash=state_hash,
            run_id=run_id,
        )

    create_branch = record.get("history_create_branch") is True
    if "history_expected_tip" in record:
        expected_tip = record["history_expected_tip"]
        if not isinstance(expected_tip, str):
            raise HistoryIntegrityError("explicit history source commit is invalid")
    elif record.get("parent") is not None:
        if not isinstance(record.get("parent"), str):
            raise _ParentHistoryUnavailable("child history parent ID is invalid")
        parent_commit = parent.get("history_commit") if parent else None
        if (
            parent is None
            or parent.get("history_status") != "recorded"
            or not isinstance(parent_commit, str)
        ):
            raise _ParentHistoryUnavailable(
                "child history parent has no exact recorded commit"
            )
        expected_tip = parent_commit
    else:
        expected_tip = None

    if isinstance(record.get("parent"), str):
        if expected_tip is None:
            raise _ParentHistoryUnavailable("child history parent commit is unavailable")
        if (
            record.get("history_operation") == "restore"
            and record.get("history_restore_from") == expected_tip
        ):
            _require_restore_lineage_binding(
                repository,
                record=record,
                expected_tip=expected_tip,
            )
        else:
            _require_parent_lineage_binding(
                repository,
                record=record,
                parent=parent,
                expected_tip=expected_tip,
            )

    adopted = _matching_tip_projection(
        repository,
        branch=branch,
        expected_tip=expected_tip,
        generation=generation,
        state_hash=state_hash,
        run_id=run_id,
    )
    if adopted is not None:
        return adopted

    actual_tip = repository.tip(branch)
    allow_divergence_fallback = record.get("history_allow_divergence_fallback") is True
    legacy_implicit_child = (
        "history_expected_tip" not in record and "history_branch" not in record
    )
    if (
        isinstance(record.get("parent"), str)
        and actual_tip != expected_tip
        and (allow_divergence_fallback or legacy_implicit_child)
    ):
        branch = validate_branch_name(f"iteration/{run_id}")
        adopted = _matching_tip_projection(
            repository,
            branch=branch,
            expected_tip=expected_tip,
            generation=generation,
            state_hash=state_hash,
            run_id=run_id,
        )
        if adopted is not None:
            return adopted
        create_branch = True
    elif (
        record.get("parent") is None
        and "history_expected_tip" not in record
        and actual_tip is not None
    ):
        if "history_branch" in record:
            raise HistoryIntegrityError(
                "parentless history record cannot infer a source from an existing branch"
            )
        branch = validate_branch_name(f"run/{run_id}")
        adopted = _matching_tip_projection(
            repository,
            branch=branch,
            expected_tip=None,
            generation=generation,
            state_hash=state_hash,
            run_id=run_id,
        )
        if adopted is not None:
            return adopted
        # A parentless run is a root snapshot. repository.commit() will CAS
        # this deterministic branch from nonexistence instead of borrowing an
        # unrelated project's ambient tip.
        expected_tip = None

    if create_branch:
        if expected_tip is None:
            raise HistoryIntegrityError("divergent history branch has no source commit")
        actual_tip = repository.tip(branch)
        if actual_tip is None:
            repository.create_branch(branch, from_oid=expected_tip)
        elif actual_tip != expected_tip:
            raise RefConflictError(
                branch=branch,
                expected_oid=expected_tip,
                actual_oid=actual_tip,
                attempted_oid=expected_tip,
            )

    operation = record.get("history_operation", "commit")
    metadata = {
        "source_run_id": run_id,
        "source_parent_run_id": record.get("parent"),
        "source_parent_generation": record.get("parent_generation"),
        "intake_kind": record.get("intake_kind"),
        "restore_from_commit": record.get("history_restore_from"),
    }
    try:
        commit = repository.commit(
            branch=branch,
            expected_tip=expected_tip,
            entities=entities,
            message=f"Record terminal design for run {run_id}",
            source_generation=generation,
            source_state_hash=state_hash,
            actor={"kind": "system", "name": "Lattice API"},
            metadata=metadata,
            operation=operation,
        )
    except RefConflictError:
        adopted = _matching_tip_projection(
            repository,
            branch=branch,
            expected_tip=expected_tip,
            generation=generation,
            state_hash=state_hash,
            run_id=run_id,
        )
        if adopted is not None:
            return adopted
        raise
    return {
        "history_status": "recorded",
        "history_project": project.id,
        "history_branch": branch,
        "history_commit": commit.oid,
        "history_object_format": repository.object_format,
        "history_authored_state_sha256": commit.authored_state_sha256,
        "history_requires_regeneration": False,
        "history_error_code": None,
    }


def terminal_history_projection(
    *,
    store: Any,
    run_id: str,
    run_dir: Path,
    generation: str,
    entities: list[Any],
) -> dict[str, Any]:
    """Return a truthful non-fatal history projection for a valid terminal run."""

    try:
        return record_terminal_history(
            store=store,
            run_id=run_id,
            run_dir=run_dir,
            generation=generation,
            entities=entities,
        )
    except _ParentHistoryUnavailable:
        return {
            "history_status": "unavailable",
            "history_requires_regeneration": False,
            "history_error_code": "parent_history_unavailable",
        }
    except RefConflictError as exc:
        return {
            "history_status": "conflict",
            "history_branch": exc.branch,
            "history_expected_tip": exc.expected_oid,
            "history_actual_tip": exc.actual_oid,
            "history_attempted_commit": exc.attempted_oid,
            "history_requires_regeneration": False,
            "history_error_code": "ref_conflict",
        }
    except GitUnavailableError:
        code = "git_unavailable"
    except HistoryIntegrityError:
        code = "integrity_error"
    except DesignHistoryError:
        code = "history_error"
    except (OSError, TimeoutError):
        code = "storage_unavailable"
    except Exception:
        # A history projection must never turn a reconciled terminal generation
        # into an error run.  The bounded code is retained for diagnostics, and
        # callers can explicitly retry through the history endpoint.
        code = "internal_error"
    return {
        "history_status": "unavailable",
        "history_requires_regeneration": False,
        "history_error_code": code,
    }


def _persist_lazy_projection(
    store: Any,
    run_id: str,
    projection: dict[str, Any],
    *,
    reason: str,
) -> dict[str, Any]:
    """Persist a lazy projection without downgrading a verified recorded run."""

    from api import main

    latest = store.get(run_id)
    if latest is None or latest.get("worker_active") is True:
        return projection
    if (
        projection.get("history_status") != "recorded"
        and latest.get("history_status") == "recorded"
        and isinstance(latest.get("history_commit"), str)
    ):
        generation, entities = main._restore_pinned_entities(latest)
        return record_terminal_history(
            store=store,
            run_id=run_id,
            run_dir=Path(latest["run_dir"]),
            generation=generation,
            entities=entities,
        )
    store.admin_update(run_id, reason=reason, **projection)
    return projection


def ensure_finished_history(store: Any, run_id: str) -> dict[str, Any]:
    """Lazily import a finished run once per API process and run identity."""

    with _HISTORY_IMPORT_LOCK:
        return _ensure_finished_history_locked(store, run_id)


def _ensure_finished_history_locked(store: Any, run_id: str) -> dict[str, Any]:
    """Import implementation protected by ``_HISTORY_IMPORT_LOCK``."""

    from api import main

    run = main._require_finished(run_id)
    if run.get("history_status") == "recorded" and run.get("history_commit"):
        generation, entities = main._restore_pinned_entities(run)
        return record_terminal_history(
            store=store,
            run_id=run_id,
            run_dir=Path(run["run_dir"]),
            generation=generation,
            entities=entities,
        )

    parent_id = run.get("parent")
    has_verified_restore_parent = (
        run.get("history_operation") == "restore"
        and isinstance(run.get("history_restore_from"), str)
        and run.get("history_expected_tip") == run.get("history_restore_from")
        and run.get("history_source_run") == parent_id
        and _restore_context_run_id(run) is not None
    )
    if isinstance(parent_id, str) and not has_verified_restore_parent:
        parent = store.get(parent_id)
        if parent is None or parent.get("status") != "finished":
            parent_projection = None
        else:
            parent_projection = ensure_finished_history(store, parent_id)
        if (
            parent_projection is None
            or parent_projection.get("history_status") != "recorded"
        ):
            projection = {
                "history_status": "unavailable",
                "history_requires_regeneration": False,
                "history_error_code": "parent_history_unavailable",
            }
            return _persist_lazy_projection(
                store,
                run_id,
                projection,
                reason="defer history import until parent history is recorded",
            )
        run = main._require_finished(run_id)

    generation, entities = main._restore_pinned_entities(run)
    projection = terminal_history_projection(
        store=store,
        run_id=run_id,
        run_dir=Path(run["run_dir"]),
        generation=generation,
        entities=entities,
    )
    return _persist_lazy_projection(
        store,
        run_id,
        projection,
        reason="record verified terminal generation in design history",
    )


def _history_context(run_id: str) -> tuple[Any, dict[str, Any], DesignHistoryRepository]:
    from api import main

    run = main._require_finished(run_id)
    try:
        projection = ensure_finished_history(main.STORE, run_id)
    except (GitUnavailableError, OSError, TimeoutError) as exc:
        raise _bounded_history_error(exc) from exc
    except DesignHistoryError as exc:
        raise _bounded_history_error(exc) from exc
    status = projection.get("history_status")
    if status != "recorded":
        code = projection.get("history_error_code")
        if status == "conflict":
            raise HTTPException(409, {"code": code, **projection})
        if code == "integrity_error":
            raise HTTPException(409, {"code": code})
        raise HTTPException(503, {"code": code or "history_unavailable"})
    try:
        repository = _repository(main.STORE, projection["history_project"])
    except (GitUnavailableError, OSError, TimeoutError) as exc:
        raise _bounded_history_error(exc) from exc
    except DesignHistoryError as exc:
        raise _bounded_history_error(exc) from exc
    projected_run = {**run, **projection}
    projected_run["generation"] = run.get("generation")
    return main, projected_run, repository


def _bounded_history_error(exc: BaseException) -> HTTPException:
    """Map internal Git/storage failures without returning command diagnostics."""

    if isinstance(exc, GitUnavailableError):
        return HTTPException(
            503,
            {
                "code": "git_unavailable",
                "message": "verified design history is temporarily unavailable",
            },
        )
    if isinstance(exc, (OSError, TimeoutError)):
        return HTTPException(
            503,
            {
                "code": "history_storage_unavailable",
                "message": "verified design history storage is temporarily unavailable",
            },
        )
    return HTTPException(
        409,
        {
            "code": "history_integrity_error",
            "message": "verified design history could not complete the requested operation",
        },
    )


def _commit_payload(commit: Any) -> dict[str, Any]:
    return asdict(commit)


def _history_identity(
    *,
    run_id: str,
    repository: DesignHistoryRepository,
) -> dict[str, str]:
    return {
        "run_id": run_id,
        "project": repository.project_id,
        "object_format": repository.object_format,
    }


_MAX_PUBLIC_HISTORY_ITEMS = 1024
_MAX_PUBLIC_HISTORY_FIELDS = 4096
_MAX_PUBLIC_SEMANTIC_PATH_BYTES = 1024
_PUBLIC_SEMANTIC_PATH = re.compile(
    r"[A-Za-z_][A-Za-z0-9_-]*"
    r"(?:(?:\.[A-Za-z0-9_][A-Za-z0-9_-]*)|(?:\[(?:0|[1-9][0-9]{0,8})\]))*"
)


def _public_semantic_history_path(main: Any, value: Any) -> str:
    """Preserve one bounded semantic field path, never a filesystem path."""

    if (
        not isinstance(value, str)
        or not value
        or len(value.encode("utf-8")) > _MAX_PUBLIC_SEMANTIC_PATH_BYTES
        or _PUBLIC_SEMANTIC_PATH.fullmatch(value) is None
        or any(ord(character) < 32 or 127 <= ord(character) <= 159 for character in value)
        or main._safe_public_text(value) != value
    ):
        return "redacted"
    return value


def _public_history_state_diff(main: Any, value: Any) -> dict[str, Any]:
    """Project the closed semantic-diff shape while retaining its field paths."""

    if not isinstance(value, Mapping) or set(value) != {"added", "removed", "changed"}:
        raise HistoryIntegrityError("history comparison has an invalid state diff")
    added = value["added"]
    removed = value["removed"]
    changed = value["changed"]
    if (
        not isinstance(added, list)
        or not isinstance(removed, list)
        or not isinstance(changed, list)
        or len(added) > _MAX_PUBLIC_HISTORY_ITEMS
        or len(removed) > _MAX_PUBLIC_HISTORY_ITEMS
        or len(changed) > _MAX_PUBLIC_HISTORY_ITEMS
        or not all(isinstance(item, str) for item in [*added, *removed])
    ):
        raise HistoryIntegrityError("history comparison exceeds its state diff bounds")

    public_changes: list[dict[str, Any]] = []
    for change in changed:
        if not isinstance(change, Mapping) or set(change) != {"id", "fields"}:
            raise HistoryIntegrityError("history comparison has an invalid entity change")
        entity_id = change["id"]
        fields = change["fields"]
        if (
            not isinstance(entity_id, str)
            or not isinstance(fields, list)
            or len(fields) > _MAX_PUBLIC_HISTORY_FIELDS
        ):
            raise HistoryIntegrityError("history comparison has an invalid field change set")
        public_fields: list[dict[str, Any]] = []
        for field in fields:
            if not isinstance(field, Mapping) or set(field) != {"path", "old", "new"}:
                raise HistoryIntegrityError("history comparison has an invalid field change")
            public_fields.append(
                {
                    "path": _public_semantic_history_path(main, field["path"]),
                    "old": main._safe_public_value(field["old"]),
                    "new": main._safe_public_value(field["new"]),
                }
            )
        public_changes.append(
            {
                "id": main._safe_public_value(entity_id),
                "fields": public_fields,
            }
        )
    return {
        "added": main._safe_public_value(added),
        "removed": main._safe_public_value(removed),
        "changed": public_changes,
    }


def _safe_history_comparison(main: Any, value: Mapping[str, Any]) -> dict[str, Any]:
    """Scrub a comparison without confusing semantic paths with local paths."""

    remainder = dict(value)
    authored = remainder.pop("authored", None)
    derived = remainder.pop("derived", None)
    public = main._safe_public_value(remainder)
    if not isinstance(public, dict):
        raise HistoryIntegrityError("history comparison projection is invalid")
    public["authored"] = _public_history_state_diff(main, authored)
    public["derived"] = _public_history_state_diff(main, derived)
    return public


def _safe_history_merge_preview(main: Any, value: Mapping[str, Any]) -> dict[str, Any]:
    """Scrub a merge preview while retaining bounded semantic conflict paths."""

    remainder = dict(value)
    conflicts = remainder.pop("conflicts", None)
    if not isinstance(conflicts, list) or len(conflicts) > _MAX_PUBLIC_HISTORY_ITEMS:
        raise HistoryIntegrityError("history merge preview has invalid conflicts")
    public = main._safe_public_value(remainder)
    if not isinstance(public, dict):
        raise HistoryIntegrityError("history merge preview projection is invalid")
    public_conflicts: list[dict[str, Any]] = []
    expected = {"entity_id", "path", "reason", "base", "ours", "theirs"}
    for conflict in conflicts:
        if not isinstance(conflict, Mapping) or set(conflict) != expected:
            raise HistoryIntegrityError("history merge preview has an invalid conflict")
        if not isinstance(conflict["entity_id"], str) or not isinstance(
            conflict["reason"], str
        ):
            raise HistoryIntegrityError("history merge preview conflict identity is invalid")
        public_conflicts.append(
            {
                "entity_id": main._safe_public_value(conflict["entity_id"]),
                "path": _public_semantic_history_path(main, conflict["path"]),
                "reason": main._safe_public_value(conflict["reason"]),
                "base": main._safe_public_value(conflict["base"]),
                "ours": main._safe_public_value(conflict["ours"]),
                "theirs": main._safe_public_value(conflict["theirs"]),
            }
        )
    public["conflicts"] = public_conflicts
    return public


def _safe_history_commit_detail(main: Any, value: Mapping[str, Any]) -> dict[str, Any]:
    """Scrub commit detail while retaining only validated relative input paths."""

    pointers = value.get("input_artifact_pointers")
    if not isinstance(pointers, list) or len(pointers) > _MAX_PUBLIC_HISTORY_ITEMS:
        raise HistoryIntegrityError("history commit has invalid input pointers")
    public = main._safe_public_value(value)
    if not isinstance(public, dict):
        raise HistoryIntegrityError("history commit projection is invalid")
    public_pointers: list[dict[str, Any]] = []
    for pointer in pointers:
        if not isinstance(pointer, Mapping):
            raise HistoryIntegrityError("history commit has an invalid input pointer")
        path = pointer.get("path")
        if (
            not isinstance(path, str)
            or len(path.encode("utf-8")) > 512
            or not path.startswith("inputs/")
            or path.count("/") != 1
            or path.removeprefix("inputs/") in {"", ".", ".."}
            or "\\" in path
            or any(
                ord(character) < 32 or 127 <= ord(character) <= 159
                for character in path
            )
            or main._safe_public_text(path) != path
        ):
            raise HistoryIntegrityError("history commit has an unsafe input pointer path")
        public_pointer = main._safe_public_value(pointer)
        if not isinstance(public_pointer, dict):
            raise HistoryIntegrityError("history commit input pointer projection is invalid")
        public_pointer["path"] = path
        public_pointers.append(public_pointer)
    public["input_artifact_pointers"] = public_pointers
    return public


def _resolve_history_selector(
    repository: DesignHistoryRepository,
    *,
    kind: HistorySelectorKind,
    value: str,
) -> str:
    if kind == "branch":
        tip = repository.tip(value)
        if tip is None:
            raise KeyError("unknown design branch")
        return tip
    snapshot = repository.checkout_oid(value)
    return snapshot.oid


def _bounded_history_run_id(value: Any) -> str | None:
    if (
        isinstance(value, str)
        and 1 <= len(value) <= 128
        and value not in {".", ".."}
        and all(character.isascii() and (character.isalnum() or character in "-_") for character in value)
    ):
        return value
    return None


def _restore_context_run_id(record: Mapping[str, Any]) -> str | None:
    """Read new restore context, with the exact pre-context legacy fallback."""

    explicit = _bounded_history_run_id(record.get("history_context_run"))
    if explicit is not None:
        return explicit
    if (
        record.get("history_context_run") is not None
        or record.get("history_operation") != "restore"
    ):
        return None
    source = _bounded_history_run_id(record.get("history_source_run"))
    if source is None or record.get("parent") != source:
        return None
    # Before context_run existed, restore admission required the URL run and
    # selected commit source to be this same run. Preserve only that narrower
    # durable contract; newer arbitrary-source records always persist context.
    return source


def _recorded_source_run_id(snapshot: Any) -> str | None:
    metadata = snapshot.manifest.get("metadata", {})
    value = metadata.get("source_run_id") if isinstance(metadata, Mapping) else None
    return _bounded_history_run_id(value)


def _pointer_with_availability(
    pointer: Mapping[str, Any],
    *,
    backing_run_retained: bool,
) -> dict[str, Any]:
    return {
        **pointer,
        "availability": {
            "bytes_in_history": False,
            "local_backing_state": (
                "retained_unverified" if backing_run_retained else "unavailable"
            ),
        },
    }


def _commit_detail_payload(
    main: Any,
    *,
    run_id: str,
    repository: DesignHistoryRepository,
    snapshot: Any,
) -> dict[str, Any]:
    source_run_id = _recorded_source_run_id(snapshot)
    source_run = main.STORE.get(source_run_id) if source_run_id is not None else None
    backing_run_retained = bool(
        source_run is not None
        and source_run.get("status") == "finished"
        and source_run.get("generation") == snapshot.manifest.get("source_generation")
        and source_run.get("history_project") == repository.project_id
        and source_run.get("history_commit") == snapshot.oid
        and isinstance(source_run.get("run_dir"), str)
    )
    authored_entities = [
        entity.model_dump(mode="json") for entity in snapshot.authored_entities
    ]
    derived_entities = [
        entity.model_dump(mode="json") for entity in snapshot.derived_entities
    ]
    artifact_pointers = [
        _pointer_with_availability(
            pointer,
            backing_run_retained=backing_run_retained,
        )
        for pointer in snapshot.manifest.get("artifact_pointers", [])
    ]
    input_pointers = [
        _pointer_with_availability(
            pointer,
            backing_run_retained=backing_run_retained,
        )
        for pointer in snapshot.manifest.get("input_artifact_pointers", [])
    ]
    return {
        **_history_identity(run_id=run_id, repository=repository),
        "commit": snapshot.oid,
        "parents": list(snapshot.parents),
        "operation": snapshot.manifest["operation"],
        "created_at": snapshot.manifest["created_at"],
        "actor": snapshot.manifest["actor"],
        "source_run_id": source_run_id,
        "source_generation": snapshot.manifest.get("source_generation"),
        "source_state_hash": snapshot.manifest.get("source_state_hash"),
        "authored_state_sha256": snapshot.manifest["authored_state_sha256"],
        "entity_count": len(snapshot.entities),
        "authored_entity_ids": [entity["id"] for entity in authored_entities],
        "authored_entities": authored_entities,
        "derived_entity_ids": [entity["id"] for entity in derived_entities],
        "derived_entities": derived_entities,
        "artifact_pointers": artifact_pointers,
        "unsealed_artifact_ids": snapshot.manifest.get("unsealed_artifact_ids", []),
        "input_artifact_pointers": input_pointers,
        "invalidated_entities": snapshot.manifest.get("invalidated_entities", []),
        "byte_availability": {
            "artifact_bytes_in_history": False,
            "input_bytes_in_history": False,
            "local_backing_state": (
                "retained_unverified" if backing_run_retained else "unavailable"
            ),
        },
        "metadata": snapshot.manifest.get("metadata", {}),
    }


def _restore_source_mismatch() -> HTTPException:
    return HTTPException(
        409,
        {
            "code": "restore_source_mismatch",
            "message": "selected history commit has no usable source provenance",
        },
    )


def _snapshot_source_state_hash(snapshot: Any) -> str:
    """Recompute the declared canonical StateStore design hash in memory."""

    digest = hashlib.sha256()
    for entity in sorted(snapshot.entities, key=lambda item: item.id):
        if entity.id.startswith(("ver-", "dirty-", "vr-", "run-")):
            continue
        payload = json.dumps(
            entity.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
        digest.update(f"{entity.id}.json".encode("utf-8"))
        digest.update(b"\0")
        digest.update(payload)
        digest.update(b"\0")
    return "sha256:" + digest.hexdigest()


def _resolve_restore_source(
    main: Any,
    repository: DesignHistoryRepository,
    snapshot: Any,
) -> tuple[str, str, dict | None, Project]:
    """Resolve source identity from a verified commit, never from the URL run."""

    source_run_id = _recorded_source_run_id(snapshot)
    source_generation = snapshot.manifest.get("source_generation")
    if (
        source_run_id is None
        or not isinstance(source_generation, str)
        or snapshot.manifest.get("source_state_hash")
        != _snapshot_source_state_hash(snapshot)
    ):
        raise _restore_source_mismatch()
    try:
        project = _project_from_entities(snapshot.authored_entities)
        _require_terminal_run_binding(
            snapshot.entities,
            run_id=source_run_id,
            project_id=repository.project_id,
            generation=source_generation,
        )
    except HistoryIntegrityError as exc:
        raise _restore_source_mismatch() from exc
    if project.id != repository.project_id:
        raise _restore_source_mismatch()

    source_run = main.STORE.get(source_run_id)
    if source_run is not None and (
        source_run.get("status") != "finished"
        or source_run.get("generation") != source_generation
        or source_run.get("history_status") != "recorded"
        or source_run.get("history_project") != repository.project_id
        or source_run.get("history_object_format") != repository.object_format
        or source_run.get("history_commit") != snapshot.oid
        or source_run.get("history_authored_state_sha256")
        != snapshot.manifest.get("authored_state_sha256")
    ):
        # A local run ID collision cannot lend authority to a different commit.
        raise _restore_source_mismatch()
    return source_run_id, source_generation, source_run, project


def _restore_execution_policy(
    source_run: Mapping[str, Any] | None,
    project: Project,
) -> tuple[str, str, list[str]]:
    """Return bounded regeneration policy without borrowing the URL run."""

    if source_run is None:
        # Git integrity proves bytes, not who authored or hosted them. A fetched
        # unsigned commit may select a trusted built-in generator, but it cannot
        # self-promote the resulting evidence to a locally admitted proven tier.
        return project.job_class, "mockup", []

    example = source_run.get("example")
    tier = source_run.get("tier", "proven")
    assumptions = source_run.get("assumptions", [])
    if (
        not isinstance(example, str)
        or not example
        or len(example.encode("utf-8")) > 256
        or any(ord(character) < 32 for character in example)
        or tier not in {"proven", "mockup"}
        or not isinstance(assumptions, list)
        or len(assumptions) > 256
        or any(
            not isinstance(assumption, str)
            or len(assumption.encode("utf-8")) > 4096
            or any(
                ord(character) < 32 and character not in "\n\t"
                for character in assumption
            )
            for assumption in assumptions
        )
    ):
        raise _restore_source_mismatch()
    return example, tier, list(assumptions)


def _resolve_restore_backing(
    main: Any,
    repository: DesignHistoryRepository,
    snapshot: Any,
) -> tuple[str | None, dict | None]:
    from design_state import InputArtifact

    selected_inputs = {
        entity.id: entity.model_dump(mode="json")
        for entity in snapshot.authored_entities
        if isinstance(entity, InputArtifact)
    }
    if not selected_inputs:
        return None, None

    metadata = snapshot.manifest.get("metadata", {})
    backing_run_id = metadata.get("source_run_id") if isinstance(metadata, dict) else None
    backing_run = main.STORE.get(backing_run_id) if isinstance(backing_run_id, str) else None
    if (
        backing_run is None
        or backing_run.get("status") != "finished"
        or backing_run.get("generation") != snapshot.manifest.get("source_generation")
        or backing_run.get("history_status") != "recorded"
        or backing_run.get("history_project") != repository.project_id
        or backing_run.get("history_object_format") != repository.object_format
        or backing_run.get("history_commit") != snapshot.oid
        or not backing_run.get("run_dir")
    ):
        raise HTTPException(
            409,
            {
                "code": "restore_backing_run_unavailable",
                "message": (
                    "historical authored state is intact but its content-bound input "
                    "bytes are unavailable"
                ),
            },
        )
    _generation, backing_entities = main._restore_pinned_entities(backing_run)
    backing_inputs = {
        entity.id: entity.model_dump(mode="json")
        for entity in backing_entities
        if isinstance(entity, InputArtifact)
    }
    if backing_inputs != selected_inputs:
        raise HTTPException(
            409,
            {
                "code": "restore_input_mismatch",
                "message": "historical input provenance does not match its backing run",
            },
        )
    # Restore admission must prove that the retained paths still resolve to
    # ordinary files and that every byte still matches its persisted SHA-256.
    # The worker repeats the check while materializing to close the later race.
    main._verified_input_contents(backing_run, backing_entities)
    return backing_run_id, backing_run


def _restore_submission_payload(main: Any, run_id: str) -> dict[str, Any]:
    """Reconstruct the stable 202 payload from one durable restore record."""

    record = main.STORE.get(run_id)
    if record is None:
        raise HTTPException(
            503,
            {
                "code": "restore_submission_unavailable",
                "message": "the admitted restore could not be read safely",
            },
        )
    source_run_id = _bounded_history_run_id(
        record.get("history_source_run", record.get("parent"))
    )
    context_run_id = _restore_context_run_id(record)
    source_commit = record.get("history_restore_from")
    branch = record.get("history_branch")
    project = record.get("history_project")
    object_format = record.get("history_object_format")
    if not all(
        isinstance(value, str)
        for value in (
            source_run_id,
            context_run_id,
            source_commit,
            branch,
            project,
            object_format,
        )
    ):
        raise HTTPException(
            503,
            {
                "code": "restore_submission_unavailable",
                "message": "the admitted restore could not be read safely",
            },
        )
    return main._safe_public_value(
        {
            "run_id": run_id,
            "context_run": context_run_id,
            "source_run": source_run_id,
            "source_commit": source_commit,
            "branch": branch,
            "project": project,
            "object_format": object_format,
            "requires_regeneration": True,
        }
    )


@router.get("/runs/{run_id}/history")
def get_history(run_id: str):
    main, run, repository = _history_context(run_id)
    current = run
    try:
        branches = repository.branches()
    except (GitUnavailableError, OSError, TimeoutError) as exc:
        raise _bounded_history_error(exc) from exc
    except DesignHistoryError as exc:
        raise _bounded_history_error(exc) from exc
    return main._safe_public_value(
        {
            "run_id": run_id,
            "project": current["history_project"],
            "generation": current["generation"],
            "active_branch": current["history_branch"],
            "active_commit": current["history_commit"],
            "authored_state_sha256": current["history_authored_state_sha256"],
            "object_format": repository.object_format,
            "oid_length": repository.oid_length,
            "sha256_enabled": repository.capabilities.sha256_enabled,
            "branches": [asdict(branch) for branch in branches],
        }
    )


@router.get("/runs/{run_id}/history/log")
def get_history_log(
    run_id: str,
    branch: str = Query(default="main", min_length=1, max_length=255),
    limit: int = Query(default=50, ge=1, le=200),
):
    main, _run, repository = _history_context(run_id)
    try:
        commits = repository.log(branch, limit=limit)
    except InvalidHistoryInput as exc:
        raise HTTPException(400, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, "unknown design branch") from exc
    except (GitUnavailableError, OSError, TimeoutError) as exc:
        raise _bounded_history_error(exc) from exc
    except DesignHistoryError as exc:
        raise _bounded_history_error(exc) from exc
    return main._safe_public_value(
        {
            **_history_identity(run_id=run_id, repository=repository),
            "branch": branch,
            "commits": [_commit_payload(commit) for commit in commits],
        }
    )


@router.post("/runs/{run_id}/history/branches", status_code=201)
def create_history_branch(run_id: str, body: CreateHistoryBranchRequest):
    main, run, repository = _history_context(run_id)
    current = run
    from_oid = body.from_commit or current["history_commit"]
    try:
        branch = repository.create_branch(body.name, from_oid=from_oid)
    except InvalidHistoryInput as exc:
        raise HTTPException(400, str(exc)) from exc
    except RefConflictError as exc:
        raise HTTPException(
            409,
            {
                "code": "branch_exists",
                "branch": exc.branch,
                "actual_tip": exc.actual_oid,
            },
        ) from exc
    except (GitUnavailableError, OSError, TimeoutError) as exc:
        raise _bounded_history_error(exc) from exc
    except DesignHistoryError as exc:
        raise _bounded_history_error(exc) from exc
    return main._safe_public_value(
        {
            **_history_identity(run_id=run_id, repository=repository),
            **asdict(branch),
        }
    )


@router.get("/runs/{run_id}/history/compare")
def compare_history(
    run_id: str,
    base: str = Query(min_length=1, max_length=255),
    head: str = Query(min_length=1, max_length=255),
    base_kind: HistorySelectorKind = Query(default="branch"),
    head_kind: HistorySelectorKind = Query(default="branch"),
):
    main, _run, repository = _history_context(run_id)
    try:
        base_oid = _resolve_history_selector(repository, kind=base_kind, value=base)
        head_oid = _resolve_history_selector(repository, kind=head_kind, value=head)
        comparison = repository.compare_oids(base_oid, head_oid)
        public = _safe_history_comparison(
            main,
            {
                **_history_identity(run_id=run_id, repository=repository),
                "base_selector": {"kind": base_kind, "value": base},
                "head_selector": {"kind": head_kind, "value": head},
                **comparison,
            },
        )
    except InvalidHistoryInput as exc:
        raise HTTPException(400, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, "unknown design selector") from exc
    except (GitUnavailableError, OSError, TimeoutError) as exc:
        raise _bounded_history_error(exc) from exc
    except DesignHistoryError as exc:
        raise _bounded_history_error(exc) from exc
    return public


@router.post("/runs/{run_id}/history/merge-preview")
def preview_history_merge(run_id: str, body: MergePreviewRequest):
    main, _run, repository = _history_context(run_id)
    try:
        ours_oid = _resolve_history_selector(
            repository,
            kind=body.ours_kind,
            value=body.ours,
        )
        theirs_oid = _resolve_history_selector(
            repository,
            kind=body.theirs_kind,
            value=body.theirs,
        )
        preview = repository.preview_merge_oids(ours_oid, theirs_oid)
        public = _safe_history_merge_preview(
            main,
            {
                **_history_identity(run_id=run_id, repository=repository),
                "ours_selector": {"kind": body.ours_kind, "value": body.ours},
                "theirs_selector": {"kind": body.theirs_kind, "value": body.theirs},
                "base_commit": preview.base_oid,
                "ours_commit": preview.ours_oid,
                "theirs_commit": preview.theirs_oid,
                "clean": preview.clean,
                "conflicts": [conflict.as_dict() for conflict in preview.conflicts],
                "merged_entity_ids": [entity.id for entity in preview.merged_entities],
                "authored_state_sha256": preview.authored_state_sha256,
                "invalidated_entities": list(preview.invalidated_entities),
                "requires_regeneration": True,
            },
        )
    except InvalidHistoryInput as exc:
        raise HTTPException(400, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, "unknown design selector") from exc
    except (GitUnavailableError, OSError, TimeoutError) as exc:
        raise _bounded_history_error(exc) from exc
    except DesignHistoryError as exc:
        raise _bounded_history_error(exc) from exc
    return public


@router.get("/runs/{run_id}/history/commits/{commit_oid}")
def get_history_commit(run_id: str, commit_oid: str):
    main, _run, repository = _history_context(run_id)
    try:
        snapshot = repository.checkout_oid(commit_oid)
        public = _safe_history_commit_detail(
            main,
            _commit_detail_payload(
                main,
                run_id=run_id,
                repository=repository,
                snapshot=snapshot,
            ),
        )
    except InvalidHistoryInput as exc:
        raise HTTPException(400, str(exc)) from exc
    except (GitUnavailableError, OSError, TimeoutError) as exc:
        raise _bounded_history_error(exc) from exc
    except DesignHistoryError as exc:
        raise _bounded_history_error(exc) from exc
    return public


@router.post("/runs/{run_id}/history/restore", status_code=202)
def restore_history(
    run_id: str,
    body: RestoreHistoryRequest,
    request: Request,
):
    """Verify a historical commit, then recompute it on a fresh named branch."""

    from api import main

    replay = main._existing_job_submission(request)
    if isinstance(replay, Response):
        return replay
    if replay is not None:
        return _restore_submission_payload(main, replay.run_id)

    _main_module, _context_run, repository = _history_context(run_id)
    context_run_id = _bounded_history_run_id(run_id)
    if context_run_id is None:
        raise HTTPException(
            409,
            {
                "code": "invalid_identity",
                "message": "restore context run identity is invalid",
            },
        )
    try:
        branch = validate_branch_name(body.branch)
        snapshot = repository.checkout_oid(body.commit)
        existing_tip = repository.tip(branch)
    except InvalidHistoryInput as exc:
        raise HTTPException(400, str(exc)) from exc
    except (GitUnavailableError, OSError, TimeoutError) as exc:
        raise _bounded_history_error(exc) from exc
    except DesignHistoryError as exc:
        raise _bounded_history_error(exc) from exc
    source_run_id, source_generation, source_run, source_project = (
        _resolve_restore_source(main, repository, snapshot)
    )
    example, tier, assumptions = _restore_execution_policy(source_run, source_project)
    if existing_tip is not None:
        replay = main._existing_job_submission(request)
        if isinstance(replay, Response):
            return replay
        if replay is not None:
            return _restore_submission_payload(main, replay.run_id)
        raise HTTPException(409, {"code": "branch_exists", "branch": branch})

    new_id = main.uuid.uuid4().hex[:12]
    backing_run_id, _backing_run = _resolve_restore_backing(
        main,
        repository,
        snapshot,
    )

    submission = main._submit_job(
        request,
        run_id=new_id,
        record={
            "example": example,
            "parent": source_run_id,
            "parent_generation": source_generation,
            "inject_break": False,
            "intake_kind": "history_restore",
            "run_dir": str(main.STORE.path.parent / f"api-{new_id}"),
            "history_project": repository.project_id,
            "history_object_format": repository.object_format,
            "history_branch": branch,
            "history_expected_tip": snapshot.oid,
            "history_create_branch": True,
            "history_operation": "restore",
            "history_restore_from": snapshot.oid,
            "history_source_run": source_run_id,
            "history_context_run": context_run_id,
            "history_backing_run": backing_run_id,
            "tier": tier,
            "assumptions": assumptions,
        },
        target=_execute_history_restore,
        args=(new_id, repository.project_id, snapshot.oid, branch, backing_run_id),
    )
    if isinstance(submission, Response):
        return submission
    return _restore_submission_payload(main, submission.run_id)


def _execute_history_restore(
    run_id: str,
    project_id: str,
    commit_oid: str,
    branch: str,
    backing_run_id: str | None,
) -> None:
    """Worker target for immutable checkout followed by fresh product generation."""

    from agent_orchestrator.mechanical_state import joint_stacks_from_state
    from assembly_composer import TieredDesignRunController
    from design_state import InputArtifact, check_integrity

    from api import main
    from api.iterate import _materialize_inputs

    try:
        repository = _repository(main.STORE, project_id)
        snapshot = repository.checkout_oid(commit_oid)
        record = main.STORE.get(run_id) or {}
        source_run_id, source_generation, _source_run, source_project = (
            _resolve_restore_source(main, repository, snapshot)
        )
        if (
            source_project.id != project_id
            or record.get("history_source_run") != source_run_id
            or record.get("parent") != source_run_id
            or record.get("parent_generation") != source_generation
            or record.get("history_restore_from") != snapshot.oid
            or _restore_context_run_id(record) is None
        ):
            raise HistoryIntegrityError(
                "restore submission provenance changed before execution"
            )
        resolved_backing_run_id, resolved_backing_run = _resolve_restore_backing(
            main,
            repository,
            snapshot,
        )
        if resolved_backing_run_id != backing_run_id:
            raise HistoryIntegrityError(
                "restore backing provenance changed before execution"
            )
        entities = list(snapshot.authored_entities)
        project = _project_from_entities(entities)
        if project.id != project_id:
            raise HistoryIntegrityError("restore commit belongs to another project")
        integrity_errors = [
            issue for issue in check_integrity(entities) if issue.get("severity") == "error"
        ]
        if integrity_errors:
            raise HistoryIntegrityError(
                f"restore authored state has {len(integrity_errors)} integrity error(s)"
            )

        child_root = main.STORE.path.parent / f"api-{run_id}"
        input_entities = [entity for entity in entities if isinstance(entity, InputArtifact)]
        if input_entities:
            if backing_run_id is None or resolved_backing_run is None:
                raise HistoryIntegrityError("restore backing run is unavailable")
            backing_run = resolved_backing_run
            if not backing_run.get("run_dir"):
                raise HistoryIntegrityError("restore backing run is unavailable")
            _generation, backing_entities = main._restore_pinned_entities(backing_run)
            backing_inputs = {
                entity.id: entity.model_dump(mode="json")
                for entity in backing_entities
                if isinstance(entity, InputArtifact)
            }
            selected_inputs = {
                entity.id: entity.model_dump(mode="json") for entity in input_entities
            }
            if backing_inputs != selected_inputs:
                raise HistoryIntegrityError("restore input provenance changed before execution")
            _materialize_inputs(input_entities, Path(backing_run["run_dir"]), child_root)

        tier = record.get("tier", "proven")
        if tier not in {"proven", "mockup"}:
            raise HistoryIntegrityError("restore validation tier is invalid")
        controller = TieredDesignRunController(
            run_id=f"run-{run_id}",
            project_id=project.id,
            entities=entities,
            out_dir=child_root,
            joint_stacks=joint_stacks_from_state(entities),
            checkpoint_callback=main._checkpoint_projection(run_id, child_root),
            validation_tier=tier,
            validation_assumptions=record.get("assumptions", []),
        )
        controller.run.trigger.update(
            {
                "kind": "history_restore",
                "history_commit": snapshot.oid,
                "history_object_format": repository.object_format,
                "history_operation": "restore",
            }
        )
        result = controller.execute()
        main._record_run_result(run_id, result)
    except Exception as exc:
        main._update_job(run_id, status="error", error=f"{type(exc).__name__}: {exc}")
