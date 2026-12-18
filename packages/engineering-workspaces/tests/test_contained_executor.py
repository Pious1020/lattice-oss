from __future__ import annotations

from types import SimpleNamespace

import pytest

from engineering_workspaces.contained_executor import (
    CadRunnerContainedExecutor,
    ContainedExecutionUnavailable,
)


def _capabilities(**changes):
    values = {
        "backend": "fixture-containment",
        "resource_limits": True,
        "network_enforced": True,
        "filesystem_write_enforced": True,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def test_cad_runner_executor_uses_fixed_argv_and_bounded_containment(tmp_path) -> None:
    calls = []
    capability_checks = 0

    def capabilities():
        nonlocal capability_checks
        capability_checks += 1
        return _capabilities()

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(
            returncode=0,
            stdout="solver complete",
            stderr="",
            timed_out=False,
            backend="fixture-containment",
            output_truncated=False,
        )

    executor = CadRunnerContainedExecutor(
        capability_detector=capabilities,
        runner=runner,
    )
    result = executor.run(
        ("/usr/bin/true", "input.deck"),
        cwd=tmp_path,
        timeout_s=2.5,
        max_output_bytes=4_096,
    )

    assert result.returncode == 0
    command, options = calls[0]
    assert command == ("/usr/bin/true", "input.deck")
    assert options["timeout_s"] == 3
    assert options["writable_paths"] == (tmp_path,)
    assert options["trust_mode"] == "trusted_codegen"
    assert options["limits"].output_bytes == 4_096
    assert options["capabilities"].network_enforced is True
    assert capability_checks == 1


@pytest.mark.parametrize(
    "missing",
    ["resource_limits", "network_enforced", "filesystem_write_enforced"],
)
def test_cad_runner_executor_fails_closed_when_containment_is_unavailable(
    tmp_path, missing
) -> None:
    calls = []
    executor = CadRunnerContainedExecutor(
        capability_detector=lambda: _capabilities(**{missing: False}),
        runner=calls.append,
    )

    with pytest.raises(ContainedExecutionUnavailable):
        executor.run(
            ("/usr/bin/true",),
            cwd=tmp_path,
            timeout_s=1,
            max_output_bytes=1_024,
        )

    assert calls == []
