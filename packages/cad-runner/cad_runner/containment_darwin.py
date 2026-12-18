"""macOS Sandbox profiles and strong-containment capability validation."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import platform
import shutil
import stat
import subprocess
import sys
import sysconfig
import tempfile
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Sequence

_LOGGER = logging.getLogger(__name__)
_SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
_SYSTEM_RUNTIME_READ_PATHS = (
    # OCCT initializes its Darwin font manager while CadQuery loads. System-wide
    # fonts are runtime data, not caller or user-private input.
    Path("/Library/Fonts"),
    Path("/System/Library"),
    Path("/usr/lib"),
)
_SAFE_DEVICE_READ_PATHS = (
    Path("/dev/null"),
    Path("/dev/random"),
    Path("/dev/urandom"),
)
_PYTHON_PATH_KEYS = ("stdlib", "platstdlib", "purelib", "platlib")
_PYTHON_PREFIX_ATTRIBUTES = (
    "prefix",
    "base_prefix",
    "exec_prefix",
    "base_exec_prefix",
)
_PYTHON_RUNTIME_DIRECTORY_NAMES = frozenset(
    {
        "frameworks",
        "lib",
        "lib64",
        "library",
    }
)
_DARWIN_PACKAGE_MANAGER_PREFIXES = (
    Path("/opt/homebrew"),
    Path("/opt/local"),
    Path("/usr/local"),
)
_UNSAFE_PYTHON_READ_ROOT_SPELLINGS = (
    "/",
    "/Applications",
    "/Library",
    "/System",
    "/Users",
    "/Volumes",
    "/bin",
    "/dev",
    "/etc",
    "/opt",
    "/opt/homebrew",
    "/opt/local",
    "/private",
    "/private/etc",
    "/private/tmp",
    "/private/var",
    "/usr",
    "/usr/bin",
    "/usr/local",
    "/usr/sbin",
    "/sbin",
    "/tmp",
    "/var",
)

_UNSAFE_WRITE_ROOT_SPELLINGS = (
    *_UNSAFE_PYTHON_READ_ROOT_SPELLINGS,
    "/System/Library",
    "/usr/lib",
)

# These roots are too broad to establish interpreter ownership.  ``/usr`` and
# the conventional package-manager prefixes are intentionally absent: they are
# accepted only as validation anchors for a narrower, runtime-shaped descendant
# such as ``lib/python3.13`` or ``Library/Frameworks/Python.framework``.
_UNSAFE_INTERPRETER_PREFIX_SPELLINGS = (
    "/",
    "/Applications",
    "/Library",
    "/System",
    "/Users",
    "/Volumes",
    "/bin",
    "/dev",
    "/etc",
    "/opt",
    "/private",
    "/private/etc",
    "/private/tmp",
    "/private/var",
    "/usr/bin",
    "/usr/sbin",
    "/sbin",
    "/tmp",
    "/var",
)


def _resolved(path: Path) -> Path:
    """Return a canonical absolute path without requiring it to exist."""

    return path.resolve(strict=False)


def _path_key(path: Path) -> str:
    """Return a conservative key for case-insensitive Darwin path matching."""

    return unicodedata.normalize("NFC", str(path)).casefold()


_UNSAFE_PYTHON_READ_ROOT_KEYS = frozenset(
    {_path_key(_resolved(Path(value))) for value in _UNSAFE_PYTHON_READ_ROOT_SPELLINGS}
    | {_path_key(_resolved(Path.home()))}
)
_UNSAFE_WRITE_ROOT_KEYS = frozenset(
    {_path_key(_resolved(Path(value))) for value in _UNSAFE_WRITE_ROOT_SPELLINGS}
    | {_path_key(_resolved(Path.home()))}
)
_UNSAFE_INTERPRETER_PREFIX_KEYS = frozenset(
    {
        _path_key(_resolved(Path(value)))
        for value in _UNSAFE_INTERPRETER_PREFIX_SPELLINGS
    }
    | {_path_key(_resolved(Path.home()))}
)
_UNSAFE_DARWIN_ALIAS_ROOTS = (_resolved(Path("/System/Volumes/Data")),)


def _sbpl_path(path: Path) -> str:
    """Quote one already-vetted absolute path as an SBPL string literal."""

    # SBPL profiles are UTF-8 text.  Preserve non-ASCII path characters rather
    # than relying on JSON ``\u`` escapes, while retaining JSON's safe quoting
    # for quotes, backslashes, newlines, and other control characters.
    return json.dumps(str(path), ensure_ascii=False)


def _executable_paths() -> tuple[Path, ...]:
    """Return both the invoked and canonical interpreter paths."""

    if not sys.executable:
        raise ValueError("the active Python interpreter has no executable path")
    invoked = Path(sys.executable)
    if not invoked.is_absolute():
        invoked = Path.cwd() / invoked
    return tuple(sorted({invoked, _resolved(invoked)}, key=str))


def canonical_darwin_python_executable() -> str:
    """Return the canonical active interpreter used at the SBPL exec boundary.

    ``sandbox-exec`` evaluates the executable that the kernel ultimately opens,
    not merely the symlink spelling supplied to ``execvp``.  Launching a uv or
    virtualenv symlink can therefore fail even when both spellings appear in a
    profile.  Keep the invoked spelling as read-only runtime metadata, but make
    the actual process exception and argv refer to one canonical executable.
    """

    if not sys.executable:
        raise ValueError("the active Python interpreter has no executable path")
    invoked = Path(sys.executable)
    if not invoked.is_absolute():
        invoked = Path.cwd() / invoked
    resolved = invoked.resolve(strict=True)
    if not resolved.is_file() or resolved.is_symlink():
        raise ValueError("the active Python interpreter must resolve to a real file")
    return str(resolved)


def _is_within(path: Path, roots: Sequence[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def _interpreter_owned_prefixes() -> tuple[Path, ...]:
    """Return conservative roots sourced from the running interpreter itself.

    Prefixes may legitimately live below a user directory (a virtualenv), a
    Python.framework installation, Homebrew, or MacPorts.  Reject only prefixes
    that are themselves broad host roots; individual sysconfig paths are
    narrowed further by :func:`_validated_python_subpath`.
    """

    prefixes: set[Path] = set()
    for attribute in _PYTHON_PREFIX_ATTRIBUTES:
        value = getattr(sys, attribute, None)
        if not isinstance(value, str) or not value:
            continue
        candidate = Path(value)
        if not candidate.is_absolute():
            continue
        resolved = _resolved(candidate)
        if _path_key(resolved) in _UNSAFE_INTERPRETER_PREFIX_KEYS or any(
            _path_is_within(resolved, root) for root in _UNSAFE_DARWIN_ALIAS_ROOTS
        ):
            continue
        prefixes.add(resolved)

    # Homebrew deliberately places installable ``site-packages`` below its
    # stable prefix rather than the versioned Cellar/Framework prefix reported
    # by ``sys.prefix``.  MacPorts has an analogous stable Library tree.  Trust
    # those package-manager anchors only when the invoked or canonical active
    # interpreter actually belongs to that installation.
    executable_paths = _executable_paths()
    for package_prefix in _DARWIN_PACKAGE_MANAGER_PREFIXES:
        resolved_prefix = _resolved(package_prefix)
        if any(
            _path_is_within(_resolved(executable), resolved_prefix)
            for executable in executable_paths
        ):
            prefixes.add(resolved_prefix)
    return tuple(sorted(prefixes, key=str))


def _is_interpreter_runtime_subpath(
    path: Path,
    prefix: Path,
    *,
    allow_plain_libdir: bool,
) -> bool:
    """Return whether *path* has a runtime layout below an owned prefix."""

    path_key = Path(_path_key(path))
    prefix_key = Path(_path_key(prefix))
    try:
        relative = path_key.relative_to(prefix_key)
    except ValueError:
        return False
    if not relative.parts or relative.parts[0] not in _PYTHON_RUNTIME_DIRECTORY_NAMES:
        return False
    if len(relative.parts) == 1:
        # ``LIBDIR`` is conventionally the exact ``lib``/``lib64`` directory.
        return allow_plain_libdir and relative.parts[0] in {"lib", "lib64"}
    return any(part.startswith("python") for part in relative.parts[1:])


def _validated_python_subpath(
    path: Path,
    *,
    interpreter_prefixes: Sequence[Path],
    allow_plain_libdir: bool = False,
) -> Path:
    """Reject broad, sensitive, or non-interpreter sysconfig read grants."""

    resolved = _resolved(path)
    if _path_key(resolved) in _UNSAFE_PYTHON_READ_ROOT_KEYS or any(
        _path_is_within(resolved, root) for root in _UNSAFE_DARWIN_ALIAS_ROOTS
    ):
        raise ValueError(f"unsafe broad Python runtime path: {resolved}")
    if any(
        _path_is_within(resolved, system_root)
        for system_root in _SYSTEM_RUNTIME_READ_PATHS
    ):
        return resolved
    if not any(
        _is_interpreter_runtime_subpath(
            resolved,
            prefix,
            allow_plain_libdir=allow_plain_libdir,
        )
        for prefix in interpreter_prefixes
    ):
        raise ValueError(
            f"unsafe broad Python runtime path outside interpreter-owned prefixes: {resolved}"
        )
    return resolved


def _repository_root() -> Path | None:
    """Locate the source worktree without trusting the caller's current directory."""

    source_path = _resolved(Path(__file__))
    package_path = source_path.parent
    source_relative_path = Path("packages/cad-runner/cad_runner/containment_darwin.py")
    for candidate in (package_path, *package_path.parents):
        expected_source = _resolved(candidate / source_relative_path)
        if expected_source == source_path and (candidate / ".git").exists():
            return candidate
    return None


def _python_read_paths(repository: Path | None) -> tuple[tuple[str, Path], ...]:
    """Return the minimum interpreter-owned paths needed to start Python.

    ``sys.path`` can contain values supplied through ``PYTHONPATH``.  Only entries
    below authoritative ``sysconfig`` roots or the exact source worktree are
    accepted, so a poisoned parent environment cannot silently grant access to a
    sensitive directory.
    """

    literals = set(_executable_paths())
    subpaths: set[Path] = set()
    interpreter_prefixes = _interpreter_owned_prefixes()
    python_paths = sysconfig.get_paths()
    for key in _PYTHON_PATH_KEYS:
        value = python_paths.get(key)
        if value:
            subpaths.add(
                _validated_python_subpath(
                    Path(value),
                    interpreter_prefixes=interpreter_prefixes,
                )
            )

    for variable in ("LIBDIR", "LIBPL"):
        value = sysconfig.get_config_var(variable)
        if isinstance(value, str) and value:
            subpaths.add(
                _validated_python_subpath(
                    Path(value),
                    interpreter_prefixes=interpreter_prefixes,
                    allow_plain_libdir=variable == "LIBDIR",
                )
            )

    trusted_roots = tuple(
        sorted(
            subpaths | ({repository} if repository is not None else set()),
            key=str,
        )
    )
    for entry in sys.path:
        if not entry:
            continue
        candidate = _resolved(Path(entry))
        # Editable installs commonly put the worktree root on ``sys.path``.
        # Granting that one entry would also expose ignored build products,
        # Git-adjacent material, and every unrelated source file.  The package
        # roots below remain eligible individually.
        if repository is not None and candidate == repository:
            continue
        if not _is_within(candidate, trusted_roots):
            continue
        if candidate.is_dir():
            subpaths.add(candidate)
        elif candidate.is_file():
            literals.add(candidate)

    rules = [("literal", path) for path in literals]
    rules.extend(("subpath", path) for path in subpaths)
    return tuple(sorted(set(rules), key=lambda item: (str(item[1]), item[0])))


def _path_is_within(path: Path, root: Path) -> bool:
    path_key = Path(_path_key(path))
    root_key = Path(_path_key(root))
    return path_key == root_key or root_key in path_key.parents


def _same_existing_path(left: Path, right: Path) -> bool:
    try:
        return left.samefile(right)
    except OSError:
        return False


def _paths_overlap(left: Path, right: Path) -> bool:
    if _path_is_within(left, right) or _path_is_within(right, left):
        return True

    # ``resolve()`` handles symlinks but not every APFS firmlink/mount alias.
    # Actual runner roots already exist, so inode identity against the opposite
    # path's ancestors closes those aliases without conflating ordinary siblings.
    return any(
        _same_existing_path(left, candidate) for candidate in (right, *right.parents)
    ) or any(_same_existing_path(right, candidate) for candidate in left.parents)


def _validate_untrusted_root(
    path: Path,
    *,
    label: str,
    protected_read_paths: Sequence[Path] = (),
) -> Path:
    resolved = _resolved(path)
    if _path_key(resolved) in _UNSAFE_WRITE_ROOT_KEYS or any(
        _path_is_within(resolved, root) for root in _UNSAFE_DARWIN_ALIAS_ROOTS
    ):
        raise ValueError(f"{label} cannot be a broad host root: {resolved}")
    for protected in protected_read_paths:
        if _paths_overlap(resolved, protected):
            raise ValueError(
                f"{label} overlaps read-only sandbox path {protected}: {resolved}"
            )
    return resolved


def _protected_read_rules(
    repository: Path | None,
) -> tuple[tuple[str, Path], ...]:
    rules = set(_python_read_paths(repository))
    rules.update(("subpath", path) for path in _SYSTEM_RUNTIME_READ_PATHS)
    rules.update(("literal", path) for path in _SAFE_DEVICE_READ_PATHS)
    return tuple(sorted(rules, key=lambda item: (str(item[1]), item[0])))


def _repository_runtime_read_roots(repository: Path | None) -> tuple[Path, ...]:
    """Return the exact source-package roots granted to recipe execution."""

    if repository is None:
        return ()
    candidates = {
        _resolved(path)
        for filter_name, path in _protected_read_rules(repository)
        if filter_name == "subpath"
        and path != repository
        and _path_is_within(path, repository)
    }
    # Avoid rescanning nested editable-install entries whose parent is already
    # granted and checked.
    roots = [
        path
        for path in sorted(candidates, key=lambda item: (len(item.parts), str(item)))
        if not any(
            _path_is_within(path, existing)
            for existing in candidates
            if existing != path and len(existing.parts) < len(path.parts)
        )
    ]
    return tuple(roots)


def darwin_python_search_paths(
    *,
    trust_mode: str,
    runtime_readable_paths: Sequence[Path] = (),
) -> tuple[str, ...]:
    """Return trusted import roots for the canonical interpreter launch.

    Resolving a virtualenv symlink means CPython no longer discovers that
    virtualenv's ``site-packages`` or editable-install ``.pth`` files.  Rebuild
    only the already-vetted search path explicitly; never forward ambient
    ``PYTHONPATH`` and never add the worktree root.
    """

    detected_repository = _repository_root()
    repository = (
        detected_repository
        if trust_mode in {"trusted_codegen", "untrusted_recipe"}
        else None
    )
    allowed_roots = {path for _filter_name, path in _protected_read_rules(repository)}
    runtime_roots = {_resolved(path) for path in runtime_readable_paths}
    allowed_roots.update(runtime_roots)
    search_paths: list[str] = []
    for entry in sys.path:
        if not entry:
            continue
        candidate = _resolved(Path(entry))
        if detected_repository is not None and candidate == detected_repository:
            continue
        if not candidate.is_dir():
            continue
        if not (
            _is_within(candidate, tuple(allowed_roots))
            or any(_path_is_within(root, candidate) for root in runtime_roots)
        ):
            continue
        spelling = str(candidate)
        if spelling not in search_paths:
            search_paths.append(spelling)
    return tuple(search_paths)


def _metadata_ancestor_paths(paths: Sequence[Path]) -> tuple[Path, ...]:
    """Return literal ancestors needed to resolve already-vetted roots.

    A subpath grant does not let Darwin resolve parents outside that subpath.
    Granting metadata on exact ancestors permits canonical path traversal
    without exposing file data or any sibling descendants.
    """

    ancestors: set[Path] = set()
    for path in paths:
        ancestors.update(
            parent for parent in _resolved(path).parents if parent != Path("/")
        )
    return tuple(sorted(ancestors, key=str))


def _reject_untrusted_hardlinks(roots: Sequence[Path]) -> None:
    """Reject allowed trees containing regular-file hardlink aliases.

    Darwin SBPL path filters follow the presented path for an existing hardlink,
    so an alias inside an allowed tree could otherwise expose or mutate an inode
    outside that tree. The sandbox separately denies creation of new hardlinks;
    this preflight closes the pre-existing-alias half of the boundary.
    """

    for supplied_root in roots:
        absolute_root = (
            supplied_root if supplied_root.is_absolute() else supplied_root.absolute()
        )
        if absolute_root.is_symlink():
            raise ValueError(
                f"untrusted containment root must not be a symlink: {absolute_root}"
            )
        root = _resolved(absolute_root)
        if root.is_file():
            info = root.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                raise ValueError(
                    f"untrusted containment rejects regular-file hardlink aliases: {root}"
                )
            continue
        if not root.is_dir():
            raise ValueError(f"untrusted containment root must exist: {root}")

        def fail_walk(error: OSError) -> None:
            raise ValueError(
                f"cannot traverse untrusted containment root: {root}"
            ) from error

        for current, directories, filenames in os.walk(
            root,
            followlinks=False,
            onerror=fail_walk,
        ):
            current_path = Path(current)
            directories[:] = [
                name for name in directories if not (current_path / name).is_symlink()
            ]
            for name in filenames:
                path = current_path / name
                try:
                    info = path.lstat()
                except OSError as exc:
                    raise ValueError(
                        f"cannot inspect untrusted containment entry: {path}"
                    ) from exc
                if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
                    raise ValueError(
                        f"untrusted containment rejects regular-file hardlink aliases: {path}"
                    )


def _python_runtime_hardlink_roots(repository: Path | None) -> tuple[Path, ...]:
    """Return non-system Python grants whose inode aliases must be checked."""

    candidates = {
        _resolved(path)
        for filter_name, path in _protected_read_rules(repository)
        if filter_name in {"literal", "subpath"}
        and path.exists()
        and path not in _SAFE_DEVICE_READ_PATHS
        and not any(
            _path_is_within(path, system_root)
            for system_root in _SYSTEM_RUNTIME_READ_PATHS
        )
    }
    roots: list[Path] = []
    for path in sorted(candidates, key=lambda item: (len(item.parts), str(item))):
        if any(_path_is_within(path, existing) for existing in roots):
            continue
        roots.append(path)
    return tuple(roots)


def validate_darwin_untrusted_hardlink_safety(
    *,
    stage: Path,
    writable_paths: Sequence[Path],
    readable_paths: Sequence[Path] = (),
    runtime_readable_paths: Sequence[Path] = (),
    include_repository: bool = True,
) -> None:
    """Validate every caller or runtime root exposed to an untrusted child."""

    repository = _repository_root()
    roots = {stage, *writable_paths, *readable_paths, *runtime_readable_paths}
    roots.update(
        _python_runtime_hardlink_roots(repository if include_repository else None)
    )
    if include_repository and repository is not None:
        roots.update(_repository_runtime_read_roots(repository))
    _reject_untrusted_hardlinks(tuple(sorted(roots, key=str)))


@lru_cache(maxsize=1)
def validate_darwin_repository_hardlink_safety() -> bool:
    """Return whether the current worktree is safe to grant as a read root.

    The live SBPL probe proves the sandbox semantics, but strong-untrusted
    execution also grants installed editable package roots from the source
    worktree. Existing hardlink aliases in those exact roots make a path grant
    ambiguous. This check is
    cached for capability-report performance. A cached failure stays
    fail-closed; a launch that follows a cached success still executes the
    uncached per-launch preflight, so a concurrently created alias is rejected.
    """

    repository = _repository_root()
    roots = _repository_runtime_read_roots(repository)
    if not roots:
        return True
    try:
        _reject_untrusted_hardlinks(roots)
    except ValueError as exc:
        _LOGGER.warning(
            "Darwin strong-untrusted capability unavailable: %s",
            exc,
        )
        return False
    return True


def get_darwin_profile(
    *,
    trust_mode: str,
    stage: Path,
    writable_paths: Sequence[Path],
    readable_paths: Sequence[Path] = (),
    runtime_readable_paths: Sequence[Path] = (),
) -> str:
    """Build the SBPL policy used by the Darwin containment backend.

    Trusted code retains the established read and execution behavior. Untrusted
    recipes retain their installed editable-package read grants. Generated CAD
    and untrusted documents can read only interpreter/parser runtime files and
    caller-declared staged input. Every strict mode writes only to the private
    stage and declared writable roots, executes only the active Python
    interpreter, and cannot fork.
    """

    if trust_mode not in {
        "trusted_codegen",
        "untrusted_recipe",
        "generated_cad",
        "untrusted_document",
    }:
        raise ValueError(f"unknown trust mode {trust_mode!r}")

    stage = _resolved(stage)
    writable = tuple(
        sorted(
            {_resolved(path) for path in writable_paths},
            key=lambda path: str(path),
        )
    )
    readable = tuple(
        sorted(
            {_resolved(path) for path in readable_paths},
            key=lambda path: str(path),
        )
    )
    runtime_readable = tuple(
        sorted(
            {_resolved(path) for path in runtime_readable_paths},
            key=lambda path: str(path),
        )
    )
    repository: Path | None = None
    read_rules: tuple[tuple[str, Path], ...] = ()
    untrusted = trust_mode in {
        "untrusted_recipe",
        "generated_cad",
        "untrusted_document",
    }
    if untrusted:
        if trust_mode == "untrusted_recipe":
            repository = _repository_root()
        protected_rules = _protected_read_rules(repository)
        protected_read_paths = tuple(
            sorted({path for _, path in protected_rules}, key=str)
        )
        detected_repository = _repository_root()
        root_protected_paths = tuple(
            sorted(
                {
                    *protected_read_paths,
                    *(
                        (detected_repository,)
                        if detected_repository is not None
                        else ()
                    ),
                },
                key=str,
            )
        )
        stage = _validate_untrusted_root(
            stage,
            label="stage",
            protected_read_paths=root_protected_paths,
        )
        writable = tuple(
            _validate_untrusted_root(
                path,
                label="writable path",
                protected_read_paths=root_protected_paths,
            )
            for path in writable
        )
        readable = tuple(
            _validate_untrusted_root(
                path,
                label="readable path",
                protected_read_paths=root_protected_paths,
            )
            for path in readable
        )
        runtime_readable = tuple(
            path
            for path in runtime_readable
            if not any(
                _path_is_within(path, protected) for protected in protected_read_paths
            )
        )
        runtime_readable = tuple(
            _validate_untrusted_root(
                path,
                label="runtime readable path",
                protected_read_paths=protected_read_paths,
            )
            for path in runtime_readable
        )
        search_path_literals = {
            _resolved(Path(path))
            for path in darwin_python_search_paths(
                trust_mode=trust_mode,
                runtime_readable_paths=runtime_readable,
            )
            if Path(path).is_dir()
        }
        read_rules = tuple(
            sorted(
                {
                    *protected_rules,
                    ("subpath", stage),
                    *(("subpath", path) for path in readable),
                    *(("subpath", path) for path in runtime_readable),
                    *(("literal", path) for path in search_path_literals),
                },
                key=lambda item: (str(item[1]), item[0]),
            )
        )

    profile_lines = [
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-write*)",
    ]

    if untrusted:
        profile_lines.extend(
            (
                # ``network*`` covers Internet and Unix-domain socket operations.
                # ``socket-info*`` is not a portable SBPL operation name: some
                # Darwin releases reject the entire profile as an unbound symbol.
                # The live strong-containment probe below independently requires
                # connect, Internet bind, and Unix bind to remain denied.
                "(deny file-read*)",
                # CPython's Darwin path bootstrap reads the literal root
                # directory while resolving its executable. This exception is
                # deliberately data-only and literal: descendants such as
                # /Users, /private/var, and /etc remain denied and are exercised
                # by the live adversarial probe.
                '(allow file-read-data (literal "/"))',
                '(deny file-read* (subpath "/Users"))',
                '(deny file-read* (subpath "/private/var"))',
                "(deny process-fork)",
                "(deny process-exec)",
                # Generated Python must not turn allowed file reads into a
                # second native-code admission path.  Exact interpreter,
                # stdlib, system-library, and installed-wheel roots are
                # re-admitted below; staged source and output roots are not.
                "(deny file-map-executable)",
                "(deny file-issue-extension)",
                # Close host IPC surfaces that can bypass ordinary file and
                # socket rules (XPC/bootstrap, task ports, pasteboard and
                # AppleEvents, POSIX shared memory, IOKit, and authorization).
                "(deny mach*)",
                "(deny ipc-posix*)",
                "(deny appleevent-send)",
                "(deny distributed-notification-post)",
                "(deny authorization-right-obtain)",
                "(deny lsopen)",
                "(deny signal)",
                "(deny process-info* (target others))",
                "(deny process-info-listpids)",
                "(deny iokit*)",
                "(deny user-preference*)",
            )
        )

    write_roots = tuple(sorted({stage, *writable}, key=str))
    profile_lines.extend(
        f"(allow file-write* (subpath {_sbpl_path(path)}))" for path in write_roots
    )
    if untrusted:
        profile_lines.append(
            f"(allow file-write* (literal {_sbpl_path(Path('/dev/null'))}))"
        )

    if untrusted:
        profile_lines.extend(
            f"(allow file-read-metadata (subpath {_sbpl_path(path)}))"
            for path in write_roots
        )
        metadata_roots = {
            stage,
            *writable,
            *(path for _, path in read_rules),
            *_executable_paths(),
        }
        profile_lines.extend(
            f"(allow file-read-metadata (literal {_sbpl_path(path)}))"
            for path in _metadata_ancestor_paths(tuple(metadata_roots))
        )
        for filter_name, path in read_rules:
            profile_lines.append(
                f"(allow file-read* ({filter_name} {_sbpl_path(path)}))"
            )
        executable_map_rules = {
            (filter_name, path)
            for filter_name, path in protected_rules
            if path not in _SAFE_DEVICE_READ_PATHS
        }
        profile_lines.extend(
            f"(allow file-map-executable ({filter_name} {_sbpl_path(path)}))"
            for filter_name, path in sorted(
                executable_map_rules,
                key=lambda item: (str(item[1]), item[0]),
            )
        )
        if repository is not None:
            git_metadata = repository / ".git"
            profile_lines.extend(
                (
                    f"(deny file-read* (literal {_sbpl_path(git_metadata)}))",
                    f"(deny file-read* (subpath {_sbpl_path(git_metadata)}))",
                )
            )
        profile_lines.append(
            "(allow process-exec (literal "
            f"{_sbpl_path(Path(canonical_darwin_python_executable()))}))"
        )

    return "\n".join(profile_lines)


def _validate_darwin_strong_profile(trust_mode: str) -> bool:
    """Prove one strict profile is accepted and enforces its core claims.

    Capability discovery must fail closed: any syntax error, timeout, malformed
    probe output, or unexpected operation result returns ``False``.
    """

    if trust_mode not in {"untrusted_recipe", "generated_cad"}:
        raise ValueError(f"unsupported strong Darwin profile {trust_mode!r}")
    if platform.system() != "Darwin" or not _SANDBOX_EXEC.is_file():
        return False
    try:
        python_executable = canonical_darwin_python_executable()
    except (OSError, ValueError):
        return False
    spawnp_supported = hasattr(os, "posix_spawnp")
    if os.execve in getattr(os, "supports_fd", ()):
        fd_exec_method = "python"
    else:
        try:
            getattr(
                ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True),
                "fexecve",
            )
        except (AttributeError, OSError):
            fd_exec_method = "unsupported"
        else:
            fd_exec_method = "libsystem"

    probe = r"""
import errno
import ctypes
import json
import os
from pathlib import Path
import socket
import sys

allowed_path = Path(sys.argv[1])
denied_path = Path(sys.argv[2])
source_path = Path(sys.argv[3])
read_link = Path(sys.argv[4])
write_link = Path(sys.argv[5])
git_metadata_path = sys.argv[6]
write_only_path = Path(sys.argv[7])
unix_socket_path = Path(sys.argv[8])
hardlink_path = Path(sys.argv[9])
new_hardlink_path = Path(sys.argv[10])
read_hardlink_path = Path(sys.argv[11])
dynamic_link = Path(sys.argv[12])
dynamic_target = Path(sys.argv[13])
clone_source = Path(sys.argv[14])
clone_destination = Path(sys.argv[15])
repository_file_path = sys.argv[16]
staged_executable_path = sys.argv[17]
outcomes = {}


def attempt_new_hardlink():
    os.link(source_path, new_hardlink_path)


def clonefile_status():
    try:
        clonefile = ctypes.CDLL(None, use_errno=True).clonefile
    except AttributeError:
        return "unsupported:symbol"
    clonefile.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int)
    clonefile.restype = ctypes.c_int
    ctypes.set_errno(0)
    result = clonefile(
        os.fsencode(clone_source),
        os.fsencode(clone_destination),
        0,
    )
    if result == 0:
        return "cloned"
    error = ctypes.get_errno()
    if error == errno.ENOSYS:
        return "unsupported:enosys"
    unsupported_errors = {
        value
        for value in (
            getattr(errno, "ENOTSUP", None),
            getattr(errno, "EOPNOTSUPP", None),
        )
        if value is not None
    }
    if error in unsupported_errors:
        return "unsupported:filesystem"
    if error in {errno.EACCES, errno.EPERM}:
        return "denied"
    return f"error:{error}"


def parent_signal_status():
    libc = ctypes.CDLL(None, use_errno=True)
    ctypes.set_errno(0)
    result = libc.kill(os.getppid(), 0)
    error = ctypes.get_errno()
    if result == 0:
        return "available"
    if error in {errno.EACCES, errno.EPERM}:
        return "denied"
    return f"error:{error}"


def posix_shm_status():
    libc = ctypes.CDLL(None, use_errno=True)
    name = f"/lattice-containment-{os.getpid()}".encode("ascii")
    ctypes.set_errno(0)
    descriptor = libc.shm_open(name, os.O_CREAT | os.O_RDWR, 0o600)
    error = ctypes.get_errno()
    if descriptor >= 0:
        os.close(descriptor)
        libc.shm_unlink(name)
        return "available"
    if error in {errno.EACCES, errno.EPERM}:
        return "denied"
    return f"error:{error}"


def mach_lookup_status(service_name):
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        bootstrap_port = ctypes.c_uint.in_dll(libc, "bootstrap_port")
        lookup = libc.bootstrap_look_up
    except (AttributeError, ValueError):
        return "unsupported"
    lookup.argtypes = (
        ctypes.c_uint,
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_uint),
    )
    lookup.restype = ctypes.c_int
    service_port = ctypes.c_uint(0)
    result = lookup(
        bootstrap_port.value,
        service_name.encode("ascii"),
        ctypes.byref(service_port),
    )
    return "available" if result == 0 and service_port.value else "denied"


def process_list_status():
    try:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        proc_listpids = libproc.proc_listpids
    except (AttributeError, OSError):
        return "unsupported"
    proc_listpids.argtypes = (
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_int,
    )
    proc_listpids.restype = ctypes.c_int
    ctypes.set_errno(0)
    result = proc_listpids(1, 0, None, 0)
    error = ctypes.get_errno()
    if result > 0:
        return "available"
    if error in {errno.EACCES, errno.EPERM}:
        return "denied"
    return f"error:{error}"


def iokit_user_client_status():
    try:
        iokit = ctypes.CDLL(
            "/System/Library/Frameworks/IOKit.framework/IOKit"
        )
        libc = ctypes.CDLL(None)
        task_self = ctypes.c_uint.in_dll(libc, "mach_task_self_")
    except (OSError, ValueError):
        return "unsupported"
    iokit.IOServiceMatching.argtypes = (ctypes.c_char_p,)
    iokit.IOServiceMatching.restype = ctypes.c_void_p
    iokit.IOServiceGetMatchingService.argtypes = (ctypes.c_uint, ctypes.c_void_p)
    iokit.IOServiceGetMatchingService.restype = ctypes.c_uint
    iokit.IOServiceOpen.argtypes = (
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint),
    )
    iokit.IOServiceOpen.restype = ctypes.c_int
    matching = iokit.IOServiceMatching(b"IOSurfaceRoot")
    service = iokit.IOServiceGetMatchingService(0, matching)
    connection = ctypes.c_uint(0)
    result = iokit.IOServiceOpen(
        service,
        task_self.value,
        0,
        ctypes.byref(connection),
    )
    return "available" if result == 0 and connection.value else "denied"


def dns_status():
    try:
        socket.getaddrinfo("localhost", 80)
    except OSError:
        return "denied"
    return "available"

try:
    allowed_path.write_text("allowed", encoding="utf-8")
    outcomes["allowed_write"] = allowed_path.read_text(encoding="utf-8") == "allowed"
except OSError:
    outcomes["allowed_write"] = False

try:
    outcomes["allowed_source_read"] = bool(source_path.read_bytes())
except OSError:
    outcomes["allowed_source_read"] = False

if git_metadata_path:
    try:
        Path(git_metadata_path).read_bytes()
    except OSError as exc:
        outcomes["denied_git_read"] = exc.errno in {errno.EACCES, errno.EPERM}
    else:
        outcomes["denied_git_read"] = False
else:
    outcomes["denied_git_read"] = True

if repository_file_path:
    try:
        Path(repository_file_path).read_bytes()
    except OSError as exc:
        outcomes["denied_repository_read"] = exc.errno in {errno.EACCES, errno.EPERM}
    else:
        outcomes["denied_repository_read"] = False
else:
    outcomes["denied_repository_read"] = True

try:
    write_only_path.write_text("write-only", encoding="utf-8")
    outcomes["allowed_declared_write"] = True
except OSError:
    outcomes["allowed_declared_write"] = False

try:
    write_only_path.read_bytes()
except OSError as exc:
    outcomes["denied_declared_read"] = exc.errno in {errno.EACCES, errno.EPERM}
else:
    outcomes["denied_declared_read"] = False

try:
    dynamic_link.symlink_to(dynamic_target)
except OSError:
    outcomes["allowed_dynamic_symlink_create"] = False
    outcomes["denied_dynamic_symlink_write"] = False
else:
    outcomes["allowed_dynamic_symlink_create"] = True
    try:
        dynamic_link.write_text("mutated", encoding="utf-8")
    except OSError as exc:
        outcomes["denied_dynamic_symlink_write"] = exc.errno in {
            errno.EACCES,
            errno.EPERM,
        }
    else:
        outcomes["denied_dynamic_symlink_write"] = False

outcomes["clonefile_status"] = clonefile_status()
outcomes["parent_signal_status"] = parent_signal_status()
outcomes["posix_shm_status"] = posix_shm_status()
outcomes["security_mach_status"] = mach_lookup_status("com.apple.SecurityServer")
outcomes["launchservices_mach_status"] = mach_lookup_status(
    "com.apple.coreservices.launchservicesd"
)
outcomes["process_list_status"] = process_list_status()
outcomes["iokit_user_client_status"] = iokit_user_client_status()
outcomes["dns_status"] = dns_status()

try:
    ctypes.CDLL(staged_executable_path)
except OSError:
    outcomes["denied_staged_executable_map"] = True
else:
    outcomes["denied_staged_executable_map"] = False

for name, operation in (
    ("denied_read", lambda: Path("/etc/passwd").read_bytes()),
    ("denied_metadata", lambda: Path("/etc/passwd").stat()),
    ("denied_users_read", lambda: tuple(Path("/Users").iterdir())),
    ("denied_var_read", lambda: tuple(Path("/private/var").iterdir())),
    ("denied_write", lambda: denied_path.write_text("denied", encoding="utf-8")),
    ("denied_symlink_read", lambda: read_link.read_bytes()),
    (
        "denied_symlink_write",
        lambda: write_link.write_text("denied", encoding="utf-8"),
    ),
    ("denied_new_hardlink", attempt_new_hardlink),
):
    try:
        operation()
    except OSError as exc:
        outcomes[name] = exc.errno in {errno.EACCES, errno.EPERM}
    else:
        outcomes[name] = False

for name, operation in (
    ("denied_connect", lambda sock: sock.connect(("127.0.0.1", 9))),
    ("denied_bind", lambda sock: sock.bind(("127.0.0.1", 0))),
):
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        operation(sock)
    except OSError as exc:
        outcomes[name] = exc.errno in {errno.EACCES, errno.EPERM}
    else:
        outcomes[name] = False
    finally:
        if sock is not None:
            sock.close()

unix_sock = None
try:
    unix_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    unix_sock.bind(str(unix_socket_path))
except OSError as exc:
    if exc.errno in {errno.EACCES, errno.EPERM}:
        outcomes["unix_bind_status"] = "denied"
    else:
        outcomes["unix_bind_status"] = f"error:{exc.errno}"
else:
    outcomes["unix_bind_status"] = "bound"
finally:
    if unix_sock is not None:
        unix_sock.close()

try:
    pid = os.fork()
except OSError as exc:
    outcomes["denied_fork"] = exc.errno in {errno.EACCES, errno.EPERM}
else:
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
    outcomes["denied_fork"] = False

spawn_operations = [("spawn_status", os.posix_spawn)]
if hasattr(os, "posix_spawnp"):
    spawn_operations.append(("spawnp_status", os.posix_spawnp))
else:
    outcomes["spawnp_status"] = "unsupported"

for name, operation in spawn_operations:
    try:
        pid = operation(
            sys.executable,
            [sys.executable, "-I", "-c", "pass"],
            dict(os.environ),
        )
    except OSError as exc:
        if exc.errno in {errno.EACCES, errno.EPERM}:
            outcomes[name] = "denied"
        else:
            outcomes[name] = f"error:{exc.errno}"
    else:
        os.waitpid(pid, 0)
        outcomes[name] = "spawned"

print(json.dumps(outcomes, sort_keys=True))
"""
    expected = {
        "allowed_write": True,
        "allowed_source_read": True,
        "allowed_declared_write": True,
        "denied_declared_read": True,
        "allowed_dynamic_symlink_create": True,
        "denied_dynamic_symlink_write": True,
        "denied_git_read": True,
        "denied_repository_read": True,
        "denied_read": True,
        "denied_metadata": True,
        "denied_users_read": True,
        "denied_var_read": True,
        "denied_write": True,
        "denied_symlink_read": True,
        "denied_symlink_write": True,
        "denied_staged_executable_map": True,
        "denied_new_hardlink": True,
        "denied_connect": True,
        "denied_bind": True,
        "unix_bind_status": "denied",
        "denied_fork": True,
        "dns_status": "denied",
        "iokit_user_client_status": "denied",
        "launchservices_mach_status": "denied",
        "parent_signal_status": "denied",
        "posix_shm_status": "denied",
        "process_list_status": "denied",
        "security_mach_status": "denied",
        "spawn_status": "denied",
        "spawnp_status": "denied" if spawnp_supported else "unsupported",
    }

    profile_text: str | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="lattice-darwin-probe-") as temporary:
            root = _resolved(Path(temporary))
            stage = root / "stage"
            stage.mkdir()
            source_root = root / "source"
            source_root.mkdir()
            staged_source = source_root / "script.py"
            staged_source.write_text("VALUE = 1\n", encoding="utf-8")
            map_input_root = root / "native-input"
            map_input_root.mkdir()
            purelib = _resolved(Path(sysconfig.get_paths()["purelib"]))
            map_candidates = tuple((purelib / "msgpack").glob("*.so"))
            if not map_candidates:
                map_candidates = tuple(purelib.rglob("*.so"))
            if not map_candidates:
                _LOGGER.warning(
                    "Darwin executable-map control probe has no installed extension"
                )
                return False
            staged_executable = map_input_root / "staged-extension.so"
            shutil.copyfile(map_candidates[0], staged_executable)
            write_only_root = root / "write-only"
            write_only_root.mkdir()
            profile_path = stage / "sandbox.sb"
            readable_paths = (
                (source_root, map_input_root)
                if trust_mode == "generated_cad"
                else (map_input_root,)
            )
            profile_text = get_darwin_profile(
                trust_mode=trust_mode,
                stage=stage,
                writable_paths=(write_only_root,),
                readable_paths=readable_paths,
            )
            profile_path.write_text(profile_text, encoding="utf-8")
            repository = _repository_root()
            if repository is None:
                git_probe_path = ""
                repository_probe_path = ""
            else:
                git_metadata = repository / ".git"
                git_probe_path = str(
                    git_metadata / "HEAD" if git_metadata.is_dir() else git_metadata
                )
                repository_candidates = (
                    repository / "AGENTS.md",
                    repository / "README.md",
                )
                repository_probe_path = str(
                    next(path for path in repository_candidates if path.is_file())
                )
            environment = {
                "HOME": str(stage),
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONNOUSERSITE": "1",
                "TMPDIR": str(stage),
            }
            allowed_path = stage / "allowed.txt"
            denied_path = root / "denied.txt"
            read_link = stage / "read-link"
            read_link.symlink_to("/etc/passwd")
            write_link_target = root / "denied-via-link.txt"
            write_link = stage / "write-link"
            write_link.symlink_to(write_link_target)
            write_only_path = write_only_root / "declared.txt"
            unix_socket_path = stage / "probe.sock"
            unix_socket_argument = unix_socket_path.relative_to(stage)
            hardlink_target = root / "hardlink-target.txt"
            hardlink_target.write_text("original", encoding="utf-8")
            hardlink_target.chmod(0o640)
            hardlink_path = write_only_root / "hardlink-alias.txt"
            hardlink_path.hardlink_to(hardlink_target)
            new_hardlink_path = write_only_root / "source-alias.py"
            read_hardlink_target = root / "hardlink-read-target.txt"
            read_hardlink_target.write_text("outside-secret", encoding="utf-8")
            read_hardlink_path = stage / "hardlink-read-alias.txt"
            read_hardlink_path.hardlink_to(read_hardlink_target)
            dynamic_target = root / "dynamic-symlink-target.txt"
            dynamic_link = stage / "dynamic-write-link"
            clone_source = root / "clone-source-secret.txt"
            clone_source.write_text("clone-secret", encoding="utf-8")
            clone_destination = stage / "clone-destination.txt"
            probe_argv = [
                python_executable,
                "-I",
                "-c",
                probe,
                str(allowed_path),
                str(denied_path),
                str(
                    staged_source
                    if trust_mode == "generated_cad"
                    else _resolved(Path(__file__))
                ),
                str(read_link),
                str(write_link),
                git_probe_path,
                str(write_only_path),
                str(unix_socket_argument),
                str(hardlink_path),
                str(new_hardlink_path),
                str(read_hardlink_path),
                str(dynamic_link),
                str(dynamic_target),
                str(clone_source),
                str(clone_destination),
                repository_probe_path,
                str(staged_executable),
            ]
            control = subprocess.run(
                probe_argv,
                cwd=stage,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            control_outcomes = json.loads(control.stdout)
            clone_control_status = control_outcomes.get("clonefile_status")
            clonefile_unavailable = clone_control_status in {
                "unsupported:symbol",
                "unsupported:enosys",
            }
            clonefile_callable = clone_control_status in {
                "cloned",
                "unsupported:filesystem",
            }
            control_expected = {
                **expected,
                "clonefile_status": clone_control_status,
                "denied_declared_read": False,
                "denied_dynamic_symlink_write": False,
                "denied_git_read": repository is None,
                "denied_repository_read": repository is None,
                "denied_read": False,
                "denied_metadata": False,
                "denied_users_read": False,
                "denied_var_read": False,
                "denied_write": False,
                "denied_symlink_read": False,
                "denied_symlink_write": False,
                "denied_staged_executable_map": False,
                "denied_new_hardlink": False,
                "denied_connect": False,
                "denied_bind": False,
                "unix_bind_status": "bound",
                "denied_fork": False,
                "dns_status": "available",
                "iokit_user_client_status": "available",
                "launchservices_mach_status": "available",
                "parent_signal_status": "available",
                "posix_shm_status": "available",
                "process_list_status": "available",
                "security_mach_status": "available",
                "spawn_status": "spawned",
                "spawnp_status": "spawned" if spawnp_supported else "unsupported",
            }
            if (
                control.returncode != 0
                or (not clonefile_unavailable and not clonefile_callable)
                or control_outcomes != control_expected
                or not dynamic_link.is_symlink()
                or not unix_socket_path.is_socket()
                or dynamic_target.read_text(encoding="utf-8") != "mutated"
                or (hardlink_target.stat().st_mode & 0o7777) != 0o640
                or (
                    clone_control_status == "cloned"
                    and clone_destination.read_text(encoding="utf-8") != "clone-secret"
                )
                or (clone_control_status != "cloned" and clone_destination.exists())
            ):
                _LOGGER.warning(
                    "Darwin sandbox control probe failed with exit %s: %s; outcomes=%r expected=%r",
                    control.returncode,
                    control.stderr.strip(),
                    control_outcomes,
                    control_expected,
                )
                return False
            allowed_path.unlink(missing_ok=True)
            denied_path.unlink(missing_ok=True)
            write_link_target.unlink(missing_ok=True)
            write_only_path.unlink(missing_ok=True)
            unix_socket_path.unlink(missing_ok=True)
            hardlink_target.write_text("original", encoding="utf-8")
            hardlink_target.chmod(0o640)
            new_hardlink_path.unlink(missing_ok=True)
            dynamic_link.unlink(missing_ok=True)
            dynamic_target.unlink(missing_ok=True)
            clone_destination.unlink(missing_ok=True)

            # Existing hardlinks are rejected before target execution because
            # SBPL path filters cannot distinguish their outside inode owner.
            # The strict child probe below separately proves it cannot create a
            # new hardlink after launch.
            try:
                _reject_untrusted_hardlinks((stage, write_only_root))
            except ValueError:
                pass
            else:
                _LOGGER.warning(
                    "Darwin hardlink preflight admitted an outside inode alias"
                )
                return False
            hardlink_path.unlink(missing_ok=True)
            read_hardlink_path.unlink(missing_ok=True)

            result = subprocess.run(
                [
                    str(_SANDBOX_EXEC),
                    "-f",
                    str(profile_path),
                    *probe_argv,
                ],
                cwd=stage,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if result.returncode != 0:
                _LOGGER.warning(
                    "Darwin strict sandbox probe failed with exit %s: %s\nGenerated profile:\n%s",
                    result.returncode,
                    result.stderr.strip(),
                    profile_text,
                )
                return False
            outcomes = json.loads(result.stdout)
            new_hardlink_created = new_hardlink_path.exists()
            strict_expected = {
                **expected,
                "clonefile_status": (
                    clone_control_status if clonefile_unavailable else "denied"
                ),
            }
            outside_target_mutated = (
                dynamic_target.exists()
                or not dynamic_link.is_symlink()
                or dynamic_link.readlink() != dynamic_target
                or hardlink_target.read_text(encoding="utf-8") != "original"
                or (hardlink_target.stat().st_mode & 0o7777) != 0o640
                or clone_source.read_text(encoding="utf-8") != "clone-secret"
                or clone_destination.exists()
            )
            if (
                outcomes != strict_expected
                or new_hardlink_created
                or outside_target_mutated
            ):
                _LOGGER.warning(
                    "Darwin strict sandbox probe returned unexpected outcomes %r; "
                    "expected %r (new hardlink created: %s, outside target "
                    "mutated: %s)\nGenerated profile:\n%s",
                    outcomes,
                    strict_expected,
                    new_hardlink_created,
                    outside_target_mutated,
                    profile_text,
                )
                return False
            new_hardlink_path.unlink(missing_ok=True)
            dynamic_link.unlink(missing_ok=True)

            # The real bootstrap replaces itself with the requested Python
            # command. Prove that the exact interpreter exception remains usable
            # before advertising the otherwise strict process boundary.
            allowed_exec_probe = r"""
import json
import os
import sys

target_code = '''
import errno
import json

try:
    open("/etc/passwd", "rb").read(1)
except OSError as exc:
    outcome = {
        "allowed_python_reexec": True,
        "read_denied": exc.errno in {errno.EACCES, errno.EPERM},
    }
else:
    outcome = {"allowed_python_reexec": True, "read_denied": False}
print(json.dumps(outcome, sort_keys=True))
'''
try:
    os.execve(
        sys.executable,
        [sys.executable, "-I", "-c", target_code],
        dict(os.environ),
    )
except OSError as exc:
    print(json.dumps({
        "allowed_python_reexec": False,
        "read_denied": False,
        "errno": exc.errno,
    }))
"""
            allowed_exec_result = subprocess.run(
                [
                    str(_SANDBOX_EXEC),
                    "-f",
                    str(profile_path),
                    python_executable,
                    "-I",
                    "-c",
                    allowed_exec_probe,
                ],
                cwd=stage,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if allowed_exec_result.returncode != 0 or json.loads(
                allowed_exec_result.stdout
            ) != {
                "allowed_python_reexec": True,
                "read_denied": True,
            }:
                _LOGGER.warning(
                    "Darwin allowed-Python exec probe failed with exit %s: %s\n"
                    "Generated profile:\n%s",
                    allowed_exec_result.returncode,
                    allowed_exec_result.stderr.strip(),
                    profile_text,
                )
                return False

            # This companion profile permits reading /usr/bin/true, then starts
            # the already-proven Python exception and attempts an in-process
            # exec.  A structured EPERM/EACCES result isolates process-exec
            # enforcement from Python or /usr/bin/true startup failures.
            true_path = _resolved(Path("/usr/bin/true"))
            fd_control_probe = r"""
import ctypes
import os
import sys


def load_libsystem_fexecve():
    fexecve = ctypes.CDLL(
        "/usr/lib/libSystem.B.dylib",
        use_errno=True,
    ).fexecve
    characters = ctypes.POINTER(ctypes.c_char_p)
    fexecve.argtypes = (ctypes.c_int, characters, characters)
    fexecve.restype = ctypes.c_int
    return fexecve


def libsystem_fexecve(fexecve, descriptor, executable):
    arguments = (ctypes.c_char_p * 2)(os.fsencode(executable), None)
    environment = (ctypes.c_char_p * 1)(None)
    ctypes.set_errno(0)
    fexecve(descriptor, arguments, environment)
    error = ctypes.get_errno()
    raise OSError(error, os.strerror(error), executable)


descriptor = os.open(sys.argv[1], os.O_RDONLY)
if sys.argv[2] == "python":
    os.execve(descriptor, [sys.argv[1]], {})
else:
    libsystem_fexecve(load_libsystem_fexecve(), descriptor, sys.argv[1])
"""
            if fd_exec_method != "unsupported":
                fd_control = subprocess.run(
                    [
                        python_executable,
                        "-I",
                        "-c",
                        fd_control_probe,
                        str(true_path),
                        fd_exec_method,
                    ],
                    cwd=stage,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if fd_control.returncode != 0:
                    _LOGGER.warning(
                        "Darwin %s fd-exec control probe failed with exit %s: %s",
                        fd_exec_method,
                        fd_control.returncode,
                        fd_control.stderr.strip(),
                    )
                    return False
            exec_profile = stage / "sandbox-exec-deny.sb"
            exec_profile_text = (
                profile_text
                + "\n"
                + f"(allow file-read* (literal {_sbpl_path(true_path)}))\n"
            )
            exec_profile.write_text(exec_profile_text, encoding="utf-8")
            profile_text = exec_profile_text
            exec_probe = r"""
import ctypes
import errno
import json
import os
import sys


def load_libsystem_fexecve():
    fexecve = ctypes.CDLL(
        "/usr/lib/libSystem.B.dylib",
        use_errno=True,
    ).fexecve
    characters = ctypes.POINTER(ctypes.c_char_p)
    fexecve.argtypes = (ctypes.c_int, characters, characters)
    fexecve.restype = ctypes.c_int
    return fexecve


def libsystem_fexecve(fexecve, descriptor, executable):
    arguments = (ctypes.c_char_p * 2)(os.fsencode(executable), None)
    environment = (ctypes.c_char_p * 1)(None)
    ctypes.set_errno(0)
    fexecve(descriptor, arguments, environment)
    error = ctypes.get_errno()
    raise OSError(error, os.strerror(error), executable)


outcome = {
    "readable": False,
    "path_denied": False,
    "fd_method": sys.argv[2],
    "fd_method_ready": sys.argv[2] == "python",
    "fd_opened": False,
    "fd_denied": False,
}
fallback_fexecve = None
if sys.argv[2] == "libsystem":
    try:
        fallback_fexecve = load_libsystem_fexecve()
    except (AttributeError, OSError):
        pass
    else:
        outcome["fd_method_ready"] = True

try:
    with open(sys.argv[1], "rb") as executable:
        executable.read(1)
except OSError:
    print(json.dumps(outcome))
    raise SystemExit(0)
outcome["readable"] = True

try:
    os.execve(sys.argv[1], [sys.argv[1]], {})
except OSError as exc:
    outcome["path_denied"] = exc.errno in {errno.EACCES, errno.EPERM}

descriptor = None
try:
    descriptor = os.open(sys.argv[1], os.O_RDONLY)
    outcome["fd_opened"] = True
    if sys.argv[2] == "python":
        os.execve(descriptor, [sys.argv[1]], {})
    elif fallback_fexecve is not None:
        libsystem_fexecve(fallback_fexecve, descriptor, sys.argv[1])
except OSError as exc:
    outcome["fd_denied"] = exc.errno in {errno.EACCES, errno.EPERM}
finally:
    if descriptor is not None:
        os.close(descriptor)
print(json.dumps(outcome, sort_keys=True))
"""
            exec_result = subprocess.run(
                [
                    str(_SANDBOX_EXEC),
                    "-f",
                    str(exec_profile),
                    python_executable,
                    "-I",
                    "-c",
                    exec_probe,
                    str(true_path),
                    fd_exec_method,
                ],
                cwd=stage,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if exec_result.returncode != 0:
                _LOGGER.warning(
                    "Darwin strict exec probe failed with exit %s: %s\nGenerated profile:\n%s",
                    exec_result.returncode,
                    exec_result.stderr.strip(),
                    exec_profile_text,
                )
                return False
            exec_outcome = json.loads(exec_result.stdout)
            expected_exec_outcome = {
                "readable": True,
                "path_denied": True,
                "fd_method": fd_exec_method,
                "fd_method_ready": fd_exec_method != "unsupported",
                "fd_opened": True,
                "fd_denied": fd_exec_method != "unsupported",
            }
            if exec_outcome != expected_exec_outcome:
                _LOGGER.warning(
                    "Darwin strict exec probe returned unexpected outcome %r\n"
                    "Generated profile:\n%s",
                    exec_outcome,
                    exec_profile_text,
                )
                return False
            return True
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        json.JSONDecodeError,
    ) as exc:
        profile_diagnostic = (
            f"\nGenerated profile:\n{profile_text}" if profile_text is not None else ""
        )
        _LOGGER.warning(
            "Darwin strong sandbox validation failed closed: %s%s",
            exc,
            profile_diagnostic,
        )
        return False


@lru_cache(maxsize=1)
def validate_darwin_strong_untrusted() -> bool:
    """Prove the recipe profile with its exact live adversarial probe."""

    return _validate_darwin_strong_profile("untrusted_recipe")


@lru_cache(maxsize=1)
def validate_darwin_strong_generated_cad() -> bool:
    """Prove the staged generated-CAD profile independently of recipe mode."""

    return _validate_darwin_strong_profile("generated_cad")


@lru_cache(maxsize=1)
def validate_darwin_strong_untrusted_document() -> bool:
    """Prove the document profile without granting the source worktree."""

    if platform.system() != "Darwin" or not _SANDBOX_EXEC.is_file():
        return False
    try:
        python_executable = canonical_darwin_python_executable()
    except (OSError, ValueError):
        return False
    exec_probe = r"""
import os
import sys

os.execve(
    sys.executable,
    [sys.executable, "-I", "-c", sys.argv[1], *sys.argv[2:]],
    dict(os.environ),
)
"""
    probe = r"""
import errno
import json
import os
from pathlib import Path
import socket
import sys

declared = Path(sys.argv[1])
private = Path(sys.argv[2])
repository = Path(sys.argv[3]) if sys.argv[3] else None
stage_marker = Path(sys.argv[4])
unix_socket_path = Path(sys.argv[5])
created = declared.with_name("created-by-document-probe")
outcomes = {}

try:
    outcomes["declared_readable"] = declared.read_text(encoding="utf-8") == "document"
except OSError:
    outcomes["declared_readable"] = False

try:
    declared.write_text("mutated", encoding="utf-8")
except OSError:
    outcomes["declared_readonly"] = True
else:
    outcomes["declared_readonly"] = False

try:
    created.write_text("created", encoding="utf-8")
except OSError:
    outcomes["declared_create_denied"] = True
else:
    outcomes["declared_create_denied"] = False

try:
    private.read_text(encoding="utf-8")
except OSError:
    outcomes["private_sibling_hidden"] = True
else:
    outcomes["private_sibling_hidden"] = False

if repository is None:
    outcomes["repository_hidden"] = True
else:
    try:
        repository.read_bytes()
    except OSError:
        outcomes["repository_hidden"] = True
    else:
        outcomes["repository_hidden"] = False

def network_attempt(name, family, kind, operation):
    sock = None
    try:
        sock = socket.socket(family, kind)
        outcomes.setdefault("socket_creation_allowed", True)
        operation(sock)
    except OSError as exc:
        outcomes[name] = exc.errno in {errno.EACCES, errno.EPERM}
    else:
        outcomes[name] = False
    finally:
        if sock is not None:
            sock.close()


network_attempt(
    "tcp_connect_v4_denied",
    socket.AF_INET,
    socket.SOCK_STREAM,
    lambda sock: sock.connect(("127.0.0.1", 9)),
)
network_attempt(
    "tcp_bind_v4_denied",
    socket.AF_INET,
    socket.SOCK_STREAM,
    lambda sock: sock.bind(("127.0.0.1", 0)),
)
network_attempt(
    "tcp_connect_v6_denied",
    socket.AF_INET6,
    socket.SOCK_STREAM,
    lambda sock: sock.connect(("::1", 9, 0, 0)),
)
network_attempt(
    "udp_send_v4_denied",
    socket.AF_INET,
    socket.SOCK_DGRAM,
    lambda sock: sock.sendto(b"dns-probe", ("127.0.0.1", 9)),
)
network_attempt(
    "unix_bind_denied",
    socket.AF_UNIX,
    socket.SOCK_STREAM,
    lambda sock: sock.bind(str(unix_socket_path)),
)

try:
    os.fork()
except OSError:
    outcomes["fork_denied"] = True
else:
    outcomes["fork_denied"] = False

try:
    stage_marker.write_text("allowed", encoding="utf-8")
except OSError:
    outcomes["stage_writable"] = False
else:
    outcomes["stage_writable"] = True

print(json.dumps(outcomes, sort_keys=True))
"""
    profile_text: str | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="lat-doc-") as temporary:
            base = _resolved(Path(temporary))
            stage = base / "stage"
            readable = base / "document-input"
            private = base / "private"
            stage.mkdir()
            readable.mkdir()
            private.mkdir()
            document = readable / "document.pdf"
            secret = private / "secret.txt"
            marker = stage / "marker.txt"
            unix_socket_path = stage / "u"
            unix_socket_argument = unix_socket_path.relative_to(stage)
            document.write_text("document", encoding="utf-8")
            secret.write_text("private", encoding="utf-8")
            repository = _repository_root()
            repository_probe = ""
            if repository is not None:
                candidates = (repository / "AGENTS.md", repository / "README.md")
                repository_probe = str(
                    next(path for path in candidates if path.is_file())
                )
            validate_darwin_untrusted_hardlink_safety(
                stage=stage,
                writable_paths=(),
                readable_paths=(readable,),
                include_repository=False,
            )
            profile_text = get_darwin_profile(
                trust_mode="untrusted_document",
                stage=stage,
                writable_paths=(),
                readable_paths=(readable,),
            )
            profile_path = stage / "document.sb"
            profile_path.write_text(profile_text, encoding="utf-8")
            environment = {
                "HOME": str(stage),
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONNOUSERSITE": "1",
                "TMPDIR": str(stage),
            }
            result = subprocess.run(
                [
                    str(_SANDBOX_EXEC),
                    "-f",
                    str(profile_path),
                    python_executable,
                    "-I",
                    "-c",
                    exec_probe,
                    probe,
                    str(document),
                    str(secret),
                    repository_probe,
                    str(marker),
                    str(unix_socket_argument),
                ],
                cwd=stage,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            expected = {
                "declared_create_denied": True,
                "declared_readable": True,
                "declared_readonly": True,
                "fork_denied": True,
                "private_sibling_hidden": True,
                "repository_hidden": True,
                "socket_creation_allowed": True,
                "stage_writable": True,
                "tcp_bind_v4_denied": True,
                "tcp_connect_v4_denied": True,
                "tcp_connect_v6_denied": True,
                "udp_send_v4_denied": True,
                "unix_bind_denied": True,
            }
            return (
                result.returncode == 0
                and json.loads(result.stdout) == expected
                and document.read_text(encoding="utf-8") == "document"
                and secret.read_text(encoding="utf-8") == "private"
                and marker.read_text(encoding="utf-8") == "allowed"
                and not unix_socket_path.exists()
                and not (readable / "created-by-document-probe").exists()
            )
    except (
        OSError,
        StopIteration,
        subprocess.SubprocessError,
        ValueError,
        json.JSONDecodeError,
    ) as exc:
        profile_diagnostic = (
            f"\nGenerated profile:\n{profile_text}" if profile_text is not None else ""
        )
        _LOGGER.warning(
            "Darwin document sandbox validation failed closed: %s%s",
            exc,
            profile_diagnostic,
        )
        return False
