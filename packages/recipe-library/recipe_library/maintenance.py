"""Race-conscious auditing and pruning for persisted recipe scripts.

Ingestion writes immutable ``recipe_<id>.py`` files before committing their
database rows.  This module deliberately treats the database as authoritative
for content checks while applying a grace period and fresh database lookups
before removing an unclaimed file.
"""

from __future__ import annotations

import errno
import math
import os
import re
import stat
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Generic, Literal, Protocol, TypeVar

from .database import IngestedRecipe, RecipeDatabase
from .script_store_lock import script_store_lock


DEFAULT_ORPHAN_GRACE_SECONDS = 60 * 60
DEFAULT_DATABASE_PAGE_SIZE = 5_000
DEFAULT_REPORT_DETAIL_LIMIT = 1_000

_RECIPE_FILE_RE = re.compile(r"^recipe_([0-9a-f]{64})\.py$")
_TEMP_FILE_RE = re.compile(r"^\.recipe_[^.]+\.py\.[^.]+\.tmp$")

IssueKind = Literal["missing", "corrupt", "orphan", "temporary"]

_REPORT_DETAIL_FIELDS = (
    "missing",
    "corrupt",
    "orphans",
    "temporary",
    "prune_candidates",
    "pruned",
    "prune_skipped",
)

_T = TypeVar("_T")


class ScriptMaintenanceError(RuntimeError):
    """Raised when the script store cannot be inspected safely."""


class RecipeDatabaseLike(Protocol):
    """Database surface needed by the reconciliation tool."""

    path: Path

    def initialize(self) -> None: ...

    def list_recipes_after(
        self,
        *,
        after_id: str | None = None,
        limit: int = 100,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]: ...

    def get(self, recipe_id: str) -> IngestedRecipe | None: ...


@dataclass(frozen=True, slots=True)
class ScriptIssue:
    """One discrepancy between the recipes table and the script directory."""

    kind: IssueKind
    path: Path
    recipe_id: str | None
    reason: str
    size_bytes: int | None = None
    modified_time_ns: int | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "modified_time_ns": self.modified_time_ns,
            "path": str(self.path),
            "reason": self.reason,
            "recipe_id": self.recipe_id,
            "size_bytes": self.size_bytes,
        }


@dataclass(frozen=True, slots=True)
class PruneSkip:
    """A stale orphan that became unsafe to remove after the audit scan."""

    path: Path
    recipe_id: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {
            "path": str(self.path),
            "reason": self.reason,
            "recipe_id": self.recipe_id,
        }


@dataclass(frozen=True, slots=True)
class ScriptStoreReport:
    """Reconciliation result with exact audit counts and bounded issue samples.

    ``counts`` and the detail tuples describe what the audit observed before
    pruning.  ``remaining_issue_counts`` describes the conservative final
    state: only a successfully unlinked orphan is considered repaired.  This
    preserves the original evidence while allowing a fully successful
    destructive reconciliation to report a healthy script store.
    """

    database_path: Path
    scripts_directory: Path
    database_rows: int
    filesystem_entries: int
    valid_scripts: int
    missing: tuple[ScriptIssue, ...]
    corrupt: tuple[ScriptIssue, ...]
    orphans: tuple[ScriptIssue, ...]
    temporary: tuple[ScriptIssue, ...]
    prune_candidates: tuple[ScriptIssue, ...]
    pruned: tuple[Path, ...]
    prune_skipped: tuple[PruneSkip, ...]
    dry_run: bool
    orphan_grace_seconds: float
    counts: Mapping[str, int] = field(default_factory=dict)
    report_detail_limit: int | None = None

    def __post_init__(self) -> None:
        if self.report_detail_limit is not None and (
            isinstance(self.report_detail_limit, bool)
            or not isinstance(self.report_detail_limit, int)
            or self.report_detail_limit < 0
        ):
            raise ValueError("limit must be a non-negative integer or None")
        # The defaults preserve construction compatibility for callers that
        # build a legacy, fully detailed report directly.
        exact_counts = dict(self.counts)
        if not exact_counts:
            exact_counts = {
                name: len(getattr(self, name)) for name in _REPORT_DETAIL_FIELDS
            }
        if set(exact_counts) != set(_REPORT_DETAIL_FIELDS):
            raise ValueError("counts must contain every report detail category")
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in exact_counts.values()
        ):
            raise ValueError("counts values must be non-negative integers")
        for name in _REPORT_DETAIL_FIELDS:
            if exact_counts[name] < len(getattr(self, name)):
                raise ValueError("counts cannot be smaller than retained details")
            if (
                self.report_detail_limit is not None
                and len(getattr(self, name)) > self.report_detail_limit
            ):
                raise ValueError("retained details cannot exceed limit")
        if exact_counts["pruned"] > exact_counts["prune_candidates"]:
            raise ValueError("pruned count cannot exceed prune candidates")
        if exact_counts["prune_candidates"] > exact_counts["orphans"]:
            raise ValueError("prune candidates count cannot exceed orphans")
        object.__setattr__(self, "counts", MappingProxyType(exact_counts))

    @property
    def healthy(self) -> bool:
        """Whether no audited issue remains after this reconciliation.

        A prune skip is deliberately still unhealthy because the corresponding
        audited orphan was not confirmed removed.  Dry runs and non-prunable
        orphans remain unhealthy for the same reason.
        """

        return not any(self.remaining_issue_counts.values())

    @property
    def remaining_issue_counts(self) -> Mapping[str, int]:
        """Exact conservative issue counts after confirmed pruning.

        Missing, corrupt, and temporary entries are never repaired by this
        operation.  The final orphan count subtracts only successful unlinks,
        not candidates or skipped attempts.
        """

        return MappingProxyType(
            {
                "missing": self.counts["missing"],
                "corrupt": self.counts["corrupt"],
                "orphans": self.counts["orphans"] - self.counts["pruned"],
                "temporary": self.counts["temporary"],
            }
        )

    @property
    def omitted(self) -> Mapping[str, int]:
        return MappingProxyType(
            {
                name: self.counts[name] - len(getattr(self, name))
                for name in _REPORT_DETAIL_FIELDS
            }
        )

    @property
    def details_truncated(self) -> bool:
        return any(self.omitted.values())

    def as_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "corrupt": [issue.as_dict() for issue in self.corrupt],
            "database_path": str(self.database_path),
            "database_rows": self.database_rows,
            "dry_run": self.dry_run,
            "filesystem_entries": self.filesystem_entries,
            "healthy": self.healthy,
            "missing": [issue.as_dict() for issue in self.missing],
            "orphan_grace_seconds": self.orphan_grace_seconds,
            "orphans": [issue.as_dict() for issue in self.orphans],
            "prune_candidates": [issue.as_dict() for issue in self.prune_candidates],
            "prune_skipped": [item.as_dict() for item in self.prune_skipped],
            "pruned": [str(path) for path in self.pruned],
            "scripts_directory": str(self.scripts_directory),
            "temporary": [issue.as_dict() for issue in self.temporary],
            "valid_scripts": self.valid_scripts,
        }
        # Append bounded-report metadata so all legacy keys retain their values
        # and shape when ``limit=None``.
        result["counts"] = dict(self.counts)
        result["omitted"] = dict(self.omitted)
        result["details_truncated"] = self.details_truncated
        result["report_detail_limit"] = self.report_detail_limit
        result["remaining_issue_counts"] = dict(self.remaining_issue_counts)
        return result


@dataclass(slots=True)
class _DetailCollector(Generic[_T]):
    """Count every detail while materializing only the retained prefix."""

    limit: int | None
    count: int = 0
    details: list[_T] = field(default_factory=list)

    @property
    def wants_detail(self) -> bool:
        return self.limit is None or len(self.details) < self.limit

    def add(self, detail: _T | Callable[[], _T]) -> None:
        self.count += 1
        if not self.wants_detail:
            return
        self.details.append(detail() if callable(detail) else detail)


@dataclass(frozen=True, slots=True)
class _Fingerprint:
    device: int
    inode: int
    mode: int
    size: int
    modified_time_ns: int
    changed_time_ns: int

    @classmethod
    def from_stat(cls, metadata: os.stat_result) -> _Fingerprint:
        return cls(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            mode=metadata.st_mode,
            size=metadata.st_size,
            modified_time_ns=metadata.st_mtime_ns,
            changed_time_ns=metadata.st_ctime_ns,
        )


@dataclass(frozen=True, slots=True)
class _ScannedEntry:
    name: str
    fingerprint: _Fingerprint | None
    stat_error: str | None = None


def _issue(
    kind: IssueKind,
    scripts_directory: Path,
    entry: _ScannedEntry | None,
    *,
    name: str,
    recipe_id: str | None,
    reason: str,
) -> ScriptIssue:
    fingerprint = None if entry is None else entry.fingerprint
    return ScriptIssue(
        kind=kind,
        path=scripts_directory / name,
        recipe_id=recipe_id,
        reason=reason,
        size_bytes=None if fingerprint is None else fingerprint.size,
        modified_time_ns=None if fingerprint is None else fingerprint.modified_time_ns,
    )


def _open_scripts_directory(path: Path) -> int | None:
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ScriptMaintenanceError(
                f"scripts path must be a real directory, not a symlink or file: {path}"
            ) from exc
        raise ScriptMaintenanceError(f"cannot open scripts directory {path}: {exc}") from exc
    try:
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise ScriptMaintenanceError(f"scripts path is not a directory: {path}")
    except Exception:
        os.close(descriptor)
        raise
    return descriptor


def _scan_directory(descriptor: int) -> dict[str, _ScannedEntry]:
    entries: dict[str, _ScannedEntry] = {}
    try:
        with os.scandir(descriptor) as iterator:
            for directory_entry in iterator:
                try:
                    metadata = directory_entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    entries[directory_entry.name] = _ScannedEntry(
                        name=directory_entry.name,
                        fingerprint=None,
                        stat_error=str(exc),
                    )
                else:
                    entries[directory_entry.name] = _ScannedEntry(
                        name=directory_entry.name,
                        fingerprint=_Fingerprint.from_stat(metadata),
                    )
    except OSError as exc:
        raise ScriptMaintenanceError(f"cannot scan scripts directory: {exc}") from exc
    return entries


def _scan_named_entry(descriptor: int, name: str) -> _ScannedEntry | None:
    """Inspect one entry that may have appeared after the directory snapshot."""

    try:
        metadata = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return _ScannedEntry(name=name, fingerprint=None, stat_error=str(exc))
    return _ScannedEntry(name=name, fingerprint=_Fingerprint.from_stat(metadata))


def _open_entry(descriptor: int, name: str) -> int:
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    return os.open(name, flags, dir_fd=descriptor)


def _read_unchanged_entry(
    directory_descriptor: int,
    entry: _ScannedEntry,
) -> tuple[bytes | None, str | None]:
    expected = entry.fingerprint
    if expected is None:
        return None, entry.stat_error or "file metadata could not be inspected"
    if not stat.S_ISREG(expected.mode):
        return None, "script path is not a regular file"
    try:
        descriptor = _open_entry(directory_descriptor, entry.name)
    except OSError as exc:
        return None, f"script could not be opened safely: {exc}"
    try:
        opened = _Fingerprint.from_stat(os.fstat(descriptor))
        if opened != expected or not stat.S_ISREG(opened.mode):
            return None, "script changed during audit"
        chunks: list[bytes] = []
        while True:
            chunk = os.read(descriptor, 64 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        if _Fingerprint.from_stat(os.fstat(descriptor)) != opened:
            return None, "script changed while its bytes were being verified"
        return b"".join(chunks), None
    except OSError as exc:
        return None, f"script could not be read safely: {exc}"
    finally:
        os.close(descriptor)


def _iter_recipes(
    database: RecipeDatabaseLike,
    *,
    page_size: int,
) -> Iterator[IngestedRecipe]:
    after_id: str | None = None
    while True:
        page = database.list_recipes_after(after_id=after_id, limit=page_size)
        if len(page) > page_size:
            raise ScriptMaintenanceError("database returned more rows than requested")
        if not page:
            return
        for recipe in page:
            if after_id is not None and recipe.id <= after_id:
                raise ScriptMaintenanceError(
                    "database keyset page is not strictly ordered after its cursor"
                )
            yield recipe
            after_id = recipe.id
        if len(page) < page_size:
            return


def _audit_owned_recipe(
    recipe: IngestedRecipe,
    *,
    scripts_path: Path,
    directory_descriptor: int | None,
    entries: dict[str, _ScannedEntry],
    missing: _DetailCollector[ScriptIssue],
    corrupt: _DetailCollector[ScriptIssue],
) -> bool:
    """Remove and verify one database-owned entry, returning whether it is valid."""

    name = f"recipe_{recipe.id}.py"
    entry = entries.pop(name, None)
    if entry is None and directory_descriptor is not None:
        entry = _scan_named_entry(directory_descriptor, name)
    if entry is None:
        missing.add(
            lambda: _issue(
                "missing",
                scripts_path,
                None,
                name=name,
                recipe_id=recipe.id,
                reason="database row has no script file",
            )
        )
        return False
    if directory_descriptor is None:
        raise AssertionError("entry exists without an open scripts directory")
    try:
        expected_bytes = recipe.source_code.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ScriptMaintenanceError(
            f"database recipe {recipe.id} contains non-UTF-8 source text"
        ) from exc
    if entry.fingerprint is not None and entry.fingerprint.size != len(expected_bytes):
        actual_bytes = None
        read_error = "script size does not match database source_code bytes"
    else:
        actual_bytes, read_error = _read_unchanged_entry(
            directory_descriptor,
            entry,
        )
    if read_error is not None:
        corrupt.add(
            lambda: _issue(
                "corrupt",
                scripts_path,
                entry,
                name=name,
                recipe_id=recipe.id,
                reason=read_error,
            )
        )
        return False
    if actual_bytes != expected_bytes:
        corrupt.add(
            lambda: _issue(
                "corrupt",
                scripts_path,
                entry,
                name=name,
                recipe_id=recipe.id,
                reason="script bytes do not exactly match database source_code",
            )
        )
        return False
    return True


def _is_stale(entry: _ScannedEntry, *, now_ns: int, grace_ns: int) -> bool:
    fingerprint = entry.fingerprint
    return bool(
        fingerprint is not None
        and stat.S_ISREG(fingerprint.mode)
        and fingerprint.modified_time_ns <= now_ns - grace_ns
    )


def _same_current_entry(
    directory_descriptor: int,
    entry: _ScannedEntry,
    *,
    now_ns: int,
    grace_ns: int,
) -> tuple[bool, str]:
    expected = entry.fingerprint
    if expected is None or not stat.S_ISREG(expected.mode):
        return False, "entry is not a regular file"
    try:
        current = _Fingerprint.from_stat(
            os.stat(entry.name, dir_fd=directory_descriptor, follow_symlinks=False)
        )
    except FileNotFoundError:
        return False, "entry disappeared after audit"
    except OSError as exc:
        return False, f"entry could not be re-inspected: {exc}"
    if current != expected:
        return False, "entry changed after audit"
    if current.modified_time_ns > now_ns - grace_ns:
        return False, "entry is now inside the grace period"
    return True, ""


def _prune_one(
    database: RecipeDatabaseLike,
    directory_descriptor: int,
    entry: _ScannedEntry,
    *,
    recipe_id: str,
    now_ns: int,
    grace_ns: int,
) -> str | None:
    """Remove one unchanged stale orphan, or return why it was preserved."""

    try:
        opened_descriptor = _open_entry(directory_descriptor, entry.name)
    except OSError as exc:
        return f"entry could not be opened safely: {exc}"
    try:
        opened = _Fingerprint.from_stat(os.fstat(opened_descriptor))
        if opened != entry.fingerprint or not stat.S_ISREG(opened.mode):
            return "entry changed after audit"

        # A first lookup catches a row claimed since the directory scan.  The
        # subsequent identity check catches a path replaced during that lookup.
        if database.get(recipe_id) is not None:
            return "database row appeared after audit"
        unchanged, reason = _same_current_entry(
            directory_descriptor,
            entry,
            now_ns=now_ns,
            grace_ns=grace_ns,
        )
        if not unchanged:
            return reason

        # Keep this final database lookup immediately adjacent to unlink.  If a
        # concurrent ingester has committed ownership, the file is preserved.
        if database.get(recipe_id) is not None:
            return "database row appeared immediately before prune"
        # The database lookup itself can yield to arbitrary storage code.  Recheck
        # the pathname once more so a replacement made during that lookup is not
        # mistaken for the audited orphan represented by ``opened_descriptor``.
        unchanged, reason = _same_current_entry(
            directory_descriptor,
            entry,
            now_ns=now_ns,
            grace_ns=grace_ns,
        )
        if not unchanged:
            return reason
        try:
            os.unlink(entry.name, dir_fd=directory_descriptor)
        except FileNotFoundError:
            return "entry disappeared immediately before prune"
        except OSError as exc:
            return f"entry could not be pruned: {exc}"
        return None
    finally:
        os.close(opened_descriptor)


def _coerce_database(
    database: RecipeDatabaseLike | str | Path,
) -> tuple[RecipeDatabaseLike, bool]:
    if isinstance(database, (str, Path)):
        return RecipeDatabase(database), True
    return database, False


def reconcile_script_store(
    database: RecipeDatabaseLike | str | Path,
    *,
    scripts_directory: str | Path | None = None,
    orphan_grace_seconds: float = DEFAULT_ORPHAN_GRACE_SECONDS,
    dry_run: bool = True,
    database_page_size: int = DEFAULT_DATABASE_PAGE_SIZE,
    report_detail_limit: int | None = DEFAULT_REPORT_DETAIL_LIMIT,
) -> ScriptStoreReport:
    """Audit scripts and optionally prune unchanged, stale, unclaimed orphans.

    ``dry_run`` defaults to true.  Setting it to false only enables deletion for
    canonical recipe files that were already older than ``orphan_grace_seconds``
    at the scan, remain byte-for-byte the same filesystem object, and still have
    no database row in two fresh checks immediately before removal.  Temporary,
    malformed, symlinked, non-regular, valid, and recently modified entries are
    never deleted.  ``report_detail_limit`` caps each detail tuple while exact
    counts are retained; ``None`` restores full legacy details and ``0`` emits
    a summary-only report.
    """

    if not isinstance(dry_run, bool):
        raise TypeError("dry_run must be boolean")
    if (
        isinstance(orphan_grace_seconds, bool)
        or not isinstance(orphan_grace_seconds, (int, float))
        or not math.isfinite(orphan_grace_seconds)
        or orphan_grace_seconds < 0
    ):
        raise ValueError("orphan_grace_seconds must be a finite non-negative number")
    if (
        isinstance(database_page_size, bool)
        or not isinstance(database_page_size, int)
        or database_page_size < 1
    ):
        raise ValueError("database_page_size must be a positive integer")
    if report_detail_limit is not None and (
        isinstance(report_detail_limit, bool)
        or not isinstance(report_detail_limit, int)
        or report_detail_limit < 0
    ):
        raise ValueError("report_detail_limit must be a non-negative integer or None")

    database_handle, owned_database = _coerce_database(database)
    directory_descriptor: int | None = None
    try:
        database_handle.initialize()
        database_path = Path(database_handle.path)
        scripts_path = (
            Path(scripts_directory)
            if scripts_directory is not None
            else database_path.parent / "scripts"
        )
        scan_started_ns = time.time_ns()
        directory_descriptor = _open_scripts_directory(scripts_path)
        entries = {} if directory_descriptor is None else _scan_directory(directory_descriptor)
        filesystem_entries = len(entries)

        missing = _DetailCollector[ScriptIssue](report_detail_limit)
        corrupt = _DetailCollector[ScriptIssue](report_detail_limit)
        valid_scripts = 0
        database_rows = 0
        for recipe in _iter_recipes(database_handle, page_size=database_page_size):
            database_rows += 1
            if _audit_owned_recipe(
                recipe,
                scripts_path=scripts_path,
                directory_descriptor=directory_descriptor,
                entries=entries,
                missing=missing,
                corrupt=corrupt,
            ):
                valid_scripts += 1

        # A row committed with an ID behind the current keyset cursor cannot
        # appear in a later page.  Recheck canonical files left by the scan so
        # such a concurrent owner is audited instead of reported as an orphan.
        for name in sorted(tuple(entries)):
            match = _RECIPE_FILE_RE.fullmatch(name)
            if match is None:
                continue
            recipe_id = match.group(1)
            recipe = database_handle.get(recipe_id)
            if recipe is None:
                continue
            if recipe.id != recipe_id:
                raise ScriptMaintenanceError(
                    "database returned a recipe that does not match the requested ID"
                )
            database_rows += 1
            if _audit_owned_recipe(
                recipe,
                scripts_path=scripts_path,
                directory_descriptor=directory_descriptor,
                entries=entries,
                missing=missing,
                corrupt=corrupt,
            ):
                valid_scripts += 1

        orphans = _DetailCollector[ScriptIssue](report_detail_limit)
        temporary = _DetailCollector[ScriptIssue](report_detail_limit)
        prune_candidates = _DetailCollector[ScriptIssue](report_detail_limit)
        pruned = _DetailCollector[Path](report_detail_limit)
        prune_skipped = _DetailCollector[PruneSkip](report_detail_limit)
        grace_ns = int(float(orphan_grace_seconds) * 1_000_000_000)
        # Destructive mode streams each candidate directly from the filesystem
        # snapshot into its final checks.  The report collectors retain at most
        # ``report_detail_limit`` details, so no second O(orphan count) work list
        # is kept merely to defer pruning until after classification.
        # ``script_store_lock`` uses the supplied path's canonical parent as
        # its namespace.  A custom store may live beside neither the database
        # nor its default ``scripts`` directory, so derive the key from the
        # actual store parent while retaining the database filename as an
        # otherwise ignored placeholder.  In the default layout this remains
        # exactly ``database_path``.
        try:
            script_store_parent = scripts_path.expanduser().resolve(strict=False).parent
        except OSError:
            script_store_parent = scripts_path.expanduser().absolute().parent
        script_store_lock_key = script_store_parent / database_path.name
        mutation_guard = (
            script_store_lock(script_store_lock_key, required=True)
            if not dry_run
            else nullcontext()
        )
        with mutation_guard:
            for name, entry in sorted(entries.items()):
                if _TEMP_FILE_RE.fullmatch(name) or name.endswith(".tmp"):
                    temporary.add(
                        lambda name=name, entry=entry: _issue(
                            "temporary",
                            scripts_path,
                            entry,
                            name=name,
                            recipe_id=None,
                            reason="unfinished ingestion temporary file",
                        )
                    )
                    continue
                match = _RECIPE_FILE_RE.fullmatch(name)
                recipe_id = None if match is None else match.group(1)
                reason = (
                    "canonical script file has no database row"
                    if recipe_id is not None
                    else "unexpected non-canonical entry is not owned by a database row"
                )
                issue_reason = (
                    reason
                    if entry.stat_error is None
                    else f"{reason}; {entry.stat_error}"
                )
                orphans.add(
                    lambda name=name,
                    entry=entry,
                    recipe_id=recipe_id,
                    issue_reason=issue_reason: _issue(
                        "orphan",
                        scripts_path,
                        entry,
                        name=name,
                        recipe_id=recipe_id,
                        reason=issue_reason,
                    )
                )
                if recipe_id is None or not _is_stale(
                    entry,
                    now_ns=scan_started_ns,
                    grace_ns=grace_ns,
                ):
                    continue
                prune_candidates.add(
                    lambda name=name,
                    entry=entry,
                    recipe_id=recipe_id,
                    issue_reason=issue_reason: _issue(
                        "orphan",
                        scripts_path,
                        entry,
                        name=name,
                        recipe_id=recipe_id,
                        reason=issue_reason,
                    )
                )
                if dry_run:
                    continue
                if directory_descriptor is None:
                    raise AssertionError(
                        "prune candidate exists without an open scripts directory"
                    )
                candidate_path = scripts_path / name
                skip_reason = _prune_one(
                    database_handle,
                    directory_descriptor,
                    entry,
                    recipe_id=recipe_id,
                    now_ns=scan_started_ns,
                    grace_ns=grace_ns,
                )
                if skip_reason is None:
                    pruned.add(candidate_path)
                else:
                    prune_skipped.add(
                        lambda candidate_path=candidate_path,
                        recipe_id=recipe_id,
                        skip_reason=skip_reason: PruneSkip(
                            path=candidate_path,
                            recipe_id=recipe_id,
                            reason=skip_reason,
                        )
                    )

        counts = {
            "missing": missing.count,
            "corrupt": corrupt.count,
            "orphans": orphans.count,
            "temporary": temporary.count,
            "prune_candidates": prune_candidates.count,
            "pruned": pruned.count,
            "prune_skipped": prune_skipped.count,
        }

        return ScriptStoreReport(
            database_path=database_path,
            scripts_directory=scripts_path,
            database_rows=database_rows,
            filesystem_entries=filesystem_entries,
            valid_scripts=valid_scripts,
            missing=tuple(missing.details),
            corrupt=tuple(corrupt.details),
            orphans=tuple(orphans.details),
            temporary=tuple(temporary.details),
            prune_candidates=tuple(prune_candidates.details),
            pruned=tuple(pruned.details),
            prune_skipped=tuple(prune_skipped.details),
            dry_run=dry_run,
            orphan_grace_seconds=float(orphan_grace_seconds),
            counts=counts,
            report_detail_limit=report_detail_limit,
        )
    finally:
        if directory_descriptor is not None:
            os.close(directory_descriptor)
        if owned_database:
            close = getattr(database_handle, "close", None)
            if close is not None:
                close()


def audit_script_store(
    database: RecipeDatabaseLike | str | Path,
    *,
    scripts_directory: str | Path | None = None,
    orphan_grace_seconds: float = DEFAULT_ORPHAN_GRACE_SECONDS,
    database_page_size: int = DEFAULT_DATABASE_PAGE_SIZE,
    report_detail_limit: int | None = DEFAULT_REPORT_DETAIL_LIMIT,
) -> ScriptStoreReport:
    """Read-only convenience wrapper around :func:`reconcile_script_store`."""

    return reconcile_script_store(
        database,
        scripts_directory=scripts_directory,
        orphan_grace_seconds=orphan_grace_seconds,
        dry_run=True,
        database_page_size=database_page_size,
        report_detail_limit=report_detail_limit,
    )


__all__ = [
    "DEFAULT_DATABASE_PAGE_SIZE",
    "DEFAULT_ORPHAN_GRACE_SECONDS",
    "DEFAULT_REPORT_DETAIL_LIMIT",
    "PruneSkip",
    "RecipeDatabaseLike",
    "ScriptIssue",
    "ScriptMaintenanceError",
    "ScriptStoreReport",
    "audit_script_store",
    "reconcile_script_store",
]
