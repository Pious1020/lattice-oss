"""Linux namespace and seccomp launcher for untrusted CAD subprocesses.

The strong backend is deliberately self-probing.  Merely finding libseccomp is
not evidence that the current host permits unprivileged user, mount, network,
PID, IPC, and UTS namespaces.  ``is_strong_untrusted_available`` executes this
exact launcher and advertises the boundary only after every layer is proven.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import fcntl
import functools
import json
import os
import platform
import resource
import runpy
import shutil
import signal
import stat
import subprocess
import sys
import sysconfig
import tempfile
import time
import traceback
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


class LinuxContainmentError(RuntimeError):
    """The Linux strong-containment launcher could not establish its boundary."""


# Namespace flags from linux/sched.h.
_CLONE_NEWNS = 0x00020000
_CLONE_VM = 0x00000100
_CLONE_SIGHAND = 0x00000800
_CLONE_NEWUTS = 0x04000000
_CLONE_NEWCGROUP = 0x02000000
_CLONE_NEWIPC = 0x08000000
_CLONE_NEWUSER = 0x10000000
_CLONE_NEWPID = 0x20000000
_CLONE_NEWNET = 0x40000000
_CLONE_NEWTIME = 0x00000080
_CLONE_THREAD = 0x00010000
_CLONE_VFORK = 0x00004000

# Mount flags from linux/mount.h.
_MS_RDONLY = 1
_MS_NOSUID = 2
_MS_NODEV = 4
_MS_NOEXEC = 8
_MS_REMOUNT = 32
_MS_BIND = 4096
_MS_REC = 16384
_MS_PRIVATE = 1 << 18
_PROC_SUPER_MAGIC = 0x9FA0
_TMPFS_SUPER_MAGIC = 0x01021994
_UNSAFE_FILESYSTEM_TYPES = frozenset(
    {
        0x0187,  # autofs
        0x1CD1,  # devpts
        0x9FA2,  # usbdevicefs
        0x0BAD1DEA,  # obsolete futexfs
        0x27E0EB,  # cgroup v1
        0x9FA0,  # procfs
        0x09041934,  # anonymous inode filesystem
        0x19800202,  # POSIX message queues
        0x42494E4D,  # binfmt_misc
        0x43415D53,  # Smack securityfs
        0x50495045,  # pipefs
        0x534F434B,  # sockfs
        0x6165676C,  # pstore
        0x62656570,  # configfs
        0x62646576,  # obsolete bdevfs
        0x62656572,  # sysfs
        0x63677270,  # cgroup v2
        0x64626720,  # debugfs
        0x65735543,  # fusectl
        0x65735546,  # FUSE and virtiofs
        0x67596969,  # rpc_pipefs
        0x6C6F6F70,  # binderfs
        0x6E736673,  # nsfs
        0x73636673,  # securityfs
        0x74726163,  # tracefs
        0xCAFE4A11,  # BPF filesystem
        0xDE5E81E4,  # efivarfs
        0xF97CFF8C,  # SELinux filesystem
    }
)
_SAFE_DEVICE_NUMBERS = {
    Path("/dev/null"): (1, 3),
    Path("/dev/zero"): (1, 5),
    Path("/dev/random"): (1, 8),
    Path("/dev/urandom"): (1, 9),
}

# prctl/capability constants.
_PR_SET_PDEATHSIG = 1
_PR_SET_NAME = 15
_PR_GET_NAME = 16
_PR_GET_SECCOMP = 21
_PR_CAPBSET_READ = 23
_PR_CAPBSET_DROP = 24
_PR_SET_NO_NEW_PRIVS = 38
_PR_GET_NO_NEW_PRIVS = 39
_PR_CAP_AMBIENT = 47
_PR_CAP_AMBIENT_CLEAR_ALL = 4
_PR_SET_SECUREBITS = 28
_SECBIT_NOROOT = 1 << 0
_SECBIT_NOROOT_LOCKED = 1 << 1
_SECBIT_NO_SETUID_FIXUP = 1 << 2
_SECBIT_NO_SETUID_FIXUP_LOCKED = 1 << 3
_LINUX_CAPABILITY_VERSION_3 = 0x20080522

# libseccomp actions and comparison operators.
_SCMP_ACT_ALLOW = 0x7FFF0000
_SCMP_ACT_ERRNO_BASE = 0x00050000
_SCMP_CMP_EQ = 4
_SCMP_CMP_MASKED_EQ = 7

_F_DUPFD = 0
_F_GETFD = 1
_F_SETFD = 2
_F_GETFL = 3
_F_SETFL = 4
_F_DUPFD_CLOEXEC = 1030
_FD_CLOEXEC = 1

_TCGETS = 0x5401
_TIOCGWINSZ = 0x5413
_FIONREAD = 0x541B
_FIONBIO = 0x5421


def _scmp_act_errno(error: int) -> int:
    return _SCMP_ACT_ERRNO_BASE | (error & 0xFFFF)


class _ScmpArgCmp(ctypes.Structure):
    _fields_ = [
        ("arg", ctypes.c_uint),
        ("op", ctypes.c_uint),
        ("datum_a", ctypes.c_uint64),
        ("datum_b", ctypes.c_uint64),
    ]


class _CapHeader(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]


class _CapData(ctypes.Structure):
    _fields_ = [
        ("effective", ctypes.c_uint32),
        ("permitted", ctypes.c_uint32),
        ("inheritable", ctypes.c_uint32),
    ]


class _StatFs(ctypes.Structure):
    _fields_ = [
        ("f_type", ctypes.c_long),
        ("f_bsize", ctypes.c_long),
        ("f_blocks", ctypes.c_ulong),
        ("f_bfree", ctypes.c_ulong),
        ("f_bavail", ctypes.c_ulong),
        ("f_files", ctypes.c_ulong),
        ("f_ffree", ctypes.c_ulong),
        ("f_fsid", ctypes.c_int * 2),
        ("f_namelen", ctypes.c_long),
        ("f_frsize", ctypes.c_long),
        ("f_flags", ctypes.c_long),
        ("f_spare", ctypes.c_long * 4),
    ]


def _supported_linux_abi() -> bool:
    return (
        platform.machine().lower()
        in {"aarch64", "amd64", "arm64", "riscv64", "x86_64"}
        and ctypes.sizeof(ctypes.c_long) == 8
        and ctypes.sizeof(ctypes.c_void_p) == 8
        and ctypes.sizeof(_StatFs) == 120
    )


@functools.lru_cache(maxsize=1)
def _libc() -> ctypes.CDLL:
    library = ctypes.CDLL(None, use_errno=True)
    library.unshare.argtypes = [ctypes.c_int]
    library.unshare.restype = ctypes.c_int
    library.mount.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_ulong,
        ctypes.c_void_p,
    ]
    library.mount.restype = ctypes.c_int
    library.prctl.argtypes = [
        ctypes.c_int,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    library.prctl.restype = ctypes.c_int
    library.fstatfs.argtypes = [ctypes.c_int, ctypes.POINTER(_StatFs)]
    library.fstatfs.restype = ctypes.c_int
    # glibc intentionally exposes no capset wrapper; use syscall(2) below.
    library.syscall.argtypes = [ctypes.c_long]
    library.syscall.restype = ctypes.c_long
    library.execve.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_char_p),
        ctypes.POINTER(ctypes.c_char_p),
    ]
    library.execve.restype = ctypes.c_int
    return library


@functools.lru_cache(maxsize=1)
def _libseccomp() -> ctypes.CDLL:
    name = ctypes.util.find_library("seccomp")
    if not name:
        raise LinuxContainmentError("libseccomp is unavailable")
    library = ctypes.CDLL(name, use_errno=True)
    library.seccomp_init.argtypes = [ctypes.c_uint32]
    library.seccomp_init.restype = ctypes.c_void_p
    library.seccomp_release.argtypes = [ctypes.c_void_p]
    library.seccomp_release.restype = None
    library.seccomp_load.argtypes = [ctypes.c_void_p]
    library.seccomp_load.restype = ctypes.c_int
    library.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    library.seccomp_syscall_resolve_name.restype = ctypes.c_int
    # seccomp_rule_add is variadic.  Only its four fixed arguments are typed.
    library.seccomp_rule_add.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    library.seccomp_rule_add.restype = ctypes.c_int
    library.seccomp_rule_add_array.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.POINTER(_ScmpArgCmp),
    ]
    library.seccomp_rule_add_array.restype = ctypes.c_int
    return library


def _raise_errno(operation: str) -> None:
    error = ctypes.get_errno()
    raise OSError(error, f"{operation}: {os.strerror(error)}")


def _require_zero(result: int, operation: str) -> None:
    if result != 0:
        _raise_errno(operation)


def _require_seccomp(result: int, operation: str) -> None:
    if result < 0:
        error = -result
        raise OSError(error, f"{operation}: {os.strerror(error)}")


def is_seccomp_available() -> bool:
    """Return whether this is Linux and the native seccomp API can be loaded."""

    if platform.system() != "Linux":
        return False
    try:
        library = _libseccomp()
        return library.seccomp_syscall_resolve_name(b"read") >= 0
    except (AttributeError, OSError, LinuxContainmentError):
        return False


# CPython, its dynamic loader, common CAD native libraries, and pthreads need
# substantially more than the illustrative syscall list in the track brief.
# This remains a default-deny allowlist: network, namespace, mount, ptrace,
# module, keyring, BPF, io_uring, and handle-based filesystem calls are absent.
_ALLOWED_SYSCALLS = frozenset(
    {
        "_llseek",
        "access",
        "alarm",
        "arch_prctl",
        "brk",
        "capget",
        "chdir",
        "chmod",
        "chown",
        "clock_getres",
        "clock_gettime",
        "clock_nanosleep",
        "close",
        "close_range",
        "copy_file_range",
        "creat",
        "dup",
        "dup2",
        "dup3",
        "epoll_create",
        "epoll_create1",
        "epoll_ctl",
        "epoll_pwait",
        "epoll_wait",
        "eventfd",
        "eventfd2",
        "exit",
        "exit_group",
        "faccessat",
        "faccessat2",
        "fallocate",
        "fchmod",
        "fchmodat",
        "fchown",
        "fchownat",
        "fdatasync",
        "fstat",
        "fstat64",
        "fstatfs",
        "fstatfs64",
        "fsync",
        "ftruncate",
        "ftruncate64",
        "futex",
        "futex_waitv",
        "get_mempolicy",
        "get_robust_list",
        "getcpu",
        "getcwd",
        "getdents",
        "getdents64",
        "getegid",
        "geteuid",
        "getgid",
        "getgroups",
        "getitimer",
        "getpgid",
        "getpgrp",
        "getpid",
        "getppid",
        "getrandom",
        "getresgid",
        "getresuid",
        "getrlimit",
        "getrusage",
        "getsid",
        "gettid",
        "gettimeofday",
        "getuid",
        "getxattr",
        "inotify_add_watch",
        "inotify_init",
        "inotify_init1",
        "inotify_rm_watch",
        "kill",
        "lchown",
        "lgetxattr",
        "link",
        "listxattr",
        "linkat",
        "lseek",
        "lstat",
        "lstat64",
        "madvise",
        "mbind",
        "mincore",
        "mkdir",
        "mkdirat",
        "mlock",
        "mlock2",
        "mmap",
        "mmap2",
        "mprotect",
        "mremap",
        "msync",
        "munlock",
        "munlockall",
        "munmap",
        "nanosleep",
        "newfstatat",
        "open",
        "openat",
        "openat2",
        "pause",
        "pipe",
        "pipe2",
        "poll",
        "ppoll",
        "pread64",
        "preadv",
        "preadv2",
        "prlimit64",
        "pselect6",
        "pwrite64",
        "pwritev",
        "pwritev2",
        "read",
        "readlink",
        "readlinkat",
        "readv",
        "remap_file_pages",
        "rename",
        "renameat",
        "renameat2",
        "restart_syscall",
        "rmdir",
        "rseq",
        "rt_sigaction",
        "rt_sigpending",
        "rt_sigprocmask",
        "rt_sigqueueinfo",
        "rt_sigreturn",
        "rt_sigsuspend",
        "rt_sigtimedwait",
        "sched_getaffinity",
        "sched_getparam",
        "sched_getscheduler",
        "sched_setaffinity",
        "sched_yield",
        "select",
        "sendfile",
        "sendfile64",
        "set_mempolicy",
        "set_robust_list",
        "setrlimit",
        "set_tid_address",
        "setitimer",
        "sigaltstack",
        "signalfd",
        "signalfd4",
        "splice",
        "stat",
        "stat64",
        "statfs",
        "statfs64",
        "statx",
        "symlink",
        "symlinkat",
        "sync_file_range",
        "sysinfo",
        "tee",
        "tgkill",
        "time",
        "timer_create",
        "timer_delete",
        "timer_getoverrun",
        "timer_gettime",
        "timer_settime",
        "timerfd_create",
        "timerfd_gettime",
        "timerfd_settime",
        "times",
        "tkill",
        "truncate",
        "truncate64",
        "umask",
        "uname",
        "unlink",
        "unlinkat",
        "utime",
        "utimensat",
        "utimes",
        "vmsplice",
        "wait4",
        "waitid",
        "write",
        "writev",
    }
)

_NETWORK_SYSCALLS = frozenset(
    {
        "accept",
        "accept4",
        "bind",
        "connect",
        "getpeername",
        "getsockname",
        "getsockopt",
        "listen",
        "recvmmsg",
        "recvfrom",
        "recvmsg",
        "sendmmsg",
        "sendmsg",
        "sendto",
        "setsockopt",
        "shutdown",
        "socket",
        "socketcall",
        "socketpair",
    }
)

_UNTRUSTED_DENIED_SYSCALLS = frozenset(
    {
        "kill",
        "link",
        "linkat",
        "rt_sigqueueinfo",
        "symlink",
        "symlinkat",
        "tkill",
    }
)

_REQUIRED_SYSCALLS = frozenset(
    {
        "brk",
        "close",
        "exit",
        "exit_group",
        "fstat",
        "mmap",
        "mprotect",
        "munmap",
        "openat",
        "read",
        "rt_sigaction",
        "rt_sigprocmask",
        "write",
    }
)


def _resolve_syscall(library: ctypes.CDLL, name: str, *, required: bool) -> int | None:
    number = library.seccomp_syscall_resolve_name(name.encode("ascii"))
    if number >= 0:
        return number
    if required:
        raise LinuxContainmentError(f"required syscall is unresolved: {name}")
    return None


def _install_seccomp_filter(*, allow_processes: bool) -> None:
    machine = platform.machine().lower()
    if not allow_processes and not _supported_linux_abi():
        raise LinuxContainmentError(
            f"clone flag filtering is unsupported on architecture {machine!r}"
        )

    library = _libseccomp()
    context = library.seccomp_init(_scmp_act_errno(errno.EPERM))
    if not context:
        raise LinuxContainmentError("seccomp_init returned a null context")
    try:
        allowed = _ALLOWED_SYSCALLS - _NETWORK_SYSCALLS
        if not allow_processes:
            allowed -= _UNTRUSTED_DENIED_SYSCALLS
        added_numbers: set[int] = set()
        for name in sorted(allowed):
            number = _resolve_syscall(
                library, name, required=name in _REQUIRED_SYSCALLS
            )
            if number is None:
                continue
            if number in added_numbers:
                continue
            _require_seccomp(
                library.seccomp_rule_add(context, _SCMP_ACT_ALLOW, number, 0),
                f"allow seccomp syscall {name}",
            )
            added_numbers.add(number)

        prctl = _resolve_syscall(library, "prctl", required=True)
        for option in (
            _PR_SET_NAME,
            _PR_GET_NAME,
            _PR_GET_SECCOMP,
            _PR_CAPBSET_READ,
            _PR_GET_NO_NEW_PRIVS,
        ):
            comparison = _ScmpArgCmp(
                arg=0,
                op=_SCMP_CMP_EQ,
                datum_a=option,
                datum_b=0,
            )
            _require_seccomp(
                library.seccomp_rule_add_array(
                    context,
                    _SCMP_ACT_ALLOW,
                    prctl,
                    1,
                    ctypes.byref(comparison),
                ),
                f"allow harmless prctl option {option}",
            )

        fcntl_numbers = {
            number
            for name in ("fcntl", "fcntl64")
            if (number := _resolve_syscall(library, name, required=False)) is not None
        }
        for number in fcntl_numbers:
            for command in (
                _F_DUPFD,
                _F_GETFD,
                _F_GETFL,
                _F_SETFL,
                _F_DUPFD_CLOEXEC,
            ):
                comparison = _ScmpArgCmp(
                    arg=1,
                    op=_SCMP_CMP_EQ,
                    datum_a=command,
                    datum_b=0,
                )
                _require_seccomp(
                    library.seccomp_rule_add_array(
                        context,
                        _SCMP_ACT_ALLOW,
                        number,
                        1,
                        ctypes.byref(comparison),
                    ),
                    f"allow safe fcntl command {command}",
                )

            for descriptor_flags in (0, _FD_CLOEXEC):
                comparisons = (_ScmpArgCmp * 2)(
                    _ScmpArgCmp(
                        arg=1,
                        op=_SCMP_CMP_EQ,
                        datum_a=_F_SETFD,
                        datum_b=0,
                    ),
                    _ScmpArgCmp(
                        arg=2,
                        op=_SCMP_CMP_EQ,
                        datum_a=descriptor_flags,
                        datum_b=0,
                    ),
                )
                _require_seccomp(
                    library.seccomp_rule_add_array(
                        context,
                        _SCMP_ACT_ALLOW,
                        number,
                        2,
                        comparisons,
                    ),
                    f"allow safe fcntl descriptor flags {descriptor_flags}",
                )

        ioctl = _resolve_syscall(library, "ioctl", required=True)
        if allow_processes:
            _require_seccomp(
                library.seccomp_rule_add(context, _SCMP_ACT_ALLOW, ioctl, 0),
                "allow trusted ioctl requests",
            )
        else:
            for request in (_TCGETS, _TIOCGWINSZ, _FIONREAD, _FIONBIO):
                comparison = _ScmpArgCmp(
                    arg=1,
                    op=_SCMP_CMP_EQ,
                    datum_a=request,
                    datum_b=0,
                )
                _require_seccomp(
                    library.seccomp_rule_add_array(
                        context,
                        _SCMP_ACT_ALLOW,
                        ioctl,
                        1,
                        ctypes.byref(comparison),
                    ),
                    f"allow safe ioctl request {request:#x}",
                )

        if allow_processes:
            for name in ("clone", "clone3", "execve", "fork", "vfork"):
                number = _resolve_syscall(library, name, required=False)
                if name == "clone3" and number is None:
                    number = 435
                if number is not None:
                    _require_seccomp(
                        library.seccomp_rule_add(
                            context, _SCMP_ACT_ALLOW, number, 0
                        ),
                        f"allow trusted process syscall {name}",
                    )
        else:
            clone3 = _resolve_syscall(library, "clone3", required=False)
            if clone3 is None:
                # clone3 is native syscall 435 on every architecture this
                # backend supports; older libseccomp releases may not name it.
                clone3 = 435
            _require_seccomp(
                library.seccomp_rule_add(
                    context, _scmp_act_errno(errno.ENOSYS), clone3, 0
                ),
                "force clone3 pthread fallback",
            )
            clone = _resolve_syscall(library, "clone", required=True)
            namespace_mask = (
                _CLONE_THREAD
                | _CLONE_VM
                | _CLONE_SIGHAND
                | _CLONE_VFORK
                | _CLONE_NEWNS
                | _CLONE_NEWUTS
                | _CLONE_NEWCGROUP
                | _CLONE_NEWIPC
                | _CLONE_NEWUSER
                | _CLONE_NEWPID
                | _CLONE_NEWNET
                | _CLONE_NEWTIME
            )
            comparison = _ScmpArgCmp(
                arg=0,
                op=_SCMP_CMP_MASKED_EQ,
                datum_a=namespace_mask,
                datum_b=_CLONE_THREAD | _CLONE_VM | _CLONE_SIGHAND,
            )
            _require_seccomp(
                library.seccomp_rule_add_array(
                    context,
                    _SCMP_ACT_ALLOW,
                    clone,
                    1,
                    ctypes.byref(comparison),
                ),
                "allow thread-shaped clone",
            )

        _require_seccomp(library.seccomp_load(context), "load seccomp filter")
    finally:
        library.seccomp_release(context)


def _as_bytes(value: str | None) -> bytes | None:
    return None if value is None else os.fsencode(value)


def _mount(
    source: str | None,
    target: str | Path,
    filesystem: str | None,
    flags: int,
    data: str | None = None,
) -> None:
    result = _libc().mount(
        _as_bytes(source),
        os.fsencode(target),
        _as_bytes(filesystem),
        flags,
        ctypes.c_char_p(_as_bytes(data)) if data is not None else None,
    )
    _require_zero(result, f"mount {source or filesystem or 'none'} on {target}")


def _unshare_user_namespace() -> None:
    outer_uid = os.getuid()
    outer_gid = os.getgid()
    _require_zero(_libc().unshare(_CLONE_NEWUSER), "unshare user namespace")
    setgroups = Path("/proc/self/setgroups")
    if setgroups.exists():
        setgroups.write_text("deny\n", encoding="ascii")
    Path("/proc/self/uid_map").write_text(
        f"0 {outer_uid} 1\n", encoding="ascii"
    )
    Path("/proc/self/gid_map").write_text(
        f"0 {outer_gid} 1\n", encoding="ascii"
    )


def _path_inside(root: Path, absolute: Path) -> Path:
    if not absolute.is_absolute() or ".." in absolute.parts:
        raise LinuxContainmentError(f"sandbox path must be absolute: {absolute}")
    return root.joinpath(*absolute.parts[1:])


def _ensure_mount_target(root: Path, target: Path, *, directory: bool) -> Path:
    inside = _path_inside(root, target)
    inside.parent.mkdir(parents=True, exist_ok=True)
    if directory:
        inside.mkdir(parents=True, exist_ok=True)
    elif not inside.exists():
        inside.touch(mode=0o600)
    return inside


def _bind_mount(
    *,
    root: Path,
    source: Path,
    target: Path,
    readonly: bool,
    expected_device: tuple[int, int] | None = None,
    expected_identity: tuple[int, int, int] | None = None,
    validate_runtime_contents: bool = False,
    validate_readable_contents: bool = False,
    validate_contents: bool = False,
) -> None:
    if validate_runtime_contents and (
        not readonly
        or expected_device is not None
        or validate_readable_contents
        or validate_contents
    ):
        raise LinuxContainmentError("invalid readonly runtime validation policy")
    if validate_readable_contents and (
        not readonly or expected_device is not None or validate_contents
    ):
        raise LinuxContainmentError("invalid readonly input validation policy")
    if validate_contents and (readonly or expected_device is not None):
        raise LinuxContainmentError("invalid writable validation policy")
    source_fd = _open_path_no_symlinks(source)
    try:
        source_stat = os.fstat(source_fd)
        source_filesystem = _filesystem_type(source_fd)
        if source_filesystem in _UNSAFE_FILESYSTEM_TYPES:
            raise LinuxContainmentError(
                f"kernel API filesystem cannot be a bind source: {source}"
            )
        source_type = stat.S_IFMT(source_stat.st_mode)
        permitted_types = {stat.S_IFDIR, stat.S_IFREG}
        if expected_device is not None:
            actual_device = (
                os.major(source_stat.st_rdev),
                os.minor(source_stat.st_rdev),
            )
            if (
                not stat.S_ISCHR(source_stat.st_mode)
                or actual_device != expected_device
            ):
                raise LinuxContainmentError(
                    f"unapproved device bind source: {source}"
                )
            permitted_types.add(stat.S_IFCHR)
        if source_type not in permitted_types:
            raise LinuxContainmentError(
                f"unsupported bind-mount source type: {source}"
            )
        inside = _ensure_mount_target(
            root, target, directory=stat.S_ISDIR(source_stat.st_mode)
        )
        _mount(f"/proc/self/fd/{source_fd}", inside, None, _MS_BIND)
        mounted_fd = os.open(
            inside, os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW
        )
        try:
            mounted_stat = os.fstat(mounted_fd)
            mounted_filesystem = _filesystem_type(mounted_fd)
        finally:
            os.close(mounted_fd)
        mounted_identity = (
            mounted_stat.st_dev,
            mounted_stat.st_ino,
            stat.S_IFMT(mounted_stat.st_mode),
        )
        source_identity = (
            source_stat.st_dev,
            source_stat.st_ino,
            source_type,
        )
        if expected_identity is not None and source_identity != expected_identity:
            raise LinuxContainmentError(
                f"bind source changed after validation: {source}"
            )
        if mounted_identity != source_identity:
            raise LinuxContainmentError(
                f"bind-mount identity changed during setup: {source}"
            )
        if expected_device is not None:
            mounted_device = (
                os.major(mounted_stat.st_rdev),
                os.minor(mounted_stat.st_rdev),
            )
            if (
                mounted_stat.st_rdev != source_stat.st_rdev
                or mounted_device != expected_device
            ):
                raise LinuxContainmentError(
                    f"bind-mount device identity changed during setup: {source}"
                )
        if (
            mounted_filesystem in _UNSAFE_FILESYSTEM_TYPES
            or mounted_filesystem != source_filesystem
        ):
            raise LinuxContainmentError(
                f"bind-mount filesystem changed during setup: {source}"
            )
        flags = _MS_BIND | _MS_REMOUNT | _MS_NOSUID
        if readonly:
            flags |= _MS_RDONLY
        if expected_device is None:
            flags |= _MS_NODEV
        if not readonly:
            flags |= _MS_NOEXEC
        _mount(None, inside, None, flags)
        if validate_runtime_contents:
            mounted_tree_identity = _validate_runtime_tree(inside)
            if mounted_tree_identity != source_identity:
                raise LinuxContainmentError(
                    f"runtime bind identity changed during validation: {source}"
                )
        if validate_readable_contents:
            mounted_tree_identity = _validate_readable_tree(inside)
            if mounted_tree_identity != source_identity:
                raise LinuxContainmentError(
                    f"readable bind identity changed during validation: {source}"
                )
        if validate_contents:
            mounted_tree_identity = _validate_writable_tree(inside)
            if mounted_tree_identity != source_identity:
                raise LinuxContainmentError(
                    f"writable bind identity changed during validation: {source}"
                )
    finally:
        os.close(source_fd)


def _filesystem_type(descriptor: int) -> int:
    filesystem = _StatFs()
    _require_zero(
        _libc().fstatfs(descriptor, ctypes.byref(filesystem)),
        "inspect bind-mount filesystem",
    )
    return int(filesystem.f_type)


def _open_path_no_symlinks(path: Path) -> int:
    if not path.is_absolute() or path == Path("/"):
        raise LinuxContainmentError(
            f"bind source must be a non-root absolute path: {path}"
        )
    components = path.parts[1:]
    descriptor = os.open(
        "/", os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
    )
    try:
        for index, component in enumerate(components):
            flags = os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW
            if index < len(components) - 1:
                flags |= os.O_DIRECTORY
            next_descriptor = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
            if stat.S_ISLNK(os.fstat(descriptor).st_mode):
                raise LinuxContainmentError(
                    f"bind source contains a symlink component: {path}"
                )
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _paths_overlap(first: Path, second: Path) -> bool:
    return _is_relative_to(first, second) or _is_relative_to(second, first)


def _add_runtime_mount(
    mounts: dict[Path, Path], source: str | Path, target: str | Path | None = None
) -> None:
    logical = Path(target if target is not None else source)
    candidate = Path(source)
    if (
        not logical.is_absolute()
        or not candidate.is_absolute()
        or not candidate.exists()
    ):
        return
    mounts.setdefault(logical, candidate.resolve())


def _runtime_mounts(command_executable: Path) -> list[tuple[Path, Path]]:
    mounts: dict[Path, Path] = {}
    for library_root in ("/lib", "/lib64", "/usr/lib", "/usr/lib64"):
        _add_runtime_mount(mounts, library_root)
    for config_file in ("/etc/ld.so.cache", "/etc/localtime"):
        _add_runtime_mount(mounts, config_file)
    _add_runtime_mount(mounts, "/usr/share/zoneinfo")

    prefixes = {Path(sys.prefix), Path(sys.base_prefix)}
    for prefix in prefixes:
        _add_runtime_mount(mounts, prefix / "lib")
        _add_runtime_mount(mounts, prefix / "lib64")
        _add_runtime_mount(mounts, prefix / "pyvenv.cfg")
    configured_paths = sysconfig.get_paths()
    for name in ("stdlib", "platstdlib", "purelib", "platlib"):
        configured = configured_paths.get(name)
        if configured:
            _add_runtime_mount(mounts, configured)

    _add_runtime_mount(mounts, Path(__file__).resolve().parent)
    _add_runtime_mount(mounts, command_executable.resolve(), command_executable)
    _add_runtime_mount(mounts, command_executable.resolve())

    # A parent directory mount already supplies its descendants.  Avoid nested
    # mounts so readonly remount semantics remain simple and auditable.
    selected: list[tuple[Path, Path]] = []
    for target, source in sorted(mounts.items(), key=lambda item: len(item[0].parts)):
        if any(
            parent_source.is_dir() and _is_relative_to(target, parent_target)
            for parent_target, parent_source in selected
        ):
            continue
        selected.append((target, source))
    return selected


def _resolve_command(
    command: Sequence[str], environment: Mapping[str, str]
) -> list[str]:
    if not command or not all(isinstance(item, str) and item for item in command):
        raise LinuxContainmentError("sandbox command must be a non-empty argv")
    executable = command[0]
    if os.path.isabs(executable):
        resolved = Path(executable)
    else:
        found = shutil.which(executable, path=environment.get("PATH"))
        if not found:
            raise LinuxContainmentError(
                f"sandbox executable is unavailable: {executable}"
            )
        resolved = Path(found)
    if not resolved.is_file():
        raise LinuxContainmentError(f"sandbox executable is not a file: {resolved}")
    return [str(resolved.absolute()), *command[1:]]


def _normalize_writable_paths(
    writable_paths: Sequence[str],
    *,
    root: Path,
    home: Path,
    runtime_mounts: Sequence[tuple[Path, Path]],
) -> list[tuple[Path, tuple[int, int, int]]]:
    normalized: list[tuple[Path, tuple[int, int, int]]] = []
    for raw_path in writable_paths:
        path = Path(raw_path).resolve()
        if path == Path("/") or not path.is_dir():
            raise LinuxContainmentError(
                f"writable root must be an existing directory: {path}"
            )
        if _paths_overlap(path, root) or _paths_overlap(path, home):
            raise LinuxContainmentError(
                f"writable root overlaps sandbox control storage: {path}"
            )
        protected = [Path("/proc"), Path("/dev")]
        if any(
            _paths_overlap(path, protected_path) for protected_path in protected
        ) or any(
            _paths_overlap(path, target) or _paths_overlap(path, source)
            for target, source in runtime_mounts
        ):
            raise LinuxContainmentError(
                f"writable root overlaps readonly runtime storage: {path}"
            )
        if any(
            _is_relative_to(path, existing_path)
            for existing_path, _identity in normalized
        ):
            continue
        normalized = [
            (existing_path, identity)
            for existing_path, identity in normalized
            if not _is_relative_to(existing_path, path)
        ]
        normalized.append((path, _validate_writable_tree(path)))
    return normalized


def _normalize_readable_paths(
    readable_paths: Sequence[str],
    *,
    root: Path,
    home: Path,
    runtime_mounts: Sequence[tuple[Path, Path]],
    writable_paths: Sequence[tuple[Path, tuple[int, int, int]]],
) -> list[tuple[Path, tuple[int, int, int]]]:
    normalized: list[tuple[Path, tuple[int, int, int]]] = []
    for raw_path in readable_paths:
        path = Path(raw_path).resolve()
        if path == Path("/") or not path.is_dir():
            raise LinuxContainmentError(
                f"readable root must be an existing non-root directory: {path}"
            )
        if _paths_overlap(path, root) or _paths_overlap(path, home):
            raise LinuxContainmentError(
                f"readable root overlaps sandbox control storage: {path}"
            )
        protected = [Path("/proc"), Path("/dev")]
        if any(_paths_overlap(path, protected_path) for protected_path in protected):
            raise LinuxContainmentError(
                f"readable root overlaps protected kernel storage: {path}"
            )
        if any(
            _is_relative_to(path, target) or _is_relative_to(path, source)
            for target, source in runtime_mounts
        ):
            # The runtime mount already exposes this exact subtree read-only.
            continue
        if any(
            _paths_overlap(path, target) or _paths_overlap(path, source)
            for target, source in runtime_mounts
        ):
            raise LinuxContainmentError(
                f"readable root overlaps readonly runtime storage: {path}"
            )
        if any(_paths_overlap(path, writable) for writable, _identity in writable_paths):
            raise LinuxContainmentError(
                f"readable root overlaps writable storage: {path}"
            )
        if any(
            _is_relative_to(path, existing_path)
            for existing_path, _identity in normalized
        ):
            continue
        normalized = [
            (existing_path, identity)
            for existing_path, identity in normalized
            if not _is_relative_to(existing_path, path)
        ]
        normalized.append((path, _validate_readable_tree(path)))
    return normalized


def _validate_writable_tree(root: Path) -> tuple[int, int, int]:
    """Reject aliases and host IPC endpoints in a granted writable tree."""

    root_before = os.stat(root, follow_symlinks=False)
    root_identity = (
        root_before.st_dev,
        root_before.st_ino,
        stat.S_IFMT(root_before.st_mode),
    )
    for current, directory_names, file_names in os.walk(
        root, followlinks=False, onerror=_raise_walk_error
    ):
        current_path = Path(current)
        for name in [*directory_names, *file_names]:
            candidate = current_path / name
            metadata = os.stat(candidate, follow_symlinks=False)
            if stat.S_ISLNK(metadata.st_mode):
                raise LinuxContainmentError(
                    f"writable root contains a symlink: {candidate}"
                )
            if stat.S_ISREG(metadata.st_mode):
                if metadata.st_nlink > 1:
                    raise LinuxContainmentError(
                        f"writable root contains a hardlinked file: {candidate}"
                    )
                continue
            if stat.S_ISDIR(metadata.st_mode):
                continue
            raise LinuxContainmentError(
                f"writable root contains a special file: {candidate}"
            )
    root_after = os.stat(root, follow_symlinks=False)
    if root_identity != (
        root_after.st_dev,
        root_after.st_ino,
        stat.S_IFMT(root_after.st_mode),
    ):
        raise LinuxContainmentError("writable root changed during validation")
    return root_identity


def _validate_readable_tree(root: Path) -> tuple[int, int, int]:
    """Reject aliases and host IPC endpoints from a caller-readable tree."""

    root_before = os.stat(root, follow_symlinks=False)
    root_identity = (
        root_before.st_dev,
        root_before.st_ino,
        stat.S_IFMT(root_before.st_mode),
    )
    for current, directory_names, file_names in os.walk(
        root, followlinks=False, onerror=_raise_walk_error
    ):
        current_path = Path(current)
        for name in [*directory_names, *file_names]:
            candidate = current_path / name
            metadata = os.stat(candidate, follow_symlinks=False)
            if stat.S_ISLNK(metadata.st_mode):
                raise LinuxContainmentError(
                    f"readable root contains a symlink: {candidate}"
                )
            if stat.S_ISREG(metadata.st_mode):
                if metadata.st_nlink > 1:
                    raise LinuxContainmentError(
                        f"readable root contains a hardlinked file: {candidate}"
                    )
                continue
            if stat.S_ISDIR(metadata.st_mode):
                continue
            raise LinuxContainmentError(
                f"readable root contains a special file: {candidate}"
            )
    root_after = os.stat(root, follow_symlinks=False)
    if root_identity != (
        root_after.st_dev,
        root_after.st_ino,
        stat.S_IFMT(root_after.st_mode),
    ):
        raise LinuxContainmentError("readable root changed during validation")
    return root_identity


def _validate_runtime_tree(root: Path) -> tuple[int, int, int]:
    """Reject host IPC and device endpoints from a readonly runtime tree."""

    root_before = os.stat(root, follow_symlinks=False)
    root_identity = (
        root_before.st_dev,
        root_before.st_ino,
        stat.S_IFMT(root_before.st_mode),
    )
    if stat.S_ISDIR(root_before.st_mode):
        for current, directory_names, file_names in os.walk(
            root, followlinks=False, onerror=_raise_walk_error
        ):
            current_path = Path(current)
            for name in [*directory_names, *file_names]:
                candidate = current_path / name
                metadata = os.stat(candidate, follow_symlinks=False)
                if any(
                    predicate(metadata.st_mode)
                    for predicate in (stat.S_ISDIR, stat.S_ISREG, stat.S_ISLNK)
                ):
                    continue
                raise LinuxContainmentError(
                    f"readonly runtime contains a special file: {candidate}"
                )
    elif not stat.S_ISREG(root_before.st_mode):
        raise LinuxContainmentError(
            f"readonly runtime source is not a file or directory: {root}"
        )
    root_after = os.stat(root, follow_symlinks=False)
    if root_identity != (
        root_after.st_dev,
        root_after.st_ino,
        stat.S_IFMT(root_after.st_mode),
    ):
        raise LinuxContainmentError("readonly runtime changed during validation")
    return root_identity


def _raise_walk_error(error: OSError) -> None:
    raise error


def _apply_resource_limits(limits: Mapping[str, int | None]) -> None:
    configured = (
        (resource.RLIMIT_CPU, limits.get("cpu_seconds")),
        (resource.RLIMIT_AS, limits.get("address_space_bytes")),
        (resource.RLIMIT_FSIZE, limits.get("file_size_bytes")),
        (resource.RLIMIT_NOFILE, limits.get("open_files")),
        (resource.RLIMIT_NPROC, limits.get("process_count")),
    )
    for kind, requested in configured:
        if requested is None:
            continue
        value = int(requested)
        if value <= 0:
            raise LinuxContainmentError("resource limits must be positive")
        _soft, current_hard = resource.getrlimit(kind)
        hard = (
            value
            if current_hard == resource.RLIM_INFINITY
            else min(value, current_hard)
        )
        resource.setrlimit(kind, (min(value, hard), hard))


def _prctl(option: int, argument: int) -> None:
    _require_zero(
        _libc().prctl(option, argument, 0, 0, 0),
        f"prctl option {option}",
    )


def _drop_capabilities() -> None:
    securebits = (
        _SECBIT_NOROOT
        | _SECBIT_NOROOT_LOCKED
        | _SECBIT_NO_SETUID_FIXUP
        | _SECBIT_NO_SETUID_FIXUP_LOCKED
    )
    _prctl(_PR_CAP_AMBIENT, _PR_CAP_AMBIENT_CLEAR_ALL)
    _prctl(_PR_SET_SECUREBITS, securebits)
    for capability in range(64):
        result = _libc().prctl(_PR_CAPBSET_DROP, capability, 0, 0, 0)
        if result != 0 and ctypes.get_errno() != errno.EINVAL:
            _raise_errno(f"drop capability {capability} from bounding set")
    header = _CapHeader(version=_LINUX_CAPABILITY_VERSION_3, pid=0)
    data = (_CapData * 2)()
    capset_numbers = {
        "aarch64": 91,
        "amd64": 126,
        "arm64": 91,
        "riscv64": 91,
        "x86_64": 126,
    }
    machine = platform.machine().lower()
    capset_number = capset_numbers.get(machine)
    if capset_number is None:
        raise LinuxContainmentError(
            f"capset syscall is unsupported on architecture {machine!r}"
        )
    _require_zero(
        _libc().syscall(
            capset_number,
            ctypes.cast(ctypes.byref(header), ctypes.c_void_p),
            ctypes.cast(data, ctypes.c_void_p),
        ),
        "clear capabilities",
    )


def _close_non_stdio_fds() -> None:
    close_range_number = 436
    _require_zero(
        _libc().syscall(
            close_range_number,
            ctypes.c_uint(3),
            ctypes.c_uint(0xFFFFFFFF),
            ctypes.c_uint(0),
        ),
        "close non-stdio file descriptors",
    )


def _validate_standard_fds() -> None:
    """Reject inherited descriptors that could bypass chroot or seccomp."""

    metadata = [os.fstat(descriptor) for descriptor in range(3)]
    access_modes = [
        fcntl.fcntl(descriptor, _F_GETFL) & os.O_ACCMODE
        for descriptor in range(3)
    ]

    def is_null_device(item: os.stat_result) -> bool:
        return stat.S_ISCHR(item.st_mode) and (
            os.major(item.st_rdev),
            os.minor(item.st_rdev),
        ) == _SAFE_DEVICE_NUMBERS[Path("/dev/null")]

    if not is_null_device(metadata[0]) or access_modes[0] not in {
        os.O_RDONLY,
        os.O_RDWR,
    }:
        raise LinuxContainmentError("sandbox stdin must be /dev/null")
    for descriptor, item in enumerate(metadata[1:], start=1):
        is_output_pipe = (
            stat.S_ISFIFO(item.st_mode)
            and access_modes[descriptor] == os.O_WRONLY
            and os.readlink(f"/proc/self/fd/{descriptor}").startswith("pipe:[")
        )
        is_output_null = is_null_device(item) and access_modes[descriptor] in {
            os.O_WRONLY,
            os.O_RDWR,
        }
        if not (is_output_pipe or is_output_null):
            raise LinuxContainmentError(
                f"sandbox output descriptor {descriptor} must be an anonymous "
                "write pipe or /dev/null"
            )


def _prepare_execve(
    command: Sequence[str], environment: Mapping[str, str]
) -> tuple[
    ctypes.Array[ctypes.c_char],
    ctypes.Array[ctypes.c_char_p],
    ctypes.Array[ctypes.c_char_p],
    list[ctypes.Array[ctypes.c_char]],
]:
    path_buffer = ctypes.create_string_buffer(os.fsencode(command[0]))
    argument_buffers = [
        ctypes.create_string_buffer(os.fsencode(item)) for item in command
    ]
    environment_buffers = [
        ctypes.create_string_buffer(os.fsencode(f"{key}={value}"))
        for key, value in sorted(environment.items())
    ]
    argv = (ctypes.c_char_p * (len(argument_buffers) + 1))()
    envp = (ctypes.c_char_p * (len(environment_buffers) + 1))()
    for index, buffer in enumerate(argument_buffers):
        argv[index] = ctypes.cast(buffer, ctypes.c_char_p)
    for index, buffer in enumerate(environment_buffers):
        envp[index] = ctypes.cast(buffer, ctypes.c_char_p)
    return path_buffer, argv, envp, [*argument_buffers, *environment_buffers]


def _python_exit_code(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, int):
        return value & 0xFF
    print(value, file=sys.stderr)
    return 1


def _run_python_target(command: Sequence[str]) -> int:
    arguments = list(command[1:])
    if not arguments:
        raise LinuxContainmentError(
            "untrusted Python target must use -c, -m, or an explicit script"
        )
    try:
        if arguments[0] == "-c" and len(arguments) >= 2:
            sys.argv = ["-c", *arguments[2:]]
            namespace = {
                "__builtins__": __builtins__,
                "__name__": "__main__",
                "__package__": None,
                "__spec__": None,
            }
            exec(compile(arguments[1], "<string>", "exec"), namespace, namespace)
        elif arguments[0] == "-m" and len(arguments) >= 2:
            sys.argv = [arguments[1], *arguments[2:]]
            runpy.run_module(arguments[1], run_name="__main__", alter_sys=True)
        elif not arguments[0].startswith("-"):
            sys.argv = [arguments[0], *arguments[1:]]
            runpy.run_path(arguments[0], run_name="__main__")
        else:
            raise LinuxContainmentError(
                f"unsupported untrusted Python invocation: {arguments[0]!r}"
            )
    except SystemExit as exc:
        return _python_exit_code(exc.code)
    except BaseException:
        traceback.print_exc()
        return 1
    return 0


def _flush_standard_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (BrokenPipeError, OSError):
            pass


def _wait_for_child_exit_code(child_pid: int) -> int:
    while True:
        try:
            _waited, status = os.waitpid(child_pid, 0)
            break
        except InterruptedError:
            continue
    if os.WIFEXITED(status):
        return os.WEXITSTATUS(status)
    if os.WIFSIGNALED(status):
        return 128 + os.WTERMSIG(status)
    return 125


def _child_exec(
    specification: Mapping[str, Any],
    root_fd: int,
    home: Path,
    *,
    child_armed_fd: int,
    parent_release_fd: int,
) -> None:
    try:
        _prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
        try:
            os.write(child_armed_fd, b"1")
        finally:
            os.close(child_armed_fd)
        try:
            parent_release = os.read(parent_release_fd, 1)
        finally:
            os.close(parent_release_fd)
        if parent_release != b"1":
            raise LinuxContainmentError("sandbox parent died during child setup")
        _validate_standard_fds()
        required_namespaces = {"ipc", "mnt", "net", "user", "uts"}
        if not specification["allow_processes"]:
            required_namespaces.add("pid")
        child_namespaces = _namespace_links()
        if any(
            child_namespaces[name] == specification["parent_namespaces"][name]
            for name in required_namespaces
        ):
            raise LinuxContainmentError(
                "sandbox child did not enter every required namespace"
            )
        os.fchdir(root_fd)
        os.chroot(".")
        os.chdir(home)
        _close_non_stdio_fds()
        _apply_resource_limits(specification["limits"])
        _prctl(_PR_SET_NO_NEW_PRIVS, 1)
        _drop_capabilities()
        allow_processes = bool(specification["allow_processes"])
        os.environ.clear()
        os.environ.update(specification["environment"])
        if not allow_processes:
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            payload_pid = os.fork()
            if payload_pid == 0:
                _prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
                if os.getppid() != 1:
                    raise LinuxContainmentError(
                        "sandbox PID-1 supervisor died before payload setup"
                    )
                _install_seccomp_filter(allow_processes=False)
                exit_code = _run_python_target(specification["command"])
                _flush_standard_streams()
                os._exit(exit_code)

            # Keep a non-programmable namespace init alive above the payload.
            # If this PID-1 process dies, Linux kills every remaining task in
            # the PID namespace, including payload threads whose per-thread
            # parent-death signal was cleared by clone(2).
            _install_seccomp_filter(allow_processes=False)
            os._exit(_wait_for_child_exit_code(payload_pid))

        path_buffer, argv, envp, keepalive = _prepare_execve(
            specification["command"], specification["environment"]
        )
        _install_seccomp_filter(allow_processes=True)
        result = _libc().execve(
            ctypes.cast(path_buffer, ctypes.c_void_p),
            argv,
            envp,
        )
        # Keep argument/environment storage live through the native call.
        del keepalive
        _require_zero(result, "execve sandbox target")
    except BaseException as exc:
        message = (
            "lattice linux containment child failed: "
            f"{type(exc).__name__}: {exc}\n"
        )
        try:
            os.write(2, message.encode("utf-8", errors="replace"))
        finally:
            os._exit(125)


def _validate_specification(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise LinuxContainmentError("sandbox specification must be an object")
    required = {
        "allow_processes",
        "command",
        "environment",
        "home",
        "home_identity",
        "limits",
        "parent_namespaces",
        "parent_pid",
        "root",
        "root_identity",
        "readable_paths",
        "writable_paths",
    }
    if set(raw) != required:
        raise LinuxContainmentError("sandbox specification has unexpected fields")
    command = raw["command"]
    environment = raw["environment"]
    readable_paths = raw["readable_paths"]
    writable_paths = raw["writable_paths"]
    limits = raw["limits"]
    parent_namespaces = raw["parent_namespaces"]
    if not isinstance(command, list) or not all(
        isinstance(item, str) and item for item in command
    ):
        raise LinuxContainmentError("invalid sandbox command")
    if not isinstance(environment, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in environment.items()
    ):
        raise LinuxContainmentError("invalid sandbox environment")
    if not isinstance(writable_paths, list) or not all(
        isinstance(item, str) for item in writable_paths
    ):
        raise LinuxContainmentError("invalid sandbox writable paths")
    if not isinstance(readable_paths, list) or not all(
        isinstance(item, str) for item in readable_paths
    ):
        raise LinuxContainmentError("invalid sandbox readable paths")
    if not isinstance(limits, dict) or not all(
        isinstance(key, str) and (value is None or isinstance(value, int))
        for key, value in limits.items()
    ):
        raise LinuxContainmentError("invalid sandbox resource limits")
    if not isinstance(raw["allow_processes"], bool):
        raise LinuxContainmentError("invalid sandbox process policy")
    if not isinstance(raw["parent_pid"], int) or raw["parent_pid"] <= 1:
        raise LinuxContainmentError("invalid sandbox parent PID")
    for path_field in ("home", "root"):
        value = raw[path_field]
        if (
            not isinstance(value, str)
            or not value
            or "\0" in value
            or not Path(value).is_absolute()
        ):
            raise LinuxContainmentError(f"invalid sandbox {path_field} path")
    for identity_field in ("home_identity", "root_identity"):
        identity = raw[identity_field]
        if (
            not isinstance(identity, list)
            or len(identity) != 3
            or any(type(value) is not int or value < 0 for value in identity)
        ):
            raise LinuxContainmentError(
                f"invalid sandbox {identity_field.replace('_', ' ')}"
            )
    expected_namespaces = {"ipc", "mnt", "net", "pid", "user", "uts"}
    if (
        not isinstance(parent_namespaces, dict)
        or set(parent_namespaces) != expected_namespaces
        or not all(
            isinstance(value, str)
            and value.startswith(f"{name}:[")
            and value.endswith("]")
            and value[len(name) + 2 : -1].isdigit()
            for name, value in parent_namespaces.items()
        )
    ):
        raise LinuxContainmentError("invalid parent namespace identities")
    validated = dict(raw)
    validated["home_identity"] = tuple(raw["home_identity"])
    validated["root_identity"] = tuple(raw["root_identity"])
    return validated


def _launch_specification(specification_path: Path) -> int:
    specification = _validate_specification(
        json.loads(specification_path.read_text(encoding="utf-8"))
    )
    _prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
    if os.getppid() != specification["parent_pid"]:
        raise LinuxContainmentError("sandbox supervisor died before launcher setup")
    if _namespace_links() != specification["parent_namespaces"]:
        raise LinuxContainmentError("sandbox launcher namespace identity changed")
    root = Path(specification["root"]).resolve()
    home = Path(specification["home"]).resolve()
    root_identity = tuple(specification["root_identity"])
    home_identity = tuple(specification["home_identity"])
    environment = specification["environment"]
    command = _resolve_command(specification["command"], environment)
    specification["command"] = command
    allow_processes = bool(specification["allow_processes"])
    if (
        not allow_processes
        and Path(command[0]).resolve() != Path(sys.executable).resolve()
    ):
        raise LinuxContainmentError(
            "untrusted containment accepts only the current Python interpreter"
        )

    # ctypes.util discovery intentionally cannot work after chroot because the
    # clean root omits ldconfig/compiler tools.  Load libseccomp in the wrapper
    # now; the mapped library and configured ctypes handle survive the fork.
    seccomp = _libseccomp()
    for required_syscall in ("clone", "execve", "prctl", "read", "write"):
        _resolve_syscall(seccomp, required_syscall, required=True)

    if root == Path("/") or home == Path("/") or _paths_overlap(root, home):
        raise LinuxContainmentError("sandbox root and home must be isolated siblings")
    if not root.is_dir() or _validate_writable_tree(root) != root_identity:
        raise LinuxContainmentError("sandbox root changed after specification")
    if not home.is_dir() or _validate_writable_tree(home) != home_identity:
        raise LinuxContainmentError("sandbox home changed after specification")
    if any(root.iterdir()):
        raise LinuxContainmentError("sandbox root must start empty")

    runtime_mounts = _runtime_mounts(Path(command[0]))
    if any(
        _paths_overlap(control_path, runtime_path)
        for control_path in (root, home)
        for target, source in runtime_mounts
        for runtime_path in (target, source)
    ):
        raise LinuxContainmentError(
            "sandbox control storage overlaps readonly runtime storage"
        )
    writable_paths = _normalize_writable_paths(
        specification["writable_paths"],
        root=root,
        home=home,
        runtime_mounts=runtime_mounts,
    )
    readable_paths = _normalize_readable_paths(
        specification["readable_paths"],
        root=root,
        home=home,
        runtime_mounts=runtime_mounts,
        writable_paths=writable_paths,
    )

    _unshare_user_namespace()
    isolate_pid = not allow_processes
    namespace_flags = _CLONE_NEWNS | _CLONE_NEWNET | _CLONE_NEWIPC | _CLONE_NEWUTS
    if isolate_pid:
        namespace_flags |= _CLONE_NEWPID
    _require_zero(_libc().unshare(namespace_flags), "unshare containment namespaces")
    _mount(None, "/", None, _MS_REC | _MS_PRIVATE)
    root_source_fd = _open_path_no_symlinks(root)
    try:
        root_source_stat = os.fstat(root_source_fd)
        observed_root_identity = (
            root_source_stat.st_dev,
            root_source_stat.st_ino,
            stat.S_IFMT(root_source_stat.st_mode),
        )
        if observed_root_identity != root_identity:
            raise LinuxContainmentError("sandbox root changed before tmpfs mount")
        _mount(
            "tmpfs",
            f"/proc/self/fd/{root_source_fd}",
            "tmpfs",
            _MS_NOSUID | _MS_NODEV,
            "mode=0755,size=64m",
        )
    finally:
        os.close(root_source_fd)

    mounted_root_fd = _open_path_no_symlinks(root)
    if _filesystem_type(mounted_root_fd) != _TMPFS_SUPER_MAGIC:
        os.close(mounted_root_fd)
        raise LinuxContainmentError("sandbox root did not become tmpfs")
    mounted_root = Path(f"/proc/self/fd/{mounted_root_fd}")

    for target, source in runtime_mounts:
        _bind_mount(
            root=mounted_root,
            source=source,
            target=target,
            readonly=True,
            validate_runtime_contents=True,
        )
    for device_path, expected_device in _SAFE_DEVICE_NUMBERS.items():
        if device_path.exists():
            _bind_mount(
                root=mounted_root,
                source=device_path,
                target=device_path,
                readonly=True,
                expected_device=expected_device,
            )
    for readable, identity in readable_paths:
        _bind_mount(
            root=mounted_root,
            source=readable,
            target=readable,
            readonly=True,
            expected_identity=identity,
            validate_readable_contents=True,
        )
    _bind_mount(
        root=mounted_root,
        source=home,
        target=home,
        readonly=False,
        expected_identity=home_identity,
        validate_contents=True,
    )
    for writable, identity in writable_paths:
        _bind_mount(
            root=mounted_root,
            source=writable,
            target=writable,
            readonly=False,
            expected_identity=identity,
            validate_contents=True,
        )
    _ensure_mount_target(mounted_root, Path("/proc"), directory=True)
    _mount(
        None,
        mounted_root,
        None,
        _MS_REMOUNT | _MS_RDONLY | _MS_NOSUID | _MS_NODEV,
    )

    child_armed_read, child_armed_write = os.pipe()
    parent_release_read, parent_release_write = os.pipe()
    child_pid = os.fork()
    if child_pid == 0:
        os.close(child_armed_read)
        os.close(parent_release_write)
        _child_exec(
            specification,
            mounted_root_fd,
            home,
            child_armed_fd=child_armed_write,
            parent_release_fd=parent_release_read,
        )
    os.close(mounted_root_fd)
    os.close(child_armed_write)
    os.close(parent_release_read)
    try:
        child_armed = os.read(child_armed_read, 1)
    finally:
        os.close(child_armed_read)
    if child_armed != b"1":
        os.close(parent_release_write)
        raise LinuxContainmentError("sandbox child failed to arm parent-death signal")
    try:
        os.write(parent_release_write, b"1")
    finally:
        os.close(parent_release_write)
    return _wait_for_child_exit_code(child_pid)


def run_contained_linux_hook(
    command: Sequence[str],
    stage: Path,
    writable_paths: Sequence[Path],
    env: Mapping[str, str],
    *,
    readable_paths: Sequence[Path] = (),
    limits: Mapping[str, int | None] | None = None,
    restrict_processes: bool = True,
) -> list[str]:
    """Write a fail-closed launcher specification and return its argv."""

    if (
        platform.system() != "Linux"
        or not _supported_linux_abi()
        or not is_seccomp_available()
    ):
        raise LinuxContainmentError("strong Linux containment is unavailable")
    stage = stage.resolve()
    if not stage.is_dir():
        raise LinuxContainmentError("sandbox stage must be an existing directory")
    root = stage / "linux-sandbox-root"
    home = stage / "linux-sandbox-home"
    try:
        root.mkdir(mode=0o700)
        home.mkdir(mode=0o700)
        (home / "cache").mkdir(mode=0o700)
    except FileExistsError as exc:
        raise LinuxContainmentError(
            "sandbox root and home must be newly created"
        ) from exc
    root_identity = _validate_writable_tree(root)
    home_identity = _validate_writable_tree(home)

    child_environment = dict(env)
    child_environment.update(
        {
            "HOME": str(home),
            "TMPDIR": str(home),
            "XDG_CACHE_HOME": str(home / "cache"),
        }
    )
    sandbox_limits = dict(limits or {})
    if restrict_processes:
        # RLIMIT_NPROC is accounted against the mapped host UID and can block
        # harmless pthreads on a busy host.  Seccomp is the untrusted process
        # boundary and denies every process-shaped creation syscall directly.
        sandbox_limits["process_count"] = None
    specification = {
        "allow_processes": not restrict_processes,
        "command": list(command),
        "environment": child_environment,
        "home": str(home),
        "home_identity": home_identity,
        "limits": sandbox_limits,
        "parent_namespaces": _namespace_links(),
        "parent_pid": os.getpid(),
        "root": str(root),
        "root_identity": root_identity,
        "readable_paths": [str(Path(path).resolve()) for path in readable_paths],
        "writable_paths": [str(Path(path).resolve()) for path in writable_paths],
    }
    specification_path = stage / "linux-sandbox.json"
    specification_fd = os.open(
        specification_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    with os.fdopen(specification_fd, "w", encoding="utf-8") as stream:
        json.dump(specification, stream)
    return [
        sys.executable,
        str(Path(__file__).resolve()),
        "--launch",
        str(specification_path),
    ]


def _namespace_links() -> dict[str, str]:
    return {
        name: os.readlink(f"/proc/self/ns/{name}")
        for name in ("ipc", "mnt", "net", "pid", "user", "uts")
    }


_PROBE_CODE = r"""
import ctypes
import errno
import json
import os
import pathlib
import platform
import socket
import sys
import threading

allowed, denied, secret = sys.argv[1:]
results = {}
pathlib.Path(allowed).write_text("allowed", encoding="utf-8")

try:
    pathlib.Path(denied).write_text("escape", encoding="utf-8")
except OSError:
    results["denied_write"] = True
else:
    results["denied_write"] = False

try:
    pathlib.Path(secret).read_text(encoding="utf-8")
except OSError:
    results["secret_hidden"] = True
else:
    results["secret_hidden"] = False

try:
    pathlib.Path("/forbidden").write_text("escape", encoding="utf-8")
except OSError as exc:
    results["root_readonly"] = exc.errno == errno.EROFS
else:
    results["root_readonly"] = False

try:
    socket.socket(socket.AF_INET, socket.SOCK_STREAM)
except OSError as exc:
    results["socket_denied"] = exc.errno == errno.EPERM
else:
    results["socket_denied"] = False

try:
    os.fork()
except OSError as exc:
    results["fork_denied"] = exc.errno == errno.EPERM
else:
    results["fork_denied"] = False

try:
    os.execv(sys.executable, [sys.executable, "-c", "raise SystemExit(93)"])
except OSError as exc:
    results["exec_denied"] = exc.errno == errno.EPERM
else:
    results["exec_denied"] = False

libc = ctypes.CDLL(None, use_errno=True)
ctypes.set_errno(0)
results["pdeathsig_locked"] = (
    libc.prctl(1, 0, 0, 0, 0) == -1 and ctypes.get_errno() == errno.EPERM
)
ctypes.set_errno(0)
results["unshare_denied"] = (
    libc.unshare(0x40000000) == -1 and ctypes.get_errno() == errno.EPERM
)
try:
    os.setpgid(0, 0)
except OSError as exc:
    results["setpgid_denied"] = exc.errno == errno.EPERM
else:
    results["setpgid_denied"] = False

thread_marker = []
thread = threading.Thread(target=lambda: thread_marker.append("ok"))
thread.start()
thread.join()
results["thread_allowed"] = thread_marker == ["ok"]

libc.prctl.argtypes = [
    ctypes.c_int,
    ctypes.c_ulong,
    ctypes.c_ulong,
    ctypes.c_ulong,
    ctypes.c_ulong,
]
libc.prctl.restype = ctypes.c_int
libc.syscall.argtypes = [ctypes.c_long]
libc.syscall.restype = ctypes.c_long

def read_prctl(option, argument=0):
    ctypes.set_errno(0)
    return libc.prctl(option, argument, 0, 0, 0), ctypes.get_errno()

proc_hidden = True
for proc_path in ("/proc/self/status", "/proc/self/map_files"):
    try:
        os.stat(proc_path)
    except OSError as exc:
        proc_hidden = proc_hidden and exc.errno == errno.ENOENT
    else:
        proc_hidden = False
results["proc_hidden"] = proc_hidden
results["no_new_privs"] = read_prctl(39) == (1, 0)
results["seccomp_filter"] = read_prctl(21) == (2, 0)

class CapHeader(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]

class CapData(ctypes.Structure):
    _fields_ = [
        ("effective", ctypes.c_uint32),
        ("permitted", ctypes.c_uint32),
        ("inheritable", ctypes.c_uint32),
    ]

capget_number = {
    "aarch64": 90,
    "amd64": 125,
    "arm64": 90,
    "riscv64": 90,
    "x86_64": 125,
}[platform.machine().lower()]
header = CapHeader(version=0x20080522, pid=0)
data = (CapData * 2)()
ctypes.set_errno(0)
capget_result = libc.syscall(
    ctypes.c_long(capget_number),
    ctypes.cast(ctypes.byref(header), ctypes.c_void_p),
    ctypes.cast(data, ctypes.c_void_p),
)
capget_error = ctypes.get_errno()
capability_sets_empty = capget_result == 0 and capget_error == 0 and all(
    value == 0
    for item in data
    for value in (item.effective, item.permitted, item.inheritable)
)
bounding_set_empty = True
supported_capabilities = 0
past_last_capability = False
for capability in range(64):
    present, error = read_prctl(23, capability)
    if present == 0 and error == 0 and not past_last_capability:
        supported_capabilities += 1
    elif present == -1 and error == errno.EINVAL:
        past_last_capability = True
    else:
        bounding_set_empty = False
        break
results["capabilities_cleared"] = (
    capability_sets_empty
    and bounding_set_empty
    and supported_capabilities > 0
)
results["pid_supervised"] = os.getpid() == 2 and os.getppid() == 1
print(json.dumps(results, sort_keys=True))
"""

_PARENT_DEATH_CODE = r"""
import ctypes
import pathlib
import platform
import sys
import threading
import time

ready = pathlib.Path(sys.argv[1])
delayed = pathlib.Path(sys.argv[2])
thread_ready = ready.with_name("thread-ready")
recorded = ready.with_name("recorded")

def survive_leader():
    thread_ready.write_text("ready", encoding="utf-8")
    while not recorded.is_file():
        time.sleep(0.01)
    ready.write_text("ready", encoding="utf-8")
    time.sleep(5)
    delayed.write_text("escaped", encoding="utf-8")

threading.Thread(target=survive_leader).start()
while not recorded.is_file():
    time.sleep(0.01)
exit_number = {
    "aarch64": 93,
    "amd64": 60,
    "arm64": 93,
    "riscv64": 93,
    "x86_64": 60,
}[platform.machine().lower()]
libc = ctypes.CDLL(None, use_errno=True)
libc.syscall(ctypes.c_long(exit_number), ctypes.c_int(0))
raise SystemExit(126)
"""


def _parent_death_supervisor(stage: Path, output: Path) -> int:
    ready = output / "ready"
    delayed = output / "delayed"
    thread_ready = output / "thread-ready"
    recorded = output / "recorded"
    payload_tasks = output / "payload-tasks"
    target_pid = output / "target-pid"
    wrapper_pid = output / "wrapper-pid"
    environment = {
        "HOME": str(stage),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "TMPDIR": str(stage),
    }
    argv = run_contained_linux_hook(
        [
            sys.executable,
            "-c",
            _PARENT_DEATH_CODE,
            str(ready),
            str(delayed),
        ],
        stage,
        [output],
        environment,
        limits={
            "address_space_bytes": 1024 * 1024 * 1024,
            "cpu_seconds": 5,
            "file_size_bytes": 1024 * 1024,
            "open_files": 128,
            "process_count": None,
        },
        restrict_processes=True,
    )
    process = subprocess.Popen(
        argv,
        cwd=stage,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    _wrapper_state, wrapper_start_time = _process_state_and_start_time(process.pid)
    wrapper_pid.write_text(
        f"{process.pid} {wrapper_start_time}", encoding="ascii"
    )
    deadline = time.monotonic() + 8
    task_ids_recorded = False
    payload_leader: tuple[int, int] | None = None
    payload_survivors: list[tuple[int, int]] = []
    while time.monotonic() < deadline:
        if thread_ready.is_file() and not task_ids_recorded:
            children_path = Path(
                f"/proc/{process.pid}/task/{process.pid}/children"
            )
            children = children_path.read_text(encoding="ascii").split()
            if len(children) != 1:
                return 125
            target = int(children[0])
            _target_state, target_start_time = _process_state_and_start_time(target)
            target_pid.write_text(
                f"{target} {target_start_time}", encoding="ascii"
            )
            payload_children_path = Path(
                f"/proc/{target}/task/{target}/children"
            )
            payload_children = payload_children_path.read_text(
                encoding="ascii"
            ).split()
            if len(payload_children) != 1:
                return 125
            payload = int(payload_children[0])
            task_ids = sorted(
                int(entry.name)
                for entry in Path(f"/proc/{payload}/task").iterdir()
                if entry.name.isdigit()
            )
            if len(task_ids) < 2:
                return 125
            task_records = [
                (task_id, _process_state_and_start_time(task_id)[1])
                for task_id in task_ids
            ]
            payload_leader = next(
                (record for record in task_records if record[0] == payload),
                None,
            )
            payload_survivors = [
                record for record in task_records if record[0] != payload
            ]
            if payload_leader is None or not payload_survivors:
                return 125
            payload_tasks.write_text(
                "\n".join(
                    f"{task_id} {task_start_time}"
                    for task_id, task_start_time in task_records
                ),
                encoding="ascii",
            )
            recorded.write_text("recorded", encoding="ascii")
            task_ids_recorded = True
        if (
            ready.is_file()
            and task_ids_recorded
            and payload_leader is not None
            and _process_is_gone(*payload_leader)
            and all(
                not _process_is_gone(task_pid, task_start_time)
                for task_pid, task_start_time in payload_survivors
            )
        ):
            # Do not wait for or terminate the wrapper.  Exiting this actual
            # parent is the behavior the detector needs to validate.
            os._exit(0)
        if process.poll() is not None:
            return 125
        time.sleep(0.01)
    os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    return 125


def _probe_parent_death_cascade(base: Path, environment: Mapping[str, str]) -> bool:
    stage = base / "parent-death-stage"
    output = base / "parent-death-output"
    stage.mkdir()
    output.mkdir()
    ready = output / "ready"
    delayed = output / "delayed"
    payload_tasks_path = output / "payload-tasks"
    target_pid_path = output / "target-pid"
    wrapper_pid_path = output / "wrapper-pid"
    process = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--parent-death-supervisor",
            str(stage),
            str(output),
        ],
        cwd=stage,
        env=dict(environment),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        returncode = process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        return False
    if (
        returncode != 0
        or not ready.is_file()
        or not payload_tasks_path.is_file()
        or not target_pid_path.is_file()
        or not wrapper_pid_path.is_file()
    ):
        return False
    target_pid, target_start_time = (
        int(value)
        for value in target_pid_path.read_text(encoding="ascii").split()
    )
    wrapper_pid, wrapper_start_time = (
        int(value)
        for value in wrapper_pid_path.read_text(encoding="ascii").split()
    )
    payload_tasks = [
        tuple(int(value) for value in line.split())
        for line in payload_tasks_path.read_text(encoding="ascii").splitlines()
    ]
    if len(payload_tasks) < 2 or any(len(task) != 2 for task in payload_tasks):
        return False
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if _process_is_gone(
            wrapper_pid, wrapper_start_time
        ) and _process_is_gone(target_pid, target_start_time) and all(
            _process_is_gone(task_pid, task_start_time)
            for task_pid, task_start_time in payload_tasks
        ):
            return not delayed.exists()
        time.sleep(0.02)
    return False


def _process_state_and_start_time(pid: int) -> tuple[str, int]:
    raw_status = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    command_end = raw_status.rfind(")")
    if command_end < 0:
        raise LinuxContainmentError(f"malformed process status for PID {pid}")
    fields = raw_status[command_end + 2 :].split()
    if len(fields) < 20:
        raise LinuxContainmentError(f"incomplete process status for PID {pid}")
    return fields[0], int(fields[19])


def _process_is_gone(pid: int, expected_start_time: int) -> bool:
    try:
        state, start_time = _process_state_and_start_time(pid)
    except FileNotFoundError:
        return True
    return start_time != expected_start_time or state in {"Z", "X", "x"}


@functools.lru_cache(maxsize=1)
def is_strong_untrusted_available() -> bool:
    """Actively prove the complete namespace, filesystem, and seccomp boundary."""

    if (
        platform.system() != "Linux"
        or not _supported_linux_abi()
        or not is_seccomp_available()
    ):
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="lattice-linux-probe-") as temporary:
            base = Path(temporary).resolve()
            stage = base / "stage"
            allowed = base / "allowed"
            denied = base / "denied"
            secret = base / "host-secret"
            marker = allowed / "marker"
            denied_escape = denied / "escape"
            stage.mkdir()
            allowed.mkdir()
            denied.mkdir()
            secret.write_text("must remain hidden", encoding="utf-8")
            environment = {
                "HOME": str(stage),
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONNOUSERSITE": "1",
                "TMPDIR": str(stage),
            }
            argv = run_contained_linux_hook(
                [
                    sys.executable,
                    "-c",
                    _PROBE_CODE,
                    str(marker),
                    str(denied_escape),
                    str(secret),
                ],
                stage,
                [allowed],
                environment,
                limits={
                    "address_space_bytes": 1024 * 1024 * 1024,
                    "cpu_seconds": 5,
                    "file_size_bytes": 1024 * 1024,
                    "open_files": 128,
                    "process_count": None,
                },
                restrict_processes=True,
            )
            process = subprocess.Popen(
                argv,
                cwd=stage,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                text=True,
            )
            try:
                stdout, _stderr = process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
                return False
            if process.returncode != 0:
                return False
            results = json.loads(stdout)
            expected = {
                "capabilities_cleared",
                "denied_write",
                "exec_denied",
                "fork_denied",
                "no_new_privs",
                "pdeathsig_locked",
                "pid_supervised",
                "proc_hidden",
                "root_readonly",
                "seccomp_filter",
                "secret_hidden",
                "setpgid_denied",
                "socket_denied",
                "thread_allowed",
                "unshare_denied",
            }
            boundary_valid = (
                set(results) == expected
                and all(results.values())
                and marker.read_text(encoding="utf-8") == "allowed"
                and not denied_escape.exists()
                and secret.read_text(encoding="utf-8") == "must remain hidden"
            )
            return boundary_valid and _probe_parent_death_cascade(base, environment)
    except (Exception, KeyboardInterrupt):
        return False


_DOCUMENT_READ_PROBE_CODE = r"""
import json
import pathlib
import sys

declared = pathlib.Path(sys.argv[1])
private = pathlib.Path(sys.argv[2])
created = declared.with_name("created-by-document-probe")
results = {}

try:
    results["declared_readable"] = declared.read_text(encoding="utf-8") == "document"
except OSError:
    results["declared_readable"] = False

try:
    declared.write_text("mutated", encoding="utf-8")
except OSError:
    results["declared_readonly"] = True
else:
    results["declared_readonly"] = False

try:
    created.write_text("created", encoding="utf-8")
except OSError:
    results["declared_create_denied"] = True
else:
    results["declared_create_denied"] = False

try:
    private.read_text(encoding="utf-8")
except OSError:
    results["private_sibling_hidden"] = True
else:
    results["private_sibling_hidden"] = False

print(json.dumps(results, sort_keys=True))
"""


@functools.lru_cache(maxsize=1)
def is_strong_untrusted_document_available() -> bool:
    """Prove strict document input is readable, read-only, and narrowly mounted."""

    if not is_strong_untrusted_available():
        return False
    try:
        with tempfile.TemporaryDirectory(
            prefix="lattice-linux-document-probe-"
        ) as temporary:
            base = Path(temporary).resolve()
            stage = base / "stage"
            readable = base / "document-input"
            private = base / "private"
            stage.mkdir()
            readable.mkdir()
            private.mkdir()
            document = readable / "document.pdf"
            secret = private / "secret.txt"
            document.write_text("document", encoding="utf-8")
            secret.write_text("private", encoding="utf-8")
            environment = {
                "HOME": str(stage),
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONNOUSERSITE": "1",
                "TMPDIR": str(stage),
            }
            argv = run_contained_linux_hook(
                [
                    sys.executable,
                    "-c",
                    _DOCUMENT_READ_PROBE_CODE,
                    str(document),
                    str(secret),
                ],
                stage,
                [],
                environment,
                readable_paths=[readable],
                limits={
                    "address_space_bytes": 1024 * 1024 * 1024,
                    "cpu_seconds": 5,
                    "file_size_bytes": 1024 * 1024,
                    "open_files": 128,
                    "process_count": None,
                },
                restrict_processes=True,
            )
            process = subprocess.run(
                argv,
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
                "private_sibling_hidden": True,
            }
            return (
                process.returncode == 0
                and json.loads(process.stdout) == expected
                and document.read_text(encoding="utf-8") == "document"
                and secret.read_text(encoding="utf-8") == "private"
                and not (readable / "created-by-document-probe").exists()
            )
    except (Exception, KeyboardInterrupt):
        return False


def _main(argv: Sequence[str]) -> int:
    if len(argv) == 2 and argv[0] == "--launch":
        return _launch_specification(Path(argv[1]).resolve())
    if len(argv) == 3 and argv[0] == "--parent-death-supervisor":
        return _parent_death_supervisor(
            Path(argv[1]).resolve(), Path(argv[2]).resolve()
        )
    raise LinuxContainmentError("invalid Linux containment launcher arguments")


if __name__ == "__main__":
    try:
        _exit_code = _main(sys.argv[1:])
    except Exception as exc:
        print(
            f"lattice linux containment failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(125) from None
    raise SystemExit(_exit_code)
