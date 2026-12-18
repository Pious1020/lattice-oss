"""Trusted bootstrap that installs limits before importing the CAD driver."""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import json
import os
import platform
import resource
import sys
from pathlib import Path


_LIMIT_KEYS = {
    "cpu_seconds",
    "address_space_bytes",
    "file_size_bytes",
    "open_files",
    "process_count",
    "output_bytes",
}
_OPTIONAL_LIMIT_KEYS = {"address_space_bytes", "process_count"}
_ENVIRONMENT_KEYS = {
    "PATH",
    "HOME",
    "TMPDIR",
    "XDG_CACHE_HOME",
    "PYTHONNOUSERSITE",
    "PYTHONPATH",
    "PYTHONDONTWRITEBYTECODE",
    "LANG",
    "LC_ALL",
    "TZ",
}
_NETWORK_BACKENDS = {None, "linux-seccomp"}
CONTAINMENT_SETUP_EXIT = 78


def _valid_text(value) -> bool:
    return isinstance(value, str) and bool(value) and "\x00" not in value


def _validate_bootstrap(
    payload,
) -> tuple[list[str], dict[str, str], dict, str | None, int | None]:
    if not isinstance(payload, dict) or set(payload) != {
        "command",
        "environment",
        "limits",
        "network_backend",
        "ready_fd",
    }:
        raise ValueError("invalid containment bootstrap protocol")
    command = payload["command"]
    environment = payload["environment"]
    limits = payload["limits"]
    network_backend = payload["network_backend"]
    ready_fd = payload["ready_fd"]
    if (
        not isinstance(command, list)
        or not command
        or not all(_valid_text(item) for item in command)
        or not Path(command[0]).is_absolute()
    ):
        raise ValueError("invalid containment bootstrap protocol")
    if (
        not isinstance(environment, dict)
        or not set(environment).issubset(_ENVIRONMENT_KEYS)
        or not all(
            _valid_text(key) and _valid_text(value)
            for key, value in environment.items()
        )
    ):
        raise ValueError("invalid containment bootstrap protocol")
    if not isinstance(limits, dict) or set(limits) != _LIMIT_KEYS:
        raise ValueError("invalid containment bootstrap protocol")
    for key, value in limits.items():
        if key in _OPTIONAL_LIMIT_KEYS and value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("invalid containment bootstrap protocol")
    if network_backend not in _NETWORK_BACKENDS:
        raise ValueError("invalid containment bootstrap protocol")
    if ready_fd is not None and (
        isinstance(ready_fd, bool) or not isinstance(ready_fd, int) or ready_fd < 3
    ):
        raise ValueError("invalid containment bootstrap protocol")
    return command, environment, limits, network_backend, ready_fd


def _bounded_limit(kind: int, requested: int) -> None:
    _soft, hard = resource.getrlimit(kind)
    target = requested if hard == resource.RLIM_INFINITY else min(requested, hard)
    resource.setrlimit(kind, (target, target))


def _apply_limits(limits: dict) -> None:
    _bounded_limit(resource.RLIMIT_CPU, int(limits["cpu_seconds"]))
    _bounded_limit(resource.RLIMIT_FSIZE, int(limits["file_size_bytes"]))
    _bounded_limit(resource.RLIMIT_NOFILE, int(limits["open_files"]))
    address_space = limits.get("address_space_bytes")
    if address_space is not None and platform.system() == "Linux":
        _bounded_limit(resource.RLIMIT_AS, int(address_space))
    process_count = limits.get("process_count")
    if (
        process_count is not None
        and platform.system() == "Linux"
        and hasattr(resource, "RLIMIT_NPROC")
    ):
        _bounded_limit(resource.RLIMIT_NPROC, int(process_count))
    if hasattr(resource, "RLIMIT_CORE"):
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _install_linux_network_seccomp() -> None:
    library_path = ctypes.util.find_library("seccomp")
    if library_path is None:
        raise RuntimeError("libseccomp is unavailable")
    libc = ctypes.CDLL(None, use_errno=True)
    pr_set_no_new_privs = 38
    if libc.prctl(pr_set_no_new_privs, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "failed to set no_new_privs")

    seccomp = ctypes.CDLL(library_path, use_errno=True)
    seccomp.seccomp_init.argtypes = [ctypes.c_uint32]
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_rule_add.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    seccomp.seccomp_rule_add.restype = ctypes.c_int
    seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    seccomp.seccomp_syscall_resolve_name.restype = ctypes.c_int
    seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_load.restype = ctypes.c_int
    seccomp.seccomp_release.argtypes = [ctypes.c_void_p]

    scmp_act_allow = 0x7FFF0000
    scmp_act_errno = 0x00050000 | errno.EPERM
    context = seccomp.seccomp_init(scmp_act_allow)
    if not context:
        raise RuntimeError("seccomp_init failed")
    try:
        for name in (
            "socket",
            "socketpair",
            "connect",
            "bind",
            "listen",
            "accept",
            "accept4",
            "sendto",
            "recvfrom",
            "sendmsg",
            "recvmsg",
            "sendmmsg",
            "recvmmsg",
            "shutdown",
            "getsockname",
            "getpeername",
            "setsockopt",
            "getsockopt",
        ):
            number = seccomp.seccomp_syscall_resolve_name(name.encode("ascii"))
            if number < 0:
                if name in {"accept4", "sendmmsg", "recvmmsg"}:
                    continue
                raise RuntimeError(
                    f"failed to resolve mandatory seccomp syscall {name}"
                )
            result = seccomp.seccomp_rule_add(context, scmp_act_errno, number, 0)
            if result != 0:
                raise RuntimeError(f"failed to add seccomp rule for {name}")
        if seccomp.seccomp_load(context) != 0:
            raise RuntimeError("seccomp_load failed")
    finally:
        seccomp.seccomp_release(context)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m cad_runner.subprocess_entry BOOTSTRAP.json")
    try:
        raw_path = Path(sys.argv[1])
        if raw_path.is_symlink():
            raise ValueError
        bootstrap_path = raw_path.resolve(strict=True)
        if not bootstrap_path.is_file():
            raise ValueError
        payload = json.loads(bootstrap_path.read_text(encoding="utf-8"))
        command, environment, limits, network_backend, ready_fd = _validate_bootstrap(
            payload
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise SystemExit("invalid containment bootstrap protocol") from exc
    try:
        _apply_limits(limits)
        if network_backend == "linux-seccomp":
            _install_linux_network_seccomp()
        if ready_fd is not None:
            try:
                written = os.write(ready_fd, b"1")
                if written != 1:
                    raise OSError("short containment readiness write")
            finally:
                os.close(ready_fd)
    except Exception as exc:
        print(f"containment setup failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(CONTAINMENT_SETUP_EXIT) from exc
    os.execve(command[0], command, environment)


if __name__ == "__main__":
    main()
