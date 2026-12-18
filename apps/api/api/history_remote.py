"""Typed API resources for explicit remote design-history synchronization."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from typing import Any, Mapping

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from design_state import (
    MAX_INFLIGHT_REMOTE_OPERATIONS,
    DesignHistoryError,
    DesignHistoryRepository,
    GitUnavailableError,
    HistoryIntegrityError,
    InvalidHistoryInput,
    RemoteHistoryError,
    RemoteHistoryManager,
    RemoteOperationStore,
)

from api.history import (
    _bounded_history_error,
    _history_context,
    _safe_history_comparison,
    _safe_history_merge_preview,
)


router = APIRouter(tags=["design-history-remotes"])


class _ClosedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmptyRemoteRequest(_ClosedRequest):
    pass


class _RemoteOperationRequest(_ClosedRequest):
    idempotency_key: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$",
    )


class ConfigureRemoteRequest(_ClosedRequest):
    name: str = Field(min_length=1, max_length=32)
    url: str = Field(min_length=1, max_length=4096)
    expected_revision: int | None = Field(default=None, ge=1, le=2**63 - 1)


class RemoveRemoteRequest(_ClosedRequest):
    expected_revision: int = Field(ge=1, le=2**63 - 1)


class FetchRemoteRequest(_RemoteOperationRequest):
    branch: str | None = Field(default=None, min_length=1, max_length=255)
    prune: bool = False
    expected_remote_revision: int = Field(ge=1, le=2**63 - 1)


class PublishRemoteRequest(_RemoteOperationRequest):
    branch: str = Field(min_length=1, max_length=255)
    expected_local_tip: str = Field(min_length=40, max_length=64)
    expected_remote_revision: int = Field(ge=1, le=2**63 - 1)


class PushRemoteRequest(_RemoteOperationRequest):
    branch: str = Field(min_length=1, max_length=255)
    expected_local_tip: str = Field(min_length=40, max_length=64)
    expected_remote_tip: str = Field(min_length=40, max_length=64)
    expected_remote_revision: int = Field(ge=1, le=2**63 - 1)


class PullRemoteRequest(_RemoteOperationRequest):
    branch: str = Field(min_length=1, max_length=255)
    expected_local_tip: str = Field(min_length=40, max_length=64)
    expected_remote_revision: int = Field(ge=1, le=2**63 - 1)


class CreateLocalFromRemoteRequest(_ClosedRequest):
    remote_branch: str = Field(min_length=1, max_length=255)
    local_branch: str = Field(min_length=1, max_length=255)
    expected_remote_tip: str = Field(min_length=40, max_length=64)


class RemoteMergePreviewRequest(_ClosedRequest):
    local_branch: str = Field(min_length=1, max_length=255)
    remote_branch: str = Field(min_length=1, max_length=255)


def _remote_http_error(exc: BaseException) -> HTTPException:
    if isinstance(exc, InvalidHistoryInput):
        return HTTPException(
            400,
            {"code": "invalid_configuration", "message": str(exc)[:240]},
        )
    if isinstance(exc, RemoteHistoryError):
        if exc.code == "remote_ref_missing":
            status = 404
        elif exc.code in {
            "authentication_required",
            "capability_unavailable",
            "remote_unreachable",
            "timeout",
        }:
            status = 503
        elif exc.code == "invalid_configuration":
            status = 400
        else:
            status = 409
        return HTTPException(status, exc.as_dict())
    if isinstance(exc, (GitUnavailableError, HistoryIntegrityError, DesignHistoryError)):
        return _bounded_history_error(exc)
    if isinstance(exc, (OSError, TimeoutError)):
        return _bounded_history_error(exc)
    return HTTPException(
        500,
        {
            "code": "remote_history_error",
            "message": "remote design history could not complete the requested operation",
        },
    )


class _RemoteOperationService:
    """One bounded process-local executor backed by per-project durable stores."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="lattice-remote-history"
        )
        self._lock = threading.RLock()
        self._stores: dict[str, RemoteOperationStore] = {}
        self._cancel: dict[tuple[str, str], threading.Event] = {}
        self._shutting_down = False

    def store(self, repository: DesignHistoryRepository) -> RemoteOperationStore:
        key = str(repository.root)
        with self._lock:
            store = self._stores.get(key)
            if store is not None:
                return store
            if len(self._stores) >= 64:
                active_roots = {root for root, _operation in self._cancel}
                removable = next(
                    (root for root in self._stores if root not in active_roots), None
                )
                if removable is not None:
                    self._stores.pop(removable, None)
            store = RemoteOperationStore(repository)
            store.recover_interrupted()
            self._stores[key] = store
            return store

    def start(
        self,
        *,
        repository: DesignHistoryRepository,
        run_id: str,
        action: str,
        remote: str,
        idempotency_key: str,
        branch: str | None = None,
        prune: bool = False,
        expected_remote_revision: int,
        expected_remote_tip: str | None = None,
        expected_local_tip: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        with self._lock:
            if self._shutting_down:
                raise RemoteHistoryError(
                    "interrupted", "remote operation service is shutting down"
                )
            store = self.store(repository)
            if store.get_by_idempotency_key(idempotency_key) is not None:
                record, replayed = store.create_idempotent(
                    idempotency_key=idempotency_key,
                    run_id=run_id,
                    action=action,
                    remote=remote,
                    branch=branch,
                    prune=prune,
                    expected_remote_revision=expected_remote_revision,
                    expected_remote_tip=expected_remote_tip,
                    expected_local_tip=expected_local_tip,
                )
                assert replayed
                return record, True
            if len(self._cancel) >= MAX_INFLIGHT_REMOTE_OPERATIONS:
                raise RemoteHistoryError(
                    "operation_conflict",
                    "remote operation capacity is currently full",
                )
            record, replayed = store.create_idempotent(
                idempotency_key=idempotency_key,
                run_id=run_id,
                action=action,
                remote=remote,
                branch=branch,
                prune=prune,
                expected_remote_revision=expected_remote_revision,
                expected_remote_tip=expected_remote_tip,
                expected_local_tip=expected_local_tip,
            )
            if replayed:
                return record, True
            key = (str(repository.root), record["id"])
            event = threading.Event()
            self._cancel[key] = event
            try:
                self._executor.submit(
                    self._run,
                    repository,
                    store,
                    record,
                    event,
                )
            except RuntimeError as exc:
                self._cancel.pop(key, None)
                store.fail(
                    record["id"],
                    RemoteHistoryError(
                        "interrupted", "remote operation could not be scheduled"
                    ),
                )
                raise RemoteHistoryError(
                    "interrupted", "remote operation could not be scheduled"
                ) from exc
        return record, False

    def _run(
        self,
        repository: DesignHistoryRepository,
        store: RemoteOperationStore,
        record: dict[str, Any],
        cancel_event: threading.Event,
    ) -> None:
        key = (str(repository.root), record["id"])
        try:
            active = store.mark_running(record["id"])
            if active["state"] != "running":
                return
            manager = RemoteHistoryManager(repository)
            request = active["request"]
            common = {
                "remote": active["remote"],
                "expected_remote_revision": request["expected_remote_revision"],
                "operation_id": active["id"],
                "cancel_event": cancel_event,
            }
            if active["action"] == "fetch":
                result = manager.fetch(
                    **common,
                    branch=request["branch"],
                    prune=request["prune"],
                )
            elif active["action"] == "publish":
                result = manager.publish(
                    **common,
                    branch=request["branch"],
                    expected_local_tip=request["expected_local_tip"],
                )
            elif active["action"] == "push":
                result = manager.push(
                    **common,
                    branch=request["branch"],
                    expected_local_tip=request["expected_local_tip"],
                    expected_remote_tip=request["expected_remote_tip"],
                )
            else:
                result = manager.pull(
                    **common,
                    branch=request["branch"],
                    expected_local_tip=request["expected_local_tip"],
                )
            store.succeed(active["id"], result)
        except RemoteHistoryError as exc:
            store.fail(record["id"], exc)
        except InvalidHistoryInput:
            store.fail(
                record["id"],
                RemoteHistoryError(
                    "invalid_configuration", "remote operation input is invalid"
                ),
            )
        except GitUnavailableError:
            store.fail(
                record["id"],
                RemoteHistoryError(
                    "capability_unavailable", "Git remote capability is unavailable"
                ),
            )
        except (HistoryIntegrityError, DesignHistoryError):
            store.fail(
                record["id"],
                RemoteHistoryError(
                    "verification_failed", "remote history verification failed"
                ),
            )
        except (OSError, TimeoutError):
            store.fail(
                record["id"],
                RemoteHistoryError(
                    "local_storage_failure", "remote operation storage failed"
                ),
            )
        except Exception:
            store.fail(
                record["id"],
                RemoteHistoryError(
                    "interrupted", "remote operation ended without a terminal result"
                ),
            )
        finally:
            with self._lock:
                self._cancel.pop(key, None)

    def cancel(
        self,
        repository: DesignHistoryRepository,
        operation_id: str,
    ) -> dict[str, Any]:
        key = (str(repository.root), operation_id)
        with self._lock:
            event = self._cancel.get(key)
        record = self.store(repository).request_cancel(operation_id)
        if event is not None:
            event.set()
        return record

    def shutdown(self, *, deadline_seconds: float) -> None:
        if not isinstance(deadline_seconds, (int, float)) or isinstance(
            deadline_seconds, bool
        ) or deadline_seconds <= 0:
            raise ValueError("remote operation shutdown deadline is invalid")
        deadline = time.monotonic() + float(deadline_seconds)
        with self._lock:
            self._shutting_down = True
            active = list(self._cancel.items())
            stores = dict(self._stores)
        for (root, operation_id), _event in active:
            store = stores.get(root)
            if store is None:
                continue
            try:
                store.request_cancel(operation_id)
            except (KeyError, DesignHistoryError, OSError):
                pass
        for _key, event in active:
            event.set()
        self._executor.shutdown(wait=False, cancel_futures=False)
        while time.monotonic() < deadline:
            with self._lock:
                if not self._cancel:
                    self._executor.shutdown(wait=True, cancel_futures=False)
                    return
            time.sleep(0.01)
        raise RuntimeError("remote history operations did not stop before shutdown")


_OPERATIONS = _RemoteOperationService()


def _context(run_id: str) -> tuple[Any, dict[str, Any], DesignHistoryRepository]:
    return _history_context(run_id)


def _manager(repository: DesignHistoryRepository) -> RemoteHistoryManager:
    try:
        return RemoteHistoryManager(repository)
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc


def _safe(main: Any, value: Any) -> Any:
    return main._safe_public_value(value)


def _public_operation(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: item
        for key, item in value.items()
        if key != "idempotency_key"
    }


def _bound_response(
    run_id: str,
    repository: DesignHistoryRepository,
    value: Mapping[str, Any],
) -> dict[str, Any]:
    payload = dict(value)
    if payload.get("run_id", run_id) != run_id:
        raise HistoryIntegrityError("remote response run identity is inconsistent")
    if payload.get("project_id", repository.project_id) != repository.project_id:
        raise HistoryIntegrityError("remote response project identity is inconsistent")
    return {
        "run_id": run_id,
        "project": repository.project_id,
        "object_format": repository.object_format,
        **payload,
    }


@router.get("/runs/{run_id}/history/remotes")
def list_history_remotes(run_id: str):
    main, _run, repository = _context(run_id)
    try:
        remotes = _manager(repository).list_remotes()
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    return _safe(
        main,
        _bound_response(
            run_id,
            repository,
            {"remotes": [asdict(remote) for remote in remotes]},
        ),
    )


@router.post("/runs/{run_id}/history/remotes/configure", status_code=201)
def configure_history_remote(run_id: str, body: ConfigureRemoteRequest):
    main, _run, repository = _context(run_id)
    try:
        remote = _manager(repository).configure_remote(
            name=body.name,
            url=body.url,
            expected_revision=body.expected_revision,
        )
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    return _safe(main, _bound_response(run_id, repository, asdict(remote)))


@router.post("/runs/{run_id}/history/remotes/{remote}/remove")
def remove_history_remote(run_id: str, remote: str, body: RemoveRemoteRequest):
    main, _run, repository = _context(run_id)
    try:
        _manager(repository).remove_remote(
            name=remote, expected_revision=body.expected_revision
        )
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    return _safe(
        main,
        _bound_response(
            run_id,
            repository,
            {"removed": True, "remote": remote},
        ),
    )


@router.get("/runs/{run_id}/history/remotes/{remote}/status")
def get_history_remote_status(
    run_id: str,
    remote: str,
    branch: str = Query(min_length=1, max_length=255),
):
    main, _run, repository = _context(run_id)
    try:
        status = _manager(repository).status(remote=remote, branch=branch)
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    return _safe(main, _bound_response(run_id, repository, asdict(status)))


@router.get("/runs/{run_id}/history/remotes/{remote}/branches")
def list_history_remote_branches(run_id: str, remote: str):
    main, _run, repository = _context(run_id)
    try:
        statuses = _manager(repository).statuses(remote=remote)
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    return _safe(
        main,
        _bound_response(
            run_id,
            repository,
            {
                "remote": remote,
                "branches": [asdict(status) for status in statuses],
            },
        ),
    )


def _start_operation(
    *,
    run_id: str,
    action: str,
    remote: str,
    response: Response,
    idempotency_key: str,
    branch: str | None = None,
    prune: bool = False,
    expected_remote_revision: int,
    expected_remote_tip: str | None = None,
    expected_local_tip: str | None = None,
):
    main, _run, repository = _context(run_id)
    try:
        operation, replayed = _OPERATIONS.start(
            repository=repository,
            run_id=run_id,
            action=action,
            remote=remote,
            idempotency_key=idempotency_key,
            branch=branch,
            prune=prune,
            expected_remote_revision=expected_remote_revision,
            expected_remote_tip=expected_remote_tip,
            expected_local_tip=expected_local_tip,
        )
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    response.headers["Location"] = (
        f"/runs/{run_id}/history/remote-operations/{operation['id']}"
    )
    response.headers["Idempotent-Replay"] = "true" if replayed else "false"
    return _safe(
        main,
        _bound_response(run_id, repository, _public_operation(operation)),
    )


@router.post("/runs/{run_id}/history/remotes/{remote}/fetch", status_code=202)
def start_history_remote_fetch(
    run_id: str,
    remote: str,
    body: FetchRemoteRequest,
    response: Response,
):
    return _start_operation(
        run_id=run_id,
        action="fetch",
        remote=remote,
        response=response,
        idempotency_key=body.idempotency_key,
        branch=body.branch,
        prune=body.prune,
        expected_remote_revision=body.expected_remote_revision,
    )


@router.post("/runs/{run_id}/history/remotes/{remote}/publish", status_code=202)
def start_history_remote_publish(
    run_id: str,
    remote: str,
    body: PublishRemoteRequest,
    response: Response,
):
    return _start_operation(
        run_id=run_id,
        action="publish",
        remote=remote,
        response=response,
        idempotency_key=body.idempotency_key,
        branch=body.branch,
        expected_local_tip=body.expected_local_tip,
        expected_remote_revision=body.expected_remote_revision,
    )


@router.post("/runs/{run_id}/history/remotes/{remote}/push", status_code=202)
def start_history_remote_push(
    run_id: str,
    remote: str,
    body: PushRemoteRequest,
    response: Response,
):
    return _start_operation(
        run_id=run_id,
        action="push",
        remote=remote,
        response=response,
        idempotency_key=body.idempotency_key,
        branch=body.branch,
        expected_local_tip=body.expected_local_tip,
        expected_remote_tip=body.expected_remote_tip,
        expected_remote_revision=body.expected_remote_revision,
    )


@router.post("/runs/{run_id}/history/remotes/{remote}/pull", status_code=202)
def start_history_remote_pull(
    run_id: str,
    remote: str,
    body: PullRemoteRequest,
    response: Response,
):
    return _start_operation(
        run_id=run_id,
        action="pull",
        remote=remote,
        response=response,
        idempotency_key=body.idempotency_key,
        branch=body.branch,
        expected_local_tip=body.expected_local_tip,
        expected_remote_revision=body.expected_remote_revision,
    )


@router.post("/runs/{run_id}/history/remotes/{remote}/create-local", status_code=201)
def create_local_history_branch_from_remote(
    run_id: str,
    remote: str,
    body: CreateLocalFromRemoteRequest,
):
    main, _run, repository = _context(run_id)
    try:
        branch = _manager(repository).create_local_branch_from_remote(
            remote=remote,
            remote_branch=body.remote_branch,
            local_branch=body.local_branch,
            expected_remote_tip=body.expected_remote_tip,
        )
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    return _safe(
        main,
        _bound_response(
            run_id,
            repository,
            {
                **asdict(branch),
                "remote": remote,
                "remote_branch": body.remote_branch,
            },
        ),
    )


@router.get("/runs/{run_id}/history/remotes/{remote}/compare")
def compare_history_remote(
    run_id: str,
    remote: str,
    local_branch: str = Query(min_length=1, max_length=255),
    remote_branch: str = Query(min_length=1, max_length=255),
):
    main, _run, repository = _context(run_id)
    try:
        comparison = _manager(repository).compare_remote(
            local_branch=local_branch,
            remote=remote,
            remote_branch=remote_branch,
        )
        public = _safe_history_comparison(
            main,
            _bound_response(
                run_id,
                repository,
                {
                    **comparison,
                    "remote": remote,
                    "local_branch": local_branch,
                    "remote_branch": remote_branch,
                },
            ),
        )
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    return public


@router.post("/runs/{run_id}/history/remotes/{remote}/merge-preview")
def preview_history_remote_merge(
    run_id: str,
    remote: str,
    body: RemoteMergePreviewRequest,
):
    main, _run, repository = _context(run_id)
    try:
        preview = _manager(repository).preview_remote_merge(
            local_branch=body.local_branch,
            remote=remote,
            remote_branch=body.remote_branch,
        )
        public = _safe_history_merge_preview(
            main,
            _bound_response(
                run_id,
                repository,
                {
                    "base_commit": preview.base_oid,
                    "ours_commit": preview.ours_oid,
                    "theirs_commit": preview.theirs_oid,
                    "clean": preview.clean,
                    "conflicts": [conflict.as_dict() for conflict in preview.conflicts],
                    "merged_entity_ids": [entity.id for entity in preview.merged_entities],
                    "authored_state_sha256": preview.authored_state_sha256,
                    "invalidated_entities": list(preview.invalidated_entities),
                    "requires_regeneration": True,
                    "remote": remote,
                    "local_branch": body.local_branch,
                    "remote_branch": body.remote_branch,
                },
            ),
        )
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    return public


@router.get("/runs/{run_id}/history/remote-operations")
def list_history_remote_operations(
    run_id: str,
    limit: int = Query(default=50, ge=1, le=200),
):
    main, _run, repository = _context(run_id)
    try:
        operations = _OPERATIONS.store(repository).list(run_id=run_id, limit=limit)
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    return _safe(
        main,
        _bound_response(
            run_id,
            repository,
            {
                "operations": [
                    _bound_response(
                        run_id,
                        repository,
                        _public_operation(operation),
                    )
                    for operation in operations
                ]
            },
        ),
    )


def _operation_for_run(
    *,
    repository: DesignHistoryRepository,
    run_id: str,
    operation_id: str,
) -> dict[str, Any]:
    try:
        operation = _OPERATIONS.store(repository).get(operation_id)
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    if operation is None or operation["run_id"] != run_id:
        raise HTTPException(404, "unknown remote history operation")
    return operation


@router.get("/runs/{run_id}/history/remote-operations/{operation_id}")
def get_history_remote_operation(run_id: str, operation_id: str):
    main, _run, repository = _context(run_id)
    operation = _operation_for_run(
        repository=repository,
        run_id=run_id,
        operation_id=operation_id,
    )
    return _safe(
        main,
        _bound_response(
            run_id,
            repository,
            _public_operation(operation),
        ),
    )


@router.post("/runs/{run_id}/history/remote-operations/{operation_id}/cancel")
def cancel_history_remote_operation(
    run_id: str,
    operation_id: str,
    _body: EmptyRemoteRequest,
):
    main, _run, repository = _context(run_id)
    _operation_for_run(
        repository=repository,
        run_id=run_id,
        operation_id=operation_id,
    )
    try:
        operation = _OPERATIONS.cancel(repository, operation_id)
    except KeyError as exc:
        raise HTTPException(404, "unknown remote history operation") from exc
    except (DesignHistoryError, OSError, TimeoutError) as exc:
        raise _remote_http_error(exc) from exc
    return _safe(
        main,
        _bound_response(run_id, repository, _public_operation(operation)),
    )
