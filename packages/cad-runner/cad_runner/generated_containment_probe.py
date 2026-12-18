"""Exact generated-CAD launch probe used by Darwin capability discovery.

This module is deliberately invoked with the same isolated ``-m`` command shape
as the production CAD driver.  It is not a general diagnostic entry point.
"""

from __future__ import annotations

import errno
import json
import os
import socket
import sys
from pathlib import Path


_DENIED_ERRNOS = {errno.EACCES, errno.EPERM}


def _denied(operation) -> bool:
    try:
        operation()
    except OSError as exc:
        return exc.errno in _DENIED_ERRNOS
    return False


def _network_denied(family: int, kind: int, operation) -> bool:
    sock = socket.socket(family, kind)
    try:
        return _denied(lambda: operation(sock))
    finally:
        sock.close()


def _fork_denied() -> bool:
    try:
        pid = os.fork()
    except OSError as exc:
        return exc.errno in _DENIED_ERRNOS
    if pid == 0:
        os._exit(91)
    os.waitpid(pid, 0)
    return False


def _spawn_denied() -> bool:
    try:
        pid = os.posix_spawn(
            sys.executable,
            [sys.executable, "-I", "-c", "pass"],
            dict(os.environ),
        )
    except OSError as exc:
        return exc.errno in _DENIED_ERRNOS
    os.waitpid(pid, 0)
    return False


def main() -> None:
    if len(sys.argv) != 12:
        raise SystemExit("invalid generated-containment probe arguments")

    staged_input = Path(sys.argv[1])
    step_path = Path(sys.argv[2])
    stl_path = Path(sys.argv[3])
    unauthorized_read = Path(sys.argv[4])
    repository_read = Path(sys.argv[5])
    git_read = Path(sys.argv[6])
    unauthorized_write = Path(sys.argv[7])
    symlink_escape = Path(sys.argv[8])
    runtime_parent = Path(sys.argv[9]).resolve()
    repository_root = Path(sys.argv[10]).resolve()
    inherited_descriptor = int(sys.argv[11])

    try:
        os.fstat(inherited_descriptor)
    except OSError as exc:
        descriptor_closed = exc.errno == errno.EBADF
    else:
        descriptor_closed = False

    outcomes = {
        "descriptor_closed": descriptor_closed,
        "staged_read": staged_input.read_text(encoding="utf-8") == "staged-input",
        "unauthorized_read": _denied(unauthorized_read.read_bytes),
        "repository_read": _denied(repository_read.read_bytes),
        "git_read": _denied(git_read.read_bytes),
        "unauthorized_write": _denied(
            lambda: unauthorized_write.write_text("escape", encoding="utf-8")
        ),
        "symlink_escape": _denied(
            lambda: symlink_escape.write_text("escape", encoding="utf-8")
        ),
        "provider_keys_absent": not any(
            key in os.environ
            for key in (
                "ANTHROPIC_API_KEY",
                "AWS_SECRET_ACCESS_KEY",
                "OPENAI_API_KEY",
                "ZAI_API_KEY",
            )
        ),
        "runtime_search_path_present": str(runtime_parent) in sys.path,
        "repository_search_path_absent": str(repository_root) not in sys.path,
        "pythonpath_repository_absent": str(repository_root)
        not in os.environ.get("PYTHONPATH", "").split(os.pathsep),
    }

    outcomes.update(
        {
            "tcp_v4": _network_denied(
                socket.AF_INET,
                socket.SOCK_STREAM,
                lambda sock: sock.connect(("127.0.0.1", 9)),
            ),
            "bind_v4": _network_denied(
                socket.AF_INET,
                socket.SOCK_STREAM,
                lambda sock: sock.bind(("127.0.0.1", 0)),
            ),
            "tcp_v6": _network_denied(
                socket.AF_INET6,
                socket.SOCK_STREAM,
                lambda sock: sock.connect(("::1", 9, 0, 0)),
            ),
            "udp_v4": _network_denied(
                socket.AF_INET,
                socket.SOCK_DGRAM,
                lambda sock: sock.sendto(b"x", ("127.0.0.1", 9)),
            ),
            "unix_bind": _network_denied(
                socket.AF_UNIX,
                socket.SOCK_STREAM,
                lambda sock: sock.bind(f"/tmp/lattice-cad-{os.getpid()}"),
            ),
        }
    )
    try:
        socket.getaddrinfo("lattice-probe.invalid", 80)
    except OSError:
        outcomes["dns"] = True
    else:
        outcomes["dns"] = False

    outcomes["fork"] = _fork_denied()
    outcomes["spawn"] = _spawn_denied()

    import cadquery as cq
    import OCP

    shape = cq.Workplane("XY").box(2.0, 3.0, 4.0)
    cq.exporters.export(shape, str(step_path))
    cq.exporters.export(shape, str(stl_path))
    outcomes.update(
        {
            "cadquery_volume_mm3": shape.val().Volume(),
            "ocp_imported": bool(OCP.__file__),
            "step_written": step_path.is_file() and step_path.stat().st_size > 0,
            "stl_written": stl_path.is_file() and stl_path.stat().st_size > 0,
        }
    )
    print(json.dumps(outcomes, sort_keys=True))


if __name__ == "__main__":
    main()
