#!/usr/bin/env python3
"""Remove one explicitly contained path without following symlinks."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import pwd
import shutil
import stat
from typing import Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]


class SafeRemoveError(ValueError):
    """Raised when a requested removal is missing, ambiguous, or unsafe."""


@dataclass(frozen=True)
class RemovalPlan:
    """A validated removal anchored to the target's resolved parent directory."""

    requested_target: Path
    allowed_root: Path
    resolved_parent: Path
    target_name: str
    parent_device: int
    parent_inode: int
    target_device: int
    target_inode: int
    target_mode: int


def actual_home() -> Path:
    """Return the login home from the password database, never from ``HOME``."""

    try:
        passwd_home = pwd.getpwuid(os.getuid()).pw_dir
    except (KeyError, OSError) as exc:
        raise SafeRemoveError("cannot determine the actual passwd home") from exc
    if not passwd_home:
        raise SafeRemoveError("passwd entry has an empty home directory")
    return Path(passwd_home).resolve(strict=False)


def _absolute_unambiguous_path(value: str | os.PathLike[str], label: str) -> Path:
    raw = os.fspath(value)
    if not isinstance(raw, str):
        raise SafeRemoveError(f"{label} must be text")
    if not raw:
        raise SafeRemoveError(f"{label} must not be empty")
    if raw != raw.strip() or any(ord(character) < 32 for character in raw):
        raise SafeRemoveError(f"{label} contains ambiguous whitespace or control characters")
    if not os.path.isabs(raw):
        raise SafeRemoveError(f"{label} must be an absolute path")
    if raw.startswith("//") or os.path.normpath(raw) != raw:
        raise SafeRemoveError(
            f"{label} must be normalized without '.', '..', duplicate separators, or a trailing slash"
        )
    return Path(raw)


def _is_strict_descendant(path: Path, root: Path) -> bool:
    if path == root:
        return False
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _is_same_as_or_ancestor(candidate: Path, protected: Path) -> bool:
    try:
        protected.relative_to(candidate)
    except ValueError:
        return False
    return True


def _protected_paths() -> tuple[tuple[str, Path], ...]:
    return (
        ("filesystem root", Path("/")),
        ("actual passwd home", actual_home()),
        ("repository root", REPO_ROOT),
        ("current working directory", Path.cwd().resolve(strict=False)),
    )


def _matches_protected_path_or_ancestor(
    target_status: os.stat_result,
    protected: Path,
) -> bool:
    """Compare filesystem identities without dereferencing a target symlink."""

    if stat.S_ISLNK(target_status.st_mode):
        return False
    candidate = protected
    while True:
        try:
            candidate_status = os.stat(candidate)
        except OSError:
            pass
        else:
            if (
                candidate_status.st_dev == target_status.st_dev
                and candidate_status.st_ino == target_status.st_ino
            ):
                return True
        if candidate.parent == candidate:
            return False
        candidate = candidate.parent


def _open_directory(path: Path) -> int:
    flags = os.O_RDONLY
    flags |= getattr(os, "O_DIRECTORY", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        return os.open(path, flags)
    except OSError as exc:
        raise SafeRemoveError(f"cannot safely open parent directory {path}: {exc}") from exc


def plan_removal(
    target_value: str | os.PathLike[str],
    allowed_root_value: str | os.PathLike[str],
) -> RemovalPlan:
    """Validate a target without following its final path component."""

    target = _absolute_unambiguous_path(target_value, "target")
    allowed_root = _absolute_unambiguous_path(allowed_root_value, "allowed root")

    if target == Path("/"):
        raise SafeRemoveError("target is the protected filesystem root")
    if not _is_strict_descendant(target, allowed_root):
        raise SafeRemoveError("target must be a strict lexical descendant of the allowed root")

    try:
        resolved_root = allowed_root.resolve(strict=True)
    except OSError as exc:
        raise SafeRemoveError(f"allowed root cannot be resolved: {exc}") from exc
    if not resolved_root.is_dir():
        raise SafeRemoveError("allowed root must resolve to an existing directory")

    try:
        resolved_parent = target.parent.resolve(strict=True)
    except OSError as exc:
        raise SafeRemoveError(f"target parent cannot be resolved: {exc}") from exc
    effective_target = resolved_parent / target.name
    if not _is_strict_descendant(effective_target, resolved_root):
        raise SafeRemoveError("target escapes the allowed root after resolving its parent")

    for label, protected in _protected_paths():
        protected = protected.resolve(strict=False)
        if _is_same_as_or_ancestor(effective_target, protected):
            raise SafeRemoveError(f"target is or contains the protected {label}: {protected}")

    parent_fd = _open_directory(resolved_parent)
    try:
        parent_status = os.fstat(parent_fd)
        try:
            target_status = os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError as exc:
            raise SafeRemoveError(f"target does not exist: {target}") from exc
        except OSError as exc:
            raise SafeRemoveError(f"cannot inspect target {target}: {exc}") from exc
    finally:
        os.close(parent_fd)

    for label, protected in _protected_paths():
        if _matches_protected_path_or_ancestor(target_status, protected):
            raise SafeRemoveError(f"target aliases the protected {label} or one of its ancestors")

    return RemovalPlan(
        requested_target=target,
        allowed_root=resolved_root,
        resolved_parent=resolved_parent,
        target_name=target.name,
        parent_device=parent_status.st_dev,
        parent_inode=parent_status.st_ino,
        target_device=target_status.st_dev,
        target_inode=target_status.st_ino,
        target_mode=target_status.st_mode,
    )


def _same_object(status: os.stat_result, *, device: int, inode: int, mode: int | None = None) -> bool:
    if status.st_dev != device or status.st_ino != inode:
        return False
    return mode is None or stat.S_IFMT(status.st_mode) == stat.S_IFMT(mode)


def execute_removal(plan: RemovalPlan) -> None:
    """Execute a validated plan while anchored to the verified parent directory."""

    parent_fd = _open_directory(plan.resolved_parent)
    try:
        parent_status = os.fstat(parent_fd)
        if not _same_object(
            parent_status,
            device=plan.parent_device,
            inode=plan.parent_inode,
        ):
            raise SafeRemoveError("target parent changed after validation")

        try:
            target_status = os.stat(plan.target_name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError as exc:
            raise SafeRemoveError("target disappeared after validation") from exc
        if not _same_object(
            target_status,
            device=plan.target_device,
            inode=plan.target_inode,
            mode=plan.target_mode,
        ):
            raise SafeRemoveError("target changed after validation")

        if stat.S_ISDIR(target_status.st_mode):
            if not shutil.rmtree.avoids_symlink_attacks:
                raise SafeRemoveError(
                    "this platform cannot remove directory trees without following symlinks"
                )
            shutil.rmtree(plan.target_name, dir_fd=parent_fd)
        else:
            os.unlink(plan.target_name, dir_fd=parent_fd)
    except OSError as exc:
        raise SafeRemoveError(f"removal failed: {exc}") from exc
    finally:
        os.close(parent_fd)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target",
        required=True,
        help="absolute, normalized file, symlink, or directory to remove",
    )
    parser.add_argument(
        "--allowed-root",
        required=True,
        help="absolute, normalized directory that must strictly contain the target",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and report the target without deleting it",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        plan = plan_removal(args.target, args.allowed_root)
        if args.dry_run:
            print(f"DRY-RUN: would remove {plan.requested_target}")
            return 0
        execute_removal(plan)
    except SafeRemoveError as exc:
        parser.error(str(exc))
    print(f"REMOVED: {plan.requested_target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
