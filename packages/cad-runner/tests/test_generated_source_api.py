"""Contract tests for the narrow model-authored CAD execution entrypoint."""

from __future__ import annotations

import inspect
import json
import stat
from pathlib import Path

import pytest

import cad_runner
import cad_runner.runner as runner
from cad_runner.containment import ContainedProcessResult


_SOURCE = """\
import cadquery as cq


def build(params):
    return cq.Workplane("XY").box(params["width"], 2, 3)
"""


def _script(tmp_path: Path) -> Path:
    path = tmp_path / "part.py"
    path.write_text(_SOURCE, encoding="utf-8")
    return path


def _process(
    payload: object,
    *,
    canceled: bool = False,
) -> ContainedProcessResult:
    return ContainedProcessResult(
        returncode=0,
        stdout=json.dumps(payload),
        stderr="",
        timed_out=False,
        backend="test-containment",
        canceled=canceled,
    )


def _successful_payload(config_path: str | Path) -> dict[str, object]:
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    output_root = Path(config["out_dir"])
    step_path = output_root / f"{config['name']}.step"
    stl_path = output_root / f"{config['name']}.stl"
    step_path.write_bytes(b"STEP")
    stl_path.write_bytes(b"STL")
    return {
        "status": "ok",
        "facts": {
            "solid_count": 1,
            "volume_mm3": 6.0,
            "is_valid": True,
            "exports": {"step": str(step_path), "stl": str(stl_path)},
        },
    }


def test_generated_source_api_is_public_and_has_no_containment_downgrade_knobs(
    tmp_path: Path,
) -> None:
    assert cad_runner.run_generated_part_source is runner.run_generated_part_source
    parameters = inspect.signature(runner.run_generated_part_source).parameters
    assert tuple(parameters) == (
        "source",
        "params",
        "out_dir",
        "name",
        "hole_probes",
        "wall_probes",
        "timeout_s",
        "cancel_probe",
        "deadline",
    )
    assert {
        "trust_mode",
        "argv",
        "command",
        "env",
        "readable_paths",
        "runtime_readable_paths",
        "writable_paths",
        "script",
        "runtime",
    }.isdisjoint(parameters)

    with pytest.raises(TypeError):
        runner.run_generated_part_source(
            _SOURCE,
            {"width": 1},
            tmp_path / "out",
            **{"trust_mode": "trusted_codegen"},
        )


def test_generated_source_is_runner_staged_and_forces_generated_trust(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[tuple[Path, dict[str, object]]] = []

    def cancel_probe() -> bool:
        return False

    def part_runner(
        script: str | Path,
        params: dict[str, object],
        out_dir: str | Path,
        **kwargs: object,
    ) -> runner.CadResult:
        source_path = Path(script)
        assert source_path.name == "generated.py"
        assert source_path.read_text(encoding="utf-8") == _SOURCE
        assert not source_path.is_symlink()
        assert not source_path.stat().st_mode & stat.S_IWUSR
        assert params == {"width": 7}
        assert Path(out_dir) == tmp_path / "exports"
        calls.append((source_path, kwargs))
        return runner.CadResult(status="canceled", error_type="Canceled")

    monkeypatch.setattr(runner, "run_part_script", part_runner)

    result = runner.run_generated_part_source(
        _SOURCE,
        {"width": 7},
        tmp_path / "exports",
        name="custom-part",
        hole_probes=[{"id": "hole-1"}],
        wall_probes=[{"id": "wall-1"}],
        timeout_s=37,
        cancel_probe=cancel_probe,
        deadline=1234.5,
    )

    assert result.status == "canceled"
    assert len(calls) == 1
    staged_path, kwargs = calls[0]
    assert not staged_path.exists()
    assert kwargs == {
        "name": "custom-part",
        "hole_probes": [{"id": "hole-1"}],
        "timeout_s": 37,
        "wall_probes": [{"id": "wall-1"}],
        "trust_mode": "generated_cad",
        "cancel_probe": cancel_probe,
        "deadline": 1234.5,
    }


@pytest.mark.parametrize(
    ("source", "error_type"),
    [
        ("import os\n\ndef build(params):\n    return None\n", "import_not_allowed"),
        ("x" * (runner.MAX_SOURCE_BYTES + 1), "source_too_large"),
        (object(), "InvalidGeneratedSource"),
    ],
)
def test_generated_source_is_policy_checked_before_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source: object,
    error_type: str,
) -> None:
    monkeypatch.setattr(
        runner,
        "_run_contained",
        lambda *args, **kwargs: pytest.fail("invalid source reached containment"),
    )

    result = runner.run_generated_part_source(
        source,
        {},
        tmp_path / "out",
    )

    assert result.status == "policy_error"
    assert result.error_type == error_type


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeout_s": 0},
        {"timeout_s": runner.MAX_GENERATED_TIMEOUT_S + 1},
        {"hole_probes": [{}] * (runner.MAX_GENERATED_PROBES + 1)},
        {"wall_probes": [{}] * (runner.MAX_GENERATED_PROBES + 1)},
    ],
)
def test_generated_execution_controls_are_bounded_before_delegation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kwargs: dict[str, object],
) -> None:
    monkeypatch.setattr(
        runner,
        "run_part_script",
        lambda *args, **inner_kwargs: pytest.fail(
            "invalid generated controls reached the path runner"
        ),
    )

    result = runner.run_generated_part_source(
        _SOURCE,
        {"width": 1},
        tmp_path / "out",
        **kwargs,
    )

    assert result.status == "policy_error"
    assert result.error_type == "InvalidConfig"


def test_part_runner_forwards_deadline_and_classifies_cancellation_before_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    def cancel_probe() -> bool:
        return True

    def contained(command: list[str], **kwargs: object) -> ContainedProcessResult:
        calls.append(kwargs)
        return _process(_successful_payload(command[-1]), canceled=True)

    monkeypatch.setattr(runner, "_run_contained", contained)

    result = runner.run_part_script(
        _script(tmp_path),
        {"width": 1},
        tmp_path / "out",
        trust_mode="generated_cad",
        cancel_probe=cancel_probe,
        deadline=987.25,
    )

    assert result.status == "canceled"
    assert result.error_type == "Canceled"
    assert result.facts == {}
    assert result.containment_backend == "test-containment"
    assert calls[0]["trust_mode"] == "generated_cad"
    assert calls[0]["cancel_probe"] is cancel_probe
    assert calls[0]["deadline"] == 987.25
    assert not (tmp_path / "out" / "part.step").exists()
    assert not (tmp_path / "out" / "part.stl").exists()


def test_existing_part_runner_defaults_and_exports_remain_compatible(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    def contained(command: list[str], **kwargs: object) -> ContainedProcessResult:
        calls.append(kwargs)
        return _process(_successful_payload(command[-1]))

    monkeypatch.setattr(runner, "_run_contained", contained)

    result = runner.run_part_script(
        _script(tmp_path),
        {"width": 1},
        tmp_path / "out",
    )

    assert result.ok, result.error
    assert Path(result.facts["exports"]["step"]) == tmp_path / "out" / "part.step"
    assert Path(result.facts["exports"]["stl"]) == tmp_path / "out" / "part.stl"
    assert calls[0]["trust_mode"] == "trusted_codegen"
    assert "cancel_probe" not in calls[0]
    assert "deadline" not in calls[0]
