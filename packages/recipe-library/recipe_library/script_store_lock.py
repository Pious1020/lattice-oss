"""Cross-process coordination for hash-addressed script-store mutations."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

try:  # pragma: no cover - exercised through the injected unsupported-platform test.
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows and other non-POSIX runtimes.
    _fcntl = None


class ScriptStoreLockError(RuntimeError):
    """Raised when safe cross-process script-store locking is unavailable."""


def script_store_lock_path(database_path: str | Path) -> Path:
    """Return the persistent lock path shared by the default script store.

    Script files live in a directory shared by every database in the same
    parent directory. Keying the lock by the database filename would let
    aliases (including hard links) acquire different locks while mutating that
    same store, so the canonical parent directory is the lock namespace.
    """

    path = Path(database_path).expanduser()
    try:
        canonical_parent = path.parent.resolve(strict=False)
    except OSError:
        canonical_parent = path.parent.absolute()
    return canonical_parent / ".script-store.lock"


def _open_lock_file(path: Path) -> int:
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise ScriptStoreLockError(f"cannot open script-store lock {path}: {exc}") from exc
    try:
        opened = os.fstat(descriptor)
        current = os.stat(path, follow_symlinks=False)
        if (
            not stat.S_ISREG(opened.st_mode)
            or not stat.S_ISREG(current.st_mode)
            or opened.st_dev != current.st_dev
            or opened.st_ino != current.st_ino
            or opened.st_nlink != 1
        ):
            raise ScriptStoreLockError(
                f"script-store lock must be one persistent regular file: {path}"
            )
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


@contextmanager
def script_store_lock(
    database_path: str | Path,
    *,
    required: bool,
) -> Iterator[None]:
    """Hold the exclusive mutation lock, or fail closed when it is required.

    The lock file is intentionally persistent. Removing it would allow two
    processes to lock different inodes for the same database. Kernel advisory
    locks are released automatically when the descriptor closes or a process
    exits.
    """

    if _fcntl is None:
        if required:
            raise ScriptStoreLockError(
                "destructive script-store maintenance requires POSIX flock support"
            )
        yield
        return

    path = script_store_lock_path(database_path)
    descriptor = _open_lock_file(path)
    try:
        try:
            _fcntl.flock(descriptor, _fcntl.LOCK_EX)
        except OSError as exc:
            raise ScriptStoreLockError(
                f"cannot acquire script-store lock {path}: {exc}"
            ) from exc
        current = os.stat(path, follow_symlinks=False)
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(current.st_mode)
            or current.st_dev != opened.st_dev
            or current.st_ino != opened.st_ino
            or opened.st_nlink != 1
        ):
            raise ScriptStoreLockError(
                f"script-store lock changed while it was being acquired: {path}"
            )
        yield
    finally:
        try:
            _fcntl.flock(descriptor, _fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


__all__ = [
    "ScriptStoreLockError",
    "script_store_lock",
    "script_store_lock_path",
]
