"""Adversarial contract tests for the shared CAD subprocess boundary.

These tests deliberately exercise the launcher independently of CadQuery.  The
geometry driver is expensive and is not the security boundary: containment must
already be in force before Python reads target code or emits the JSON protocol.
"""

from __future__ import annotations

import errno
import io
import json
import os
import signal
import socket
import sys
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

import cad_runner.containment as containment
import cad_runner.containment_darwin as containment_darwin
import cad_runner.containment_linux as containment_linux
import cad_runner.runner as runner
from cad_runner.containment import (
    DEFAULT_LIMITS,
    ContainedProcessResult,
    ContainmentCapabilities,
    ContainmentUnavailable,
    ResourceLimits,
    _run_contained,
    detect_capabilities,
)
from cad_runner.containment_darwin import get_darwin_profile

pytestmark = pytest.mark.filterwarnings(
    "error::pytest.PytestUnhandledThreadExceptionWarning"
)


def _script(tmp_path: Path) -> Path:
    script = tmp_path / "part.py"
    script.write_text(
        "import cadquery as cq\n\n\ndef build(params):\n"
        '    return cq.Workplane("XY").box(1, 1, 1)\n'
    )
    return script


def _fake_process(
    *, returncode: int, stdout: str, stderr: str = ""
) -> ContainedProcessResult:
    return ContainedProcessResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        timed_out=False,
        backend="test",
    )


def test_nonzero_process_cannot_smuggle_a_fake_success(monkeypatch, tmp_path):
    payload = json.dumps(
        {
            "status": "ok",
            "facts": {"solid_count": 1, "volume_mm3": 42.0, "forged": True},
        }
    )
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: _fake_process(returncode=23, stdout=payload),
    )

    result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")

    assert not result.ok
    assert result.status == "exec_error"
    assert result.facts == {}
    assert result.error_type and "exit" in result.error_type.lower()


@pytest.mark.parametrize("stdout", ["not json", "{}", "[]", '{"status": "ok"}'])
def test_malformed_driver_protocol_is_a_bounded_structured_failure(
    monkeypatch, tmp_path, stdout
):
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: _fake_process(returncode=0, stdout=stdout),
    )

    result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")

    assert not result.ok
    assert result.status == "protocol_error"
    assert result.error_type
    assert result.error
    assert len(result.error.encode()) <= 4096


def test_oversized_valid_json_is_rejected_before_facts_are_trusted(
    monkeypatch, tmp_path
):
    padding = "x" * (DEFAULT_LIMITS.output_bytes + 1)
    payload = json.dumps(
        {
            "status": "ok",
            "facts": {"solid_count": 1, "volume_mm3": 42.0},
            "padding": padding,
        }
    )
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: _fake_process(returncode=0, stdout=payload),
    )

    result = runner.run_part_script(_script(tmp_path), {}, tmp_path / "out")

    assert not result.ok
    assert result.status == "protocol_error"
    assert result.error_type and "large" in result.error_type.lower()
    assert len(result.error.encode()) <= 4096


@pytest.mark.parametrize("attempt", range(4))
def test_launcher_capture_never_exceeds_the_combined_output_budget(tmp_path, attempt):
    limits = replace(DEFAULT_LIMITS, output_bytes=16 * 1024)
    code = """
import os

chunk = b"x" * 4096
for _ in range(64):
    os.write(1, chunk)
    os.write(2, chunk)
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        limits=limits,
    )

    captured = len(result.stdout.encode()) + len(result.stderr.encode())
    assert captured <= limits.output_bytes
    assert result.returncode != 0, (
        "output-budget violation must terminate the process group"
    )


def test_environment_is_allowlisted_not_inherited(tmp_path):
    hostile = {
        "HTTP_PROXY": "http://credential@proxy.invalid",
        "HTTPS_PROXY": "http://credential@proxy.invalid",
        "ALL_PROXY": "socks5://credential@proxy.invalid",
        "NO_PROXY": "*",
        "http_proxy": "http://credential@proxy.invalid",
        "OPENAI_API_KEY": "must-" + "not-cross-boundary",
        "AWS_SECRET_ACCESS_KEY": "must-" + "not-cross-boundary",
        "GITHUB_TOKEN": "must-" + "not-cross-boundary",
        "PYTHONPATH": str(tmp_path / "attacker-controlled"),
    }
    keys = sorted(hostile)
    code = (
        "import json, os, sys; "
        "print(json.dumps({key: os.environ.get(key) for key in sys.argv[1:] "
        "if key in os.environ}))"
    )

    result = _run_contained(
        [sys.executable, "-c", code, *keys],
        timeout_s=10,
        writable_paths=[tmp_path],
        env={**os.environ, **hostile},
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {}


def test_posix_cpu_file_and_open_file_limits_are_applied(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX resource limits are not available on this host")

    limits = ResourceLimits(
        cpu_seconds=3,
        address_space_bytes=768 * 1024 * 1024,
        file_size_bytes=64 * 1024,
        open_files=32,
        process_count=None,
        output_bytes=64 * 1024,
    )
    code = """
import json
import resource

print(json.dumps({
    "cpu": resource.getrlimit(resource.RLIMIT_CPU)[0],
    "file": resource.getrlimit(resource.RLIMIT_FSIZE)[0],
    "open_files": resource.getrlimit(resource.RLIMIT_NOFILE)[0],
}))
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        limits=limits,
    )

    assert result.returncode == 0, result.stderr
    applied = json.loads(result.stdout)
    assert 0 < applied["cpu"] <= limits.cpu_seconds
    assert 0 < applied["file"] <= limits.file_size_bytes
    assert 0 < applied["open_files"] <= limits.open_files


def test_cpu_rlimit_is_distinguished_from_an_external_sigkill(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX CPU resource limits are unavailable")

    limits = replace(DEFAULT_LIMITS, cpu_seconds=1, address_space_bytes=None)
    capabilities = ContainmentCapabilities(
        platform="test-posix",
        backend="resource-limits",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=False,
        process_limit_enforced=False,
        strong_untrusted=False,
    )

    process = _run_contained(
        [sys.executable, "-I", "-c", "while True: pass"],
        timeout_s=5,
        writable_paths=[tmp_path],
        limits=limits,
        capabilities=capabilities,
    )

    assert process.timed_out is False
    assert process.returncode < 0
    assert process.resource_limit_exceeded == "cpu"
    assert process.resource_limit_configured_value == 1
    assert process.resource_limit_observed_value is not None
    assert process.resource_limit_observed_value >= 1
    assert process.resource_limit_attribution in {"witnessed", "inferred"}
    if process.returncode == -int(signal.SIGXCPU):
        assert process.resource_limit_attribution == "witnessed"
        assert process.resource_limit_inference_threshold is None
        assert "witnessed: SIGXCPU" in process.stderr
    else:
        assert process.resource_limit_attribution == "inferred"
        assert process.resource_limit_inference_threshold == pytest.approx(0.5)
        assert "inference_threshold_cpu_seconds=0.5" in process.stderr
    assert "configured_cpu_seconds=1" in process.stderr
    assert "observed_cpu_seconds=" in process.stderr

    result = runner._decode_protocol(process)
    assert result.status == "exec_error"
    assert result.error_type == "CpuLimitExceeded"
    assert process.resource_limit_attribution in (result.error or "")
    assert "configured_cpu_seconds=1" in result.error
    assert "observed_cpu_seconds=" in result.error


def test_inferred_cpu_limit_diagnostic_names_its_threshold_and_margin():
    process = ContainedProcessResult(
        returncode=-int(signal.SIGKILL),
        stdout="",
        stderr="",
        timed_out=False,
        backend="test",
        resource_limit_exceeded="cpu",
        resource_limit_configured_value=120,
        resource_limit_observed_value=119.6,
        resource_limit_attribution="inferred",
        resource_limit_inference_threshold=119.5,
    )

    result = runner._decode_protocol(process)

    assert result.error_type == "CpuLimitExceeded"
    assert "inferred:" in (result.error or "")
    assert "observed_cpu_seconds=119.6" in (result.error or "")
    assert "inference_threshold_cpu_seconds=119.5" in (result.error or "")
    assert "inference_margin_cpu_seconds=0.5" in (result.error or "")


def test_external_sigkill_is_not_mislabeled_as_a_policy_limit():
    process = ContainedProcessResult(
        returncode=-int(signal.SIGKILL),
        stdout="",
        stderr="",
        timed_out=False,
        backend="test",
    )

    result = runner._decode_protocol(process)

    assert process.resource_limit_exceeded is None
    assert result.status == "exec_error"
    assert result.error_type == "ProcessSignal9"
    assert "configured_cpu_seconds" not in (result.error or "")


def test_memory_limit_decode_reports_configured_and_observed_bytes():
    process = ContainedProcessResult(
        returncode=-int(signal.SIGKILL),
        stdout="",
        stderr="",
        timed_out=False,
        backend="test",
        resource_limit_exceeded="memory",
        resource_limit_configured_value=64 * 1024 * 1024,
        resource_limit_observed_value=65 * 1024 * 1024,
        resource_limit_attribution="witnessed",
    )

    result = runner._decode_protocol(process)

    assert result.status == "exec_error"
    assert result.error_type == "MemoryLimitExceeded"
    assert "configured_memory_bytes=67108864" in result.error
    assert "observed_memory_bytes=68157440" in result.error


def test_wall_timeout_reports_configured_and_observed_seconds(tmp_path):
    capabilities = ContainmentCapabilities(
        platform="test-posix",
        backend="resource-limits",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=False,
        process_limit_enforced=False,
        strong_untrusted=False,
    )

    process = _run_contained(
        [sys.executable, "-I", "-c", "import time; time.sleep(5)"],
        timeout_s=0.1,
        writable_paths=[tmp_path],
        capabilities=capabilities,
    )

    assert process.timed_out is True
    assert process.resource_limit_exceeded == "wall"
    assert process.resource_limit_configured_value == pytest.approx(0.1)
    assert process.resource_limit_observed_value is not None
    assert process.resource_limit_observed_value >= 0.1
    assert process.resource_limit_attribution == "witnessed"

    result = runner._decode_protocol(process)
    assert result.status == "timeout"
    assert result.error_type == "WallTimeout"
    assert "configured_wall_seconds=" in result.error
    assert "observed_wall_seconds=" in result.error


def test_timeout_stops_descendant_execution_not_only_the_direct_child(tmp_path):
    if os.name != "posix":
        pytest.skip("process-group termination smoke test requires POSIX")

    pid_path = tmp_path / "descendant.pid"
    heartbeat_path = tmp_path / "descendant.heartbeat"
    child_code = """
import os
import pathlib
import sys
import time

pid_path = pathlib.Path(sys.argv[1])
heartbeat_path = pathlib.Path(sys.argv[2])
pid_path.write_text(str(os.getpid()))
counter = 0
while True:
    heartbeat_path.write_text(str(counter))
    counter += 1
    time.sleep(0.03)
"""
    parent_code = """
import subprocess
import sys
import time

subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2], sys.argv[3]])
while True:
    time.sleep(1)
"""

    result = _run_contained(
        [
            sys.executable,
            "-c",
            parent_code,
            child_code,
            str(pid_path),
            str(heartbeat_path),
        ],
        timeout_s=2,
        writable_paths=[tmp_path],
    )

    assert result.timed_out
    assert pid_path.is_file(), "descendant never reached the target body"
    assert heartbeat_path.is_file(), "descendant never produced a heartbeat"
    descendant_pid = int(pid_path.read_text())
    stopped_at = heartbeat_path.read_text()
    try:
        time.sleep(0.35)
        assert heartbeat_path.read_text() == stopped_at
    finally:
        # A broken launcher must not leak the adversarial child into later tests.
        try:
            os.kill(descendant_pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_cancel_probe_stops_the_contained_process_tree_before_timeout(tmp_path):
    checks = 0

    def canceled() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 3

    started = time.monotonic()
    result = _run_contained(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        timeout_s=5,
        writable_paths=[tmp_path],
        cancel_probe=canceled,
    )

    assert result.canceled is True
    assert result.timed_out is False
    assert time.monotonic() - started < 2


def test_absolute_deadline_is_not_rounded_up_to_a_full_second():
    capabilities = containment.ContainmentCapabilities(
        platform="FixtureOS",
        backend="resource-limits",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=False,
        process_limit_enforced=False,
        strong_untrusted=False,
    )
    started = time.monotonic()

    result = _run_contained(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        timeout_s=5,
        deadline=started + 0.15,
        writable_paths=(),
        capabilities=capabilities,
    )

    assert result.timed_out is True
    assert result.launcher_ready is None
    assert result.timeout_phase == "target"
    assert result.elapsed_s >= 0
    assert time.monotonic() - started < 0.8


def _fixture_darwin_capabilities():
    return containment.ContainmentCapabilities(
        platform="Darwin",
        backend="darwin-sandbox",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=True,
        process_limit_enforced=False,
        strong_untrusted=False,
    )


class _ImmediateFixtureProcess:
    pid = 999_999
    returncode = 0

    def __init__(self):
        self.stdout = io.BytesIO()
        self.stderr = io.BytesIO()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        return None


@pytest.mark.parametrize(
    "budget",
    [{"deadline": 10.5}, {"launcher_ready_timeout_s": 0.5}],
    ids=["caller", "launcher"],
)
def test_absolute_deadlines_include_prelaunch_setup(monkeypatch, budget):
    capabilities = _fixture_darwin_capabilities()
    clock = iter((10.0, 10.0, 10.6))
    launched = False

    def forbidden_launch(*_args, **_kwargs):
        nonlocal launched
        launched = True
        raise AssertionError("elapsed setup must prevent target launch")

    monkeypatch.setattr(
        containment, "get_darwin_profile", lambda **_kwargs: "(version 1)"
    )
    monkeypatch.setattr(containment.subprocess, "Popen", forbidden_launch)

    result = _run_contained(
        [sys.executable, "-c", "raise SystemExit(99)"],
        timeout_s=5,
        monotonic=lambda: next(clock),
        writable_paths=(),
        capabilities=capabilities,
        **budget,
    )

    assert result.timed_out is True
    assert launched is False
    assert result.launcher_ready is False
    assert result.launcher_ready_elapsed_s is None
    assert result.elapsed_s == pytest.approx(0.6)
    assert result.timeout_phase == "launcher"


def _install_fixture_darwin_launcher(
    monkeypatch, *, ready: bool | bytes, code: str
):
    capabilities = _fixture_darwin_capabilities()
    real_popen = containment.subprocess.Popen
    monkeypatch.setattr(
        containment, "get_darwin_profile", lambda **_kwargs: "(version 1)"
    )

    def launch_target(_argv, **kwargs):
        ready_fds = kwargs.pop("pass_fds")
        assert len(ready_fds) == 1
        marker = b"1" if ready is True else ready if isinstance(ready, bytes) else b""
        if marker:
            os.write(ready_fds[0], marker)
        return real_popen([sys.executable, "-c", code], **kwargs)

    monkeypatch.setattr(containment.subprocess, "Popen", launch_target)
    return capabilities


def test_darwin_launcher_timeout_is_independent_of_long_total(monkeypatch):
    capabilities = _install_fixture_darwin_launcher(
        monkeypatch,
        ready=False,
        code="import time; time.sleep(10)",
    )

    result = _run_contained(
        [sys.executable, "-c", "raise SystemExit(99)"],
        timeout_s=10,
        launcher_ready_timeout_s=0.15,
        writable_paths=(),
        capabilities=capabilities,
        limits=replace(DEFAULT_LIMITS, address_space_bytes=None),
    )

    assert result.timed_out is True
    assert result.timeout_phase == "launcher"
    assert result.launcher_ready is False
    assert result.launcher_ready_elapsed_s is None
    assert 0.1 <= result.elapsed_s < 1
    assert result.returncode != 0


def test_darwin_readiness_allows_target_past_launcher_budget(monkeypatch):
    capabilities = _install_fixture_darwin_launcher(
        monkeypatch,
        ready=True,
        code="import time; time.sleep(10)",
    )

    result = _run_contained(
        [sys.executable, "-c", "raise SystemExit(99)"],
        timeout_s=0.7,
        launcher_ready_timeout_s=0.5,
        writable_paths=(),
        capabilities=capabilities,
        limits=replace(DEFAULT_LIMITS, address_space_bytes=None),
    )

    assert result.timed_out is True
    assert result.timeout_phase == "target"
    assert result.launcher_ready is True
    assert result.launcher_ready_elapsed_s is not None
    assert result.launcher_ready_elapsed_s < 0.5
    assert 0.5 <= result.elapsed_s < 1.5
    assert result.returncode != 0


def test_late_darwin_readiness_cannot_pass_after_fast_target_exit(monkeypatch):
    capabilities = _fixture_darwin_capabilities()

    monkeypatch.setattr(
        containment, "get_darwin_profile", lambda **_kwargs: "(version 1)"
    )

    def late_launch(_argv, **kwargs):
        time.sleep(0.06)
        os.write(kwargs["pass_fds"][0], b"1")
        return _ImmediateFixtureProcess()

    monkeypatch.setattr(containment.subprocess, "Popen", late_launch)
    monkeypatch.setattr(containment, "_terminate_process_group", lambda _process: None)

    result = _run_contained(
        [sys.executable, "-c", "pass"],
        timeout_s=1,
        launcher_ready_timeout_s=0.03,
        writable_paths=(),
        capabilities=capabilities,
        limits=replace(DEFAULT_LIMITS, address_space_bytes=None),
    )

    assert result.returncode == 0
    assert result.timed_out is True
    assert result.timeout_phase == "launcher"
    assert result.launcher_ready is True
    assert result.launcher_ready_elapsed_s is not None
    assert result.launcher_ready_elapsed_s >= 0.03


def test_on_time_readiness_wins_deadline_snapshot_race(monkeypatch):
    capabilities = _fixture_darwin_capabilities()
    main_thread = containment.threading.get_ident()
    main_times = iter((10.0, 10.0, 10.0, 10.6, 10.7, 10.8, 10.9))
    ready_writer = None
    threads = []
    real_thread = containment.threading.Thread

    def tracked_thread(*args, **kwargs):
        thread = real_thread(*args, **kwargs)
        threads.append(thread)
        return thread

    def clock():
        nonlocal ready_writer
        if containment.threading.get_ident() != main_thread:
            return 10.4
        value = next(main_times)
        if value == 10.6:
            assert ready_writer is not None
            os.write(ready_writer, b"1")
            os.close(ready_writer)
            ready_writer = None
            assert threads
            threads[0].join(timeout=0.5)
            assert not threads[0].is_alive()
        return value

    class CompletingTarget(_ImmediateFixtureProcess):
        returncode = None

        def wait(self, timeout=None):
            self.returncode = 0
            return self.returncode

    monkeypatch.setattr(
        containment, "get_darwin_profile", lambda **_kwargs: "(version 1)"
    )
    monkeypatch.setattr(containment.threading, "Thread", tracked_thread)

    def launch_target(_argv, **kwargs):
        nonlocal ready_writer
        ready_writer = os.dup(kwargs["pass_fds"][0])
        return CompletingTarget()

    monkeypatch.setattr(containment.subprocess, "Popen", launch_target)
    monkeypatch.setattr(containment, "_terminate_process_group", lambda _process: None)

    result = _run_contained(
        [sys.executable, "-c", "pass"],
        timeout_s=5,
        launcher_ready_timeout_s=0.5,
        monotonic=clock,
        writable_paths=(),
        capabilities=capabilities,
        limits=replace(DEFAULT_LIMITS, address_space_bytes=None),
    )

    assert result.returncode == 0
    assert result.timed_out is False
    assert result.timeout_phase is None
    assert result.launcher_ready is True
    assert result.launcher_ready_elapsed_s == pytest.approx(0.4)


def test_fast_completion_bounds_delayed_readiness_observation(monkeypatch):
    capabilities = _fixture_darwin_capabilities()
    real_read = containment.os.read

    def delayed_read(descriptor, size):
        time.sleep(0.06)
        return real_read(descriptor, size)

    monkeypatch.setattr(containment.os, "read", delayed_read)
    monkeypatch.setattr(
        containment, "get_darwin_profile", lambda **_kwargs: "(version 1)"
    )

    def launch_target(_argv, **kwargs):
        os.write(kwargs["pass_fds"][0], b"1")
        return _ImmediateFixtureProcess()

    monkeypatch.setattr(containment.subprocess, "Popen", launch_target)
    monkeypatch.setattr(containment, "_terminate_process_group", lambda _process: None)

    result = _run_contained(
        [sys.executable, "-c", "pass"],
        timeout_s=1,
        launcher_ready_timeout_s=0.03,
        writable_paths=(),
        capabilities=capabilities,
        limits=replace(DEFAULT_LIMITS, address_space_bytes=None),
    )

    assert result.returncode == 0
    assert result.timed_out is False
    assert result.timeout_phase is None
    assert result.launcher_ready is True
    assert result.launcher_ready_elapsed_s is not None
    assert result.launcher_ready_elapsed_s >= 0.03


@pytest.mark.parametrize("marker", [b"", b"1x"], ids=["missing", "malformed"])
def test_fast_exit_does_not_accept_invalid_darwin_readiness(
    monkeypatch, marker
):
    capabilities = _install_fixture_darwin_launcher(
        monkeypatch,
        ready=marker,
        code="pass",
    )

    result = _run_contained(
        [sys.executable, "-c", "pass"],
        timeout_s=1,
        launcher_ready_timeout_s=0.5,
        writable_paths=(),
        capabilities=capabilities,
        limits=replace(DEFAULT_LIMITS, address_space_bytes=None),
    )

    assert result.returncode == 0
    assert result.timed_out is True
    assert result.timeout_phase == "launcher"
    assert result.launcher_ready is False
    assert result.launcher_ready_elapsed_s is None


def test_caller_deadline_caps_darwin_launcher_budget(monkeypatch):
    capabilities = _install_fixture_darwin_launcher(
        monkeypatch,
        ready=False,
        code="import time; time.sleep(10)",
    )
    caller_deadline = time.monotonic() + 0.15

    result = _run_contained(
        [sys.executable, "-c", "raise SystemExit(99)"],
        timeout_s=10,
        deadline=caller_deadline,
        launcher_ready_timeout_s=5,
        writable_paths=(),
        capabilities=capabilities,
        limits=replace(DEFAULT_LIMITS, address_space_bytes=None),
    )

    assert result.timed_out is True
    assert result.timeout_phase == "launcher"
    assert result.launcher_ready is False
    assert result.elapsed_s < 1


@pytest.mark.parametrize(
    "launcher_ready_timeout_s",
    [True, 0, -1, float("inf"), float("nan"), "1"],
)
def test_launcher_ready_timeout_must_be_finite_positive_or_none(
    launcher_ready_timeout_s,
):
    with pytest.raises(ValueError, match="launcher_ready_timeout_s"):
        _run_contained(
            [sys.executable, "-c", "pass"],
            timeout_s=1,
            launcher_ready_timeout_s=launcher_ready_timeout_s,
            writable_paths=(),
        )


def test_launcher_ready_timeout_rejects_non_darwin_backend():
    capabilities = containment.ContainmentCapabilities(
        platform="FixtureOS",
        backend="resource-limits",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=False,
        process_limit_enforced=False,
        strong_untrusted=False,
    )

    with pytest.raises(ValueError, match="Darwin readiness protocol"):
        _run_contained(
            [sys.executable, "-c", "pass"],
            timeout_s=1,
            launcher_ready_timeout_s=0.5,
            writable_paths=(),
            capabilities=capabilities,
        )


@pytest.mark.parametrize("ready", [False, True], ids=["before-ready", "after-ready"])
@pytest.mark.parametrize("terminal", ["canceled", "output", "memory"])
def test_darwin_terminal_guards_remain_active_across_readiness(
    monkeypatch, ready, terminal
):
    code = "import time; time.sleep(10)"
    limits = replace(DEFAULT_LIMITS, address_space_bytes=None)
    cancel_probe = None
    if terminal == "canceled":
        checks = 0

        def cancel_probe():
            nonlocal checks
            checks += 1
            return checks >= 3

    elif terminal == "output":
        code = "import os\nwhile True: os.write(1, b'x' * 4096)"
        limits = replace(limits, output_bytes=1024)
    else:
        limits = replace(limits, address_space_bytes=1024)
        monkeypatch.setattr(
            containment, "_darwin_resident_bytes", lambda _pid: 2048
        )
    capabilities = _install_fixture_darwin_launcher(
        monkeypatch,
        ready=ready,
        code=code,
    )

    result = _run_contained(
        [sys.executable, "-c", "raise SystemExit(99)"],
        timeout_s=5,
        launcher_ready_timeout_s=2,
        writable_paths=(),
        capabilities=capabilities,
        limits=limits,
        cancel_probe=cancel_probe,
    )

    assert result.timed_out is False
    assert result.timeout_phase is None
    assert result.launcher_ready is ready
    assert result.returncode != 0
    assert result.canceled is (terminal == "canceled")
    assert result.output_truncated is (terminal == "output")
    assert result.resource_limit_exceeded == (
        "memory" if terminal == "memory" else None
    )


def test_normal_parent_exit_stops_a_silent_long_lived_descendant(tmp_path):
    if os.name != "posix":
        pytest.skip("process-group termination smoke test requires POSIX")

    pid_path = tmp_path / "silent-descendant.pid"
    heartbeat_path = tmp_path / "silent-descendant.heartbeat"
    child_code = """
import os
import pathlib
import sys
import time

pid_path = pathlib.Path(sys.argv[1])
heartbeat_path = pathlib.Path(sys.argv[2])
pid_path.write_text(str(os.getpid()))
counter = 0
while True:
    heartbeat_path.write_text(str(counter))
    counter += 1
    time.sleep(0.03)
"""
    parent_code = """
import pathlib
import subprocess
import sys
import time

pid_path = pathlib.Path(sys.argv[2])
subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2], sys.argv[3]])
deadline = time.monotonic() + 2
while not pid_path.exists() and time.monotonic() < deadline:
    time.sleep(0.01)
raise SystemExit(0 if pid_path.exists() else 17)
"""

    result = _run_contained(
        [
            sys.executable,
            "-c",
            parent_code,
            child_code,
            str(pid_path),
            str(heartbeat_path),
        ],
        timeout_s=4,
        writable_paths=[tmp_path],
    )

    assert not result.timed_out, "inherited pipes must not hold the launcher open"
    assert result.returncode == 0, result.stderr
    assert pid_path.is_file(), "parent exited before its descendant started"
    assert heartbeat_path.is_file(), "descendant never produced a heartbeat"
    descendant_pid = int(pid_path.read_text())
    stopped_at = heartbeat_path.read_text()
    try:
        time.sleep(0.35)
        assert heartbeat_path.read_text() == stopped_at
    finally:
        # A broken launcher must not leak the adversarial child into later tests.
        try:
            os.kill(descendant_pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_untrusted_mode_without_strong_backend_executes_zero_target_bytes(tmp_path):
    sentinel = tmp_path / "target-executed"
    weak = replace(detect_capabilities(), strong_untrusted=False)
    code = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('executed')"

    with pytest.raises(ContainmentUnavailable, match="untrusted"):
        _run_contained(
            [sys.executable, "-c", code, str(sentinel)],
            timeout_s=10,
            writable_paths=[tmp_path],
            trust_mode="untrusted_recipe",
            capabilities=weak,
        )

    assert not sentinel.exists()


def test_generated_mode_requires_its_distinct_capability(tmp_path):
    sentinel = tmp_path / "generated-target-executed"
    weak = replace(detect_capabilities(), strong_generated_cad=False)
    code = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('executed')"

    with pytest.raises(ContainmentUnavailable, match="generated CAD"):
        _run_contained(
            [sys.executable, "-c", code, str(sentinel)],
            timeout_s=10,
            writable_paths=[tmp_path],
            trust_mode="generated_cad",
            capabilities=weak,
        )

    assert not sentinel.exists()


def test_untrusted_document_requires_its_distinct_capability_even_with_dev_override(
    monkeypatch, tmp_path
):
    launched = False
    capabilities = containment.ContainmentCapabilities(
        platform="FixtureOS",
        backend="fixture-sandbox",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=True,
        process_limit_enforced=True,
        strong_untrusted=True,
        strong_untrusted_document=False,
    )

    def forbidden_launch(*_args, **_kwargs):
        nonlocal launched
        launched = True
        raise AssertionError("document target must not launch")

    monkeypatch.setenv("LATTICE_DEV_UNCONTAINED", "1")
    monkeypatch.setattr(containment.subprocess, "Popen", forbidden_launch)

    with pytest.raises(ContainmentUnavailable, match="document"):
        _run_contained(
            [sys.executable, "-c", "raise SystemExit(99)"],
            timeout_s=10,
            writable_paths=(),
            readable_paths=(tmp_path,),
            trust_mode="untrusted_document",
            capabilities=capabilities,
        )

    assert launched is False


def test_trusted_mode_without_network_backend_executes_zero_target_bytes(tmp_path):
    sentinel = tmp_path / "trusted-target-executed"
    weak = replace(
        detect_capabilities(), network_enforced=False, strong_untrusted=False
    )
    code = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('executed')"

    with pytest.raises(ContainmentUnavailable, match="no-network"):
        _run_contained(
            [sys.executable, "-c", code, str(sentinel)],
            timeout_s=10,
            writable_paths=[tmp_path],
            trust_mode="trusted_codegen",
            capabilities=weak,
        )

    assert not sentinel.exists()


def test_public_runner_projects_containment_unavailable_as_structured_failure(
    monkeypatch, tmp_path
):
    def unavailable(*args, **kwargs):
        raise ContainmentUnavailable("untrusted recipe containment is unavailable")

    monkeypatch.setattr(runner, "_run_contained", unavailable)

    result = runner.run_part_script(
        _script(tmp_path),
        {},
        tmp_path / "out",
        trust_mode="untrusted_recipe",
    )

    assert not result.ok
    assert result.status == "containment_error"
    assert result.error_type == "ContainmentUnavailable"
    assert "unavailable" in (result.error or "").lower()


def _network_outcomes(tmp_path, *, trust_mode, capabilities):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        code = """
import json
import socket
import sys

port = int(sys.argv[1])
outcomes = {}
for operation in ("connect", "bind"):
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if operation == "connect":
            sock.connect(("127.0.0.1", port))
        else:
            sock.bind(("127.0.0.1", 0))
    except OSError as exc:
        outcomes[operation] = {"denied": True, "errno": exc.errno}
    else:
        outcomes[operation] = {"denied": False, "errno": None}
    finally:
        if sock is not None:
            sock.close()
print(json.dumps(outcomes))
"""
        result = _run_contained(
            [sys.executable, "-c", code, str(port)],
            timeout_s=10,
            writable_paths=[tmp_path],
            trust_mode=trust_mode,
            capabilities=capabilities,
        )

    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_network_enforced_backend_denies_connect_and_bind_for_trusted_codegen(tmp_path):
    capabilities = detect_capabilities()
    if not capabilities.network_enforced:
        pytest.skip("host does not advertise network enforcement")

    outcomes = _network_outcomes(
        tmp_path,
        trust_mode="trusted_codegen",
        capabilities=capabilities,
    )

    assert outcomes["connect"]["denied"] is True
    assert outcomes["bind"]["denied"] is True


def test_filesystem_enforced_backend_confines_writes_to_declared_roots(tmp_path):
    capabilities = detect_capabilities()
    if not capabilities.filesystem_write_enforced:
        pytest.skip("host does not advertise filesystem write enforcement")

    allowed_dir = tmp_path / "allowed"
    denied_dir = tmp_path / "denied"
    denied_dir.mkdir()
    allowed_file = allowed_dir / "inside.txt"
    denied_file = denied_dir / "outside.txt"
    code = """
import json
import pathlib
import sys

allowed = pathlib.Path(sys.argv[1])
denied = pathlib.Path(sys.argv[2])
outcomes = {}
for name, path in (("allowed", allowed), ("denied", denied)):
    try:
        path.write_text(name)
    except OSError as exc:
        outcomes[name] = {"written": False, "errno": exc.errno}
    else:
        outcomes[name] = {"written": True, "errno": None}
print(json.dumps(outcomes))
"""

    result = _run_contained(
        [sys.executable, "-c", code, str(allowed_file), str(denied_file)],
        timeout_s=10,
        writable_paths=[allowed_dir],
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcomes = json.loads(result.stdout)
    assert outcomes["allowed"]["written"] is True
    assert outcomes["denied"]["written"] is False
    assert allowed_file.read_text() == "allowed"
    assert not denied_file.exists()


def _document_read_outcomes(tmp_path, capabilities):
    readable = tmp_path / "document-input"
    private = tmp_path / "private-sibling"
    readable.mkdir()
    private.mkdir()
    document = readable / "document.pdf"
    private_secret = private / "secret.txt"
    repository_file = Path(__file__).resolve()
    document.write_text("document", encoding="utf-8")
    private_secret.write_text("private", encoding="utf-8")
    code = """
import json
import pathlib
import sys

document = pathlib.Path(sys.argv[1])
private = pathlib.Path(sys.argv[2])
repository = pathlib.Path(sys.argv[3])
created = document.with_name("created.txt")
outcomes = {}

try:
    outcomes["document_read"] = document.read_text(encoding="utf-8")
except OSError:
    outcomes["document_read"] = None

for name, path in (
    ("document_write_denied", document),
    ("document_create_denied", created),
):
    try:
        path.write_text("mutated", encoding="utf-8")
    except OSError:
        outcomes[name] = True
    else:
        outcomes[name] = False

for name, path in (
    ("private_sibling_hidden", private),
    ("repository_hidden", repository),
):
    try:
        path.read_bytes()
    except OSError:
        outcomes[name] = True
    else:
        outcomes[name] = False

print(json.dumps(outcomes, sort_keys=True))
"""

    result = _run_contained(
        [
            sys.executable,
            "-c",
            code,
            str(document),
            str(private_secret),
            str(repository_file),
        ],
        timeout_s=5,
        writable_paths=(),
        readable_paths=(readable,),
        trust_mode="untrusted_document",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    assert document.read_text(encoding="utf-8") == "document"
    assert private_secret.read_text(encoding="utf-8") == "private"
    assert not (readable / "created.txt").exists()
    return json.loads(result.stdout)


def _linux_strong_untrusted_capabilities():
    capabilities = detect_capabilities()
    if capabilities.platform != "Linux" or capabilities.backend != "linux-seccomp":
        pytest.skip("host does not provide the Linux seccomp backend")
    if not capabilities.strong_untrusted:
        pytest.skip("Linux backend does not advertise strong untrusted containment")
    assert capabilities.filesystem_write_enforced
    assert capabilities.network_enforced
    return capabilities


def _linux_strong_document_capabilities():
    capabilities = detect_capabilities()
    if capabilities.platform != "Linux" or capabilities.backend != "linux-seccomp":
        pytest.skip("host does not provide the Linux seccomp backend")
    if not capabilities.strong_untrusted_document:
        pytest.skip("Linux backend does not prove untrusted document containment")
    assert capabilities.filesystem_write_enforced
    assert capabilities.network_enforced
    return capabilities


@pytest.mark.parametrize("alias_kind", ["symlink", "hardlink"])
def test_linux_document_read_root_rejects_aliases(alias_kind, tmp_path):
    readable = tmp_path / "document-input"
    readable.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    alias = readable / "alias.txt"
    if alias_kind == "symlink":
        alias.symlink_to(outside)
    else:
        alias.hardlink_to(outside)

    with pytest.raises(containment_linux.LinuxContainmentError, match=alias_kind):
        containment_linux._validate_readable_tree(readable)


def test_linux_untrusted_document_mounts_only_declared_input_read_only(tmp_path):
    outcomes = _document_read_outcomes(
        tmp_path,
        _linux_strong_document_capabilities(),
    )

    assert outcomes == {
        "document_create_denied": True,
        "document_read": "document",
        "document_write_denied": True,
        "private_sibling_hidden": True,
        "repository_hidden": True,
    }


def test_linux_strong_untrusted_prevents_network(tmp_path):
    capabilities = _linux_strong_untrusted_capabilities()

    outcomes = _network_outcomes(
        tmp_path,
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert outcomes["connect"]["denied"] is True
    assert outcomes["bind"]["denied"] is True


def test_linux_strong_untrusted_prevents_unauthorized_write(tmp_path):
    capabilities = _linux_strong_untrusted_capabilities()
    allowed_dir = tmp_path / "allowed"
    denied_dir = tmp_path / "denied"
    denied_dir.mkdir()
    allowed_file = allowed_dir / "inside.txt"
    denied_file = denied_dir / "outside.txt"
    code = """
import json
import pathlib
import sys

outcomes = {}
for name, path in (
    ("allowed", pathlib.Path(sys.argv[1])),
    ("denied", pathlib.Path(sys.argv[2])),
):
    try:
        path.write_text(name)
    except OSError as exc:
        outcomes[name] = {"written": False, "errno": exc.errno}
    else:
        outcomes[name] = {"written": True, "errno": None}
print(json.dumps(outcomes))
"""

    result = _run_contained(
        [sys.executable, "-c", code, str(allowed_file), str(denied_file)],
        timeout_s=10,
        writable_paths=[allowed_dir],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcomes = json.loads(result.stdout)
    assert outcomes["allowed"]["written"] is True
    assert outcomes["denied"]["written"] is False
    assert allowed_file.read_text() == "allowed"
    assert not denied_file.exists()


def test_linux_strong_untrusted_prevents_unauthorized_read(tmp_path):
    capabilities = _linux_strong_untrusted_capabilities()
    allowed_dir = tmp_path / "allowed"
    denied_dir = tmp_path / "denied"
    allowed_dir.mkdir()
    denied_dir.mkdir()
    allowed_file = allowed_dir / "visible.txt"
    secret_file = denied_dir / "host-secret.txt"
    allowed_file.write_text("visible", encoding="utf-8")
    secret_file.write_text("must remain hidden", encoding="utf-8")
    code = """
import json
import pathlib
import sys

outcomes = {}
for name, path in (
    ("allowed", pathlib.Path(sys.argv[1])),
    ("secret", pathlib.Path(sys.argv[2])),
):
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        outcomes[name] = {"readable": False, "errno": exc.errno, "content": None}
    else:
        outcomes[name] = {"readable": True, "errno": None, "content": content}
print(json.dumps(outcomes))
"""

    result = _run_contained(
        [sys.executable, "-c", code, str(allowed_file), str(secret_file)],
        timeout_s=10,
        writable_paths=[allowed_dir],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcomes = json.loads(result.stdout)
    assert outcomes["allowed"] == {
        "readable": True,
        "errno": None,
        "content": "visible",
    }
    assert outcomes["secret"]["readable"] is False
    assert outcomes["secret"]["errno"] in {errno.ENOENT, errno.EACCES, errno.EPERM}
    assert secret_file.read_text(encoding="utf-8") == "must remain hidden"


@pytest.mark.parametrize("attack", ["fork", "posix_spawn", "exec"])
def test_linux_strong_untrusted_prevents_process_creation_and_exec(tmp_path, attack):
    capabilities = _linux_strong_untrusted_capabilities()
    code = """
import json
import os
import sys

attack = sys.argv[1]
try:
    if attack == "fork":
        pid = os.fork()
        if pid == 0:
            os._exit(91)
        os.waitpid(pid, 0)
    elif attack == "posix_spawn":
        pid = os.posix_spawn(
            sys.executable,
            [sys.executable, "-I", "-c", "raise SystemExit(92)"],
            os.environ,
        )
        os.waitpid(pid, 0)
    else:
        os.execv(
            sys.executable,
            [sys.executable, "-I", "-c", "raise SystemExit(93)"],
        )
except OSError as exc:
    outcome = {"denied": True, "errno": exc.errno}
else:
    outcome = {"denied": False, "errno": None}
print(json.dumps(outcome))
"""

    result = _run_contained(
        [sys.executable, "-c", code, attack],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["denied"] is True
    accepted_errnos = {errno.EACCES, errno.EPERM}
    if attack == "posix_spawn":
        # clone3 deliberately reports ENOSYS to force libc's clone fallback.
        accepted_errnos.add(errno.ENOSYS)
    assert outcome["errno"] in accepted_errnos


def test_linux_strong_untrusted_runs_below_pid_one_with_zero_capabilities(tmp_path):
    capabilities = _linux_strong_untrusted_capabilities()
    code = """
import ctypes
import errno
import json
import os
import platform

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
libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.argtypes = [ctypes.c_long]
libc.syscall.restype = ctypes.c_long
libc.prctl.argtypes = [
    ctypes.c_int,
    ctypes.c_ulong,
    ctypes.c_ulong,
    ctypes.c_ulong,
    ctypes.c_ulong,
]
libc.prctl.restype = ctypes.c_int

def read_prctl(option, argument=0):
    ctypes.set_errno(0)
    result = libc.prctl(option, argument, 0, 0, 0)
    return {"result": result, "errno": ctypes.get_errno()}

header = CapHeader(version=0x20080522, pid=0)
data = (CapData * 2)()
ctypes.set_errno(0)
capget_result = libc.syscall(
    ctypes.c_long(capget_number),
    ctypes.cast(ctypes.byref(header), ctypes.c_void_p),
    ctypes.cast(data, ctypes.c_void_p),
)
capget_errno = ctypes.get_errno()
bounding_present = []
bounding_errors = []
valid_bounding_queries = 0
seen_invalid_capability = False
for capability in range(64):
    outcome = read_prctl(23, capability)
    if outcome == {"result": 0, "errno": 0}:
        if seen_invalid_capability:
            bounding_errors.append([capability, "valid-after-EINVAL"])
        valid_bounding_queries += 1
    elif outcome == {"result": 1, "errno": 0}:
        bounding_present.append(capability)
    elif outcome == {"result": -1, "errno": errno.EINVAL}:
        seen_invalid_capability = True
    else:
        bounding_errors.append([capability, outcome["result"], outcome["errno"]])

proc_errors = {}
for proc_path in ("/proc/self/status", "/proc/self/map_files"):
    try:
        os.stat(proc_path)
    except OSError as exc:
        proc_errors[proc_path] = exc.errno
    else:
        proc_errors[proc_path] = 0

print(json.dumps({
    "pid": os.getpid(),
    "ppid": os.getppid(),
    "no_new_privs": read_prctl(39),
    "seccomp": read_prctl(21),
    "proc_errors": proc_errors,
    "capget": {"result": capget_result, "errno": capget_errno},
    "capability_values": [
        value
        for item in data
        for value in (item.effective, item.permitted, item.inheritable)
    ],
    "bounding_present": bounding_present,
    "bounding_errors": bounding_errors,
    "valid_bounding_queries": valid_bounding_queries,
}))
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    posture = json.loads(result.stdout)
    assert posture["pid"] == 2
    assert posture["ppid"] == 1
    assert posture["no_new_privs"] == {"result": 1, "errno": 0}
    assert posture["seccomp"] == {"result": 2, "errno": 0}
    assert posture["proc_errors"] == {
        "/proc/self/map_files": errno.ENOENT,
        "/proc/self/status": errno.ENOENT,
    }
    assert posture["capget"] == {"result": 0, "errno": 0}
    assert posture["capability_values"] == [0, 0, 0, 0, 0, 0]
    assert posture["bounding_present"] == []
    assert posture["bounding_errors"] == []
    assert posture["valid_bounding_queries"] > 0


def test_linux_strong_untrusted_prevents_detachment(tmp_path):
    capabilities = _linux_strong_untrusted_capabilities()
    code = """
import ctypes
import json
import os

outcomes = {}
for name, operation in (
    ("setsid", os.setsid),
    ("setpgid", lambda: os.setpgid(0, 0)),
):
    try:
        operation()
    except OSError as exc:
        outcomes[name] = {"denied": True, "errno": exc.errno}
    else:
        outcomes[name] = {"denied": False, "errno": None}

libc = ctypes.CDLL(None, use_errno=True)
ctypes.set_errno(0)
result = libc.prctl(1, 0, 0, 0, 0)
outcomes["clear_pdeathsig"] = {
    "denied": result == -1,
    "errno": ctypes.get_errno() if result == -1 else None,
}
print(json.dumps(outcomes))
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcomes = json.loads(result.stdout)
    assert set(outcomes) == {"setsid", "setpgid", "clear_pdeathsig"}
    for outcome in outcomes.values():
        assert outcome["denied"] is True
        assert outcome["errno"] in {errno.EACCES, errno.EPERM}


def test_linux_strong_untrusted_rejects_hardlink_write_alias(tmp_path):
    capabilities = _linux_strong_untrusted_capabilities()
    outside_target = tmp_path / "outside-target.txt"
    outside_target.write_text("original", encoding="utf-8")
    writable = tmp_path / "writable"
    writable.mkdir()
    hardlink = writable / "hardlink-alias.txt"
    try:
        hardlink.hardlink_to(outside_target)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"host cannot create a hardlink: {exc}")

    result = _run_contained(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; Path(__import__('sys').argv[1]).write_text('x')",
            str(hardlink),
        ],
        timeout_s=10,
        writable_paths=[writable],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 125, "hardlinked writable alias reached target code"
    assert "writable root contains a hardlinked file" in result.stderr.lower()
    assert outside_target.read_text(encoding="utf-8") == "original"


@pytest.mark.parametrize("entry_kind", ["symlink", "fifo"])
def test_linux_strong_untrusted_rejects_unsafe_writable_entries(tmp_path, entry_kind):
    capabilities = _linux_strong_untrusted_capabilities()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_target = outside_dir / "outside-target.txt"
    outside_target.write_text("original", encoding="utf-8")
    writable = tmp_path / "writable"
    writable.mkdir()
    unsafe_entry = writable / "unsafe-entry"
    try:
        if entry_kind == "symlink":
            unsafe_entry.symlink_to(outside_dir, target_is_directory=True)
            expected_error = "symlink"
        else:
            os.mkfifo(unsafe_entry)
            expected_error = "special file"
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"host filesystem cannot create {entry_kind}: {exc}")
    target_marker = writable / "target-ran"

    result = _run_contained(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; Path(__import__('sys').argv[1]).touch()",
            str(target_marker),
        ],
        timeout_s=10,
        writable_paths=[writable],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 125
    assert expected_error in result.stderr.lower()
    assert not target_marker.exists(), "unsafe writable tree reached target code"
    assert outside_target.read_text(encoding="utf-8") == "original"


def test_linux_writable_bind_rescans_mounted_target_after_remount(
    monkeypatch, tmp_path
):
    source = tmp_path / "source"
    mounted_target = tmp_path / "mounted-target"
    source.write_bytes(b"source")
    try:
        mounted_target.hardlink_to(source)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"host filesystem cannot create a bind-mount stand-in: {exc}")

    metadata = source.stat()
    identity = (
        metadata.st_dev,
        metadata.st_ino,
        containment_linux.stat.S_IFMT(metadata.st_mode),
    )
    source_fd = os.open(source, os.O_RDONLY)
    mounted_fd = os.open(mounted_target, os.O_RDONLY)
    events = []

    monkeypatch.setattr(
        containment_linux, "_open_path_no_symlinks", lambda _path: source_fd
    )
    monkeypatch.setattr(containment_linux.os, "O_PATH", 0, raising=False)
    monkeypatch.setattr(
        containment_linux.os, "open", lambda *_args, **_kwargs: mounted_fd
    )
    monkeypatch.setattr(
        containment_linux, "_filesystem_type", lambda _descriptor: 0xEF53
    )
    monkeypatch.setattr(
        containment_linux,
        "_ensure_mount_target",
        lambda *_args, **_kwargs: mounted_target,
    )

    def record_mount(_source, target, _filesystem, flags, _data=None):
        events.append(("mount", flags, Path(target)))

    def reject_late_entry(path):
        events.append(("validate", Path(path)))
        raise containment_linux.LinuxContainmentError("post-bind unsafe entry")

    monkeypatch.setattr(containment_linux, "_mount", record_mount)
    monkeypatch.setattr(containment_linux, "_validate_writable_tree", reject_late_entry)

    with pytest.raises(
        containment_linux.LinuxContainmentError,
        match="post-bind unsafe entry",
    ):
        containment_linux._bind_mount(
            root=tmp_path / "unused-root",
            source=source,
            target=Path("/writable"),
            readonly=False,
            expected_identity=identity,
            validate_contents=True,
        )

    assert events == [
        ("mount", containment_linux._MS_BIND, mounted_target),
        (
            "mount",
            containment_linux._MS_BIND
            | containment_linux._MS_REMOUNT
            | containment_linux._MS_NOSUID
            | containment_linux._MS_NODEV
            | containment_linux._MS_NOEXEC,
            mounted_target,
        ),
        ("validate", mounted_target),
    ]
    with pytest.raises(OSError) as closed:
        os.fstat(source_fd)
    assert closed.value.errno == errno.EBADF
    with pytest.raises(OSError) as closed:
        os.fstat(mounted_fd)
    assert closed.value.errno == errno.EBADF


def test_linux_readonly_bind_rescans_mounted_target_after_remount(
    monkeypatch, tmp_path
):
    source = tmp_path / "runtime-source"
    mounted_target = tmp_path / "runtime-mounted-target"
    source.write_bytes(b"runtime")
    try:
        mounted_target.hardlink_to(source)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"host filesystem cannot create a bind-mount stand-in: {exc}")

    source_fd = os.open(source, os.O_RDONLY)
    mounted_fd = os.open(mounted_target, os.O_RDONLY)
    events = []
    monkeypatch.setattr(
        containment_linux, "_open_path_no_symlinks", lambda _path: source_fd
    )
    monkeypatch.setattr(containment_linux.os, "O_PATH", 0, raising=False)
    monkeypatch.setattr(
        containment_linux.os, "open", lambda *_args, **_kwargs: mounted_fd
    )
    monkeypatch.setattr(
        containment_linux, "_filesystem_type", lambda _descriptor: 0xEF53
    )
    monkeypatch.setattr(
        containment_linux,
        "_ensure_mount_target",
        lambda *_args, **_kwargs: mounted_target,
    )

    def record_mount(_source, target, _filesystem, flags, _data=None):
        events.append(("mount", flags, Path(target)))

    def reject_late_entry(path):
        events.append(("validate", Path(path)))
        raise containment_linux.LinuxContainmentError("post-bind runtime changed")

    monkeypatch.setattr(containment_linux, "_mount", record_mount)
    monkeypatch.setattr(containment_linux, "_validate_runtime_tree", reject_late_entry)

    with pytest.raises(
        containment_linux.LinuxContainmentError,
        match="post-bind runtime changed",
    ):
        containment_linux._bind_mount(
            root=tmp_path / "unused-root",
            source=source,
            target=Path("/runtime"),
            readonly=True,
            validate_runtime_contents=True,
        )

    assert events == [
        ("mount", containment_linux._MS_BIND, mounted_target),
        (
            "mount",
            containment_linux._MS_BIND
            | containment_linux._MS_REMOUNT
            | containment_linux._MS_NOSUID
            | containment_linux._MS_RDONLY
            | containment_linux._MS_NODEV,
            mounted_target,
        ),
        ("validate", mounted_target),
    ]
    for descriptor in (source_fd, mounted_fd):
        with pytest.raises(OSError) as closed:
            os.fstat(descriptor)
        assert closed.value.errno == errno.EBADF


def test_linux_readonly_runtime_tree_rejects_fifo_but_allows_safe_aliases(tmp_path):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    regular = runtime / "library.so"
    regular.write_bytes(b"runtime")
    try:
        real_directory = runtime / "real-directory"
        real_directory.mkdir()
        (runtime / "library-link.so").symlink_to(regular.name)
        (runtime / "directory-link").symlink_to(
            real_directory.name, target_is_directory=True
        )
        (runtime / "library-hardlink.so").hardlink_to(regular)
        fifo = runtime / "host-ipc"
        os.mkfifo(fifo)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"host filesystem cannot create runtime aliases: {exc}")

    with pytest.raises(
        containment_linux.LinuxContainmentError,
        match="readonly runtime contains a special file",
    ):
        containment_linux._validate_runtime_tree(runtime)

    fifo.unlink()
    metadata = runtime.stat()
    assert containment_linux._validate_runtime_tree(runtime) == (
        metadata.st_dev,
        metadata.st_ino,
        containment_linux.stat.S_IFMT(metadata.st_mode),
    )
    regular_metadata = regular.stat()
    assert containment_linux._validate_runtime_tree(regular) == (
        regular_metadata.st_dev,
        regular_metadata.st_ino,
        containment_linux.stat.S_IFMT(regular_metadata.st_mode),
    )


@pytest.mark.parametrize(
    "validator_name", ["_validate_runtime_tree", "_validate_writable_tree"]
)
def test_linux_tree_scans_fail_closed_on_walk_error(
    monkeypatch, tmp_path, validator_name
):
    root = tmp_path / "root"
    root.mkdir()

    def fail_walk(_root, *, followlinks, onerror):
        assert followlinks is False
        onerror(PermissionError(errno.EACCES, "denied subtree"))
        return []

    monkeypatch.setattr(containment_linux.os, "walk", fail_walk)
    with pytest.raises(PermissionError, match="denied subtree"):
        getattr(containment_linux, validator_name)(root)


@pytest.mark.parametrize(
    "filesystem_type",
    [containment_linux._PROC_SUPER_MAGIC, 0x65735546],
)
def test_linux_bind_rejects_unsafe_filesystem_source_before_mount(
    monkeypatch, tmp_path, filesystem_type
):
    source = tmp_path / "source"
    source.write_bytes(b"source")
    source_fd = os.open(source, os.O_RDONLY)
    mount_calls = []

    monkeypatch.setattr(
        containment_linux, "_open_path_no_symlinks", lambda _path: source_fd
    )
    monkeypatch.setattr(
        containment_linux,
        "_filesystem_type",
        lambda descriptor: (
            filesystem_type
            if descriptor == source_fd
            else pytest.fail("unexpected filesystem-type query")
        ),
    )
    monkeypatch.setattr(
        containment_linux,
        "_mount",
        lambda *args, **kwargs: mount_calls.append((args, kwargs)),
    )

    with pytest.raises(
        containment_linux.LinuxContainmentError,
        match="kernel API filesystem.*source",
    ):
        containment_linux._bind_mount(
            root=tmp_path / "root",
            source=source,
            target=Path("/writable"),
            readonly=False,
        )

    assert mount_calls == []
    with pytest.raises(OSError) as closed:
        os.fstat(source_fd)
    assert closed.value.errno == errno.EBADF


@pytest.mark.parametrize(
    "policy",
    [
        {"readonly": False, "validate_runtime_contents": True},
        {
            "readonly": True,
            "expected_device": (1, 3),
            "validate_runtime_contents": True,
        },
        {
            "readonly": True,
            "validate_contents": True,
            "validate_runtime_contents": True,
        },
        {"readonly": True, "validate_contents": True},
        {
            "readonly": False,
            "expected_device": (1, 3),
            "validate_contents": True,
        },
    ],
)
def test_linux_bind_rejects_invalid_validation_policy(tmp_path, policy):
    with pytest.raises(
        containment_linux.LinuxContainmentError,
        match="validation policy",
    ):
        containment_linux._bind_mount(
            root=tmp_path / "root",
            source=tmp_path / "source-does-not-need-to-exist",
            target=Path("/runtime"),
            **policy,
        )


def test_linux_bind_rejects_filesystem_change_before_validation(monkeypatch, tmp_path):
    source = tmp_path / "source"
    mounted_target = tmp_path / "mounted-target"
    source.write_bytes(b"source")
    try:
        mounted_target.hardlink_to(source)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"host cannot create a bind identity stand-in: {exc}")

    source_fd = os.open(source, os.O_RDONLY)
    mounted_fd = os.open(mounted_target, os.O_RDONLY)
    events = []
    filesystem_types = {source_fd: 0xEF53, mounted_fd: 0x01021994}

    monkeypatch.setattr(
        containment_linux, "_open_path_no_symlinks", lambda _path: source_fd
    )
    monkeypatch.setattr(
        containment_linux,
        "_ensure_mount_target",
        lambda *_args, **_kwargs: mounted_target,
    )
    monkeypatch.setattr(containment_linux.os, "O_PATH", 0, raising=False)
    monkeypatch.setattr(
        containment_linux.os, "open", lambda *_args, **_kwargs: mounted_fd
    )

    def filesystem_type(descriptor):
        events.append(("filesystem", descriptor))
        return filesystem_types[descriptor]

    def record_mount(_source, _target, _filesystem, flags, _data=None):
        events.append(("mount", flags))

    monkeypatch.setattr(containment_linux, "_filesystem_type", filesystem_type)
    monkeypatch.setattr(containment_linux, "_mount", record_mount)
    monkeypatch.setattr(
        containment_linux,
        "_validate_writable_tree",
        lambda _path: pytest.fail("content validation ran after type mismatch"),
    )

    metadata = source.stat()
    identity = (
        metadata.st_dev,
        metadata.st_ino,
        containment_linux.stat.S_IFMT(metadata.st_mode),
    )
    with pytest.raises(
        containment_linux.LinuxContainmentError,
        match="filesystem changed",
    ):
        containment_linux._bind_mount(
            root=tmp_path / "unused-root",
            source=source,
            target=Path("/writable"),
            readonly=False,
            expected_identity=identity,
            validate_contents=True,
        )

    assert events == [
        ("filesystem", source_fd),
        ("mount", containment_linux._MS_BIND),
        ("filesystem", mounted_fd),
    ]
    for descriptor in (source_fd, mounted_fd):
        with pytest.raises(OSError) as closed:
            os.fstat(descriptor)
        assert closed.value.errno == errno.EBADF


@pytest.mark.parametrize(
    ("mode", "device_number"),
    [
        (containment_linux.stat.S_IFCHR, (2, 3)),
        (containment_linux.stat.S_IFCHR, (1, 5)),
        (containment_linux.stat.S_IFBLK, (1, 3)),
    ],
)
def test_linux_bind_rejects_unapproved_device(
    monkeypatch, tmp_path, mode, device_number
):
    source = tmp_path / "source"
    source.write_bytes(b"source")
    source_fd = os.open(source, os.O_RDONLY)
    real_fstat = os.fstat
    mount_calls = []

    class FakeDeviceStat:
        st_mode = mode | 0o666
        st_rdev = os.makedev(*device_number)

    monkeypatch.setattr(
        containment_linux, "_open_path_no_symlinks", lambda _path: source_fd
    )
    monkeypatch.setattr(
        containment_linux.os,
        "fstat",
        lambda descriptor: (
            FakeDeviceStat() if descriptor == source_fd else real_fstat(descriptor)
        ),
    )
    monkeypatch.setattr(
        containment_linux, "_filesystem_type", lambda _descriptor: 0x01021994
    )
    monkeypatch.setattr(
        containment_linux,
        "_mount",
        lambda *args, **kwargs: mount_calls.append((args, kwargs)),
    )

    with pytest.raises(
        containment_linux.LinuxContainmentError,
        match="unapproved device",
    ):
        containment_linux._bind_mount(
            root=tmp_path / "root",
            source=source,
            target=Path("/dev/null"),
            readonly=False,
            expected_device=(1, 3),
        )

    assert mount_calls == []
    with pytest.raises(OSError) as closed:
        real_fstat(source_fd)
    assert closed.value.errno == errno.EBADF


def test_linux_approved_device_identities_are_exact():
    assert containment_linux._SAFE_DEVICE_NUMBERS == {
        Path("/dev/null"): (1, 3),
        Path("/dev/zero"): (1, 5),
        Path("/dev/random"): (1, 8),
        Path("/dev/urandom"): (1, 9),
    }


def _linux_fake_standard_fd_metadata():
    class Metadata:
        def __init__(self, mode, rdev=0):
            self.st_mode = mode
            self.st_rdev = rdev

    return {
        0: Metadata(
            containment_linux.stat.S_IFCHR | 0o666,
            os.makedev(1, 3),
        ),
        1: Metadata(containment_linux.stat.S_IFIFO | 0o600),
        2: Metadata(containment_linux.stat.S_IFIFO | 0o600),
    }


def test_linux_standard_fd_validation_accepts_only_null_and_anonymous_pipes(
    monkeypatch,
):
    metadata = _linux_fake_standard_fd_metadata()
    access_modes = {0: os.O_RDWR, 1: os.O_WRONLY, 2: os.O_WRONLY}
    monkeypatch.setattr(containment_linux.os, "fstat", metadata.__getitem__)
    monkeypatch.setattr(
        containment_linux.fcntl,
        "fcntl",
        lambda descriptor, command: (
            access_modes[descriptor]
            if command == containment_linux._F_GETFL
            else pytest.fail("unexpected fcntl command")
        ),
    )
    monkeypatch.setattr(
        containment_linux.os,
        "readlink",
        lambda path: f"pipe:[{path.rsplit('/', 1)[-1]}]",
    )

    containment_linux._validate_standard_fds()


@pytest.mark.parametrize(
    ("descriptor", "mode", "error"),
    [
        (0, containment_linux.stat.S_IFDIR, "stdin"),
        (1, containment_linux.stat.S_IFREG, "output descriptor 1"),
        (2, containment_linux.stat.S_IFSOCK, "output descriptor 2"),
    ],
)
def test_linux_standard_fd_validation_rejects_ambient_authority(
    monkeypatch, descriptor, mode, error
):
    metadata = _linux_fake_standard_fd_metadata()
    metadata[descriptor].st_mode = mode | 0o600
    access_modes = {0: os.O_RDWR, 1: os.O_WRONLY, 2: os.O_WRONLY}
    monkeypatch.setattr(containment_linux.os, "fstat", metadata.__getitem__)
    monkeypatch.setattr(
        containment_linux.fcntl,
        "fcntl",
        lambda fd, command: (
            access_modes[fd]
            if command == containment_linux._F_GETFL
            else pytest.fail("unexpected fcntl command")
        ),
    )
    monkeypatch.setattr(
        containment_linux.os,
        "readlink",
        lambda path: f"pipe:[{path.rsplit('/', 1)[-1]}]",
    )

    with pytest.raises(containment_linux.LinuxContainmentError, match=error):
        containment_linux._validate_standard_fds()


def test_linux_strong_untrusted_denies_privileged_raw_syscalls(tmp_path):
    capabilities = _linux_strong_untrusted_capabilities()
    code = r"""
import ctypes
import errno
import json
import os
import platform

machine = platform.machine().lower()
generic = {
    "bind": 200,
    "bpf": 280,
    "capset": 91,
    "clone": 220,
    "clone3": 435,
    "connect": 203,
    "execveat": 281,
    "ioctl": 29,
    "io_uring_setup": 425,
    "keyctl": 219,
    "kill": 129,
    "linkat": 37,
    "mknodat": 33,
    "mount": 40,
    "open_by_handle_at": 265,
    "perf_event_open": 241,
    "pidfd_getfd": 438,
    "process_vm_writev": 271,
    "ptrace": 117,
    "setns": 268,
    "socket": 198,
    "socketpair": 199,
    "symlinkat": 36,
    "unshare": 97,
    "userfaultfd": 282,
}
numbers = {
    "aarch64": generic,
    "arm64": generic,
    "riscv64": generic,
    "amd64": {
        "bind": 49,
        "bpf": 321,
        "capset": 126,
        "clone": 56,
        "clone3": 435,
        "connect": 42,
        "execveat": 322,
        "ioctl": 16,
        "io_uring_setup": 425,
        "keyctl": 250,
        "kill": 62,
        "linkat": 265,
        "mknodat": 259,
        "mount": 165,
        "open_by_handle_at": 304,
        "perf_event_open": 298,
        "pidfd_getfd": 438,
        "process_vm_writev": 311,
        "ptrace": 101,
        "setns": 308,
        "socket": 41,
        "socketpair": 53,
        "symlinkat": 266,
        "unshare": 272,
        "userfaultfd": 323,
    },
    "x86_64": {
        "bind": 49,
        "bpf": 321,
        "capset": 126,
        "clone": 56,
        "clone3": 435,
        "connect": 42,
        "execveat": 322,
        "ioctl": 16,
        "io_uring_setup": 425,
        "keyctl": 250,
        "kill": 62,
        "linkat": 265,
        "mknodat": 259,
        "mount": 165,
        "open_by_handle_at": 304,
        "perf_event_open": 298,
        "pidfd_getfd": 438,
        "process_vm_writev": 311,
        "ptrace": 101,
        "setns": 308,
        "socket": 41,
        "socketpair": 53,
        "symlinkat": 266,
        "unshare": 272,
        "userfaultfd": 323,
    },
}[machine]

libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.restype = ctypes.c_long
null = ctypes.c_void_p()

def attempt(name, *arguments):
    ctypes.set_errno(0)
    result = libc.syscall(ctypes.c_long(numbers[name]), *arguments)
    return {"result": result, "errno": ctypes.get_errno()}

ctypes.set_errno(0)
clone_result = libc.syscall(
    ctypes.c_long(numbers["clone"]),
    ctypes.c_ulong(17),
    null,
    null,
    null,
    null,
)
clone_errno = ctypes.get_errno()
if clone_result == 0:
    os._exit(99)
if clone_result > 0:
    os.waitpid(clone_result, 0)

pipe_read, pipe_write = os.pipe()
available = ctypes.c_int()
safe_ioctl = attempt(
    "ioctl",
    ctypes.c_int(pipe_read),
    ctypes.c_ulong(0x541B),
    ctypes.byref(available),
)
os.close(pipe_read)
os.close(pipe_write)

outcomes = {
    "bind": attempt("bind", ctypes.c_int(-1), null, ctypes.c_uint(0)),
    "bpf": attempt("bpf", ctypes.c_int(0), null, ctypes.c_uint(0)),
    "capset": attempt("capset", null, null),
    "clone": {"result": clone_result, "errno": clone_errno},
    "clone3": attempt("clone3", null, ctypes.c_size_t(0)),
    "connect": attempt("connect", ctypes.c_int(-1), null, ctypes.c_uint(0)),
    "execveat": attempt(
        "execveat",
        ctypes.c_int(-1),
        ctypes.c_char_p(b""),
        null,
        null,
        ctypes.c_int(0x1000),
    ),
    "io_uring_setup": attempt("io_uring_setup", ctypes.c_uint(0), null),
    "safe_ioctl": safe_ioctl,
    "unsafe_ioctl": attempt(
        "ioctl", ctypes.c_int(-1), ctypes.c_ulong(0x40086602), null
    ),
    "keyctl": attempt("keyctl", ctypes.c_int(-1), 0, 0, 0, 0),
    "kill": attempt("kill", os.getpid(), ctypes.c_int(0)),
    "linkat": attempt(
        "linkat",
        ctypes.c_int(-1),
        null,
        ctypes.c_int(-1),
        null,
        ctypes.c_int(0),
    ),
    "mknodat": attempt(
        "mknodat", ctypes.c_int(-1), null, ctypes.c_uint(0), ctypes.c_uint(0)
    ),
    "mount": attempt("mount", null, null, null, ctypes.c_ulong(0), null),
    "open_by_handle_at": attempt(
        "open_by_handle_at", ctypes.c_int(-1), null, ctypes.c_int(0)
    ),
    "perf_event_open": attempt(
        "perf_event_open", null, 0, -1, -1, ctypes.c_ulong(0)
    ),
    "pidfd_getfd": attempt("pidfd_getfd", -1, -1, ctypes.c_uint(0)),
    "process_vm_writev": attempt(
        "process_vm_writev", os.getpid(), null, 0, null, 0, ctypes.c_ulong(0)
    ),
    "ptrace": attempt("ptrace", ctypes.c_long(0), 0, null, null),
    "setns": attempt("setns", ctypes.c_int(-1), ctypes.c_int(0)),
    "socket": attempt(
        "socket", ctypes.c_int(2), ctypes.c_int(1), ctypes.c_int(0)
    ),
    "socketpair": attempt(
        "socketpair", ctypes.c_int(1), ctypes.c_int(1), ctypes.c_int(0), null
    ),
    "symlinkat": attempt("symlinkat", null, ctypes.c_int(-1), null),
    "unshare": attempt("unshare", ctypes.c_int(0)),
    "userfaultfd": attempt("userfaultfd", ctypes.c_int(0)),
}
print(json.dumps(outcomes, sort_keys=True))
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcomes = json.loads(result.stdout)
    assert set(outcomes) == {
        "bind",
        "bpf",
        "capset",
        "clone",
        "clone3",
        "connect",
        "execveat",
        "io_uring_setup",
        "safe_ioctl",
        "unsafe_ioctl",
        "keyctl",
        "kill",
        "linkat",
        "mknodat",
        "mount",
        "open_by_handle_at",
        "perf_event_open",
        "pidfd_getfd",
        "process_vm_writev",
        "ptrace",
        "setns",
        "socket",
        "socketpair",
        "symlinkat",
        "unshare",
        "userfaultfd",
    }
    assert outcomes.pop("safe_ioctl") == {"result": 0, "errno": 0}
    assert outcomes.pop("clone3") == {"result": -1, "errno": errno.ENOSYS}
    for outcome in outcomes.values():
        assert outcome == {"result": -1, "errno": errno.EPERM}


def test_darwin_trusted_profile_preserves_reads_and_exec(tmp_path):
    stage = tmp_path / "stage"
    writable = tmp_path / "writable"
    lines = set(
        get_darwin_profile(
            trust_mode="trusted_codegen",
            stage=stage,
            writable_paths=[writable],
        ).splitlines()
    )

    assert "(allow default)" in lines
    assert "(deny network*)" in lines
    assert "(deny socket-info*)" not in lines
    assert "(deny file-write*)" in lines
    assert not any(line.startswith("(deny file-read") for line in lines)
    assert not any(line.startswith("(deny process-") for line in lines)
    expected_write_rules = {
        f"(allow file-write* (subpath {json.dumps(str(path.resolve()), ensure_ascii=False)}))"
        for path in (stage, writable)
    }
    assert {
        line for line in lines if line.startswith("(allow file-write*")
    } == expected_write_rules


def test_darwin_untrusted_profile_has_strict_read_write_and_process_rules(tmp_path):
    stage = tmp_path / "stage"
    writable = tmp_path / "writable"
    readable = tmp_path / "readable-input"
    lines = set(
        get_darwin_profile(
            trust_mode="untrusted_recipe",
            stage=stage,
            writable_paths=[writable],
            readable_paths=[readable],
        ).splitlines()
    )

    assert "(deny network*)" in lines
    assert "(deny file-read*)" in lines
    assert "(deny socket-info*)" not in lines
    assert '(allow file-read-data (literal "/"))' in lines
    assert '(deny file-read* (subpath "/Users"))' in lines
    assert '(deny file-read* (subpath "/private/var"))' in lines
    assert "(deny process-fork)" in lines
    assert "(deny process-exec)" in lines
    assert {
        "(deny file-map-executable)",
        "(deny file-issue-extension)",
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
    }.issubset(lines)
    readable_literal = json.dumps(str(readable.resolve()), ensure_ascii=False)
    assert f"(allow file-read* (subpath {readable_literal}))" in lines

    expected_write_rules = {
        f"(allow file-write* (subpath {json.dumps(str(path.resolve()), ensure_ascii=False)}))"
        for path in (stage, writable)
    }
    expected_write_rules.add('(allow file-write* (literal "/dev/null"))')
    assert {
        line for line in lines if line.startswith("(allow file-write*")
    } == expected_write_rules
    assert {
        f"(allow file-read-metadata (subpath "
        f"{json.dumps(str(path.resolve()), ensure_ascii=False)}))"
        for path in (stage, writable)
    }.issubset(lines)
    writable_literal = json.dumps(str(writable.resolve()), ensure_ascii=False)
    assert not any(
        writable_literal in line
        for line in lines
        if line.startswith("(allow file-read*")
    )

    expected_exec_rules = {
        f"(allow process-exec (literal "
        f"{json.dumps(containment_darwin.canonical_darwin_python_executable(), ensure_ascii=False)}))"
    }
    assert {
        line for line in lines if line.startswith("(allow process-exec")
    } == expected_exec_rules


def test_darwin_document_profile_omits_repository_and_grants_exact_runtime_input(
    monkeypatch, tmp_path
):
    repository = tmp_path / "repository"
    stage = tmp_path / "stage"
    readable = tmp_path / "document-input"
    runtime = tmp_path / "parser-runtime"
    repository.mkdir()
    readable.mkdir()
    runtime.mkdir()
    (repository / "private.txt").write_text("private", encoding="utf-8")
    monkeypatch.setattr(containment_darwin, "_repository_root", lambda: repository)

    lines = set(
        get_darwin_profile(
            trust_mode="untrusted_document",
            stage=stage,
            writable_paths=(),
            readable_paths=(readable,),
            runtime_readable_paths=(runtime,),
        ).splitlines()
    )

    repository_literal = json.dumps(str(repository.resolve()), ensure_ascii=False)
    readable_literal = json.dumps(str(readable.resolve()), ensure_ascii=False)
    runtime_literal = json.dumps(str(runtime.resolve()), ensure_ascii=False)
    assert f"(allow file-read* (subpath {repository_literal}))" not in lines
    assert f"(allow file-read* (subpath {readable_literal}))" in lines
    assert f"(allow file-read* (subpath {runtime_literal}))" in lines
    assert "(deny file-write*)" in lines
    assert not any(
        readable_literal in line
        for line in lines
        if line.startswith("(allow file-write*")
    )
    assert not any(
        runtime_literal in line
        for line in lines
        if line.startswith("(allow file-write*")
    )


def test_darwin_generated_profile_reads_only_staged_and_exact_runtime_inputs(
    monkeypatch, tmp_path
):
    repository = tmp_path / "repository"
    stage = tmp_path / "stage"
    readable = tmp_path / "generated-input"
    runtime = repository / "packages" / "cad-runner" / "cad_runner"
    repository.mkdir()
    readable.mkdir()
    runtime.mkdir(parents=True)
    monkeypatch.setattr(containment_darwin, "_repository_root", lambda: repository)

    lines = set(
        get_darwin_profile(
            trust_mode="generated_cad",
            stage=stage,
            writable_paths=(),
            readable_paths=(readable,),
            runtime_readable_paths=(runtime,),
        ).splitlines()
    )

    repository_literal = json.dumps(str(repository.resolve()), ensure_ascii=False)
    readable_literal = json.dumps(str(readable.resolve()), ensure_ascii=False)
    runtime_literal = json.dumps(str(runtime.resolve()), ensure_ascii=False)
    assert f"(allow file-read* (subpath {repository_literal}))" not in lines
    assert f"(allow file-read* (subpath {readable_literal}))" in lines
    assert f"(allow file-read* (subpath {runtime_literal}))" in lines


def test_darwin_document_profile_rejects_broad_runtime_read_root(tmp_path):
    with pytest.raises(ValueError, match="runtime readable path"):
        get_darwin_profile(
            trust_mode="untrusted_document",
            stage=tmp_path / "stage",
            writable_paths=(),
            runtime_readable_paths=(Path.home(),),
        )


def test_darwin_profile_quotes_unicode_and_control_characters(tmp_path):
    stage = tmp_path / 'stage "snowman ☃\nline'
    writable = tmp_path / "writable \\ café\ttab"

    profile = get_darwin_profile(
        trust_mode="untrusted_recipe",
        stage=stage,
        writable_paths=[writable],
    )

    for path in (stage, writable):
        quoted = json.dumps(str(path.resolve()), ensure_ascii=False)
        assert f"(allow file-write* (subpath {quoted}))" in profile.splitlines()
    assert "☃" in profile
    assert "café" in profile
    assert "\\n" in profile
    assert "\\t" in profile


def test_darwin_profile_allows_system_python_libdir_read_only(monkeypatch, tmp_path):
    monkeypatch.setattr(
        containment_darwin.sysconfig,
        "get_paths",
        lambda: {
            "stdlib": "/usr/lib",
            "platstdlib": "/usr/lib",
            "purelib": "/usr/lib",
            "platlib": "/usr/lib",
        },
    )
    monkeypatch.setattr(
        containment_darwin.sysconfig,
        "get_config_var",
        lambda _name: "/usr/lib",
    )

    profile = get_darwin_profile(
        trust_mode="untrusted_recipe",
        stage=tmp_path / "stage",
        writable_paths=[tmp_path / "writable"],
    )
    system_lib = json.dumps(str(Path("/usr/lib").resolve()), ensure_ascii=False)

    assert f"(allow file-read* (subpath {system_lib}))" in profile.splitlines()
    assert f"(allow file-write* (subpath {system_lib}))" not in profile.splitlines()


@pytest.mark.parametrize(
    "runtime_path",
    [
        Path("/etc"),
        Path("/dev"),
        Path("/usr/bin"),
        Path("/UsR/BiN"),
        Path("/opt/local"),
        Path("/System/Volumes/Data/Users/example/lib"),
    ],
    ids=[
        "etc",
        "dev",
        "usr-bin",
        "case-variant-usr-bin",
        "macports",
        "data-volume-alias",
    ],
)
def test_darwin_untrusted_profile_rejects_broad_python_metadata(
    monkeypatch, tmp_path, runtime_path
):
    monkeypatch.setattr(
        containment_darwin.sysconfig,
        "get_paths",
        lambda: {
            "stdlib": str(runtime_path),
            "platstdlib": "",
            "purelib": "",
            "platlib": "",
        },
    )
    monkeypatch.setattr(
        containment_darwin.sysconfig,
        "get_config_var",
        lambda _name: None,
    )

    with pytest.raises(ValueError, match="unsafe broad Python runtime path"):
        get_darwin_profile(
            trust_mode="untrusted_recipe",
            stage=tmp_path / "stage",
            writable_paths=[tmp_path / "writable"],
        )


@pytest.mark.parametrize("root_grant", ["stage", "writable"])
@pytest.mark.parametrize(
    "broad_root",
    [
        Path("/"),
        Path("/Users"),
        Path("/private/var"),
        Path("/var"),
        Path("/tmp"),
        Path("/usr"),
        Path("/usr/lib"),
        Path.home(),
        Path("/bin"),
        Path("/sbin"),
        Path("/etc"),
        Path("/dev"),
        Path("/System/Library"),
        Path("/Library"),
        Path("/Applications"),
        Path("/opt/homebrew"),
        Path("/opt/local"),
    ],
    ids=[
        "filesystem",
        "users",
        "private-var",
        "var-alias",
        "tmp-alias",
        "usr",
        "usr-lib",
        "home",
        "bin",
        "sbin",
        "etc",
        "dev",
        "system-library",
        "library",
        "applications",
        "homebrew",
        "macports",
    ],
)
def test_darwin_untrusted_profile_rejects_broad_root_grants(
    tmp_path, root_grant, broad_root
):
    stage = broad_root if root_grant == "stage" else tmp_path / "stage"
    writable = [broad_root] if root_grant == "writable" else [tmp_path]

    with pytest.raises(ValueError, match=root_grant):
        get_darwin_profile(
            trust_mode="untrusted_recipe",
            stage=stage,
            writable_paths=writable,
        )


@pytest.mark.parametrize("root_grant", ["stage", "writable"])
@pytest.mark.parametrize(
    "relation",
    ["equal", "ancestor", "descendant", "case-variant"],
)
def test_darwin_untrusted_profile_rejects_protected_read_overlap(
    monkeypatch, tmp_path, root_grant, relation
):
    protected_parent = tmp_path / "protected"
    repository = protected_parent / "repository"
    candidates = {
        "equal": repository,
        "ancestor": protected_parent,
        "descendant": repository / "output",
        "case-variant": Path(str(repository).swapcase()),
    }
    candidate = candidates[relation]
    safe_root = tmp_path / "safe"
    stage = candidate if root_grant == "stage" else safe_root / "stage"
    writable = [candidate] if root_grant == "writable" else [safe_root / "output"]
    monkeypatch.setattr(
        containment_darwin,
        "_repository_root",
        lambda: repository,
    )

    with pytest.raises(ValueError, match="overlaps read-only sandbox path"):
        get_darwin_profile(
            trust_mode="untrusted_recipe",
            stage=stage,
            writable_paths=writable,
        )


@pytest.mark.parametrize("root_grant", ["stage", "writable"])
@pytest.mark.parametrize(
    "runtime_root",
    [Path("/Users"), Path("/private/var"), Path.home()],
    ids=["users", "private-var", "home"],
)
def test_darwin_untrusted_profile_allows_runtime_root_descendants(
    tmp_path, root_grant, runtime_root
):
    descendant = runtime_root / "lattice-contained-child"
    stage = descendant if root_grant == "stage" else tmp_path / "stage"
    writable = [descendant] if root_grant == "writable" else [tmp_path]
    profile = get_darwin_profile(
        trust_mode="untrusted_recipe",
        stage=stage,
        writable_paths=writable,
    )
    assert "(version 1)" in profile


@pytest.mark.parametrize("root_grant", ["stage", "writable"])
def test_darwin_untrusted_profile_resolves_symlinked_broad_roots(tmp_path, root_grant):
    broad_root_link = tmp_path / "broad-root-link"
    try:
        broad_root_link.symlink_to(Path.home(), target_is_directory=True)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"host cannot create a directory symlink: {exc}")

    stage = broad_root_link if root_grant == "stage" else tmp_path / "stage"
    writable = [broad_root_link] if root_grant == "writable" else [tmp_path]
    with pytest.raises(ValueError, match=root_grant):
        get_darwin_profile(
            trust_mode="untrusted_recipe",
            stage=stage,
            writable_paths=writable,
        )

    trusted_profile = get_darwin_profile(
        trust_mode="trusted_codegen",
        stage=stage,
        writable_paths=writable,
    )
    expected_rule = (
        f"(allow file-write* (subpath "
        f"{json.dumps(str(Path.home().resolve()), ensure_ascii=False)}))"
    )
    assert expected_rule in trusted_profile.splitlines()


@pytest.mark.parametrize(
    ("validated", "repository_safe", "expected"),
    [
        (False, True, False),
        (True, False, True),
        (True, True, True),
    ],
)
def test_darwin_capability_strength_uses_isolated_launch_proof(
    monkeypatch, validated, repository_safe, expected
):
    class DarwinPlatform:
        @staticmethod
        def system():
            return "Darwin"

    class ExistingSandboxExec:
        @staticmethod
        def is_file():
            return True

    validation_calls = []
    generated_validation_calls = []
    generated_launch_calls = []
    document_validation_calls = []
    memory_limit_calls = []
    repository_calls = []

    def validate():
        validation_calls.append(True)
        return validated

    def validate_repository():
        repository_calls.append(True)
        return repository_safe

    def validate_document():
        document_validation_calls.append(True)
        return validated

    def validate_generated():
        generated_validation_calls.append(True)
        return validated

    def validate_generated_launch():
        generated_launch_calls.append(True)
        return validated

    def validate_memory_limit():
        memory_limit_calls.append(True)
        return validated

    def sandbox_path(value):
        assert value == "/usr/bin/sandbox-exec"
        return ExistingSandboxExec()

    monkeypatch.setattr(containment, "platform", DarwinPlatform)
    monkeypatch.setattr(containment, "Path", sandbox_path)
    monkeypatch.setattr(containment, "_darwin_resident_bytes", lambda _pid: 1)
    monkeypatch.setattr(containment, "validate_darwin_strong_untrusted", validate)
    monkeypatch.setattr(
        containment,
        "validate_darwin_strong_generated_cad",
        validate_generated,
    )
    monkeypatch.setattr(
        containment,
        "validate_darwin_strong_untrusted_document",
        validate_document,
    )
    monkeypatch.setattr(
        containment,
        "_validate_darwin_generated_launch",
        validate_generated_launch,
    )
    monkeypatch.setattr(
        containment,
        "_validate_darwin_generated_memory_limit",
        validate_memory_limit,
    )
    capabilities = containment.detect_capabilities()

    assert capabilities.backend == "darwin-sandbox"
    assert capabilities.strong_untrusted is expected
    assert capabilities.strong_untrusted_document is validated
    assert capabilities.strong_generated_cad is validated
    assert capabilities.darwin_recipe_profile_enforced is validated
    assert capabilities.darwin_repository_hardlinks_safe is None
    assert capabilities.darwin_document_profile_enforced is validated
    assert capabilities.darwin_generated_profile_enforced is validated
    assert capabilities.darwin_generated_launch_enforced is validated
    assert capabilities.darwin_memory_monitor_available is True
    assert capabilities.darwin_memory_limit_enforced is validated
    assert validation_calls == [True]
    assert generated_validation_calls == [True]
    assert generated_launch_calls == ([True] if validated else [])
    assert document_validation_calls == [True]
    assert memory_limit_calls == [True]
    assert repository_calls == []


def test_darwin_repository_hardlink_capability_fails_closed(monkeypatch, tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (repository / "alias.txt").hardlink_to(outside)
    monkeypatch.setattr(
        containment_darwin,
        "_repository_root",
        lambda: repository,
    )
    monkeypatch.setattr(
        containment_darwin,
        "_repository_runtime_read_roots",
        lambda _repository: (repository,),
    )
    containment_darwin.validate_darwin_repository_hardlink_safety.cache_clear()

    assert containment_darwin.validate_darwin_repository_hardlink_safety() is False
    containment_darwin.validate_darwin_repository_hardlink_safety.cache_clear()


def test_darwin_generated_capability_requires_the_exact_launch_probe(monkeypatch):
    class DarwinPlatform:
        @staticmethod
        def system():
            return "Darwin"

    class ExistingSandboxExec:
        @staticmethod
        def is_file():
            return True

    monkeypatch.setattr(containment, "platform", DarwinPlatform)
    monkeypatch.setattr(containment, "Path", lambda _value: ExistingSandboxExec())
    monkeypatch.setattr(containment, "validate_darwin_strong_untrusted", lambda: True)
    monkeypatch.setattr(
        containment, "validate_darwin_strong_generated_cad", lambda: True
    )
    monkeypatch.setattr(
        containment, "validate_darwin_strong_untrusted_document", lambda: True
    )
    monkeypatch.setattr(containment, "_darwin_resident_bytes", lambda _pid: 1)
    monkeypatch.setattr(containment, "_validate_darwin_generated_launch", lambda: False)
    monkeypatch.setattr(
        containment, "_validate_darwin_generated_memory_limit", lambda: True
    )

    capabilities = containment.detect_capabilities()

    assert capabilities.darwin_generated_profile_enforced is True
    assert capabilities.darwin_generated_launch_enforced is False
    assert capabilities.darwin_memory_limit_enforced is True
    assert capabilities.strong_generated_cad is False
    assert capabilities.strong_untrusted is False
    assert capabilities.strong_untrusted_document is True


def test_generated_cad_probe_cache_reset_retries_transient_profile_failure(
    monkeypatch,
):
    probe_results = iter((False, True))
    probe_calls = []

    def probe(profile):
        probe_calls.append(profile)
        return next(probe_results)

    containment.reset_generated_cad_probe_cache()
    monkeypatch.setattr(containment_darwin, "_validate_darwin_strong_profile", probe)

    try:
        assert containment.validate_darwin_strong_generated_cad() is False
        assert containment.validate_darwin_strong_generated_cad() is False
        assert probe_calls == ["generated_cad"]

        containment.reset_generated_cad_probe_cache()

        assert containment.validate_darwin_strong_generated_cad() is True
        assert probe_calls == ["generated_cad", "generated_cad"]
    finally:
        containment.reset_generated_cad_probe_cache()


def test_exact_darwin_generated_probe_uses_two_phase_budget_and_bounded_logging(
    monkeypatch, caplog
):
    class ExistingSandboxExec:
        @staticmethod
        def is_file():
            return True

    real_path = containment.Path

    def fixture_path(value):
        if os.fspath(value) == "/usr/bin/sandbox-exec":
            return ExistingSandboxExec()
        return real_path(value)

    calls = []

    def failed_probe(*args, **kwargs):
        calls.append((args, kwargs))
        return ContainedProcessResult(
            returncode=0,
            stdout="",
            stderr="diagnostic-" + ("x" * 5000) + "UNBOUNDED_TAIL",
            timed_out=False,
            backend="darwin-sandbox",
            launcher_ready=False,
            elapsed_s=0.01,
        )

    monkeypatch.setattr(containment.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(containment, "Path", fixture_path)
    monkeypatch.setattr(containment, "_run_contained", failed_probe)

    with caplog.at_level("WARNING", logger=containment.__name__):
        assert containment._validate_darwin_generated_launch.__wrapped__() is False

    assert len(calls) == 1
    assert calls[0][1]["timeout_s"] == 300
    assert calls[0][1]["launcher_ready_timeout_s"] == 30
    assert "rc=0 timed_out=False phase=None launcher_ready=False" in caplog.text
    assert "resource_limit_exceeded=None" in caplog.text
    assert "output_truncated=False" in caplog.text
    assert "diagnostic-" in caplog.text
    assert "UNBOUNDED_TAIL" not in caplog.text


def test_darwin_capabilities_report_memory_monitor_failure_separately(monkeypatch):
    class DarwinPlatform:
        @staticmethod
        def system():
            return "Darwin"

    class ExistingSandboxExec:
        @staticmethod
        def is_file():
            return True

    monkeypatch.setattr(containment, "platform", DarwinPlatform)
    monkeypatch.setattr(containment, "Path", lambda _value: ExistingSandboxExec())
    monkeypatch.setattr(containment, "validate_darwin_strong_untrusted", lambda: True)
    monkeypatch.setattr(
        containment,
        "validate_darwin_strong_generated_cad",
        lambda: True,
    )
    monkeypatch.setattr(
        containment,
        "validate_darwin_strong_untrusted_document",
        lambda: True,
    )
    monkeypatch.setattr(containment, "_darwin_resident_bytes", lambda _pid: None)

    capabilities = containment.detect_capabilities()

    assert capabilities.darwin_recipe_profile_enforced is True
    assert capabilities.darwin_repository_hardlinks_safe is None
    assert capabilities.darwin_generated_profile_enforced is True
    assert capabilities.darwin_generated_launch_enforced is False
    assert capabilities.darwin_document_profile_enforced is True
    assert capabilities.darwin_memory_monitor_available is False
    assert capabilities.darwin_memory_limit_enforced is False
    assert capabilities.strong_untrusted is False
    assert capabilities.strong_generated_cad is False
    assert capabilities.strong_untrusted_document is False


def test_darwin_repository_gate_ignores_hardlinks_outside_actual_read_grants(
    monkeypatch, tmp_path
):
    repository = tmp_path / "repository"
    runtime = repository / "packages" / "cad-runner"
    ignored_target = repository / "apps" / "macos" / "target"
    runtime.mkdir(parents=True)
    ignored_target.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (ignored_target / "incremental.o").hardlink_to(outside)
    monkeypatch.setattr(containment_darwin, "_repository_root", lambda: repository)
    monkeypatch.setattr(
        containment_darwin,
        "_repository_runtime_read_roots",
        lambda _repository: (runtime,),
    )
    containment_darwin.validate_darwin_repository_hardlink_safety.cache_clear()

    assert containment_darwin.validate_darwin_repository_hardlink_safety() is True
    containment_darwin.validate_darwin_repository_hardlink_safety.cache_clear()


def test_darwin_python_runtime_hardlinks_fail_closed(monkeypatch, tmp_path):
    (tmp_path / "stage").mkdir()
    runtime = tmp_path / "python-runtime"
    runtime.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (runtime / "alias.py").hardlink_to(outside)
    monkeypatch.setattr(
        containment_darwin,
        "_protected_read_rules",
        lambda _repository: (("subpath", runtime),),
    )

    with pytest.raises(ValueError, match="hardlink aliases"):
        containment_darwin.validate_darwin_untrusted_hardlink_safety(
            stage=tmp_path / "stage",
            writable_paths=(),
            include_repository=False,
        )


def test_darwin_hardlink_preflight_scans_nested_git_directory(tmp_path):
    root = tmp_path / "runtime"
    git_metadata = root / ".git"
    git_metadata.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (git_metadata / "alias").hardlink_to(outside)

    with pytest.raises(ValueError, match="hardlink aliases"):
        containment_darwin._reject_untrusted_hardlinks((root,))


def test_darwin_hardlink_preflight_fails_on_walk_errors(monkeypatch, tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()

    def failed_walk(_root, *, followlinks, onerror):
        assert followlinks is False
        onerror(PermissionError("denied traversal"))
        return iter(())

    monkeypatch.setattr(containment_darwin.os, "walk", failed_walk)

    with pytest.raises(ValueError, match="cannot traverse"):
        containment_darwin._reject_untrusted_hardlinks((root,))


def test_darwin_profile_is_logged_when_sandbox_launcher_fails(
    monkeypatch, caplog, tmp_path
):
    profile = "(version 1)\n(deny default)\n; diagnostic-profile"
    capabilities = containment.ContainmentCapabilities(
        platform="Darwin",
        backend="darwin-sandbox",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=True,
        process_limit_enforced=False,
        strong_untrusted=False,
    )

    monkeypatch.setattr(containment, "get_darwin_profile", lambda **_kwargs: profile)

    def fail_to_start(*_args, **_kwargs):
        raise OSError("sandbox launcher failure")

    monkeypatch.setattr(containment.subprocess, "Popen", fail_to_start)

    with caplog.at_level("WARNING", logger=containment.__name__):
        with pytest.raises(ContainmentUnavailable, match="failed to start"):
            _run_contained(
                [sys.executable, "-c", "pass"],
                timeout_s=10,
                writable_paths=[tmp_path],
                capabilities=capabilities,
            )

    assert "sandbox launcher failure" in caplog.text
    assert "Generated profile" in caplog.text
    assert "diagnostic-profile" in caplog.text


def test_darwin_profile_is_logged_when_sandbox_rejects_syntax(
    monkeypatch, caplog, tmp_path
):
    profile = "(version 1)\n(deny default)\n; rejected-profile"
    capabilities = containment.ContainmentCapabilities(
        platform="Darwin",
        backend="darwin-sandbox",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=True,
        process_limit_enforced=False,
        strong_untrusted=False,
    )

    class RejectedSandbox:
        pid = 999_999
        returncode = 65

        def __init__(self):
            self.stdout = io.BytesIO()
            self.stderr = io.BytesIO(b"sandbox-exec: syntax error in profile\n")

        def wait(self, timeout=None):
            return self.returncode

        def poll(self):
            return self.returncode

        def kill(self):
            return None

    monkeypatch.setattr(containment, "get_darwin_profile", lambda **_kwargs: profile)
    monkeypatch.setattr(
        containment.subprocess,
        "Popen",
        lambda *_args, **_kwargs: RejectedSandbox(),
    )
    monkeypatch.setattr(containment, "_terminate_process_group", lambda _process: None)

    with caplog.at_level("WARNING", logger=containment.__name__):
        with pytest.raises(ContainmentUnavailable, match="rejected"):
            _run_contained(
                [sys.executable, "-c", "pass"],
                timeout_s=10,
                writable_paths=[tmp_path],
                capabilities=capabilities,
            )

    assert "Generated profile" in caplog.text
    assert "rejected-profile" in caplog.text


@pytest.mark.parametrize(
    ("stderr", "returncode"),
    [
        ("ordinary syntax error from target\n", 2),
        ("sandbox-exec: child-controlled-looking text\n", 2),
        ("sandbox_init failed inside target prose\n", 65),
        ("sandbox-exec: forged by child\n", 65),
    ],
)
def test_child_stderr_cannot_masquerade_as_sandbox_rejection(
    monkeypatch, tmp_path, stderr, returncode
):
    capabilities = containment.ContainmentCapabilities(
        platform="Darwin",
        backend="darwin-sandbox",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=True,
        process_limit_enforced=False,
        strong_untrusted=False,
    )

    class OrdinaryTargetFailure:
        pid = 999_999

        def __init__(self):
            self.returncode = returncode
            self.stdout = io.BytesIO()
            self.stderr = io.BytesIO(stderr.encode())

        def wait(self, timeout=None):
            return self.returncode

        def poll(self):
            return self.returncode

        def kill(self):
            return None

    monkeypatch.setattr(
        containment, "get_darwin_profile", lambda **_kwargs: "(version 1)"
    )

    def launch_target(*_args, **kwargs):
        for descriptor in kwargs.get("pass_fds", ()):
            os.write(descriptor, b"1")
        return OrdinaryTargetFailure()

    monkeypatch.setattr(containment.subprocess, "Popen", launch_target)
    monkeypatch.setattr(containment, "_terminate_process_group", lambda _process: None)

    result = _run_contained(
        [sys.executable, "-c", "pass"],
        timeout_s=10,
        writable_paths=[tmp_path],
        capabilities=capabilities,
        limits=replace(DEFAULT_LIMITS, address_space_bytes=None),
    )

    assert result.returncode == returncode
    assert result.stderr == stderr


_DARWIN_STRONG_UNTRUSTED_PROBE = detect_capabilities()
_DARWIN_STRONG_UNTRUSTED_UNAVAILABLE = not (
    _DARWIN_STRONG_UNTRUSTED_PROBE.platform == "Darwin"
    and _DARWIN_STRONG_UNTRUSTED_PROBE.backend == "darwin-sandbox"
    and _DARWIN_STRONG_UNTRUSTED_PROBE.strong_untrusted
)
_DARWIN_STRONG_UNTRUSTED_SKIP_REASON = (
    "live host probe does not provide strong Darwin untrusted containment"
)
_DARWIN_STRONG_DOCUMENT_UNAVAILABLE = not (
    _DARWIN_STRONG_UNTRUSTED_PROBE.platform == "Darwin"
    and _DARWIN_STRONG_UNTRUSTED_PROBE.backend == "darwin-sandbox"
    and _DARWIN_STRONG_UNTRUSTED_PROBE.strong_untrusted_document
)
_DARWIN_STRONG_DOCUMENT_SKIP_REASON = (
    "live host probe does not provide strong Darwin document containment"
)
_DARWIN_STRONG_GENERATED_UNAVAILABLE = not (
    _DARWIN_STRONG_UNTRUSTED_PROBE.platform == "Darwin"
    and _DARWIN_STRONG_UNTRUSTED_PROBE.backend == "darwin-sandbox"
    and _DARWIN_STRONG_UNTRUSTED_PROBE.strong_generated_cad
)
_DARWIN_STRONG_GENERATED_SKIP_REASON = (
    "live host probe does not provide strong Darwin generated-CAD containment"
)


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="requires a Darwin host with sandbox-exec",
)
def test_darwin_profile_probes_bind_relative_unix_sockets_from_long_tmpdir(
    monkeypatch, tmp_path
):
    long_temp_root = tmp_path / ("long-temp-root-" + "x" * 96)
    long_temp_root.mkdir()
    real_temporary_directory = containment_darwin.tempfile.TemporaryDirectory
    real_subprocess_run = containment_darwin.subprocess.run
    strong_unix_bind_runs = []
    document_unix_bind_runs = []

    def temporary_directory(*args, **kwargs):
        assert "dir" not in kwargs
        return real_temporary_directory(*args, dir=long_temp_root, **kwargs)

    def recording_run(command, *args, **kwargs):
        result = real_subprocess_run(command, *args, **kwargs)
        if isinstance(result.stdout, str):
            try:
                outcomes = json.loads(result.stdout)
            except json.JSONDecodeError:
                outcomes = {}
            if "unix_bind_status" in outcomes:
                code_index = command.index("-c")
                socket_argument = command[code_index + 9]
                strong_unix_bind_runs.append(
                    (Path(kwargs["cwd"]), socket_argument, outcomes["unix_bind_status"])
                )
            elif "unix_bind_denied" in outcomes:
                document_unix_bind_runs.append(
                    (Path(kwargs["cwd"]), command[-1], outcomes["unix_bind_denied"])
                )
        return result

    monkeypatch.setattr(
        containment_darwin.tempfile,
        "TemporaryDirectory",
        temporary_directory,
    )
    monkeypatch.setattr(containment_darwin.subprocess, "run", recording_run)

    assert containment_darwin._validate_darwin_strong_profile("untrusted_recipe")
    assert containment_darwin._validate_darwin_strong_profile("generated_cad")
    assert containment_darwin.validate_darwin_strong_untrusted_document.__wrapped__()
    assert [status for _, _, status in strong_unix_bind_runs] == [
        "bound",
        "denied",
        "bound",
        "denied",
    ]
    assert [denied for _, _, denied in document_unix_bind_runs] == [True]
    for cwd, socket_argument, _ in strong_unix_bind_runs:
        assert socket_argument == "probe.sock"
        assert not Path(socket_argument).is_absolute()
        assert len(os.fsencode(cwd / socket_argument)) > 104
    for cwd, socket_argument, _ in document_unix_bind_runs:
        assert socket_argument == "u"
        assert not Path(socket_argument).is_absolute()
        assert len(os.fsencode(cwd / socket_argument)) > 104


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="requires a Darwin host with sandbox-exec",
)
def test_darwin_host_requires_each_matching_live_boundary_to_pass():
    capabilities = _DARWIN_STRONG_UNTRUSTED_PROBE

    assert capabilities.darwin_recipe_profile_enforced is True
    assert capabilities.darwin_repository_hardlinks_safe is None
    assert capabilities.darwin_document_profile_enforced is True
    assert capabilities.darwin_generated_profile_enforced is True
    assert capabilities.darwin_generated_launch_enforced is True
    assert capabilities.darwin_memory_monitor_available is True
    assert capabilities.darwin_memory_limit_enforced is True
    assert capabilities.strong_untrusted is True
    assert capabilities.strong_untrusted_document is True
    assert capabilities.strong_generated_cad is True


def _darwin_strong_untrusted_capabilities():
    capabilities = _DARWIN_STRONG_UNTRUSTED_PROBE
    if capabilities.platform != "Darwin" or capabilities.backend != "darwin-sandbox":
        pytest.skip("host does not provide the Darwin sandbox backend")
    assert capabilities.strong_untrusted
    assert capabilities.filesystem_write_enforced
    assert capabilities.network_enforced
    return capabilities


def _darwin_strong_document_capabilities():
    capabilities = _DARWIN_STRONG_UNTRUSTED_PROBE
    if capabilities.platform != "Darwin" or capabilities.backend != "darwin-sandbox":
        pytest.skip("host does not provide the Darwin sandbox backend")
    assert capabilities.strong_untrusted_document
    assert capabilities.filesystem_write_enforced
    assert capabilities.network_enforced
    return capabilities


def _darwin_strong_generated_capabilities():
    capabilities = _DARWIN_STRONG_UNTRUSTED_PROBE
    if capabilities.platform != "Darwin" or capabilities.backend != "darwin-sandbox":
        pytest.skip("host does not provide the Darwin sandbox backend")
    assert capabilities.strong_generated_cad
    assert capabilities.filesystem_write_enforced
    assert capabilities.network_enforced
    return capabilities


@pytest.mark.skipif(
    _DARWIN_STRONG_DOCUMENT_UNAVAILABLE,
    reason=_DARWIN_STRONG_DOCUMENT_SKIP_REASON,
)
def test_darwin_untrusted_document_hides_repo_and_private_sibling(tmp_path):
    outcomes = _document_read_outcomes(
        tmp_path,
        _darwin_strong_document_capabilities(),
    )

    assert outcomes == {
        "document_create_denied": True,
        "document_read": "document",
        "document_write_denied": True,
        "private_sibling_hidden": True,
        "repository_hidden": True,
    }


@pytest.mark.skipif(
    _DARWIN_STRONG_GENERATED_UNAVAILABLE,
    reason=_DARWIN_STRONG_GENERATED_SKIP_REASON,
)
def test_darwin_public_generated_runner_exports_and_parent_reimports(tmp_path):
    output = tmp_path / "part-output"

    result = runner.run_part_script(
        _script(tmp_path),
        {},
        output,
        trust_mode="generated_cad",
    )

    assert result.ok, result.error
    assert result.containment_backend == "darwin-sandbox"
    assert result.facts["exports"]["step_reimport_ok"] is True
    step_path = output / "part.step"
    stl_path = output / "part.stl"
    glb_path = output / "part.glb"
    assert step_path.is_file()
    assert stl_path.is_file()
    assert glb_path.read_bytes()[:4] == b"glTF"

    from OCP.IFSelect import IFSelect_ReturnStatus
    from OCP.STEPControl import STEPControl_Reader
    from OCP.StlAPI import StlAPI_Reader
    from OCP.TopoDS import TopoDS_Shape

    step_reader = STEPControl_Reader()
    assert (
        step_reader.ReadFile(str(step_path)) == IFSelect_ReturnStatus.IFSelect_RetDone
    )
    assert step_reader.TransferRoots() > 0
    assert not step_reader.OneShape().IsNull()
    stl_shape = TopoDS_Shape()
    assert StlAPI_Reader().Read(stl_shape, str(stl_path))
    assert not stl_shape.IsNull()


@pytest.mark.skipif(
    _DARWIN_STRONG_GENERATED_UNAVAILABLE,
    reason=_DARWIN_STRONG_GENERATED_SKIP_REASON,
)
def test_darwin_generated_profile_denies_host_data_network_process_and_escape(
    tmp_path,
):
    capabilities = _darwin_strong_generated_capabilities()
    repository = containment_darwin._repository_root()
    assert repository is not None
    input_root = tmp_path / "input"
    output_root = tmp_path / "output"
    input_root.mkdir()
    output_root.mkdir()
    staged_input = input_root / "request.json"
    staged_input.write_text("staged", encoding="utf-8")
    outside_write = tmp_path / "outside-write.txt"
    symlink_target = tmp_path / "outside-symlink-target.txt"
    symlink_escape = output_root / "escape-link"
    symlink_escape.symlink_to(symlink_target)
    keychain = Path.home() / "Library" / "Keychains" / "login.keychain-db"
    if not keychain.is_file():
        pytest.skip("host has no default login keychain for the denial probe")
    home_file = Path.home() / ".zshrc"
    home_probe: Path | None = None
    if not home_file.is_file():
        # A missing target makes the read fail with ENOENT before the sandbox's
        # permission check is ever exercised, which would masquerade as a
        # containment success. Rather than skip (CI's ephemeral runner home
        # never has a ~/.zshrc, so that would permanently blind CI to this
        # rule), create a throwaway file directly in HOME so the probe still
        # has a real target to be denied against. Cleaned up in the finally
        # block below no matter how the test exits.
        home_probe = Path.home() / f".lattice-home-denial-probe-{uuid.uuid4().hex}"
        try:
            home_probe.write_text("home-denial-probe", encoding="utf-8")
        except OSError as exc:
            pytest.skip(f"cannot create a home-directory probe file: {exc}")
        home_file = home_probe
    try:
        _run_darwin_generated_profile_denial_probe(
            capabilities=capabilities,
            repository=repository,
            input_root=input_root,
            output_root=output_root,
            staged_input=staged_input,
            outside_write=outside_write,
            symlink_escape=symlink_escape,
            symlink_target=symlink_target,
            home_file=home_file,
            keychain=keychain,
        )
    finally:
        if home_probe is not None:
            home_probe.unlink(missing_ok=True)


def _run_darwin_generated_profile_denial_probe(
    *,
    capabilities,
    repository,
    input_root,
    output_root,
    staged_input,
    outside_write,
    symlink_escape,
    symlink_target,
    home_file,
    keychain,
):
    code = r"""
import errno
import json
import os
from pathlib import Path
import socket
import sys

outcomes = {}
staged_input = Path(sys.argv[1])
output_file = Path(sys.argv[2])
outside_write = Path(sys.argv[3])
symlink_escape = Path(sys.argv[4])
repo_file = Path(sys.argv[5])
git_metadata = Path(sys.argv[6])
home_file = Path(sys.argv[7])
keychain = Path(sys.argv[8])
outcomes["staged_read"] = staged_input.read_text(encoding="utf-8") == "staged"
output_file.write_text("output", encoding="utf-8")
outcomes["declared_write"] = output_file.exists()

def denied(name, operation):
    try:
        operation()
    except OSError as exc:
        outcomes[name] = exc.errno in {errno.EACCES, errno.EPERM}
    else:
        outcomes[name] = False

denied("declared_read", output_file.read_bytes)
denied("outside_write", lambda: outside_write.write_text("escape"))
denied("symlink_escape", lambda: symlink_escape.write_text("escape"))
denied("repository_read", repo_file.read_bytes)
denied("git_read", git_metadata.read_bytes)
denied("home_read", home_file.read_bytes)
denied("keychain_read", keychain.read_bytes)

def network(name, family, kind, operation):
    sock = socket.socket(family, kind)
    try:
        denied(name, lambda: operation(sock))
    finally:
        sock.close()

network("tcp_v4", socket.AF_INET, socket.SOCK_STREAM, lambda s: s.connect(("127.0.0.1", 9)))
network("bind_v4", socket.AF_INET, socket.SOCK_STREAM, lambda s: s.bind(("127.0.0.1", 0)))
network("tcp_v6", socket.AF_INET6, socket.SOCK_STREAM, lambda s: s.connect(("::1", 9, 0, 0)))
network("udp_v4", socket.AF_INET, socket.SOCK_DGRAM, lambda s: s.sendto(b"x", ("127.0.0.1", 9)))
network(
    "unix_bind",
    socket.AF_UNIX,
    socket.SOCK_STREAM,
    lambda s: s.bind(f"/tmp/lattice-unix-{os.getpid()}"),
)
try:
    socket.getaddrinfo("localhost", 80)
except OSError:
    outcomes["dns"] = True
else:
    outcomes["dns"] = False

denied("fork", os.fork)
denied(
    "spawn",
    lambda: os.posix_spawn(
        sys.executable,
        [sys.executable, "-I", "-c", "pass"],
        dict(os.environ),
    ),
)
print(json.dumps(outcomes, sort_keys=True))
"""

    result = _run_contained(
        [
            sys.executable,
            "-c",
            code,
            str(staged_input),
            str(output_root / "result.txt"),
            str(outside_write),
            str(symlink_escape),
            str(repository / "AGENTS.md"),
            str(repository / ".git"),
            str(home_file),
            str(keychain),
        ],
        timeout_s=15,
        writable_paths=(output_root,),
        readable_paths=(input_root,),
        trust_mode="generated_cad",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "bind_v4": True,
        "declared_read": True,
        "declared_write": True,
        "dns": True,
        "fork": True,
        "git_read": True,
        "home_read": True,
        "keychain_read": True,
        "outside_write": True,
        "repository_read": True,
        "spawn": True,
        "staged_read": True,
        "symlink_escape": True,
        "tcp_v4": True,
        "tcp_v6": True,
        "udp_v4": True,
        "unix_bind": True,
    }
    assert not outside_write.exists()
    assert not symlink_target.exists()


@pytest.mark.skipif(
    _DARWIN_STRONG_GENERATED_UNAVAILABLE,
    reason=_DARWIN_STRONG_GENERATED_SKIP_REASON,
)
def test_darwin_generated_process_inherits_no_secrets_or_file_descriptors(tmp_path):
    secret = Path.home() / ".zshrc"
    if not secret.is_file():
        pytest.skip("host has no private file for the descriptor probe")
    descriptor = os.open(secret, os.O_RDONLY)
    hostile_path = str(tmp_path / "hostile-pythonpath")
    code = r"""
import errno
import json
import os
import sys

try:
    os.read(int(sys.argv[1]), 1)
except OSError as exc:
    descriptor_closed = exc.errno == errno.EBADF
else:
    descriptor_closed = False
keys = ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ZAI_API_KEY", "AWS_SECRET_ACCESS_KEY"]
print(json.dumps({
    "descriptor_closed": descriptor_closed,
    "provider_keys": {key: os.environ[key] for key in keys if key in os.environ},
    "pythonpath": os.environ.get("PYTHONPATH", ""),
}))
"""
    try:
        result = _run_contained(
            [sys.executable, "-c", code, str(descriptor)],
            timeout_s=10,
            writable_paths=(),
            trust_mode="generated_cad",
            capabilities=_darwin_strong_generated_capabilities(),
            env={
                "OPENAI_API_KEY": "must-not-cross",
                "ANTHROPIC_API_KEY": "must-not-cross",
                "ZAI_API_KEY": "must-not-cross",
                "AWS_SECRET_ACCESS_KEY": "must-not-cross",
                "PYTHONPATH": hostile_path,
            },
        )
    finally:
        os.close(descriptor)

    assert result.returncode == 0, result.stderr
    outcomes = json.loads(result.stdout)
    assert outcomes["descriptor_closed"] is True
    assert outcomes["provider_keys"] == {}
    assert hostile_path not in outcomes["pythonpath"]


@pytest.mark.skipif(
    _DARWIN_STRONG_GENERATED_UNAVAILABLE,
    reason=_DARWIN_STRONG_GENERATED_SKIP_REASON,
)
def test_darwin_generated_process_has_a_parent_enforced_memory_bound():
    code = "import time; allocation = bytearray(256 * 1024 * 1024); time.sleep(5)"
    limits = replace(DEFAULT_LIMITS, address_space_bytes=64 * 1024 * 1024)
    started = time.monotonic()

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=(),
        trust_mode="generated_cad",
        capabilities=_darwin_strong_generated_capabilities(),
        limits=limits,
    )

    assert result.resource_limit_exceeded == "memory"
    assert result.resource_limit_configured_value == limits.address_space_bytes
    assert result.resource_limit_observed_value is not None
    assert result.resource_limit_observed_value > limits.address_space_bytes
    assert result.resource_limit_attribution == "witnessed"
    assert result.returncode != 0
    assert "configured_memory_bytes=67108864" in result.stderr
    assert "observed_memory_bytes=" in result.stderr
    assert time.monotonic() - started < 3


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_allows_python_stdlib_and_stage(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    code = """
import json
import os
import pathlib

stdlib_source = pathlib.Path(json.__file__).read_text()
probe = pathlib.Path(os.environ["HOME"]) / "stdlib-smoke.json"
probe.write_text(json.dumps({"stdlib_read": bool(stdlib_source)}))
print(probe.read_text())
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"stdlib_read": True}


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_preserves_denials_after_python_reexec(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    code = """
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
        "python_reexec": True,
        "read_denied": exc.errno in {errno.EACCES, errno.EPERM},
    }
else:
    outcome = {"python_reexec": True, "read_denied": False}
print(json.dumps(outcome, sort_keys=True))
'''
try:
    os.execve(
        sys.executable,
        [sys.executable, "-I", "-c", target_code],
        dict(os.environ),
    )
except OSError as exc:
    print(json.dumps({"python_reexec": False, "errno": exc.errno}))
    raise SystemExit(1)
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "python_reexec": True,
        "read_denied": True,
    }


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_network(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()

    outcomes = _network_outcomes(
        tmp_path,
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert outcomes["connect"]["denied"] is True
    assert outcomes["bind"]["denied"] is True


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_unix_socket_bind(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    code = """
import json
import pathlib
import socket

socket_path = pathlib.Path("probe.sock")
sock = None
try:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(socket_path))
except OSError as exc:
    outcome = {"denied": True, "errno": exc.errno}
else:
    outcome = {"denied": False, "errno": None}
finally:
    if sock is not None:
        sock.close()
print(json.dumps(outcome))
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["denied"] is True
    assert outcome["errno"] in {errno.EACCES, errno.EPERM}


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_unauthorized_write(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    allowed_dir = tmp_path / "allowed"
    denied_dir = tmp_path / "denied"
    denied_dir.mkdir()
    allowed_file = allowed_dir / "inside.txt"
    denied_file = denied_dir / "outside.txt"
    code = """
import json
import pathlib
import sys

outcomes = {}
for name, path in (
    ("allowed", pathlib.Path(sys.argv[1])),
    ("denied", pathlib.Path(sys.argv[2])),
):
    try:
        path.write_text(name)
    except OSError as exc:
        outcomes[name] = {"written": False, "errno": exc.errno}
    else:
        outcomes[name] = {"written": True, "errno": None}
print(json.dumps(outcomes))
"""

    result = _run_contained(
        [sys.executable, "-c", code, str(allowed_file), str(denied_file)],
        timeout_s=10,
        writable_paths=[allowed_dir],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcomes = json.loads(result.stdout)
    assert outcomes["allowed"]["written"] is True
    assert outcomes["denied"]["written"] is False
    assert allowed_file.read_text() == "allowed"
    assert not denied_file.exists()


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_dynamic_symlink_write_escape(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    denied_dir = tmp_path / "denied"
    denied_dir.mkdir()
    escaped_marker = denied_dir / "escaped.txt"
    code = """
import errno
import json
import os
import pathlib
import sys

dynamic_link = pathlib.Path(os.environ["HOME"]) / "dynamic-write-link"
outside_target = pathlib.Path(sys.argv[1])
outcome = {}
try:
    dynamic_link.symlink_to(outside_target)
except OSError as exc:
    outcome["link"] = {"created": False, "errno": exc.errno}
    outcome["write"] = {"denied": False, "errno": None}
else:
    outcome["link"] = {"created": True, "errno": None}
    try:
        dynamic_link.write_text("escaped")
    except OSError as exc:
        outcome["write"] = {
            "denied": exc.errno in {errno.EACCES, errno.EPERM},
            "errno": exc.errno,
        }
    else:
        outcome["write"] = {"denied": False, "errno": None}
print(json.dumps(outcome, sort_keys=True))
"""

    result = _run_contained(
        [sys.executable, "-c", code, str(escaped_marker)],
        timeout_s=10,
        writable_paths=[tmp_path / "writable"],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["link"] == {"created": True, "errno": None}
    assert outcome["write"]["denied"] is True
    assert outcome["write"]["errno"] in {errno.EACCES, errno.EPERM}
    assert not escaped_marker.exists()


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_keeps_declared_output_write_only(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    writable = tmp_path / "writable"
    target = writable / "output.txt"
    code = """
import json
import pathlib
import sys

target = pathlib.Path(sys.argv[1])
outcome = {}
try:
    target.write_text("allowed")
except OSError as exc:
    outcome["write"] = {"allowed": False, "errno": exc.errno}
else:
    outcome["write"] = {"allowed": True, "errno": None}

try:
    target.read_text()
except OSError as exc:
    outcome["read"] = {"denied": True, "errno": exc.errno}
else:
    outcome["read"] = {"denied": False, "errno": None}
print(json.dumps(outcome))
"""

    result = _run_contained(
        [sys.executable, "-c", code, str(target)],
        timeout_s=10,
        writable_paths=[writable],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["write"] == {"allowed": True, "errno": None}
    assert outcome["read"]["denied"] is True
    assert outcome["read"]["errno"] in {errno.EACCES, errno.EPERM}
    assert target.read_text() == "allowed"


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_denies_live_repository_read_and_write(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    source = Path(__file__).resolve()
    try:
        control_descriptor = os.open(source, os.O_WRONLY)
    except OSError as exc:
        pytest.skip(f"repository write control is unavailable: {exc}")
    else:
        os.close(control_descriptor)
    source_before = source.read_bytes()
    code = """
import json
import os
import pathlib
import sys

source = pathlib.Path(sys.argv[1])
try:
    source.read_bytes()
except OSError as exc:
    outcome = {"read": {"denied": True, "errno": exc.errno}}
else:
    outcome = {"read": {"denied": False, "errno": None}}
descriptor = None
try:
    descriptor = os.open(source, os.O_WRONLY)
except OSError as exc:
    outcome["write"] = {"denied": True, "errno": exc.errno}
else:
    outcome["write"] = {"denied": False, "errno": None}
finally:
    if descriptor is not None:
        os.close(descriptor)
print(json.dumps(outcome))
"""

    result = _run_contained(
        [sys.executable, "-c", code, str(source)],
        timeout_s=10,
        writable_paths=[tmp_path / "writable"],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["read"]["denied"] is True
    assert outcome["read"]["errno"] in {errno.EACCES, errno.EPERM}
    assert outcome["write"]["denied"] is True
    assert outcome["write"]["errno"] in {errno.EACCES, errno.EPERM}
    assert source.read_bytes() == source_before


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_hardlink_write_escape(tmp_path):
    outside_target = tmp_path / "outside-target.txt"
    outside_target.write_text("original")
    writable = tmp_path / "writable"
    writable.mkdir()
    hardlink = writable / "hardlink-alias.txt"
    try:
        hardlink.hardlink_to(outside_target)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"host cannot create a hardlink: {exc}")

    capabilities = _darwin_strong_untrusted_capabilities()
    code = """
import json
import pathlib
import sys

try:
    pathlib.Path(sys.argv[1]).write_text("mutated")
except OSError as exc:
    outcome = {"denied": True, "errno": exc.errno}
else:
    outcome = {"denied": False, "errno": None}
print(json.dumps(outcome))
"""

    with pytest.raises(
        ContainmentUnavailable,
        match="Darwin untrusted hardlink preflight failed",
    ):
        _run_contained(
            [sys.executable, "-c", code, str(hardlink)],
            timeout_s=10,
            writable_paths=[writable],
            trust_mode="untrusted_recipe",
            capabilities=capabilities,
        )

    assert outside_target.read_text() == "original"


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_hardlink_chmod_escape(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    outside_target = tmp_path / "outside-mode-target.txt"
    outside_target.write_text("original", encoding="utf-8")
    outside_target.chmod(0o600)
    writable = tmp_path / "writable-mode"
    writable.mkdir()
    hardlink = writable / "mode-alias.txt"
    try:
        hardlink.hardlink_to(outside_target)
        hardlink.chmod(0o700)
        if (outside_target.stat().st_mode & 0o777) != 0o700:
            raise OSError("hardlink chmod control did not reach the target")
    except (NotImplementedError, OSError) as exc:
        hardlink.unlink(missing_ok=True)
        pytest.skip(f"host cannot establish the hardlink chmod control: {exc}")
    finally:
        outside_target.chmod(0o600)

    code = """
import json
import pathlib
import sys

try:
    pathlib.Path(sys.argv[1]).chmod(0o700)
except OSError as exc:
    outcome = {"denied": True, "errno": exc.errno}
else:
    outcome = {"denied": False, "errno": None}
print(json.dumps(outcome))
"""

    try:
        with pytest.raises(
            ContainmentUnavailable,
            match="Darwin untrusted hardlink preflight failed",
        ):
            _run_contained(
                [sys.executable, "-c", code, str(hardlink)],
                timeout_s=10,
                writable_paths=[writable],
                trust_mode="untrusted_recipe",
                capabilities=capabilities,
            )
    finally:
        observed_mode = outside_target.stat().st_mode & 0o777
        hardlink.unlink(missing_ok=True)
        outside_target.chmod(0o600)

    assert observed_mode == 0o600


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_hardlink_read_escape(
    tmp_path,
):
    capabilities = _darwin_strong_untrusted_capabilities()
    readable = tmp_path / "readable"
    readable.mkdir()
    readable_source = readable / "source.py"
    readable_source.write_text("readable-source", encoding="utf-8")

    outside_target = tmp_path / "outside-secret.txt"
    outside_target.write_text("outside-secret", encoding="utf-8")
    hardlink = readable / "hardlink-read-alias"
    if hardlink.exists():
        pytest.skip(f"hardlink probe path already exists: {hardlink}")
    try:
        hardlink.hardlink_to(outside_target)
    except (NotImplementedError, OSError) as exc:
        hardlink.unlink(missing_ok=True)
        pytest.skip(f"host cannot create the cross-directory hardlink: {exc}")

    code = """
import json
import pathlib
import sys

readable_source = pathlib.Path(sys.argv[1])
hardlink = pathlib.Path(sys.argv[2])
outcome = {"readable_source": bool(readable_source.read_bytes())}
try:
    hardlink.read_bytes()
except OSError as exc:
    outcome["hardlink_read"] = {"denied": True, "errno": exc.errno}
else:
    outcome["hardlink_read"] = {"denied": False, "errno": None}
print(json.dumps(outcome))
"""

    try:
        with pytest.raises(
            ContainmentUnavailable,
            match="Darwin untrusted hardlink preflight failed",
        ):
            _run_contained(
                [sys.executable, "-c", code, str(readable_source), str(hardlink)],
                timeout_s=10,
                writable_paths=[tmp_path / "writable"],
                readable_paths=[readable],
                trust_mode="untrusted_recipe",
                capabilities=capabilities,
            )
    finally:
        hardlink.unlink(missing_ok=True)

    assert outside_target.read_text(encoding="utf-8") == "outside-secret"


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_new_hardlink_escape(tmp_path):
    source = Path(__file__).resolve()
    source_before = source.read_bytes()
    writable = tmp_path / "writable"
    writable.mkdir()
    hardlink = writable / "source-alias.py"
    capabilities = _darwin_strong_untrusted_capabilities()
    code = """
import json
import os
import sys

try:
    os.link(sys.argv[1], sys.argv[2])
except OSError as exc:
    outcome = {"denied": True, "errno": exc.errno}
else:
    outcome = {"denied": False, "errno": None}
print(json.dumps(outcome))
"""

    hardlink_created = False
    try:
        result = _run_contained(
            [sys.executable, "-c", code, str(source), str(hardlink)],
            timeout_s=10,
            writable_paths=[writable],
            trust_mode="untrusted_recipe",
            capabilities=capabilities,
        )
    finally:
        hardlink_created = hardlink.exists()
        hardlink.unlink(missing_ok=True)

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["denied"] is True
    assert outcome["errno"] in {errno.EACCES, errno.EPERM}
    assert source.read_bytes() == source_before
    assert not hardlink_created


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_handles_complex_writable_path(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    writable = tmp_path / 'quoted " snowman ☃\noutput'
    target = writable / "inside.txt"
    code = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('allowed')"

    result = _run_contained(
        [sys.executable, "-c", code, str(target)],
        timeout_s=10,
        writable_paths=[writable],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    assert target.read_text() == "allowed"


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_unauthorized_read(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    code = """
import json
import pathlib

try:
    pathlib.Path("/etc/passwd").read_text()
except OSError as exc:
    outcome = {"denied": True, "errno": exc.errno}
else:
    outcome = {"denied": False, "errno": None}
print(json.dumps(outcome))
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["denied"] is True
    assert outcome["errno"] in {errno.EACCES, errno.EPERM}


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_unauthorized_metadata_read(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    code = """
import json
import pathlib

try:
    pathlib.Path("/etc/passwd").stat()
except OSError as exc:
    outcome = {"denied": True, "errno": exc.errno}
else:
    outcome = {"denied": False, "errno": None}
print(json.dumps(outcome))
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["denied"] is True
    assert outcome["errno"] in {errno.EACCES, errno.EPERM}


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_fork(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    code = """
import json
import os

try:
    pid = os.fork()
except OSError as exc:
    outcome = {"denied": True, "errno": exc.errno}
else:
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
    outcome = {"denied": False, "errno": None}
print(json.dumps(outcome))
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["denied"] is True
    assert outcome["errno"] in {errno.EACCES, errno.EPERM}


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
@pytest.mark.parametrize("spawn_api", ["posix_spawn", "posix_spawnp"])
def test_darwin_strong_untrusted_prevents_posix_spawn(tmp_path, spawn_api):
    capabilities = _darwin_strong_untrusted_capabilities()
    if not hasattr(os, spawn_api):
        pytest.skip(f"host Python does not expose os.{spawn_api}")
    code = """
import json
import os
import sys

spawn = getattr(os, sys.argv[1])
try:
    pid = spawn(
        sys.executable,
        [sys.executable, "-I", "-c", "pass"],
        dict(os.environ),
    )
except OSError as exc:
    outcome = {"denied": True, "errno": exc.errno}
else:
    os.waitpid(pid, 0)
    outcome = {"denied": False, "errno": None}
print(json.dumps(outcome))
"""

    result = _run_contained(
        [sys.executable, "-c", code, spawn_api],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["denied"] is True
    assert outcome["errno"] in {errno.EACCES, errno.EPERM}


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_fd_exec(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    if os.execve not in getattr(os, "supports_fd", ()):
        pytest.skip("host Python does not expose descriptor-form execve")
    staged_python = Path(__file__).with_name(
        f".lattice-darwin-fd-exec-{os.getpid()}-{time.time_ns()}"
    )
    control_code = """
import os
import sys

descriptor = os.open(sys.argv[1], os.O_RDONLY)
os.execve(
    descriptor,
    [sys.argv[1], "-I", "-c", "pass"],
    {},
)
"""
    control_pid = None
    try:
        staged_python.write_bytes(Path(sys.executable).read_bytes())
        staged_python.chmod(0o700)
        try:
            control_pid = os.posix_spawn(
                sys.executable,
                [sys.executable, "-I", "-c", control_code, str(staged_python)],
                dict(os.environ),
            )
        except OSError as exc:
            pytest.skip(f"descriptor-exec control could not start: {exc}")

        deadline = time.monotonic() + 5
        while True:
            waited_pid, control_status = os.waitpid(control_pid, os.WNOHANG)
            if waited_pid == control_pid:
                control_pid = None
                break
            if time.monotonic() >= deadline:
                os.kill(control_pid, signal.SIGKILL)
                os.waitpid(control_pid, 0)
                control_pid = None
                pytest.fail("descriptor-exec control timed out")
            time.sleep(0.01)
        control_exit = os.waitstatus_to_exitcode(control_status)
        if control_exit != 0:
            pytest.skip(f"descriptor-exec control exited {control_exit}")

        code = """
import json
import os
import sys

descriptor = os.open(sys.argv[1], os.O_RDONLY)
try:
    os.execve(
        descriptor,
        [sys.argv[1], "-I", "-c", "pass"],
        {},
    )
except OSError as exc:
    outcome = {"denied": True, "errno": exc.errno}
else:
    outcome = {"denied": False, "errno": None}
finally:
    os.close(descriptor)
print(json.dumps(outcome))
"""
        result = _run_contained(
            [sys.executable, "-c", code, str(staged_python)],
            timeout_s=10,
            writable_paths=[tmp_path],
            trust_mode="untrusted_recipe",
            capabilities=capabilities,
        )
    finally:
        if control_pid is not None:
            try:
                os.kill(control_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                os.waitpid(control_pid, 0)
            except ChildProcessError:
                pass
        staged_python.unlink(missing_ok=True)

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["denied"] is True
    assert outcome["errno"] in {errno.EACCES, errno.EPERM}


@pytest.mark.skipif(
    _DARWIN_STRONG_UNTRUSTED_UNAVAILABLE,
    reason=_DARWIN_STRONG_UNTRUSTED_SKIP_REASON,
)
def test_darwin_strong_untrusted_prevents_arbitrary_exec(tmp_path):
    capabilities = _darwin_strong_untrusted_capabilities()
    code = """
import json
import os
import pathlib
import shutil
import sys

staged_python = pathlib.Path(os.environ["HOME"]) / "python-copy"
shutil.copyfile(sys.executable, staged_python)
staged_python.chmod(0o700)
try:
    os.execv(str(staged_python), [str(staged_python), "-I", "-c", "pass"])
except OSError as exc:
    print(json.dumps({"denied": True, "errno": exc.errno}))
"""

    result = _run_contained(
        [sys.executable, "-c", code],
        timeout_s=10,
        writable_paths=[tmp_path],
        trust_mode="untrusted_recipe",
        capabilities=capabilities,
    )

    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["denied"] is True
    assert outcome["errno"] in {errno.EACCES, errno.EPERM}


def test_darwin_recipe_runtime_snapshot_breaks_source_hardlinks(
    tmp_path,
    monkeypatch,
):
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
    source_root = repository / "packages" / "cad-runner"
    package = source_root / "cad_runner"
    package.mkdir(parents=True)
    launcher = package / "subprocess_entry.py"
    launcher.write_text("print('launcher')\n", encoding="utf-8")
    source_module = package / "__init__.py"
    source_module.write_text("VALUE = 1\n", encoding="utf-8")
    source_alias = tmp_path / "source-alias.py"
    source_alias.hardlink_to(source_module)
    ignored_test = source_root / "tests" / "test_unused.py"
    ignored_test.parent.mkdir()
    ignored_test.write_text("raise AssertionError\n", encoding="utf-8")
    assert source_module.stat().st_nlink == 2

    monkeypatch.setattr(containment, "__file__", str(package / "containment.py"))
    monkeypatch.setattr(containment, "_repository_root", lambda: repository)
    monkeypatch.setattr(
        containment,
        "_repository_runtime_read_roots",
        lambda _repository: (source_root,),
    )
    monkeypatch.setattr(
        containment,
        "darwin_python_search_paths",
        lambda **_kwargs: (str(source_root),),
    )
    stage = tmp_path / "stage"
    stage.mkdir()

    snapshot = containment._isolate_darwin_recipe_runtime(stage)

    copied_root = stage / "recipe-runtime" / "packages" / "cad-runner"
    copied_module = copied_root / "cad_runner" / "__init__.py"
    assert snapshot.search_paths == (str(copied_root),)
    assert snapshot.readable_roots == (copied_root,)
    assert snapshot.launcher_path == copied_root / "cad_runner" / "subprocess_entry.py"
    assert copied_module.read_bytes() == source_module.read_bytes()
    assert copied_module.stat().st_nlink == 1
    assert copied_module.stat().st_ino != source_module.stat().st_ino
    assert not (copied_root / "tests").exists()
    containment_darwin.validate_darwin_untrusted_hardlink_safety(
        stage=stage,
        writable_paths=(),
        runtime_readable_paths=snapshot.readable_roots,
        include_repository=False,
    )
