"""Unit tests for the containment bootstrap's pre-exec security boundary.

The bootstrap runs in a fresh interpreter.  These tests use fakes for resource
limits, libseccomp, and ``execve`` so the test process never changes its own
limits or installs a persistent syscall filter.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import cad_runner.subprocess_entry as entry


VALID_LIMITS = {
    "cpu_seconds": 2,
    "address_space_bytes": 256 * 1024 * 1024,
    "file_size_bytes": 1024 * 1024,
    "open_files": 32,
    "process_count": 4,
    "output_bytes": 4096,
}


def _write_bootstrap(tmp_path: Path, payload: object) -> Path:
    path = tmp_path / "bootstrap.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _assert_rejected_before_exec(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    payload: object,
) -> None:
    path = _write_bootstrap(tmp_path, payload)
    monkeypatch.setattr(entry.sys, "argv", ["cad_runner.subprocess_entry", str(path)])
    executed = False

    monkeypatch.setattr(
        entry,
        "_apply_limits",
        lambda *_args, **_kwargs: pytest.fail("invalid bootstrap reached limit setup"),
    )

    def forbidden_exec(*_args, **_kwargs):
        nonlocal executed
        executed = True
        raise AssertionError("invalid bootstrap reached execve")

    monkeypatch.setattr(entry.os, "execve", forbidden_exec)
    with pytest.raises(SystemExit, match="invalid containment bootstrap protocol"):
        entry.main()
    assert not executed


def test_wrong_argv_is_rejected_before_read_or_exec(monkeypatch):
    monkeypatch.setattr(entry.sys, "argv", ["cad_runner.subprocess_entry"])
    monkeypatch.setattr(
        entry.os,
        "execve",
        lambda *_args, **_kwargs: pytest.fail("invalid argv reached execve"),
    )

    with pytest.raises(SystemExit, match="usage:"):
        entry.main()


@pytest.mark.parametrize("contents", ["", "{", "null", "[]", '"payload"'])
def test_malformed_config_is_rejected_before_limits_or_exec(
    monkeypatch,
    tmp_path,
    contents,
):
    path = tmp_path / "bootstrap.json"
    path.write_text(contents, encoding="utf-8")
    monkeypatch.setattr(entry.sys, "argv", ["cad_runner.subprocess_entry", str(path)])
    monkeypatch.setattr(
        entry,
        "_apply_limits",
        lambda *_args, **_kwargs: pytest.fail("malformed config reached limit setup"),
    )
    monkeypatch.setattr(
        entry.os,
        "execve",
        lambda *_args, **_kwargs: pytest.fail("malformed config reached execve"),
    )

    with pytest.raises(SystemExit, match="invalid containment bootstrap protocol"):
        entry.main()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"command": [], "environment": {}, "limits": VALID_LIMITS},
        {"command": "python", "environment": {}, "limits": VALID_LIMITS},
        {"command": ["python", 7], "environment": {}, "limits": VALID_LIMITS},
        {"command": ["python", ""], "environment": {}, "limits": VALID_LIMITS},
        {"command": ["python\x00"], "environment": {}, "limits": VALID_LIMITS},
        {"command": ["python"], "environment": [], "limits": VALID_LIMITS},
        {"command": ["python"], "environment": {"PATH": 7}, "limits": VALID_LIMITS},
        {
            "command": ["python"],
            "environment": {"PATH": "/usr/bin\x00:/bin"},
            "limits": VALID_LIMITS,
        },
        {
            "command": ["python"],
            "environment": {"LD_PRELOAD": "/tmp/attacker.so"},
            "limits": VALID_LIMITS,
        },
        {"command": ["python"], "environment": {}, "limits": []},
        {"command": ["python"], "environment": {}, "limits": {}},
        {
            "command": ["python"],
            "environment": {},
            "limits": {**VALID_LIMITS, "cpu_seconds": "2"},
        },
        {
            "command": ["python"],
            "environment": {},
            "limits": {**VALID_LIMITS, "cpu_seconds": True},
        },
        {
            "command": ["python"],
            "environment": {},
            "limits": {**VALID_LIMITS, "open_files": 0},
        },
        {
            "command": ["python"],
            "environment": {},
            "limits": {**VALID_LIMITS, "process_count": -1},
        },
        {
            "command": ["python"],
            "environment": {},
            "limits": {**VALID_LIMITS, "unexpected_limit": 1},
        },
        {
            "command": ["python"],
            "environment": {},
            "limits": VALID_LIMITS,
            "network_backend": "pretend-sandbox",
        },
        {
            "command": ["/usr/bin/python3"],
            "environment": {},
            "limits": VALID_LIMITS,
            "network_backend": None,
            "ready_fd": True,
        },
        {
            "command": ["/usr/bin/python3"],
            "environment": {},
            "limits": VALID_LIMITS,
            "network_backend": None,
            "ready_fd": 2,
        },
    ],
)
def test_command_environment_and_limits_types_are_validated(
    monkeypatch,
    tmp_path,
    payload,
):
    _assert_rejected_before_exec(monkeypatch, tmp_path, payload)


def test_exec_receives_only_the_validated_bootstrap_environment(monkeypatch, tmp_path):
    environment = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "LANG": "C.UTF-8",
    }
    payload = {
        "command": ["/usr/bin/python3", "-c", "pass"],
        "environment": environment,
        "limits": VALID_LIMITS,
        "network_backend": None,
        "ready_fd": None,
    }
    path = _write_bootstrap(tmp_path, payload)
    monkeypatch.setattr(entry.sys, "argv", ["cad_runner.subprocess_entry", str(path)])
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-cross-bootstrap")
    monkeypatch.setenv("PYTHONPATH", "/attacker-controlled")
    monkeypatch.setattr(entry, "_apply_limits", lambda limits: None)
    captured: dict[str, object] = {}

    def capture_exec(executable, command, child_environment):
        captured.update(
            executable=executable,
            command=command,
            environment=child_environment,
        )
        raise RuntimeError("exec captured")

    monkeypatch.setattr(entry.os, "execve", capture_exec)

    with pytest.raises(RuntimeError, match="exec captured"):
        entry.main()

    assert captured == {
        "executable": "/usr/bin/python3",
        "command": ["/usr/bin/python3", "-c", "pass"],
        "environment": environment,
    }
    assert "OPENAI_API_KEY" not in captured["environment"]
    assert "PYTHONPATH" not in captured["environment"]


def test_bootstrap_signals_ready_then_closes_channel_before_exec(monkeypatch, tmp_path):
    read_fd, write_fd = os.pipe()
    payload = {
        "command": ["/usr/bin/python3", "-c", "pass"],
        "environment": {},
        "limits": VALID_LIMITS,
        "network_backend": None,
        "ready_fd": write_fd,
    }
    path = _write_bootstrap(tmp_path, payload)
    monkeypatch.setattr(entry.sys, "argv", ["cad_runner.subprocess_entry", str(path)])
    monkeypatch.setattr(entry, "_apply_limits", lambda _limits: None)
    observed_closed = False

    def capture_exec(*_args):
        nonlocal observed_closed
        try:
            os.fstat(write_fd)
        except OSError:
            observed_closed = True
        raise RuntimeError("exec captured")

    monkeypatch.setattr(entry.os, "execve", capture_exec)
    try:
        with pytest.raises(RuntimeError, match="exec captured"):
            entry.main()
        assert os.read(read_fd, 2) == b"1"
        assert observed_closed
    finally:
        os.close(read_fd)


def test_limit_setup_failure_uses_dedicated_containment_exit(
    monkeypatch, tmp_path, capsys
):
    payload = {
        "command": ["/usr/bin/python3", "-c", "pass"],
        "environment": {},
        "limits": VALID_LIMITS,
        "network_backend": None,
        "ready_fd": None,
    }
    path = _write_bootstrap(tmp_path, payload)
    monkeypatch.setattr(entry.sys, "argv", ["cad_runner.subprocess_entry", str(path)])
    monkeypatch.setattr(
        entry,
        "_apply_limits",
        lambda _limits: (_ for _ in ()).throw(RuntimeError("rlimit unavailable")),
    )
    monkeypatch.setattr(
        entry.os,
        "execve",
        lambda *_args: pytest.fail("failed containment setup reached execve"),
    )

    with pytest.raises(SystemExit) as caught:
        entry.main()

    assert caught.value.code == entry.CONTAINMENT_SETUP_EXIT
    assert "containment setup failed" in capsys.readouterr().err


def test_apply_limits_bounds_infinite_host_ceilings_without_overflow(monkeypatch):
    requested = {
        "cpu_seconds": 3,
        "address_space_bytes": 512 * 1024 * 1024,
        "file_size_bytes": 2 * 1024 * 1024,
        "open_files": 48,
        "process_count": 6,
        "output_bytes": 8192,
    }
    applied: list[tuple[int, tuple[int, int]]] = []
    monkeypatch.setattr(entry.platform, "system", lambda: "Linux")
    monkeypatch.setattr(
        entry.resource,
        "getrlimit",
        lambda _kind: (entry.resource.RLIM_INFINITY, entry.resource.RLIM_INFINITY),
    )
    monkeypatch.setattr(
        entry.resource,
        "setrlimit",
        lambda kind, value: applied.append((kind, value)),
    )

    entry._apply_limits(requested)

    expected = {
        entry.resource.RLIMIT_CPU: requested["cpu_seconds"],
        entry.resource.RLIMIT_FSIZE: requested["file_size_bytes"],
        entry.resource.RLIMIT_NOFILE: requested["open_files"],
        entry.resource.RLIMIT_AS: requested["address_space_bytes"],
        entry.resource.RLIMIT_NPROC: requested["process_count"],
    }
    for kind, value in expected.items():
        assert (kind, (value, value)) in applied
    if hasattr(entry.resource, "RLIMIT_CORE"):
        assert (entry.resource.RLIMIT_CORE, (0, 0)) in applied


def test_bounded_limit_never_exceeds_a_finite_host_hard_limit(monkeypatch):
    applied: list[tuple[int, tuple[int, int]]] = []
    monkeypatch.setattr(entry.resource, "getrlimit", lambda _kind: (16, 64))
    monkeypatch.setattr(
        entry.resource,
        "setrlimit",
        lambda kind, value: applied.append((kind, value)),
    )

    entry._bounded_limit(entry.resource.RLIMIT_NOFILE, 256)

    assert applied == [(entry.resource.RLIMIT_NOFILE, (64, 64))]


@dataclass
class _FakeFunction:
    implementation: object
    calls: list[tuple[object, ...]] = field(default_factory=list)
    argtypes: object = None
    restype: object = None

    def __call__(self, *args):
        self.calls.append(args)
        return self.implementation(*args)


class _FakeLibC:
    def __init__(self, result: int = 0):
        self.prctl = _FakeFunction(lambda *_args: result)


class _FakeSeccomp:
    def __init__(
        self,
        *,
        failing_rule: str | None = None,
        unresolved_rule: str | None = None,
        load_result: int = 0,
    ):
        self.resolved_names: list[str] = []
        self.released: list[object] = []
        self._numbers: dict[int, str] = {}
        self._unresolved_rule = unresolved_rule
        self.seccomp_init = _FakeFunction(lambda _action: 1234)
        self.seccomp_syscall_resolve_name = _FakeFunction(self._resolve)
        self.seccomp_rule_add = _FakeFunction(
            lambda _context, _action, number, _count: (
                -1 if self._numbers[number] == failing_rule else 0
            )
        )
        self.seccomp_load = _FakeFunction(lambda _context: load_result)
        self.seccomp_release = _FakeFunction(self._release)

    def _resolve(self, raw_name: bytes) -> int:
        name = raw_name.decode("ascii")
        self.resolved_names.append(name)
        if name == self._unresolved_rule:
            return -1
        number = len(self.resolved_names)
        self._numbers[number] = name
        return number

    def _release(self, context) -> None:
        self.released.append(context)


def _install_fake_libraries(
    monkeypatch, libc: _FakeLibC, seccomp: _FakeSeccomp
) -> None:
    monkeypatch.setattr(entry.ctypes.util, "find_library", lambda name: "libseccomp.so")
    monkeypatch.setattr(
        entry.ctypes,
        "CDLL",
        lambda path, **_kwargs: libc if path is None else seccomp,
    )


def test_linux_seccomp_no_new_privs_failure_is_fatal(monkeypatch):
    libc = _FakeLibC(result=-1)
    seccomp = _FakeSeccomp()
    _install_fake_libraries(monkeypatch, libc, seccomp)
    monkeypatch.setattr(entry.ctypes, "get_errno", lambda: 1)

    with pytest.raises(OSError, match="no_new_privs"):
        entry._install_linux_network_seccomp()

    assert libc.prctl.calls == [(38, 1, 0, 0, 0)]
    assert seccomp.seccomp_init.calls == []


def test_linux_seccomp_rule_failure_is_fatal_and_releases_context(monkeypatch):
    libc = _FakeLibC()
    seccomp = _FakeSeccomp(failing_rule="bind")
    _install_fake_libraries(monkeypatch, libc, seccomp)

    with pytest.raises(RuntimeError, match="rule for bind"):
        entry._install_linux_network_seccomp()

    assert seccomp.released == [1234]


def test_linux_seccomp_core_syscall_resolution_failure_is_fatal(monkeypatch):
    libc = _FakeLibC()
    seccomp = _FakeSeccomp(unresolved_rule="connect")
    _install_fake_libraries(monkeypatch, libc, seccomp)

    with pytest.raises(RuntimeError, match="resolve.*connect|connect.*resolve"):
        entry._install_linux_network_seccomp()

    assert seccomp.released == [1234]


def test_linux_seccomp_blocks_network_creation_and_endpoint_operations(monkeypatch):
    libc = _FakeLibC()
    seccomp = _FakeSeccomp()
    _install_fake_libraries(monkeypatch, libc, seccomp)

    entry._install_linux_network_seccomp()

    assert {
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
    } <= set(seccomp.resolved_names)
    assert len(seccomp.seccomp_rule_add.calls) == len(seccomp.resolved_names)
    assert seccomp.seccomp_load.calls == [(1234,)]
    assert seccomp.released == [1234]


def test_linux_seccomp_load_failure_is_fatal_and_releases_context(monkeypatch):
    libc = _FakeLibC()
    seccomp = _FakeSeccomp(load_result=-1)
    _install_fake_libraries(monkeypatch, libc, seccomp)

    with pytest.raises(RuntimeError, match="seccomp_load"):
        entry._install_linux_network_seccomp()

    assert seccomp.released == [1234]
