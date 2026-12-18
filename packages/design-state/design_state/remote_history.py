"""Provider-neutral, explicit synchronization for Git-native design history.

Remote repositories are untrusted transport peers.  Objects are received into
an isolated same-format repository, verified through ``DesignHistoryRepository``,
packed from verified tips, and only then indexed into the admitted repository.
No remote URL, refspec, Git argument, or credential helper is caller supplied
after parsing.
"""

from __future__ import annotations

import contextlib
import fcntl
import ipaddress
import json
import os
import re
import signal
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator, Mapping, Sequence
from urllib.parse import SplitResult, urlsplit, urlunsplit

from .history import (
    MAX_COMMAND_OUTPUT,
    MAX_LOG_COMMITS,
    MAX_REFS,
    MAX_VERIFY_SECONDS,
    DesignHistoryError,
    DesignHistoryRepository,
    GitCommandError,
    HistoryBranch,
    HistoryIntegrityError,
    InvalidHistoryInput,
    MergePreview,
    RefConflictError,
    _canonical_json_bytes,
    validate_branch_name,
    validate_remote_name,
)


REMOTE_CONFIG_SCHEMA = "lattice.design-history-remotes/v1"
REMOTE_OPERATION_SCHEMA = "lattice.design-history-operations/v1"
MAX_REMOTES = 16
MAX_REMOTE_CONFIG_BYTES = 128 * 1024
MAX_REMOTE_OPERATIONS_BYTES = 2 * 1024 * 1024
MAX_REMOTE_OPERATIONS = 256
MAX_REMOTE_TRANSFER_BYTES = 256 * 1024 * 1024
MAX_REMOTE_ARGUMENT_BYTES = 256 * 1024
MAX_REMOTE_PATH_BYTES = 4096
MAX_REMOTE_FILE_ENTRIES = 250_000
MAX_INFLIGHT_REMOTE_OPERATIONS = 64
MAX_REMOTE_REF_CHANGES = MAX_REFS * 2
MAX_REMOTE_OBJECT_STORAGE_BYTES = 8 * 1024 * 1024 * 1024

REMOTE_ERROR_CODES = frozenset(
    {
        "invalid_configuration",
        "capability_unavailable",
        "authentication_required",
        "remote_unreachable",
        "remote_ref_missing",
        "timeout",
        "cancelled",
        "object_format_mismatch",
        "project_mismatch",
        "hostile_or_corrupt_remote",
        "oversized_transfer",
        "remote_moved",
        "stale_lease",
        "non_fast_forward",
        "diverged",
        "verification_failed",
        "local_storage_failure",
        "operation_conflict",
        "idempotency_conflict",
        "interrupted",
    }
)

_SAFE_URL_TEXT_RE = re.compile(r"[\x21-\x7e]{1,4096}\Z")
_IDEMPOTENCY_KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_SAFE_URL_PATH_RE = re.compile(r"/[A-Za-z0-9._~/-]{1,4080}\Z")
_HEX_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}\Z")
_DNS_HOST_RE = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))*\Z"
)


class RemoteHistoryError(DesignHistoryError):
    """A bounded public remote-history failure with no raw Git diagnostics."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ):
        if code not in REMOTE_ERROR_CODES:
            raise ValueError("unknown remote-history error code")
        if not isinstance(message, str) or not (1 <= len(message) <= 240):
            raise ValueError("remote-history error message is invalid")
        self.code = code
        self.safe_message = message
        self.details = _safe_details(details or {})
        super().__init__(message)

    def as_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {"code": self.code, "message": self.safe_message}
        if self.details:
            value["details"] = dict(self.details)
        return value


@dataclass(frozen=True)
class RemoteConfiguration:
    name: str
    transport: str
    display_url: str
    authentication: str
    capability: str
    revision: int
    last_attempt: Mapping[str, Any] | None
    last_success: Mapping[str, Any] | None


@dataclass(frozen=True)
class RemoteBranchStatus:
    remote: str
    branch: str
    local_tip: str | None
    remote_tip: str | None
    state: str
    ahead: int
    behind: int


@dataclass(frozen=True)
class RemoteSyncResult:
    operation_id: str
    action: str
    remote: str
    branches: tuple[RemoteBranchStatus, ...]
    updated_tracking_refs: tuple[str, ...]
    pruned_tracking_refs: tuple[str, ...]
    local_branch_updated: bool = False
    remote_branch_updated: bool = False
    atomic_transport: bool | None = None
    reconciled_after_interrupt: bool = False


@dataclass(frozen=True)
class _ParsedRemoteURL:
    normalized_url: str
    display_url: str
    transport: str
    authentication: str
    capability: str
    file_path: Path | None = None


def _safe_details(value: Mapping[str, Any]) -> dict[str, Any]:
    if len(value) > 16:
        raise ValueError("remote-history error details exceed their field limit")
    result: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) is None:
            raise ValueError("remote-history error detail key is invalid")
        if item is None or isinstance(item, bool):
            result[key] = item
        elif isinstance(item, int) and not isinstance(item, bool):
            result[key] = item
        elif isinstance(item, str) and len(item) <= 256:
            result[key] = item
        else:
            raise ValueError("remote-history error detail value is invalid")
    return result


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _validate_revision(value: int | None, *, allow_none: bool = False) -> int | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or not (1 <= value <= 2**63 - 1):
        raise InvalidHistoryInput("remote configuration revision is invalid")
    return value


def _validate_timestamp(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not (1 <= len(value) <= 64):
        raise HistoryIntegrityError(f"{label} timestamp is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HistoryIntegrityError(f"{label} timestamp is invalid") from exc
    if parsed.tzinfo is None:
        raise HistoryIntegrityError(f"{label} timestamp must include a timezone")
    return value


def _validate_operation_id(value: str) -> str:
    try:
        parsed = uuid.UUID(value)
    except (TypeError, ValueError, AttributeError) as exc:
        raise InvalidHistoryInput("remote operation ID is invalid") from exc
    if str(parsed) != value:
        raise InvalidHistoryInput("remote operation ID must be canonical lowercase UUID text")
    return value


def _validate_idempotency_key(value: str) -> str:
    if not isinstance(value, str) or _IDEMPOTENCY_KEY_RE.fullmatch(value) is None:
        raise InvalidHistoryInput("remote operation idempotency key is invalid")
    return value


def _strict_url_parts(url: str) -> SplitResult:
    if not isinstance(url, str) or _SAFE_URL_TEXT_RE.fullmatch(url) is None:
        raise InvalidHistoryInput("remote URL must be bounded printable ASCII text")
    if any(token in url for token in ("%", "\\", "::")):
        raise InvalidHistoryInput("remote URL contains ambiguous or command-like syntax")
    supplied_scheme = url.partition(":")[0]
    if not supplied_scheme or supplied_scheme != supplied_scheme.lower():
        raise InvalidHistoryInput("remote URL scheme must be explicit lowercase text")
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise InvalidHistoryInput("remote URL authority is invalid") from exc
    if parts.query or parts.fragment:
        raise InvalidHistoryInput("remote URL cannot contain a query or fragment")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise InvalidHistoryInput("remote URL cannot contain user information")
    if not parts.scheme:
        raise InvalidHistoryInput("remote URL scheme must be explicit lowercase text")
    return parts


def parse_remote_url(url: str) -> _ParsedRemoteURL:
    """Parse and normalize one credential-free, non-command remote URL."""

    parts = _strict_url_parts(url)
    if parts.scheme == "file":
        if parts.netloc:
            raise InvalidHistoryInput("file remote URL cannot name a host")
        if _SAFE_URL_PATH_RE.fullmatch(parts.path) is None:
            raise InvalidHistoryInput("file remote path contains unsupported characters")
        pure = PurePosixPath(parts.path)
        if (
            not pure.is_absolute()
            or str(pure) != parts.path
            or any(piece in {"", ".", ".."} for piece in pure.parts[1:])
        ):
            raise InvalidHistoryInput("file remote path must be canonical and absolute")
        path = Path(str(pure))
        if path.name != "repository.git":
            raise InvalidHistoryInput(
                "file remote must identify a Lattice product-history repository.git"
            )
        normalized = path.as_uri()
        return _ParsedRemoteURL(
            normalized_url=normalized,
            display_url="local Lattice history · repository.git",
            transport="file",
            authentication="none",
            capability="available",
            file_path=path,
        )
    if parts.scheme not in {"https", "ssh"}:
        raise InvalidHistoryInput("remote URL transport is not supported")
    if not parts.hostname:
        raise InvalidHistoryInput("network remote URL must contain a host")
    try:
        port = parts.port
    except ValueError as exc:
        raise InvalidHistoryInput("remote URL port is invalid") from exc
    if _SAFE_URL_PATH_RE.fullmatch(parts.path) is None:
        raise InvalidHistoryInput("network remote path contains unsupported characters")
    pure = PurePosixPath(parts.path)
    if str(pure) != parts.path or any(
        piece in {"", ".", ".."} for piece in pure.parts[1:]
    ):
        raise InvalidHistoryInput("network remote path must be canonical")
    host = parts.hostname.lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if _DNS_HOST_RE.fullmatch(host) is None:
            raise InvalidHistoryInput("network remote host is invalid") from None
    if ":" in host:
        host = f"[{host}]"
    netloc = host if port is None else f"{host}:{port}"
    normalized = urlunsplit((parts.scheme, netloc, str(pure), "", ""))
    last = pure.name or "repository"
    display = f"{parts.scheme}://{netloc}/…/{last}"
    if parts.scheme == "https":
        return _ParsedRemoteURL(
            normalized_url=normalized,
            display_url=display,
            transport="https",
            authentication="external-noninteractive-required",
            capability="authentication_required",
        )
    return _ParsedRemoteURL(
        normalized_url=normalized,
        display_url=display,
        transport="ssh",
        authentication="trusted-host-and-agent-required",
        capability="capability_unavailable",
    )


def _new_config_document(repository: DesignHistoryRepository) -> dict[str, Any]:
    return {
        "schema": REMOTE_CONFIG_SCHEMA,
        "project_id": repository.project_id,
        "object_format": repository.object_format,
        "store_revision": 1,
        "remotes": [],
    }


def _remote_public(record: Mapping[str, Any]) -> RemoteConfiguration:
    parsed = parse_remote_url(record["url"])
    return RemoteConfiguration(
        name=validate_remote_name(record["name"]),
        transport=parsed.transport,
        display_url=parsed.display_url,
        authentication=record["authentication"],
        capability=record["capability"],
        revision=record["revision"],
        last_attempt=record.get("last_attempt"),
        last_success=record.get("last_success"),
    )


def _validate_sync_metadata(
    value: Any,
    *,
    label: str,
    require_success: bool = False,
) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {
        "operation_id",
        "action",
        "at",
        "result",
        "branch_count",
    }:
        raise HistoryIntegrityError(f"remote {label} metadata is malformed")
    operation_id = _validate_operation_id(value.get("operation_id"))
    action = value.get("action")
    result = value.get("result")
    at = value.get("at")
    count = value.get("branch_count")
    if action not in {"fetch", "publish", "push", "pull"}:
        raise HistoryIntegrityError(f"remote {label} action is invalid")
    if result not in REMOTE_ERROR_CODES | {"succeeded"}:
        raise HistoryIntegrityError(f"remote {label} result is invalid")
    if require_success and result != "succeeded":
        raise HistoryIntegrityError(f"remote {label} must record a successful result")
    _validate_timestamp(at, label=f"remote {label}")
    if not isinstance(count, int) or isinstance(count, bool) or not (
        0 <= count <= MAX_REMOTE_REF_CHANGES
    ):
        raise HistoryIntegrityError(f"remote {label} branch count is invalid")
    return {
        "operation_id": operation_id,
        "action": action,
        "at": at,
        "result": result,
        "branch_count": count,
    }


def _validate_config_document(
    value: Any,
    repository: DesignHistoryRepository,
) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {
        "schema",
        "project_id",
        "object_format",
        "store_revision",
        "remotes",
    }:
        raise HistoryIntegrityError("remote configuration has an invalid shape")
    if value.get("schema") != REMOTE_CONFIG_SCHEMA:
        raise HistoryIntegrityError("remote configuration has the wrong schema")
    if value.get("project_id") != repository.project_id:
        raise HistoryIntegrityError("remote configuration belongs to another project")
    if value.get("object_format") != repository.object_format:
        raise HistoryIntegrityError("remote configuration object format is inconsistent")
    _validate_revision(value.get("store_revision"))
    records = value.get("remotes")
    if not isinstance(records, list) or len(records) > MAX_REMOTES:
        raise HistoryIntegrityError("remote configuration exceeds its remote limit")
    names: set[str] = set()
    validated: list[dict[str, Any]] = []
    expected_keys = {
        "name",
        "url",
        "transport",
        "authentication",
        "capability",
        "revision",
        "created_at",
        "updated_at",
        "last_attempt",
        "last_success",
    }
    for item in records:
        if not isinstance(item, dict) or set(item) != expected_keys:
            raise HistoryIntegrityError("remote configuration entry is malformed")
        try:
            name = validate_remote_name(item.get("name"))
            parsed = parse_remote_url(item.get("url"))
        except InvalidHistoryInput as exc:
            raise HistoryIntegrityError("remote configuration entry is invalid") from exc
        if name in names:
            raise HistoryIntegrityError("remote configuration contains duplicate names")
        names.add(name)
        if (
            item.get("url") != parsed.normalized_url
            or item.get("transport") != parsed.transport
            or item.get("authentication") != parsed.authentication
            or item.get("capability") != parsed.capability
        ):
            raise HistoryIntegrityError("remote configuration capability binding is invalid")
        _validate_revision(item.get("revision"))
        for key in ("created_at", "updated_at"):
            _validate_timestamp(item.get(key), label="remote configuration")
        validated.append(
            {
                **item,
                "last_attempt": _validate_sync_metadata(
                    item.get("last_attempt"), label="last-attempt"
                ),
                "last_success": _validate_sync_metadata(
                    item.get("last_success"),
                    label="last-success",
                    require_success=True,
                ),
            }
        )
    return {**value, "remotes": sorted(validated, key=lambda item: item["name"])}


class RemoteHistoryManager:
    """Synchronous, cancel-aware remote operations for one history repository."""

    def __init__(
        self,
        repository: DesignHistoryRepository,
        *,
        timeout_seconds: float = 30.0,
        max_transfer_bytes: int = MAX_REMOTE_TRANSFER_BYTES,
        fault_injector: Callable[[str], None] | None = None,
    ):
        if not isinstance(repository, DesignHistoryRepository):
            raise TypeError("remote history requires a DesignHistoryRepository")
        if not isinstance(timeout_seconds, (int, float)) or isinstance(
            timeout_seconds, bool
        ) or not (0.1 <= float(timeout_seconds) <= MAX_VERIFY_SECONDS):
            raise InvalidHistoryInput("remote timeout must be between 0.1 and 60 seconds")
        if not isinstance(max_transfer_bytes, int) or isinstance(
            max_transfer_bytes, bool
        ) or not (64 * 1024 <= max_transfer_bytes <= MAX_REMOTE_TRANSFER_BYTES):
            raise InvalidHistoryInput("remote transfer limit is invalid")
        self.repository = repository
        self.timeout_seconds = float(timeout_seconds)
        self.max_transfer_bytes = max_transfer_bytes
        self.config_path = repository.root / "REMOTES.json"
        self.lock_path = repository.root / ".remote-history.lock"
        self._fault_injector = fault_injector

    # ------------------------------------------------------ sidecar and lock

    @contextlib.contextmanager
    def _lock(
        self,
        *,
        cancel_event: threading.Event | None = None,
        deadline: float | None = None,
    ) -> Iterator[None]:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.lock_path, flags, 0o600)
        locked = False
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise HistoryIntegrityError(
                    "remote history lock must be a singly linked regular file"
                )
            os.fchmod(descriptor, 0o600)
            while True:
                self._check_cancel(cancel_event)
                self._check_deadline(deadline)
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError:
                    time.sleep(0.025)
            path_info = self.lock_path.lstat()
            if (
                not stat.S_ISREG(path_info.st_mode)
                or path_info.st_nlink != 1
                or path_info.st_dev != info.st_dev
                or path_info.st_ino != info.st_ino
            ):
                raise HistoryIntegrityError("remote history lock changed while held")
            yield
        finally:
            if locked:
                with contextlib.suppress(OSError):
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    @staticmethod
    def _check_cancel(cancel_event: threading.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise RemoteHistoryError("cancelled", "remote operation was cancelled")

    @staticmethod
    def _check_deadline(deadline: float | None) -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise RemoteHistoryError("timeout", "remote operation exceeded its deadline")

    def _deadline(self) -> float:
        return time.monotonic() + self.timeout_seconds

    def _read_config_unlocked(self) -> dict[str, Any]:
        try:
            info = self.config_path.lstat()
        except FileNotFoundError:
            return _new_config_document(self.repository)
        except OSError as exc:
            raise HistoryIntegrityError("remote configuration is unreadable") from exc
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > MAX_REMOTE_CONFIG_BYTES
            or info.st_mode & 0o077
        ):
            raise HistoryIntegrityError("remote configuration storage is unsafe")
        try:
            raw = self.config_path.read_bytes()
            value = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HistoryIntegrityError("remote configuration is unreadable") from exc
        validated = _validate_config_document(value, self.repository)
        if raw != _canonical_json_bytes(validated):
            raise HistoryIntegrityError("remote configuration is not canonical JSON")
        return validated

    def _write_config_unlocked(self, value: Mapping[str, Any]) -> None:
        validated = _validate_config_document(dict(value), self.repository)
        payload = _canonical_json_bytes(validated)
        if len(payload) > MAX_REMOTE_CONFIG_BYTES:
            raise HistoryIntegrityError("remote configuration exceeds its byte limit")
        temporary = self.repository.root / f".REMOTES.{uuid.uuid4()}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(temporary, flags, 0o600)
        try:
            view = memoryview(payload)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("remote configuration write made no progress")
                view = view[written:]
            os.fsync(descriptor)
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise HistoryIntegrityError("remote configuration temporary file is unsafe")
        finally:
            os.close(descriptor)
        try:
            os.replace(temporary, self.config_path)
            os.chmod(self.config_path, 0o600, follow_symlinks=False)
            directory = os.open(
                self.repository.root,
                os.O_RDONLY | getattr(os, "O_CLOEXEC", 0),
            )
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()

    @staticmethod
    def _find_remote(document: Mapping[str, Any], name: str) -> dict[str, Any]:
        name = validate_remote_name(name)
        for record in document["remotes"]:
            if record["name"] == name:
                return dict(record)
        raise RemoteHistoryError(
            "invalid_configuration",
            "the selected remote is not configured",
            details={"remote": name},
        )

    @staticmethod
    def _require_remote_revision(
        record: Mapping[str, Any], expected_revision: int | None
    ) -> None:
        if expected_revision is None:
            return
        _validate_revision(expected_revision)
        if record["revision"] != expected_revision:
            raise RemoteHistoryError(
                "operation_conflict",
                "remote configuration revision does not match the queued operation",
                details={
                    "remote": record["name"],
                    "expected_revision": expected_revision,
                    "actual_revision": record["revision"],
                },
            )

    def list_remotes(self) -> tuple[RemoteConfiguration, ...]:
        with self._lock(deadline=self._deadline()):
            document = self._read_config_unlocked()
        return tuple(_remote_public(record) for record in document["remotes"])

    def configure_remote(
        self,
        *,
        name: str,
        url: str,
        expected_revision: int | None,
    ) -> RemoteConfiguration:
        name = validate_remote_name(name)
        parsed = parse_remote_url(url)
        _validate_revision(expected_revision, allow_none=True)
        with self._lock(deadline=self._deadline()):
            document = self._read_config_unlocked()
            existing = next(
                (record for record in document["remotes"] if record["name"] == name),
                None,
            )
            if existing is None:
                if expected_revision is not None:
                    raise RemoteHistoryError(
                        "operation_conflict",
                        "remote configuration revision does not match",
                        details={"remote": name, "actual_revision": None},
                    )
                if len(document["remotes"]) >= MAX_REMOTES:
                    raise RemoteHistoryError(
                        "invalid_configuration",
                        "remote configuration has reached its remote limit",
                    )
                revision = 1
                created_at = _utc_now()
                last_attempt = None
                last_success = None
            else:
                if expected_revision != existing["revision"]:
                    raise RemoteHistoryError(
                        "operation_conflict",
                        "remote configuration revision does not match",
                        details={
                            "remote": name,
                            "actual_revision": existing["revision"],
                        },
                    )
                if existing["url"] == parsed.normalized_url:
                    return _remote_public(existing)
                revision = existing["revision"] + 1
                created_at = existing["created_at"]
                last_attempt = None
                last_success = None
            now = _utc_now()
            record = {
                "name": name,
                "url": parsed.normalized_url,
                "transport": parsed.transport,
                "authentication": parsed.authentication,
                "capability": parsed.capability,
                "revision": revision,
                "created_at": created_at,
                "updated_at": now,
                "last_attempt": last_attempt,
                "last_success": last_success,
            }
            records = [
                item for item in document["remotes"] if item["name"] != name
            ]
            records.append(record)
            document = {
                **document,
                "store_revision": document["store_revision"] + 1,
                "remotes": sorted(records, key=lambda item: item["name"]),
            }
            self._write_config_unlocked(document)
            return _remote_public(record)

    def remove_remote(self, *, name: str, expected_revision: int) -> None:
        name = validate_remote_name(name)
        _validate_revision(expected_revision)
        deadline = self._deadline()
        with self._lock(deadline=deadline):
            document = self._read_config_unlocked()
            record = self._find_remote(document, name)
            if record["revision"] != expected_revision:
                raise RemoteHistoryError(
                    "operation_conflict",
                    "remote configuration revision does not match",
                    details={"remote": name, "actual_revision": record["revision"]},
                )
            tracking = self.repository.tracking_branches(name, _deadline=deadline)
            if tracking:
                try:
                    self.repository.update_tracking_refs(
                        name,
                        updates={branch.name: (None, branch.tip) for branch in tracking},
                        reason=f"remove remote {name}",
                        _deadline=deadline,
                    )
                except RefConflictError as exc:
                    raise RemoteHistoryError(
                        "operation_conflict",
                        "remote-tracking refs moved during removal",
                        details={"remote": name, "branch": exc.branch},
                    ) from exc
            document = {
                **document,
                "store_revision": document["store_revision"] + 1,
                "remotes": [
                    item for item in document["remotes"] if item["name"] != name
                ],
            }
            self._write_config_unlocked(document)

    def _record_attempt_unlocked(
        self,
        document: Mapping[str, Any],
        *,
        remote: str,
        operation_id: str,
        action: str,
        result: str,
        branch_count: int,
    ) -> dict[str, Any]:
        _validate_operation_id(operation_id)
        metadata = {
            "operation_id": operation_id,
            "action": action,
            "at": _utc_now(),
            "result": result,
            "branch_count": branch_count,
        }
        records: list[dict[str, Any]] = []
        found = False
        for item in document["remotes"]:
            if item["name"] != remote:
                records.append(dict(item))
                continue
            found = True
            updated = {**item, "last_attempt": metadata}
            if result == "succeeded":
                updated["last_success"] = metadata
            records.append(updated)
        if not found:
            raise RemoteHistoryError(
                "invalid_configuration", "the selected remote is not configured"
            )
        value = {
            **document,
            "store_revision": document["store_revision"] + 1,
            "remotes": records,
        }
        self._write_config_unlocked(value)
        return value

    # ------------------------------------------------------------- processes

    def _directory_size(
        self,
        root: Path,
        *,
        require_single_links: bool = True,
        deadline: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, int]:
        total = 0
        count = 0
        pending = [root]
        while pending:
            self._check_cancel(cancel_event)
            self._check_deadline(deadline)
            directory = pending.pop()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        self._check_cancel(cancel_event)
                        self._check_deadline(deadline)
                        count += 1
                        if count > MAX_REMOTE_FILE_ENTRIES:
                            raise RemoteHistoryError(
                                "oversized_transfer",
                                "remote transfer exceeded its file-count limit",
                            )
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(info.st_mode):
                            raise RemoteHistoryError(
                                "hostile_or_corrupt_remote",
                                "remote transfer introduced a symbolic link",
                            )
                        if stat.S_ISDIR(info.st_mode):
                            pending.append(Path(entry.path))
                        elif stat.S_ISREG(info.st_mode):
                            if require_single_links and info.st_nlink != 1:
                                raise RemoteHistoryError(
                                    "hostile_or_corrupt_remote",
                                    "remote transfer introduced a hard-linked file",
                                )
                            total += info.st_size
                        else:
                            raise RemoteHistoryError(
                                "hostile_or_corrupt_remote",
                                "remote transfer introduced a special file",
                            )
            except FileNotFoundError:
                continue
            except RemoteHistoryError:
                raise
            except OSError as exc:
                raise RemoteHistoryError(
                    "local_storage_failure",
                    "remote transfer storage could not be inspected",
                ) from exc
        return total, count

    @staticmethod
    def _git_environment(*, transport: str) -> dict[str, str]:
        false_path = "/usr/bin/false" if Path("/usr/bin/false").exists() else "/bin/false"
        true_path = "/usr/bin/true" if Path("/usr/bin/true").exists() else "/bin/true"
        return {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": false_path,
            "SSH_ASKPASS": false_path,
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_PAGER": "cat",
            "GIT_EDITOR": true_path,
            "GIT_SEQUENCE_EDITOR": true_path,
            "GIT_PROTOCOL_FROM_USER": "0",
            "GIT_ALLOW_PROTOCOL": transport,
            "GCM_INTERACTIVE": "Never",
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
            "LANG": "C",
        }

    def _git_prefix(self, git_dir: Path, *, transport: str) -> list[str]:
        return [
            self.repository.git_path,
            "--no-pager",
            "--no-replace-objects",
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "core.useReplaceRefs=false",
            "-c",
            "credential.helper=",
            "-c",
            "credential.interactive=false",
            "-c",
            "gc.auto=0",
            "-c",
            "maintenance.auto=false",
            "-c",
            "protocol.allow=never",
            "-c",
            f"protocol.{transport}.allow=always",
            "-c",
            "http.sslVerify=true",
            "-c",
            "http.followRedirects=false",
            f"--git-dir={git_dir}",
        ]

    def _run_git(
        self,
        git_dir: Path,
        arguments: Sequence[str],
        *,
        transport: str,
        deadline: float,
        cancel_event: threading.Event | None,
        input_bytes: bytes | None = None,
        max_output: int = MAX_COMMAND_OUTPUT,
        binary: bool = False,
        growth_root: Path | None = None,
    ) -> str | bytes:
        self._check_cancel(cancel_event)
        self._check_deadline(deadline)
        if any(not isinstance(value, str) or "\0" in value for value in arguments):
            raise InvalidHistoryInput("remote Git argument is invalid")
        argument_bytes = sum(len(value.encode("utf-8")) + 1 for value in arguments)
        if argument_bytes > MAX_REMOTE_ARGUMENT_BYTES:
            raise RemoteHistoryError(
                "oversized_transfer", "remote operation exceeded its argument limit"
            )
        if input_bytes is not None and len(input_bytes) > self.max_transfer_bytes:
            raise RemoteHistoryError(
                "oversized_transfer", "remote operation input exceeded its byte limit"
            )
        command = [*self._git_prefix(git_dir, transport=transport), *arguments]
        growth_baseline = (
            self._directory_size(
                growth_root,
                deadline=deadline,
                cancel_event=cancel_event,
            )[0]
            if growth_root is not None
            else 0
        )
        self._check_cancel(cancel_event)
        self._check_deadline(deadline)
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._git_environment(transport=transport),
            start_new_session=True,
        )
        output = bytearray()
        error = bytearray()
        overflow = threading.Event()
        writer_error = threading.Event()

        def terminate() -> None:
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            with contextlib.suppress(OSError):
                process.kill()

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
            except OSError:
                writer_error.set()
                terminate()
            finally:
                process.stdin.close()

        assert process.stdout is not None and process.stderr is not None
        readers = [
            threading.Thread(target=read_bounded, args=(process.stdout, output), daemon=True),
            threading.Thread(target=read_bounded, args=(process.stderr, error), daemon=True),
        ]
        for reader in readers:
            reader.start()
        writer = None
        if input_bytes is not None:
            writer = threading.Thread(target=write_input, daemon=True)
            writer.start()
        process_error: RemoteHistoryError | None = None
        try:
            while process.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    terminate()
                    process.wait()
                    raise RemoteHistoryError("cancelled", "remote operation was cancelled")
                if time.monotonic() >= deadline:
                    terminate()
                    process.wait()
                    raise RemoteHistoryError(
                        "timeout", "remote operation exceeded its deadline"
                    )
                if growth_root is not None:
                    size, _count = self._directory_size(
                        growth_root,
                        require_single_links=False,
                        deadline=deadline,
                        cancel_event=cancel_event,
                    )
                    if size - growth_baseline > self.max_transfer_bytes:
                        terminate()
                        process.wait()
                        raise RemoteHistoryError(
                            "oversized_transfer",
                            "remote transfer exceeded its storage limit",
                        )
                time.sleep(0.025)
        except RemoteHistoryError as exc:
            process_error = exc
            terminate()
            with contextlib.suppress(Exception):
                process.wait(timeout=1.0)
        finally:
            if writer is not None:
                writer.join(timeout=1.0)
            for reader in readers:
                reader.join(timeout=1.0)
        if process_error is not None:
            raise process_error
        if growth_root is not None:
            final_size, _count = self._directory_size(
                growth_root,
                deadline=deadline,
                cancel_event=cancel_event,
            )
            if final_size - growth_baseline > self.max_transfer_bytes:
                raise RemoteHistoryError(
                    "oversized_transfer",
                    "remote transfer exceeded its storage limit",
                )
        if overflow.is_set():
            raise RemoteHistoryError(
                "oversized_transfer", "remote command output exceeded its byte limit"
            )
        if writer_error.is_set():
            raise RemoteHistoryError(
                "local_storage_failure", "remote command input could not be written"
            )
        if process.returncode != 0:
            detail = bytes(error).decode("utf-8", errors="replace")[:4096]
            raise GitCommandError(arguments[0], process.returncode, detail)
        if binary:
            return bytes(output)
        try:
            return bytes(output).decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise RemoteHistoryError(
                "hostile_or_corrupt_remote",
                "remote command returned invalid text",
            ) from exc

    # ----------------------------------------------------------- admission

    def _assert_no_symlink_components(
        self,
        path: Path,
        *,
        deadline: float,
        cancel_event: threading.Event | None,
    ) -> None:
        if not path.is_absolute():
            raise RemoteHistoryError(
                "invalid_configuration", "file remote path is not absolute"
            )
        current = Path(path.anchor)
        for piece in path.parts[1:]:
            self._check_cancel(cancel_event)
            self._check_deadline(deadline)
            current /= piece
            try:
                info = current.lstat()
            except OSError as exc:
                raise RemoteHistoryError(
                    "remote_unreachable", "file remote is unavailable"
                ) from exc
            if stat.S_ISLNK(info.st_mode):
                raise RemoteHistoryError(
                    "hostile_or_corrupt_remote",
                    "file remote path contains a symbolic link",
                )

    def _admit_file_remote(
        self,
        record: Mapping[str, Any],
        *,
        deadline: float,
        cancel_event: threading.Event | None,
    ) -> tuple[_ParsedRemoteURL, DesignHistoryRepository]:
        self._check_cancel(cancel_event)
        self._check_deadline(deadline)
        parsed = parse_remote_url(record["url"])
        assert parsed.file_path is not None
        self._assert_no_symlink_components(
            parsed.file_path,
            deadline=deadline,
            cancel_event=cancel_event,
        )
        remote_root = parsed.file_path.parent
        try:
            remote = DesignHistoryRepository(
                remote_root,
                timeout_seconds=min(self.repository.timeout_seconds, self.timeout_seconds),
            )
        except FileNotFoundError as exc:
            raise RemoteHistoryError(
                "remote_unreachable", "file remote is unavailable"
            ) from exc
        except HistoryIntegrityError as exc:
            raise RemoteHistoryError(
                "hostile_or_corrupt_remote",
                "file remote failed repository admission",
            ) from exc
        if remote.git_dir != parsed.file_path:
            raise RemoteHistoryError(
                "invalid_configuration",
                "file remote does not identify its exact repository",
            )
        if remote.git_dir == self.repository.git_dir:
            raise RemoteHistoryError(
                "invalid_configuration",
                "file remote cannot be the local history repository itself",
            )
        if remote.project_id != self.repository.project_id:
            raise RemoteHistoryError(
                "project_mismatch",
                "remote history belongs to another project",
            )
        if remote.object_format != self.repository.object_format:
            raise RemoteHistoryError(
                "object_format_mismatch",
                "remote history uses a different Git object format",
            )
        self._directory_size(
            remote.git_dir / "objects",
            deadline=deadline,
            cancel_event=cancel_event,
        )
        hooks = remote.git_dir / "hooks"
        try:
            hooks_info = hooks.lstat()
        except FileNotFoundError:
            hooks_info = None
        except OSError as exc:
            raise RemoteHistoryError(
                "hostile_or_corrupt_remote", "file remote hook policy is unreadable"
            ) from exc
        if hooks_info is not None:
            if stat.S_ISLNK(hooks_info.st_mode) or not stat.S_ISDIR(hooks_info.st_mode):
                raise RemoteHistoryError(
                    "hostile_or_corrupt_remote", "file remote hook storage is unsafe"
                )
            try:
                with os.scandir(hooks) as entries:
                    for index, entry in enumerate(entries, start=1):
                        self._check_cancel(cancel_event)
                        self._check_deadline(deadline)
                        if index > 64:
                            raise RemoteHistoryError(
                                "hostile_or_corrupt_remote",
                                "file remote hook storage exceeds its entry limit",
                            )
                        info = entry.stat(follow_symlinks=False)
                        if (
                            stat.S_ISLNK(info.st_mode)
                            or not stat.S_ISREG(info.st_mode)
                            or info.st_nlink != 1
                            or not entry.name.endswith(".sample")
                            or info.st_mode & 0o111
                        ):
                            raise RemoteHistoryError(
                                "hostile_or_corrupt_remote",
                                "file remote contains an executable or custom server hook",
                            )
            except RemoteHistoryError:
                raise
            except OSError as exc:
                raise RemoteHistoryError(
                    "hostile_or_corrupt_remote", "file remote hook policy is unreadable"
                ) from exc
        return parsed, remote

    def _admit_transport(
        self,
        record: Mapping[str, Any],
        *,
        deadline: float,
        cancel_event: threading.Event | None,
    ) -> tuple[_ParsedRemoteURL, DesignHistoryRepository | None]:
        parsed = parse_remote_url(record["url"])
        if parsed.transport == "file":
            return self._admit_file_remote(
                record,
                deadline=deadline,
                cancel_event=cancel_event,
            )
        if parsed.capability == "authentication_required":
            raise RemoteHistoryError(
                "authentication_required",
                "this HTTPS remote requires an explicit noninteractive credential capability",
            )
        raise RemoteHistoryError(
            "capability_unavailable",
            "this remote transport is configured but unavailable on this runtime",
        )

    @staticmethod
    def _map_git_failure(exc: GitCommandError, *, action: str) -> RemoteHistoryError:
        detail = exc.detail.casefold()
        if "output exceeded" in detail or "too large" in detail:
            return RemoteHistoryError(
                "oversized_transfer", "remote transfer exceeded a configured limit"
            )
        format_markers = (
            "object format",
            "hash algorithm",
            "does not support this repository",
            "expected old/new/ref",
        )
        if any(marker in detail for marker in format_markers):
            return RemoteHistoryError(
                "object_format_mismatch",
                "remote history uses an incompatible Git object format",
            )
        auth_markers = (
            "authentication failed",
            "could not read username",
            "terminal prompts disabled",
            "permission denied",
        )
        if any(marker in detail for marker in auth_markers):
            return RemoteHistoryError(
                "authentication_required", "remote authentication is required"
            )
        unreachable_markers = (
            "could not resolve host",
            "connection refused",
            "unable to access",
            "does not appear to be a git repository",
            "no such file or directory",
            "repository not found",
        )
        if any(marker in detail for marker in unreachable_markers):
            return RemoteHistoryError(
                "remote_unreachable", "remote history is unavailable"
            )
        return RemoteHistoryError(
            "hostile_or_corrupt_remote",
            f"remote {action} did not satisfy the synchronization contract",
        )

    def _advertised_refs(
        self,
        record: Mapping[str, Any],
        *,
        parsed: _ParsedRemoteURL,
        deadline: float,
        cancel_event: threading.Event | None,
    ) -> dict[str, str]:
        try:
            output = self._run_git(
                self.repository.git_dir,
                ["ls-remote", "--refs", parsed.normalized_url],
                transport=parsed.transport,
                deadline=deadline,
                cancel_event=cancel_event,
                max_output=MAX_COMMAND_OUTPUT,
            )
        except GitCommandError as exc:
            raise self._map_git_failure(exc, action="advertisement") from exc
        assert isinstance(output, str)
        result: dict[str, str] = {}
        prefix = "refs/heads/design/"
        for index, line in enumerate(output.splitlines(), start=1):
            if index > MAX_REFS:
                raise RemoteHistoryError(
                    "oversized_transfer", "remote advertised too many refs"
                )
            try:
                oid, ref = line.split("\t", 1)
            except ValueError as exc:
                raise RemoteHistoryError(
                    "hostile_or_corrupt_remote",
                    "remote advertised a malformed ref",
                ) from exc
            if not ref.startswith(prefix):
                raise RemoteHistoryError(
                    "hostile_or_corrupt_remote",
                    "remote advertised an unexpected ref namespace",
                )
            try:
                branch = validate_branch_name(ref.removeprefix(prefix))
            except InvalidHistoryInput as exc:
                raise RemoteHistoryError(
                    "hostile_or_corrupt_remote",
                    "remote advertised a non-canonical design ref",
                ) from exc
            if re.fullmatch(rf"[0-9a-f]{{{self.repository.oid_length}}}", oid) is None:
                if _HEX_RE.fullmatch(oid) is not None:
                    raise RemoteHistoryError(
                        "object_format_mismatch",
                        "remote history uses a different Git object format",
                    )
                raise RemoteHistoryError(
                    "hostile_or_corrupt_remote",
                    "remote advertised an invalid object ID",
                )
            if branch in result:
                raise RemoteHistoryError(
                    "hostile_or_corrupt_remote", "remote advertised a duplicate ref"
                )
            result[branch] = oid
        return result

    def _reap_stale_staging(
        self,
        staging_parent: Path,
        *,
        deadline: float,
        cancel_event: threading.Event | None,
    ) -> None:
        try:
            with os.scandir(staging_parent) as entries:
                stale = list(entries)
        except OSError as exc:
            raise RemoteHistoryError(
                "local_storage_failure", "remote staging storage is unreadable"
            ) from exc
        if len(stale) > MAX_REMOTE_OPERATIONS:
            raise RemoteHistoryError(
                "oversized_transfer", "remote staging storage exceeds its entry limit"
            )
        for entry in stale:
            self._check_cancel(cancel_event)
            self._check_deadline(deadline)
            info = entry.stat(follow_symlinks=False)
            if (
                not entry.name.startswith(("operation-", "reap-"))
                or stat.S_ISLNK(info.st_mode)
                or not stat.S_ISDIR(info.st_mode)
            ):
                raise RemoteHistoryError(
                    "local_storage_failure", "remote staging storage is unsafe"
                )
            stale_path = Path(entry.path)
            self._directory_size(
                stale_path,
                deadline=deadline,
                cancel_event=cancel_event,
            )
            tombstone = (
                stale_path
                if entry.name.startswith("reap-")
                else staging_parent / f"reap-{uuid.uuid4()}"
            )
            try:
                if tombstone != stale_path:
                    os.replace(stale_path, tombstone)
                shutil.rmtree(tombstone)
            except OSError as exc:
                raise RemoteHistoryError(
                    "local_storage_failure", "stale remote staging could not be removed"
                ) from exc

    @contextlib.contextmanager
    def _staging_repository(
        self,
        *,
        deadline: float,
        cancel_event: threading.Event | None,
    ) -> Iterator[DesignHistoryRepository]:
        staging_parent = self.repository.root / ".remote-staging"
        try:
            staging_parent.mkdir(mode=0o700, exist_ok=True)
            info = staging_parent.lstat()
        except OSError as exc:
            raise RemoteHistoryError(
                "local_storage_failure", "remote staging storage is unavailable"
            ) from exc
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISDIR(info.st_mode)
            or info.st_mode & 0o077
        ):
            raise RemoteHistoryError(
                "local_storage_failure", "remote staging storage is unsafe"
            )
        self._reap_stale_staging(
            staging_parent,
            deadline=deadline,
            cancel_event=cancel_event,
        )
        temporary = Path(
            tempfile.mkdtemp(prefix="operation-", dir=staging_parent)
        )
        try:
            stage_root = temporary / "history"
            stage = DesignHistoryRepository.initialize(
                stage_root,
                project_id=self.repository.project_id,
                prefer_sha256=self.repository.object_format == "sha256",
                timeout_seconds=min(self.repository.timeout_seconds, self.timeout_seconds),
            )
            if stage.object_format != self.repository.object_format:
                raise RemoteHistoryError(
                    "object_format_mismatch",
                    "Git could not create an exact-format staging repository",
                )
            yield stage
        finally:
            if temporary.parent == staging_parent and temporary.name.startswith("operation-"):
                shutil.rmtree(temporary, ignore_errors=True)

    def _fetch_into_stage(
        self,
        stage: DesignHistoryRepository,
        *,
        parsed: _ParsedRemoteURL,
        selected: Mapping[str, str],
        deadline: float,
        cancel_event: threading.Event | None,
    ) -> None:
        if not selected:
            return
        refspecs = [
            f"+refs/heads/design/{branch}:refs/heads/design/{branch}"
            for branch in sorted(selected)
        ]
        try:
            self._run_git(
                stage.git_dir,
                [
                    "-c",
                    "fetch.fsckObjects=true",
                    "-c",
                    "transfer.fsckObjects=true",
                    "fetch",
                    "--quiet",
                    "--atomic",
                    "--no-tags",
                    "--no-write-fetch-head",
                    "--no-recurse-submodules",
                    "--no-auto-maintenance",
                    parsed.normalized_url,
                    *refspecs,
                ],
                transport=parsed.transport,
                deadline=deadline,
                cancel_event=cancel_event,
                growth_root=stage.git_dir,
            )
        except GitCommandError as exc:
            raise self._map_git_failure(exc, action="fetch") from exc
        size, _count = self._directory_size(
            stage.git_dir,
            deadline=deadline,
            cancel_event=cancel_event,
        )
        if size > self.max_transfer_bytes:
            raise RemoteHistoryError(
                "oversized_transfer", "remote transfer exceeded its storage limit"
            )
        observed = {branch.name: branch.tip for branch in stage.branches()}
        if observed != dict(selected):
            raise RemoteHistoryError(
                "hostile_or_corrupt_remote",
                "remote fetch did not produce the selected exact refs",
            )
        if (stage.git_dir / "FETCH_HEAD").exists() or (stage.git_dir / "shallow").exists():
            raise RemoteHistoryError(
                "hostile_or_corrupt_remote",
                "remote fetch introduced forbidden staging metadata",
            )
        try:
            stage.verify_integrity(_deadline=deadline)
        except HistoryIntegrityError as exc:
            message = str(exc).casefold()
            if "another project" in message or "project" in message:
                code = "project_mismatch"
                public = "remote history belongs to another project"
            else:
                code = "verification_failed"
                public = "remote history failed canonical verification"
            raise RemoteHistoryError(code, public) from exc

    def _promote_verified_objects(
        self,
        stage: DesignHistoryRepository,
        selected: Mapping[str, str],
        *,
        deadline: float,
        cancel_event: threading.Event | None,
    ) -> None:
        if not selected:
            return
        revisions = "".join(f"{oid}\n" for oid in sorted(set(selected.values()))).encode(
            "ascii"
        )
        try:
            packed = self._run_git(
                stage.git_dir,
                ["pack-objects", "--stdout", "--revs"],
                transport="file",
                deadline=deadline,
                cancel_event=cancel_event,
                input_bytes=revisions,
                max_output=self.max_transfer_bytes,
                binary=True,
            )
        except GitCommandError as exc:
            raise RemoteHistoryError(
                "verification_failed", "verified remote objects could not be packed"
            ) from exc
        assert isinstance(packed, bytes)
        if not packed or len(packed) > self.max_transfer_bytes:
            raise RemoteHistoryError(
                "oversized_transfer", "verified remote pack exceeded its byte limit"
            )
        object_size, _count = self._directory_size(
            self.repository.git_dir / "objects",
            deadline=deadline,
            cancel_event=cancel_event,
        )
        if object_size + len(packed) > MAX_REMOTE_OBJECT_STORAGE_BYTES:
            raise RemoteHistoryError(
                "oversized_transfer",
                "remote objects would exceed the aggregate project storage limit",
            )
        try:
            self._run_git(
                self.repository.git_dir,
                [
                    "-c",
                    "receive.fsckObjects=true",
                    "index-pack",
                    "--stdin",
                    "--strict",
                ],
                transport="file",
                deadline=deadline,
                cancel_event=cancel_event,
                input_bytes=packed,
                max_output=4096,
                growth_root=self.repository.git_dir / "objects",
            )
        except GitCommandError as exc:
            raise RemoteHistoryError(
                "local_storage_failure", "verified remote objects could not be admitted"
            ) from exc
        for oid in selected.values():
            try:
                self.repository.checkout_oid(oid, _deadline=deadline)
            except DesignHistoryError as exc:
                raise RemoteHistoryError(
                    "verification_failed",
                    "promoted remote objects failed canonical read-back",
                ) from exc

    def _verify_publication_budget(
        self,
        local_tip: str,
        *,
        deadline: float,
        cancel_event: threading.Event | None,
    ) -> None:
        """Bound the complete reachable pack before Git begins a push."""

        revisions = f"{self.repository._validate_oid(local_tip)}\n".encode("ascii")
        try:
            packed = self._run_git(
                self.repository.git_dir,
                ["pack-objects", "--stdout", "--revs"],
                transport="file",
                deadline=deadline,
                cancel_event=cancel_event,
                input_bytes=revisions,
                max_output=self.max_transfer_bytes,
                binary=True,
            )
        except GitCommandError as exc:
            raise RemoteHistoryError(
                "verification_failed",
                "local history could not be measured for publication",
            ) from exc
        assert isinstance(packed, bytes)
        if not packed or len(packed) > self.max_transfer_bytes:
            raise RemoteHistoryError(
                "oversized_transfer",
                "local history exceeds the publication transfer limit",
            )

    def _verify_file_destination_projection(
        self,
        *,
        record: Mapping[str, Any],
        parsed: _ParsedRemoteURL,
        remote_repository: DesignHistoryRepository,
        branch: str,
        local_tip: str,
        expected_remote_tip: str | None,
        deadline: float,
        cancel_event: threading.Event | None,
    ) -> None:
        advertised = self._advertised_refs(
            record,
            parsed=parsed,
            deadline=deadline,
            cancel_event=cancel_event,
        )
        if advertised.get(branch) != expected_remote_tip:
            raise RemoteHistoryError(
                "stale_lease",
                "remote branch moved before destination verification",
                details={
                    "remote": record["name"],
                    "branch": branch,
                    "actual_tip": advertised.get(branch),
                },
            )
        observed = {
            value.name: value.tip
            for value in remote_repository.branches(_deadline=deadline)
        }
        if observed != advertised:
            raise RemoteHistoryError(
                "hostile_or_corrupt_remote",
                "file remote refs changed during destination verification",
            )
        with self._staging_repository(
            deadline=deadline,
            cancel_event=cancel_event,
        ) as stage:
            self._fetch_into_stage(
                stage,
                parsed=parsed,
                selected=advertised,
                deadline=deadline,
                cancel_event=cancel_event,
            )
            revisions = f"{self.repository._validate_oid(local_tip)}\n".encode("ascii")
            try:
                packed = self._run_git(
                    self.repository.git_dir,
                    ["pack-objects", "--stdout", "--revs"],
                    transport="file",
                    deadline=deadline,
                    cancel_event=cancel_event,
                    input_bytes=revisions,
                    max_output=self.max_transfer_bytes,
                    binary=True,
                )
                assert isinstance(packed, bytes)
                self._run_git(
                    stage.git_dir,
                    [
                        "-c",
                        "receive.fsckObjects=true",
                        "index-pack",
                        "--stdin",
                        "--strict",
                    ],
                    transport="file",
                    deadline=deadline,
                    cancel_event=cancel_event,
                    input_bytes=packed,
                    max_output=4096,
                    growth_root=stage.git_dir / "objects",
                )
                stage.checkout_oid(local_tip, _deadline=deadline)
                stage._update_branch_cas(
                    branch,
                    new_oid=local_tip,
                    expected_oid=expected_remote_tip,
                    reason="verify remote publication projection",
                    _deadline=deadline,
                )
                stage.verify_integrity(_deadline=deadline)
            except RemoteHistoryError:
                raise
            except (DesignHistoryError, GitCommandError) as exc:
                raise RemoteHistoryError(
                    "verification_failed",
                    "remote destination would violate product-history limits",
                ) from exc

    def _fault(self, stage: str) -> None:
        if self._fault_injector is not None:
            self._fault_injector(stage)

    # -------------------------------------------------------------- status

    def _status_unlocked(
        self,
        remote: str,
        branch: str,
        *,
        deadline: float | None = None,
    ) -> RemoteBranchStatus:
        remote = validate_remote_name(remote)
        branch = validate_branch_name(branch)
        local_tip = self.repository.tip(branch, _deadline=deadline)
        remote_tip = self.repository.tracking_tip(remote, branch, _deadline=deadline)
        if local_tip is None and remote_tip is None:
            state = "absent"
            ahead = behind = 0
        elif local_tip is None:
            state = "remote_only"
            ahead, behind = 0, 1
        elif remote_tip is None:
            state = "unpublished"
            ahead, behind = 1, 0
        elif local_tip == remote_tip:
            state = "up_to_date"
            ahead = behind = 0
        else:
            ahead, behind = self.repository.ahead_behind(
                local_tip, remote_tip, _deadline=deadline
            )
            if self.repository.is_ancestor(
                remote_tip, local_tip, _deadline=deadline
            ):
                state = "ahead"
                behind = 0
            elif self.repository.is_ancestor(
                local_tip, remote_tip, _deadline=deadline
            ):
                state = "behind"
                ahead = 0
            else:
                state = "diverged"
        return RemoteBranchStatus(
            remote=remote,
            branch=branch,
            local_tip=local_tip,
            remote_tip=remote_tip,
            state=state,
            ahead=ahead,
            behind=behind,
        )

    def status(self, *, remote: str, branch: str) -> RemoteBranchStatus:
        deadline = self._deadline()
        with self._lock(deadline=deadline):
            document = self._read_config_unlocked()
            self._find_remote(document, remote)
            return self._status_unlocked(remote, branch, deadline=deadline)

    def statuses(self, *, remote: str) -> tuple[RemoteBranchStatus, ...]:
        deadline = self._deadline()
        with self._lock(deadline=deadline):
            document = self._read_config_unlocked()
            self._find_remote(document, remote)
            names = {
                branch.name
                for branch in self.repository.branches(_deadline=deadline)
            }
            names.update(
                branch.name
                for branch in self.repository.tracking_branches(
                    remote, _deadline=deadline
                )
            )
            if len(names) > MAX_REFS:
                raise HistoryIntegrityError(
                    "history repository exceeds the branch status limit"
                )
            return tuple(
                self._status_unlocked(remote, name, deadline=deadline)
                for name in sorted(names)
            )

    def compare_remote(
        self,
        *,
        local_branch: str,
        remote: str,
        remote_branch: str,
    ) -> dict[str, Any]:
        deadline = self._deadline()
        with self._lock(deadline=deadline):
            document = self._read_config_unlocked()
            self._find_remote(document, remote)
            local_tip = self.repository.tip(local_branch, _deadline=deadline)
            tracking_tip = self.repository.tracking_tip(
                remote, remote_branch, _deadline=deadline
            )
            if local_tip is None or tracking_tip is None:
                raise RemoteHistoryError(
                    "remote_ref_missing",
                    "semantic comparison requires both selected tips",
                )
            return self.repository.compare_oids(
                local_tip, tracking_tip, _deadline=deadline
            )

    def preview_remote_merge(
        self,
        *,
        local_branch: str,
        remote: str,
        remote_branch: str,
    ) -> MergePreview:
        deadline = self._deadline()
        with self._lock(deadline=deadline):
            document = self._read_config_unlocked()
            self._find_remote(document, remote)
            local_tip = self.repository.tip(local_branch, _deadline=deadline)
            tracking_tip = self.repository.tracking_tip(
                remote, remote_branch, _deadline=deadline
            )
            if local_tip is None or tracking_tip is None:
                raise RemoteHistoryError(
                    "remote_ref_missing", "merge preview requires both selected tips"
                )
            return self.repository.preview_merge_oids(
                local_tip, tracking_tip, _deadline=deadline
            )

    # ---------------------------------------------------------- synchronization

    @staticmethod
    def _new_operation_id(value: str | None) -> str:
        if value is None:
            return str(uuid.uuid4())
        return _validate_operation_id(value)

    def _fetch_locked(
        self,
        *,
        record: Mapping[str, Any],
        remote: str,
        branch: str | None,
        prune: bool,
        deadline: float,
        cancel_event: threading.Event | None,
        operation_id: str,
    ) -> RemoteSyncResult:
        if branch is not None:
            branch = validate_branch_name(branch)
        parsed, _remote_repository = self._admit_transport(
            record,
            deadline=deadline,
            cancel_event=cancel_event,
        )
        self._check_cancel(cancel_event)
        try:
            integrity = self.repository.verify_integrity(_deadline=deadline)
        except HistoryIntegrityError as exc:
            raise RemoteHistoryError(
                "verification_failed",
                "local history failed verification before synchronization",
            ) from exc
        self._fault("before_remote_advertisement")
        parsed, _remote_repository = self._admit_transport(
            record,
            deadline=deadline,
            cancel_event=cancel_event,
        )
        advertised = self._advertised_refs(
            record,
            parsed=parsed,
            deadline=deadline,
            cancel_event=cancel_event,
        )
        existing = {
            item.name: item.tip
            for item in self.repository.tracking_branches(remote, _deadline=deadline)
        }
        if branch is None:
            selected = advertised
            prune_names = set(existing) - set(advertised) if prune else set()
        elif branch in advertised:
            selected = {branch: advertised[branch]}
            prune_names = set()
        elif prune:
            selected = {}
            prune_names = {branch} if branch in existing else set()
        else:
            raise RemoteHistoryError(
                "remote_ref_missing",
                "the selected remote design branch does not exist",
                details={"remote": remote, "branch": branch},
            )
        creations = sum(1 for name in selected if name not in existing)
        projected_ref_count = integrity["refs"] + creations - len(prune_names)
        if projected_ref_count > MAX_REFS:
            raise RemoteHistoryError(
                "oversized_transfer", "remote refs would exceed the project ref limit"
            )

        with self._staging_repository(
            deadline=deadline,
            cancel_event=cancel_event,
        ) as stage:
            if parsed.transport == "file":
                self._admit_file_remote(
                    record,
                    deadline=deadline,
                    cancel_event=cancel_event,
                )
            self._fetch_into_stage(
                stage,
                parsed=parsed,
                selected=selected,
                deadline=deadline,
                cancel_event=cancel_event,
            )
            self._fault("after_staging_fetch")
            self._promote_verified_objects(
                stage,
                selected,
                deadline=deadline,
                cancel_event=cancel_event,
            )
        self._fault("after_object_promotion")
        self._check_cancel(cancel_event)
        updates: dict[str, tuple[str | None, str | None]] = {}
        updated_names: list[str] = []
        for name, oid in selected.items():
            old = existing.get(name)
            if old != oid:
                updates[name] = (oid, old)
                updated_names.append(name)
        for name in sorted(prune_names):
            updates[name] = (None, existing[name])
        if updates:
            try:
                self.repository.verify_tracking_projection(
                    remote,
                    updates={name: pair[0] for name, pair in updates.items()},
                    _deadline=deadline,
                )
            except HistoryIntegrityError as exc:
                raise RemoteHistoryError(
                    "verification_failed",
                    "remote history would exceed the combined project graph limits",
                ) from exc
            try:
                self.repository.update_tracking_refs(
                    remote,
                    updates=updates,
                    reason=f"remote fetch {remote}",
                    _deadline=deadline,
                )
            except RefConflictError as exc:
                raise RemoteHistoryError(
                    "operation_conflict",
                    "remote-tracking refs moved during fetch",
                    details={"remote": remote, "branch": exc.branch},
                ) from exc
        self._fault("after_tracking_publication")
        try:
            self.repository.verify_integrity(_deadline=deadline)
        except HistoryIntegrityError as exc:
            raise RemoteHistoryError(
                "verification_failed",
                "promoted remote history failed final verification",
            ) from exc
        status_names = sorted(set(selected) | prune_names)
        if branch is not None and branch not in status_names:
            status_names.append(branch)
        statuses = tuple(
            self._status_unlocked(remote, name, deadline=deadline)
            for name in status_names
        )
        return RemoteSyncResult(
            operation_id=operation_id,
            action="fetch",
            remote=remote,
            branches=statuses,
            updated_tracking_refs=tuple(sorted(updated_names)),
            pruned_tracking_refs=tuple(sorted(prune_names)),
        )

    def fetch(
        self,
        *,
        remote: str,
        branch: str | None = None,
        prune: bool = False,
        expected_remote_revision: int | None = None,
        operation_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RemoteSyncResult:
        remote = validate_remote_name(remote)
        if not isinstance(prune, bool):
            raise InvalidHistoryInput("remote prune flag must be boolean")
        operation_id = self._new_operation_id(operation_id)
        deadline = self._deadline()
        with self._lock(cancel_event=cancel_event, deadline=deadline):
            document = self._read_config_unlocked()
            record = self._find_remote(document, remote)
            self._require_remote_revision(record, expected_remote_revision)
            try:
                result = self._fetch_locked(
                    record=record,
                    remote=remote,
                    branch=branch,
                    prune=prune,
                    deadline=deadline,
                    cancel_event=cancel_event,
                    operation_id=operation_id,
                )
            except RemoteHistoryError as exc:
                self._record_attempt_unlocked(
                    document,
                    remote=remote,
                    operation_id=operation_id,
                    action="fetch",
                    result=exc.code,
                    branch_count=0 if branch is None else 1,
                )
                raise
            self._record_attempt_unlocked(
                document,
                remote=remote,
                operation_id=operation_id,
                action="fetch",
                result="succeeded",
                branch_count=len(result.branches),
            )
            return result

    def _read_remote_tip_for_reconciliation(
        self,
        record: Mapping[str, Any],
        *,
        parsed: _ParsedRemoteURL,
        branch: str,
        deadline: float | None = None,
    ) -> str | None:
        if deadline is None:
            deadline = time.monotonic() + min(self.timeout_seconds, 10.0)
        refs = self._advertised_refs(
            record,
            parsed=parsed,
            deadline=deadline,
            cancel_event=None,
        )
        return refs.get(branch)

    def _push_locked(
        self,
        *,
        record: Mapping[str, Any],
        remote: str,
        branch: str,
        expected_remote_tip: str | None,
        expected_local_tip: str | None,
        expected_remote_revision: int | None,
        initial: bool,
        deadline: float,
        cancel_event: threading.Event | None,
        operation_id: str,
    ) -> RemoteSyncResult:
        self._require_remote_revision(record, expected_remote_revision)
        parsed, remote_repository = self._admit_transport(
            record,
            deadline=deadline,
            cancel_event=cancel_event,
        )
        if remote_repository is None:
            return self._push_under_destination_lock(
                record=record,
                parsed=parsed,
                remote_repository=None,
                remote=remote,
                branch=branch,
                expected_remote_tip=expected_remote_tip,
                expected_local_tip=expected_local_tip,
                initial=initial,
                deadline=deadline,
                cancel_event=cancel_event,
                operation_id=operation_id,
            )
        destination_manager = RemoteHistoryManager(
            remote_repository,
            timeout_seconds=min(self.timeout_seconds, remote_repository.timeout_seconds),
            max_transfer_bytes=self.max_transfer_bytes,
        )
        with destination_manager._lock(
            cancel_event=cancel_event,
            deadline=deadline,
        ):
            parsed, remote_repository = self._admit_file_remote(
                record,
                deadline=deadline,
                cancel_event=cancel_event,
            )
            try:
                remote_repository.verify_integrity(_deadline=deadline)
            except HistoryIntegrityError as exc:
                raise RemoteHistoryError(
                    "hostile_or_corrupt_remote",
                    "file remote failed complete repository verification",
                ) from exc
            return self._push_under_destination_lock(
                record=record,
                parsed=parsed,
                remote_repository=remote_repository,
                remote=remote,
                branch=branch,
                expected_remote_tip=expected_remote_tip,
                expected_local_tip=expected_local_tip,
                initial=initial,
                deadline=deadline,
                cancel_event=cancel_event,
                operation_id=operation_id,
            )

    def _push_under_destination_lock(
        self,
        *,
        record: Mapping[str, Any],
        parsed: _ParsedRemoteURL,
        remote_repository: DesignHistoryRepository | None,
        remote: str,
        branch: str,
        expected_remote_tip: str | None,
        expected_local_tip: str | None,
        initial: bool,
        deadline: float,
        cancel_event: threading.Event | None,
        operation_id: str,
    ) -> RemoteSyncResult:
        branch = validate_branch_name(branch)
        if expected_remote_tip is not None:
            expected_remote_tip = self.repository._validate_oid(expected_remote_tip)
        if expected_local_tip is not None:
            expected_local_tip = self.repository._validate_oid(expected_local_tip)
        if initial and expected_remote_tip is not None:
            raise InvalidHistoryInput("initial publication requires an empty remote expectation")
        if not initial and expected_remote_tip is None:
            raise InvalidHistoryInput("push requires an exact expected remote tip")
        try:
            self.repository.verify_integrity(_deadline=deadline)
        except HistoryIntegrityError as exc:
            raise RemoteHistoryError(
                "verification_failed", "local history failed publication verification"
            ) from exc
        local_tip = self.repository.tip(branch, _deadline=deadline)
        if local_tip is None:
            raise RemoteHistoryError(
                "remote_ref_missing", "the selected local design branch does not exist"
            )
        if expected_local_tip is not None and local_tip != expected_local_tip:
            raise RemoteHistoryError(
                "operation_conflict",
                "local branch moved beyond the queued publication tip",
                details={
                    "remote": remote,
                    "branch": branch,
                    "expected_tip": expected_local_tip,
                    "actual_tip": local_tip,
                },
            )
        self.repository.checkout_oid(local_tip, _deadline=deadline)
        self._verify_publication_budget(
            local_tip,
            deadline=deadline,
            cancel_event=cancel_event,
        )

        fetch_result = self._fetch_locked(
            record=record,
            remote=remote,
            branch=branch,
            prune=True,
            deadline=deadline,
            cancel_event=cancel_event,
            operation_id=operation_id,
        )
        current_local_tip = self.repository.tip(branch, _deadline=deadline)
        if current_local_tip != local_tip:
            raise RemoteHistoryError(
                "operation_conflict",
                "local branch moved while publication was preparing",
                details={
                    "remote": remote,
                    "branch": branch,
                    "expected_tip": local_tip,
                    "actual_tip": current_local_tip,
                },
            )
        actual_remote_tip = self.repository.tracking_tip(
            remote, branch, _deadline=deadline
        )
        if initial:
            if actual_remote_tip is not None:
                raise RemoteHistoryError(
                    "stale_lease",
                    "initial publication requires an absent remote branch",
                    details={"remote": remote, "branch": branch, "actual_tip": actual_remote_tip},
                )
        elif actual_remote_tip != expected_remote_tip:
            raise RemoteHistoryError(
                "stale_lease",
                "remote branch moved beyond the expected tip",
                details={
                    "remote": remote,
                    "branch": branch,
                    "expected_tip": expected_remote_tip,
                    "actual_tip": actual_remote_tip,
                },
            )
        if actual_remote_tip is not None and actual_remote_tip != local_tip:
            if not self.repository.is_ancestor(
                actual_remote_tip, local_tip, _deadline=deadline
            ):
                code = (
                    "non_fast_forward"
                    if self.repository.is_ancestor(
                        local_tip, actual_remote_tip, _deadline=deadline
                    )
                    else "diverged"
                )
                raise RemoteHistoryError(
                    code,
                    "remote publication would not be a verified fast-forward",
                    details={"remote": remote, "branch": branch},
                )
        if actual_remote_tip == local_tip:
            status = self._status_unlocked(remote, branch, deadline=deadline)
            return RemoteSyncResult(
                operation_id=operation_id,
                action="publish" if initial else "push",
                remote=remote,
                branches=(status,),
                updated_tracking_refs=fetch_result.updated_tracking_refs,
                pruned_tracking_refs=fetch_result.pruned_tracking_refs,
                atomic_transport=True,
            )

        self._check_cancel(cancel_event)
        self._fault("before_push")
        if parsed.transport == "file":
            parsed, remote_repository = self._admit_file_remote(
                record,
                deadline=deadline,
                cancel_event=cancel_event,
            )
        current_local_tip = self.repository.tip(branch, _deadline=deadline)
        if current_local_tip != local_tip:
            raise RemoteHistoryError(
                "operation_conflict",
                "local branch moved before publication",
                details={
                    "remote": remote,
                    "branch": branch,
                    "expected_tip": local_tip,
                    "actual_tip": current_local_tip,
                },
            )
        if remote_repository is not None:
            self._verify_file_destination_projection(
                record=record,
                parsed=parsed,
                remote_repository=remote_repository,
                branch=branch,
                local_tip=local_tip,
                expected_remote_tip=actual_remote_tip,
                deadline=deadline,
                cancel_event=cancel_event,
            )
        remote_ref = f"refs/heads/design/{branch}"
        lease = f"--force-with-lease={remote_ref}:{expected_remote_tip or ''}"
        try:
            self._run_git(
                self.repository.git_dir,
                [
                    "push",
                    "--quiet",
                    "--porcelain",
                    "--atomic",
                    "--no-verify",
                    lease,
                    parsed.normalized_url,
                    f"{local_tip}:{remote_ref}",
                ],
                transport=parsed.transport,
                deadline=deadline,
                cancel_event=cancel_event,
            )
        except RemoteHistoryError as exc:
            if exc.code not in {"cancelled", "timeout"}:
                raise
            try:
                observed = self._read_remote_tip_for_reconciliation(
                    record, parsed=parsed, branch=branch
                )
            except RemoteHistoryError:
                raise RemoteHistoryError(
                    "interrupted",
                    "remote publication outcome requires reconciliation",
                    details={"remote": remote, "branch": branch},
                ) from exc
            if observed != local_tip:
                raise
            reconciled = True
        except GitCommandError as exc:
            try:
                observed = self._read_remote_tip_for_reconciliation(
                    record, parsed=parsed, branch=branch
                )
            except RemoteHistoryError:
                raise self._map_git_failure(exc, action="publication") from exc
            if observed != local_tip:
                if observed != expected_remote_tip:
                    raise RemoteHistoryError(
                        "stale_lease",
                        "remote branch moved while publication was in flight",
                        details={"remote": remote, "branch": branch, "actual_tip": observed},
                    ) from exc
                raise self._map_git_failure(exc, action="publication") from exc
            reconciled = True
        else:
            reconciled = False
        completion_deadline = (
            time.monotonic() + min(self.timeout_seconds, 10.0)
            if reconciled
            else deadline
        )
        self._fault("after_push_before_readback")
        try:
            observed = self._read_remote_tip_for_reconciliation(
                record,
                parsed=parsed,
                branch=branch,
                deadline=completion_deadline,
            )
        except RemoteHistoryError as exc:
            raise RemoteHistoryError(
                "interrupted",
                "remote publication outcome requires reconciliation",
                details={"remote": remote, "branch": branch},
            ) from exc
        if observed != local_tip:
            raise RemoteHistoryError(
                "remote_moved",
                "remote branch did not retain the published tip",
                details={"remote": remote, "branch": branch, "actual_tip": observed},
            )
        tracking_before = self.repository.tracking_tip(
            remote, branch, _deadline=completion_deadline
        )
        if tracking_before != local_tip:
            try:
                self.repository.update_tracking_refs(
                    remote,
                    updates={branch: (local_tip, tracking_before)},
                    reason=f"remote publication {remote}",
                    _deadline=completion_deadline,
                )
            except RefConflictError as exc:
                raise RemoteHistoryError(
                    "operation_conflict",
                    "remote-tracking ref moved after publication",
                    details={"remote": remote, "branch": branch},
                ) from exc
        self._fault("after_push_tracking_publication")
        status = self._status_unlocked(
            remote, branch, deadline=completion_deadline
        )
        return RemoteSyncResult(
            operation_id=operation_id,
            action="publish" if initial else "push",
            remote=remote,
            branches=(status,),
            updated_tracking_refs=(branch,) if tracking_before != local_tip else (),
            pruned_tracking_refs=(),
            remote_branch_updated=True,
            atomic_transport=True,
            reconciled_after_interrupt=reconciled,
        )

    def _publish_or_push(
        self,
        *,
        remote: str,
        branch: str,
        expected_remote_tip: str | None,
        expected_local_tip: str | None,
        expected_remote_revision: int | None,
        initial: bool,
        operation_id: str | None,
        cancel_event: threading.Event | None,
    ) -> RemoteSyncResult:
        remote = validate_remote_name(remote)
        branch = validate_branch_name(branch)
        operation_id = self._new_operation_id(operation_id)
        action = "publish" if initial else "push"
        deadline = self._deadline()
        with self._lock(cancel_event=cancel_event, deadline=deadline):
            document = self._read_config_unlocked()
            record = self._find_remote(document, remote)
            try:
                result = self._push_locked(
                    record=record,
                    remote=remote,
                    branch=branch,
                    expected_remote_tip=expected_remote_tip,
                    expected_local_tip=expected_local_tip,
                    expected_remote_revision=expected_remote_revision,
                    initial=initial,
                    deadline=deadline,
                    cancel_event=cancel_event,
                    operation_id=operation_id,
                )
            except RemoteHistoryError as exc:
                self._record_attempt_unlocked(
                    document,
                    remote=remote,
                    operation_id=operation_id,
                    action=action,
                    result=exc.code,
                    branch_count=1,
                )
                raise
            self._record_attempt_unlocked(
                document,
                remote=remote,
                operation_id=operation_id,
                action=action,
                result="succeeded",
                branch_count=1,
            )
            return result

    def publish(
        self,
        *,
        remote: str,
        branch: str,
        expected_local_tip: str | None = None,
        expected_remote_revision: int | None = None,
        operation_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RemoteSyncResult:
        return self._publish_or_push(
            remote=remote,
            branch=branch,
            expected_remote_tip=None,
            expected_local_tip=expected_local_tip,
            expected_remote_revision=expected_remote_revision,
            initial=True,
            operation_id=operation_id,
            cancel_event=cancel_event,
        )

    def push(
        self,
        *,
        remote: str,
        branch: str,
        expected_remote_tip: str,
        expected_local_tip: str | None = None,
        expected_remote_revision: int | None = None,
        operation_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RemoteSyncResult:
        return self._publish_or_push(
            remote=remote,
            branch=branch,
            expected_remote_tip=expected_remote_tip,
            expected_local_tip=expected_local_tip,
            expected_remote_revision=expected_remote_revision,
            initial=False,
            operation_id=operation_id,
            cancel_event=cancel_event,
        )

    def pull(
        self,
        *,
        remote: str,
        branch: str,
        expected_local_tip: str,
        expected_remote_revision: int | None = None,
        operation_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> RemoteSyncResult:
        remote = validate_remote_name(remote)
        branch = validate_branch_name(branch)
        expected_local_tip = self.repository._validate_oid(expected_local_tip)
        operation_id = self._new_operation_id(operation_id)
        deadline = self._deadline()
        with self._lock(cancel_event=cancel_event, deadline=deadline):
            document = self._read_config_unlocked()
            record = self._find_remote(document, remote)
            self._require_remote_revision(record, expected_remote_revision)
            try:
                actual_before = self.repository.tip(branch, _deadline=deadline)
                if actual_before != expected_local_tip:
                    raise RemoteHistoryError(
                        "operation_conflict",
                        "local branch moved beyond the expected tip",
                        details={
                            "remote": remote,
                            "branch": branch,
                            "expected_tip": expected_local_tip,
                            "actual_tip": actual_before,
                        },
                    )
                fetch_result = self._fetch_locked(
                    record=record,
                    remote=remote,
                    branch=branch,
                    prune=False,
                    deadline=deadline,
                    cancel_event=cancel_event,
                    operation_id=operation_id,
                )
                actual_after_fetch = self.repository.tip(
                    branch, _deadline=deadline
                )
                if actual_after_fetch != expected_local_tip:
                    raise RemoteHistoryError(
                        "operation_conflict",
                        "local branch moved while pull was in flight",
                        details={
                            "remote": remote,
                            "branch": branch,
                            "expected_tip": expected_local_tip,
                            "actual_tip": actual_after_fetch,
                        },
                    )
                status = self._status_unlocked(
                    remote, branch, deadline=deadline
                )
                local_updated = False
                if status.state == "behind":
                    assert status.remote_tip is not None
                    try:
                        self.repository._update_branch_cas(
                            branch,
                            new_oid=status.remote_tip,
                            expected_oid=expected_local_tip,
                            reason=f"safe pull from {remote}",
                            _deadline=deadline,
                        )
                    except RefConflictError as exc:
                        raise RemoteHistoryError(
                            "operation_conflict",
                            "local branch moved while pull was in flight",
                            details={"remote": remote, "branch": branch},
                        ) from exc
                    local_updated = True
                    self._fault("after_pull_local_publication")
                    status = self._status_unlocked(
                        remote, branch, deadline=deadline
                    )
                elif status.state == "diverged":
                    raise RemoteHistoryError(
                        "diverged",
                        "local and remote history diverged; no local branch was changed",
                        details={
                            "remote": remote,
                            "branch": branch,
                            "local_tip": status.local_tip,
                            "remote_tip": status.remote_tip,
                        },
                    )
                elif status.state == "remote_only":
                    raise RemoteHistoryError(
                        "operation_conflict",
                        "remote-only history requires explicit local branch creation",
                        details={"remote": remote, "branch": branch},
                    )
                elif status.state in {"absent", "unpublished"}:
                    raise RemoteHistoryError(
                        "remote_ref_missing",
                        "the selected remote design branch does not exist",
                        details={"remote": remote, "branch": branch},
                    )
                result = RemoteSyncResult(
                    operation_id=operation_id,
                    action="pull",
                    remote=remote,
                    branches=(status,),
                    updated_tracking_refs=fetch_result.updated_tracking_refs,
                    pruned_tracking_refs=fetch_result.pruned_tracking_refs,
                    local_branch_updated=local_updated,
                )
            except RemoteHistoryError as exc:
                self._record_attempt_unlocked(
                    document,
                    remote=remote,
                    operation_id=operation_id,
                    action="pull",
                    result=exc.code,
                    branch_count=1,
                )
                raise
            self._record_attempt_unlocked(
                document,
                remote=remote,
                operation_id=operation_id,
                action="pull",
                result="succeeded",
                branch_count=1,
            )
            return result

    def create_local_branch_from_remote(
        self,
        *,
        remote: str,
        remote_branch: str,
        local_branch: str,
        expected_remote_tip: str,
    ) -> HistoryBranch:
        remote = validate_remote_name(remote)
        remote_branch = validate_branch_name(remote_branch)
        local_branch = validate_branch_name(local_branch)
        expected_remote_tip = self.repository._validate_oid(expected_remote_tip)
        deadline = self._deadline()
        with self._lock(deadline=deadline):
            document = self._read_config_unlocked()
            self._find_remote(document, remote)
            tracking_tip = self.repository.tracking_tip(
                remote, remote_branch, _deadline=deadline
            )
            if tracking_tip != expected_remote_tip:
                raise RemoteHistoryError(
                    "stale_lease",
                    "remote-tracking branch moved beyond the expected tip",
                    details={
                        "remote": remote,
                        "branch": remote_branch,
                        "expected_tip": expected_remote_tip,
                        "actual_tip": tracking_tip,
                    },
                )
            try:
                return self.repository.create_branch(
                    local_branch, from_oid=expected_remote_tip
                )
            except RefConflictError as exc:
                raise RemoteHistoryError(
                    "operation_conflict",
                    "the selected local design branch already exists",
                    details={"branch": local_branch, "actual_tip": exc.actual_oid},
                ) from exc


def remote_result_dict(value: RemoteSyncResult) -> dict[str, Any]:
    """Stable JSON-ready projection shared by API and contract tests."""

    projected = asdict(value)
    projected["branches"] = [asdict(branch) for branch in value.branches]
    projected["updated_tracking_refs"] = list(value.updated_tracking_refs)
    projected["pruned_tracking_refs"] = list(value.pruned_tracking_refs)
    return projected


_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_OPERATION_STATES = frozenset({"queued", "running", "succeeded", "failed", "cancelled"})
_OPERATION_ACTIONS = frozenset({"fetch", "publish", "push", "pull"})


def _validate_operation_request(
    value: Any,
    repository: DesignHistoryRepository,
    *,
    action: str,
) -> dict[str, Any]:
    keys = {
        "branch",
        "prune",
        "expected_remote_revision",
        "expected_remote_tip",
        "expected_local_tip",
    }
    if not isinstance(value, dict) or set(value) != keys:
        raise HistoryIntegrityError("remote operation request is malformed")
    branch = value.get("branch")
    if branch is not None:
        try:
            branch = validate_branch_name(branch)
        except InvalidHistoryInput as exc:
            raise HistoryIntegrityError("remote operation branch is invalid") from exc
    if action in {"publish", "push", "pull"} and branch is None:
        raise HistoryIntegrityError("remote operation requires a branch")
    prune = value.get("prune")
    if not isinstance(prune, bool) or (action != "fetch" and prune):
        raise HistoryIntegrityError("remote operation prune contract is invalid")
    expected_remote_revision = value.get("expected_remote_revision")
    try:
        _validate_revision(expected_remote_revision)
    except InvalidHistoryInput as exc:
        raise HistoryIntegrityError(
            "remote operation expected remote revision is invalid"
        ) from exc
    expected_remote_tip = value.get("expected_remote_tip")
    expected_local_tip = value.get("expected_local_tip")
    for label, oid in (
        ("remote", expected_remote_tip),
        ("local", expected_local_tip),
    ):
        if oid is not None:
            try:
                repository._validate_oid(oid)
            except InvalidHistoryInput as exc:
                raise HistoryIntegrityError(
                    f"remote operation expected {label} tip is invalid"
                ) from exc
    if action == "push" and expected_remote_tip is None:
        raise HistoryIntegrityError("push operation requires an expected remote tip")
    if action != "push" and expected_remote_tip is not None:
        raise HistoryIntegrityError("remote operation has an unexpected remote tip")
    if action in {"publish", "push", "pull"} and expected_local_tip is None:
        raise HistoryIntegrityError(
            f"{action} operation requires an expected local tip"
        )
    if action == "fetch" and expected_local_tip is not None:
        raise HistoryIntegrityError("remote operation has an unexpected local tip")
    return {
        "branch": branch,
        "prune": prune,
        "expected_remote_revision": expected_remote_revision,
        "expected_remote_tip": expected_remote_tip,
        "expected_local_tip": expected_local_tip,
    }


def _validate_operation_error(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"code", "message", "details"}:
        raise HistoryIntegrityError("remote operation error is malformed")
    try:
        error = RemoteHistoryError(
            value.get("code"), value.get("message"), details=value.get("details") or {}
        )
    except (TypeError, ValueError) as exc:
        raise HistoryIntegrityError("remote operation error is invalid") from exc
    return error.as_dict()


def _validate_operation_result(
    value: Any, repository: DesignHistoryRepository
) -> dict[str, Any] | None:
    if value is None:
        return None
    expected = {
        "operation_id",
        "action",
        "remote",
        "branches",
        "updated_tracking_refs",
        "pruned_tracking_refs",
        "local_branch_updated",
        "remote_branch_updated",
        "atomic_transport",
        "reconciled_after_interrupt",
    }
    if not isinstance(value, dict) or set(value) != expected:
        raise HistoryIntegrityError("remote operation result is malformed")
    _validate_operation_id(value.get("operation_id"))
    if value.get("action") not in _OPERATION_ACTIONS:
        raise HistoryIntegrityError("remote operation result action is invalid")
    try:
        validate_remote_name(value.get("remote"))
    except InvalidHistoryInput as exc:
        raise HistoryIntegrityError("remote operation result remote is invalid") from exc
    branches = value.get("branches")
    if not isinstance(branches, list) or len(branches) > MAX_REMOTE_REF_CHANGES:
        raise HistoryIntegrityError("remote operation result branches are invalid")
    branch_keys = {
        "remote",
        "branch",
        "local_tip",
        "remote_tip",
        "state",
        "ahead",
        "behind",
    }
    for item in branches:
        if not isinstance(item, dict) or set(item) != branch_keys:
            raise HistoryIntegrityError("remote operation branch result is malformed")
        try:
            validate_remote_name(item.get("remote"))
            validate_branch_name(item.get("branch"))
        except InvalidHistoryInput as exc:
            raise HistoryIntegrityError("remote operation branch result is invalid") from exc
        if item.get("state") not in {
            "absent",
            "remote_only",
            "unpublished",
            "up_to_date",
            "ahead",
            "behind",
            "diverged",
        }:
            raise HistoryIntegrityError("remote operation branch state is invalid")
        for key in ("ahead", "behind"):
            count = item.get(key)
            if not isinstance(count, int) or isinstance(count, bool) or not (
                0 <= count <= MAX_LOG_COMMITS
            ):
                raise HistoryIntegrityError("remote operation ancestry count is invalid")
        for key in ("local_tip", "remote_tip"):
            oid = item.get(key)
            if oid is not None:
                try:
                    repository._validate_oid(oid)
                except InvalidHistoryInput as exc:
                    raise HistoryIntegrityError(
                        "remote operation branch tip is invalid"
                    ) from exc
        if item["remote"] != value["remote"]:
            raise HistoryIntegrityError(
                "remote operation branch result belongs to another remote"
            )
    for key in ("updated_tracking_refs", "pruned_tracking_refs"):
        names = value.get(key)
        if not isinstance(names, list) or len(names) > MAX_REFS:
            raise HistoryIntegrityError("remote operation ref result is invalid")
        try:
            normalized = [validate_branch_name(name) for name in names]
        except InvalidHistoryInput as exc:
            raise HistoryIntegrityError("remote operation ref result is invalid") from exc
        if normalized != sorted(set(normalized)):
            raise HistoryIntegrityError("remote operation ref result is not canonical")
    for key in (
        "local_branch_updated",
        "remote_branch_updated",
        "reconciled_after_interrupt",
    ):
        if not isinstance(value.get(key), bool):
            raise HistoryIntegrityError("remote operation boolean result is invalid")
    if value.get("atomic_transport") is not None and not isinstance(
        value.get("atomic_transport"), bool
    ):
        raise HistoryIntegrityError("remote operation atomic result is invalid")
    return value


class RemoteOperationStore:
    """Bounded durable operation identities and terminal remote results."""

    def __init__(self, repository: DesignHistoryRepository):
        self.repository = repository
        self.path = repository.root / "REMOTE_OPERATIONS.json"
        self.lock_path = repository.root / ".remote-operations.lock"

    @contextlib.contextmanager
    def _lock(self) -> Iterator[None]:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.lock_path, flags, 0o600)
        locked = False
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise HistoryIntegrityError(
                    "remote operation lock must be a singly linked regular file"
                )
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            locked = True
            path_info = self.lock_path.lstat()
            if (
                not stat.S_ISREG(path_info.st_mode)
                or path_info.st_nlink != 1
                or path_info.st_dev != info.st_dev
                or path_info.st_ino != info.st_ino
            ):
                raise HistoryIntegrityError("remote operation lock changed while held")
            yield
        finally:
            if locked:
                with contextlib.suppress(OSError):
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def _empty(self) -> dict[str, Any]:
        return {
            "schema": REMOTE_OPERATION_SCHEMA,
            "project_id": self.repository.project_id,
            "object_format": self.repository.object_format,
            "store_revision": 1,
            "operations": [],
        }

    def _validate_record(self, value: Any) -> dict[str, Any]:
        expected = {
            "id",
            "idempotency_key",
            "run_id",
            "project_id",
            "action",
            "remote",
            "request",
            "state",
            "cancel_requested",
            "created_at",
            "updated_at",
            "result",
            "error",
        }
        if not isinstance(value, dict) or set(value) != expected:
            raise HistoryIntegrityError("remote operation record is malformed")
        operation_id = _validate_operation_id(value.get("id"))
        try:
            idempotency_key = _validate_idempotency_key(
                value.get("idempotency_key")
            )
        except InvalidHistoryInput as exc:
            raise HistoryIntegrityError(
                "remote operation idempotency key is invalid"
            ) from exc
        run_id = value.get("run_id")
        if not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None:
            raise HistoryIntegrityError("remote operation run ID is invalid")
        if value.get("project_id") != self.repository.project_id:
            raise HistoryIntegrityError("remote operation belongs to another project")
        action = value.get("action")
        if action not in _OPERATION_ACTIONS:
            raise HistoryIntegrityError("remote operation action is invalid")
        try:
            remote = validate_remote_name(value.get("remote"))
        except InvalidHistoryInput as exc:
            raise HistoryIntegrityError("remote operation remote is invalid") from exc
        request = _validate_operation_request(
            value.get("request"), self.repository, action=action
        )
        state = value.get("state")
        if state not in _OPERATION_STATES:
            raise HistoryIntegrityError("remote operation state is invalid")
        if not isinstance(value.get("cancel_requested"), bool):
            raise HistoryIntegrityError("remote operation cancellation state is invalid")
        for key in ("created_at", "updated_at"):
            _validate_timestamp(value.get(key), label="remote operation")
        result = _validate_operation_result(value.get("result"), self.repository)
        error = _validate_operation_error(value.get("error"))
        if result is not None and (
            result["operation_id"] != operation_id
            or result["action"] != action
            or result["remote"] != remote
        ):
            raise HistoryIntegrityError(
                "remote operation result identity does not match its record"
            )
        if state == "succeeded" and (result is None or error is not None):
            raise HistoryIntegrityError("successful remote operation result is inconsistent")
        if state in {"failed", "cancelled"} and (result is not None or error is None):
            raise HistoryIntegrityError("failed remote operation result is inconsistent")
        if state in {"queued", "running"} and (result is not None or error is not None):
            raise HistoryIntegrityError("active remote operation result is inconsistent")
        return {
            "id": operation_id,
            "idempotency_key": idempotency_key,
            "run_id": run_id,
            "project_id": self.repository.project_id,
            "action": action,
            "remote": remote,
            "request": request,
            "state": state,
            "cancel_requested": value["cancel_requested"],
            "created_at": value["created_at"],
            "updated_at": value["updated_at"],
            "result": result,
            "error": error,
        }

    def _validate_document(self, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict) or set(value) != {
            "schema",
            "project_id",
            "object_format",
            "store_revision",
            "operations",
        }:
            raise HistoryIntegrityError("remote operation store has an invalid shape")
        if value.get("schema") != REMOTE_OPERATION_SCHEMA:
            raise HistoryIntegrityError("remote operation store has the wrong schema")
        if value.get("project_id") != self.repository.project_id:
            raise HistoryIntegrityError("remote operation store belongs to another project")
        if value.get("object_format") != self.repository.object_format:
            raise HistoryIntegrityError("remote operation object format is inconsistent")
        _validate_revision(value.get("store_revision"))
        operations = value.get("operations")
        if not isinstance(operations, list) or len(operations) > MAX_REMOTE_OPERATIONS:
            raise HistoryIntegrityError("remote operation store exceeds its record limit")
        validated = [self._validate_record(item) for item in operations]
        ids = [item["id"] for item in validated]
        if len(ids) != len(set(ids)):
            raise HistoryIntegrityError("remote operation store contains duplicate IDs")
        idempotency_keys = [item["idempotency_key"] for item in validated]
        if len(idempotency_keys) != len(set(idempotency_keys)):
            raise HistoryIntegrityError(
                "remote operation store contains duplicate idempotency keys"
            )
        if validated != sorted(validated, key=lambda item: (item["created_at"], item["id"])):
            raise HistoryIntegrityError("remote operation store is not canonically ordered")
        return {**value, "operations": validated}

    def _read_unlocked(self) -> dict[str, Any]:
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return self._empty()
        except OSError as exc:
            raise HistoryIntegrityError("remote operation store is unreadable") from exc
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > MAX_REMOTE_OPERATIONS_BYTES
            or info.st_mode & 0o077
        ):
            raise HistoryIntegrityError("remote operation storage is unsafe")
        try:
            raw = self.path.read_bytes()
            value = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HistoryIntegrityError("remote operation store is unreadable") from exc
        validated = self._validate_document(value)
        if raw != _canonical_json_bytes(validated):
            raise HistoryIntegrityError("remote operation store is not canonical JSON")
        return validated

    def _write_unlocked(self, value: Mapping[str, Any]) -> None:
        validated = self._validate_document(dict(value))
        payload = _canonical_json_bytes(validated)
        if len(payload) > MAX_REMOTE_OPERATIONS_BYTES:
            raise HistoryIntegrityError("remote operation store exceeds its byte limit")
        temporary = self.repository.root / f".REMOTE_OPERATIONS.{uuid.uuid4()}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(temporary, flags, 0o600)
        try:
            view = memoryview(payload)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("remote operation write made no progress")
                view = view[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            os.replace(temporary, self.path)
            os.chmod(self.path, 0o600, follow_symlinks=False)
            directory = os.open(
                self.repository.root,
                os.O_RDONLY | getattr(os, "O_CLOEXEC", 0),
            )
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()

    @staticmethod
    def _prune_terminal(operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        while len(operations) >= MAX_REMOTE_OPERATIONS:
            index = next(
                (
                    position
                    for position, item in enumerate(operations)
                    if item["state"] in {"succeeded", "failed", "cancelled"}
                ),
                None,
            )
            if index is None:
                raise RemoteHistoryError(
                    "operation_conflict",
                    "remote operation store has reached its active-operation limit",
                )
            operations.pop(index)
        return operations

    def _fit_document(
        self,
        document: Mapping[str, Any],
        *,
        preserve_id: str | None,
    ) -> dict[str, Any]:
        value = dict(document)
        operations = list(value["operations"])
        while True:
            value["operations"] = operations
            if (
                len(operations) <= MAX_REMOTE_OPERATIONS
                and len(_canonical_json_bytes(value)) <= MAX_REMOTE_OPERATIONS_BYTES
            ):
                return value
            removable = next(
                (
                    index
                    for index, item in enumerate(operations)
                    if item["state"] in {"succeeded", "failed", "cancelled"}
                    and item["id"] != preserve_id
                ),
                None,
            )
            if removable is None:
                raise HistoryIntegrityError(
                    "remote operation store cannot fit its active records"
                )
            operations.pop(removable)

    def create(
        self,
        *,
        run_id: str,
        action: str,
        remote: str,
        branch: str | None = None,
        prune: bool = False,
        expected_remote_revision: int,
        expected_remote_tip: str | None = None,
        expected_local_tip: str | None = None,
    ) -> dict[str, Any]:
        record, replayed = self.create_idempotent(
            idempotency_key=str(uuid.uuid4()),
            run_id=run_id,
            action=action,
            remote=remote,
            branch=branch,
            prune=prune,
            expected_remote_revision=expected_remote_revision,
            expected_remote_tip=expected_remote_tip,
            expected_local_tip=expected_local_tip,
        )
        assert not replayed
        return record

    def create_idempotent(
        self,
        *,
        idempotency_key: str,
        run_id: str,
        action: str,
        remote: str,
        branch: str | None = None,
        prune: bool = False,
        expected_remote_revision: int,
        expected_remote_tip: str | None = None,
        expected_local_tip: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        idempotency_key = _validate_idempotency_key(idempotency_key)
        if not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None:
            raise InvalidHistoryInput("remote operation run ID is invalid")
        if action not in _OPERATION_ACTIONS:
            raise InvalidHistoryInput("remote operation action is invalid")
        remote = validate_remote_name(remote)
        try:
            request = _validate_operation_request(
                {
                    "branch": branch,
                    "prune": prune,
                    "expected_remote_revision": expected_remote_revision,
                    "expected_remote_tip": expected_remote_tip,
                    "expected_local_tip": expected_local_tip,
                },
                self.repository,
                action=action,
            )
        except HistoryIntegrityError as exc:
            raise InvalidHistoryInput("remote operation request is invalid") from exc
        now = _utc_now()
        record = {
            "id": str(uuid.uuid4()),
            "idempotency_key": idempotency_key,
            "run_id": run_id,
            "project_id": self.repository.project_id,
            "action": action,
            "remote": remote,
            "request": request,
            "state": "queued",
            "cancel_requested": False,
            "created_at": now,
            "updated_at": now,
            "result": None,
            "error": None,
        }
        with self._lock():
            document = self._read_unlocked()
            replay = next(
                (
                    operation
                    for operation in document["operations"]
                    if operation["idempotency_key"] == idempotency_key
                ),
                None,
            )
            if replay is not None:
                expected_identity = {
                    "run_id": run_id,
                    "action": action,
                    "remote": remote,
                    "request": request,
                }
                if any(
                    replay[key] != expected
                    for key, expected in expected_identity.items()
                ):
                    raise RemoteHistoryError(
                        "idempotency_conflict",
                        "remote operation idempotency key was reused with another request",
                    )
                return dict(replay), True
            operations = self._prune_terminal(list(document["operations"]))
            operations.append(record)
            document = {
                **document,
                "store_revision": document["store_revision"] + 1,
                "operations": operations,
            }
            document = self._fit_document(document, preserve_id=record["id"])
            self._write_unlocked(document)
        return dict(record), False

    def get(self, operation_id: str) -> dict[str, Any] | None:
        operation_id = _validate_operation_id(operation_id)
        with self._lock():
            document = self._read_unlocked()
        return next(
            (dict(item) for item in document["operations"] if item["id"] == operation_id),
            None,
        )

    def get_by_idempotency_key(
        self,
        idempotency_key: str,
    ) -> dict[str, Any] | None:
        idempotency_key = _validate_idempotency_key(idempotency_key)
        with self._lock():
            document = self._read_unlocked()
        return next(
            (
                dict(item)
                for item in document["operations"]
                if item["idempotency_key"] == idempotency_key
            ),
            None,
        )

    def list(self, *, run_id: str | None = None, limit: int = 50) -> tuple[dict[str, Any], ...]:
        if run_id is not None and (
            not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None
        ):
            raise InvalidHistoryInput("remote operation run ID is invalid")
        if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 200):
            raise InvalidHistoryInput("remote operation list limit is invalid")
        with self._lock():
            document = self._read_unlocked()
        values = [
            dict(item)
            for item in document["operations"]
            if run_id is None or item["run_id"] == run_id
        ]
        return tuple(reversed(values[-limit:]))

    def _replace(
        self,
        operation_id: str,
        transform: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        operation_id = _validate_operation_id(operation_id)
        with self._lock():
            document = self._read_unlocked()
            updated: dict[str, Any] | None = None
            operations = []
            for item in document["operations"]:
                if item["id"] != operation_id:
                    operations.append(item)
                    continue
                updated = self._validate_record(transform(dict(item)))
                operations.append(updated)
            if updated is None:
                raise KeyError(operation_id)
            document = {
                **document,
                "store_revision": document["store_revision"] + 1,
                "operations": operations,
            }
            document = self._fit_document(document, preserve_id=operation_id)
            self._write_unlocked(document)
            return dict(updated)

    def mark_running(self, operation_id: str) -> dict[str, Any]:
        def transform(record: dict[str, Any]) -> dict[str, Any]:
            if record["state"] != "queued":
                return record
            if record["cancel_requested"]:
                return {
                    **record,
                    "state": "cancelled",
                    "updated_at": _utc_now(),
                    "error": RemoteHistoryError(
                        "cancelled", "remote operation was cancelled before it started"
                    ).as_dict(),
                }
            return {**record, "state": "running", "updated_at": _utc_now()}

        return self._replace(operation_id, transform)

    def request_cancel(self, operation_id: str) -> dict[str, Any]:
        def transform(record: dict[str, Any]) -> dict[str, Any]:
            if record["state"] in {"succeeded", "failed", "cancelled"}:
                return record
            if record["state"] == "queued":
                return {
                    **record,
                    "state": "cancelled",
                    "cancel_requested": True,
                    "updated_at": _utc_now(),
                    "error": RemoteHistoryError(
                        "cancelled", "remote operation was cancelled before it started"
                    ).as_dict(),
                }
            return {
                **record,
                "cancel_requested": True,
                "updated_at": _utc_now(),
            }

        return self._replace(operation_id, transform)

    def succeed(self, operation_id: str, result: RemoteSyncResult) -> dict[str, Any]:
        projected = remote_result_dict(result)

        def transform(record: dict[str, Any]) -> dict[str, Any]:
            if record["state"] not in {"running", "queued"}:
                return record
            return {
                **record,
                "state": "succeeded",
                "updated_at": _utc_now(),
                "result": projected,
                "error": None,
            }

        return self._replace(operation_id, transform)

    def fail(self, operation_id: str, error: RemoteHistoryError) -> dict[str, Any]:
        def transform(record: dict[str, Any]) -> dict[str, Any]:
            if record["state"] in {"succeeded", "failed", "cancelled"}:
                return record
            return {
                **record,
                "state": "cancelled" if error.code == "cancelled" else "failed",
                "updated_at": _utc_now(),
                "result": None,
                "error": error.as_dict(),
            }

        return self._replace(operation_id, transform)

    def recover_interrupted(self) -> int:
        with self._lock():
            document = self._read_unlocked()
            changed = 0
            operations = []
            for item in document["operations"]:
                if item["state"] not in {"queued", "running"}:
                    operations.append(item)
                    continue
                changed += 1
                operations.append(
                    {
                        **item,
                        "state": "failed",
                        "updated_at": _utc_now(),
                        "result": None,
                        "error": RemoteHistoryError(
                            "interrupted",
                            "remote operation was interrupted before a terminal result",
                        ).as_dict(),
                    }
                )
            if changed:
                document = {
                    **document,
                    "store_revision": document["store_revision"] + 1,
                    "operations": operations,
                }
                document = self._fit_document(document, preserve_id=None)
                self._write_unlocked(document)
            return changed
