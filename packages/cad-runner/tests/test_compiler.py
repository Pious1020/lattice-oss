from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Literal

import pytest

import cad_runner.compiler as compiler
from cad_runner.compiler import CompilationResult, compile_recipe
from cad_runner.containment import (
    ContainedProcessResult,
    ContainmentUnavailable,
    detect_capabilities,
)


CAD_RUNNER_ROOT = Path(__file__).resolve().parents[1]


def _write_recipe(tmp_path: Path, body: str) -> Path:
    recipe = tmp_path / "recipe.py"
    recipe.write_text(
        "import cadquery as cq\n\n\ndef build(params):\n" + body,
        encoding="utf-8",
    )
    return recipe


def _entry_environment() -> dict[str, str]:
    environment = os.environ.copy()
    package_root = str(CAD_RUNNER_ROOT)
    inherited = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (
        package_root if not inherited else package_root + os.pathsep + inherited
    )
    return environment


def _local_containment(
    command,
    *,
    timeout_s,
    writable_paths,
    readable_paths,
    trust_mode,
):
    assert command[1:4] == ["-I", "-m", "cad_runner.compiler_entry"]
    assert timeout_s > 0
    assert len(writable_paths) == 1
    assert len(readable_paths) == 1
    assert Path(readable_paths[0]).name.startswith("lattice-compiler-bundle-")
    assert trust_mode == "untrusted_recipe"
    completed = subprocess.run(
        command,
        cwd=CAD_RUNNER_ROOT,
        env=_entry_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=timeout_s,
    )
    return ContainedProcessResult(
        returncode=completed.returncode,
        stdout=completed.stdout.decode("utf-8", errors="replace"),
        stderr=completed.stderr.decode("utf-8", errors="replace"),
        timed_out=False,
        backend="test-subprocess",
    )


def _process(
    stdout: str,
    *,
    stderr: str = "",
    returncode: int = 0,
    timed_out: bool = False,
    output_truncated: bool = False,
    resource_limit_exceeded: str | None = None,
    resource_limit_configured_value: int | float | None = None,
    resource_limit_observed_value: int | float | None = None,
    resource_limit_attribution: Literal["witnessed", "inferred"] | None = None,
    resource_limit_inference_threshold: int | float | None = None,
) -> ContainedProcessResult:
    return ContainedProcessResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        backend="test-boundary",
        output_truncated=output_truncated,
        resource_limit_exceeded=resource_limit_exceeded,
        resource_limit_configured_value=resource_limit_configured_value,
        resource_limit_observed_value=resource_limit_observed_value,
        resource_limit_attribution=resource_limit_attribution,
        resource_limit_inference_threshold=resource_limit_inference_threshold,
    )


def test_compile_recipe_freezes_parameterized_geometry_and_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _local_containment)
    recipe = _write_recipe(
        tmp_path,
        '    return cq.Workplane("XY").box(\n'
        '        params["length"], params["width"], params["height"]\n'
        "    )\n",
    )
    stage = tmp_path / "frozen"

    result = compile_recipe(
        recipe,
        {"length": 11.0, "width": 7.0, "height": 3.0},
        stage,
        timeout_s=30,
    )

    assert result.ok, result.error
    assert result.status == "ok"
    assert result.stage_dir == str(stage)
    assert result.containment_backend == "test-subprocess"
    assert set(stage.iterdir()) == {
        stage / "raw_geometry.step",
        stage / "raw_geometry.stl",
        stage / "compilation_metadata.json",
    }
    on_disk = json.loads((stage / "compilation_metadata.json").read_text())
    assert result.metadata == on_disk
    assert set(on_disk) == {
        "artifacts",
        "bounding_box_mm",
        "measurements_performed",
        "schema_version",
        "timing",
    }
    assert on_disk["bounding_box_mm"] is None
    assert on_disk["measurements_performed"] is False
    for name in ("raw_geometry.step", "raw_geometry.stl"):
        raw = (stage / name).read_bytes()
        assert on_disk["artifacts"][name] == {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size_bytes": len(raw),
        }
        assert len(raw) > 0
        assert stat.S_IMODE((stage / name).stat().st_mode) == 0o444
    assert stat.S_IMODE(stage.stat().st_mode) == 0o555


@pytest.mark.skipif(sys.platform != "darwin", reason="requires the Darwin sandbox")
def test_compile_recipe_runs_through_the_live_darwin_boundary(tmp_path: Path) -> None:
    capabilities = detect_capabilities()
    if not capabilities.strong_untrusted:
        pytest.skip("live host does not provide strong recipe containment")
    recipe = _write_recipe(
        tmp_path,
        '    return cq.Workplane("XY").box(11.0, 7.0, 3.0)\n',
    )
    stage = tmp_path / "darwin-frozen"

    result = compile_recipe(recipe, {}, stage, timeout_s=60)

    assert result.ok, result.error
    assert result.containment_backend == "darwin-sandbox"
    from OCP.IFSelect import IFSelect_ReturnStatus
    from OCP.STEPControl import STEPControl_Reader
    from OCP.StlAPI import StlAPI_Reader
    from OCP.TopoDS import TopoDS_Shape

    step_reader = STEPControl_Reader()
    assert (
        step_reader.ReadFile(str(stage / "raw_geometry.step"))
        == IFSelect_ReturnStatus.IFSelect_RetDone
    )
    assert step_reader.TransferRoots() > 0
    assert not step_reader.OneShape().IsNull()
    stl_shape = TopoDS_Shape()
    assert StlAPI_Reader().Read(stl_shape, str(stage / "raw_geometry.stl"))
    assert not stl_shape.IsNull()


def test_compiler_parent_imports_no_cadquery_or_measurement_runner() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import cad_runner.compiler; "
                "assert 'cadquery' not in sys.modules; "
                "assert 'cad_runner.runner' not in sys.modules; "
                "assert 'cad_runner.verifier_validator' not in sys.modules"
            ),
        ],
        cwd=CAD_RUNNER_ROOT,
        env=_entry_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stderr.decode()
    assert completed.stdout == b""
    assert completed.stderr == b""


def test_wall_clock_rollback_keeps_monotonic_compilation_duration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _local_containment)
    wall_clock = iter([5_000, 4_000])
    monotonic_clock = iter([10_000, 42_000])
    monkeypatch.setattr(compiler.time, "time_ns", lambda: next(wall_clock))
    monkeypatch.setattr(
        compiler.time,
        "monotonic_ns",
        lambda: next(monotonic_clock),
    )
    recipe = _write_recipe(
        tmp_path,
        '    return cq.Workplane("XY").box(3, 4, 5)\n',
    )
    stage = tmp_path / "rollback-stage"

    result = compile_recipe(recipe, {}, stage, timeout_s=30)

    assert result.ok, result.as_dict()
    assert result.metadata["timing"] == {
        "duration_ns": 32_000,
        "finished_at_unix_ns": 5_000,
        "started_at_unix_ns": 5_000,
    }


def test_source_policy_rejects_recipe_before_stage_or_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = tmp_path / "unsafe.py"
    recipe.write_text(
        "import os\n\n\ndef build(params):\n    return os.listdir('/')\n",
        encoding="utf-8",
    )
    called = False

    def forbidden_execution(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("policy failure must precede execution")

    monkeypatch.setattr(compiler, "_run_contained", forbidden_execution)
    stage = tmp_path / "must-not-exist"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "policy_error"
    assert result.error_type == "import_not_allowed"
    assert not called
    assert not stage.exists()


def test_unexpected_source_policy_failure_is_structured_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(
        tmp_path,
        '    return cq.Workplane("XY").box(1, 1, 1)\n',
    )
    executed = False

    def broken_policy(*args, **kwargs):
        raise NameError("simulated incomplete policy constant")

    def forbidden_execution(*args, **kwargs):
        nonlocal executed
        executed = True
        raise AssertionError("broken policy must never execute a recipe")

    monkeypatch.setattr(compiler, "validate_source", broken_policy)
    monkeypatch.setattr(compiler, "_run_contained", forbidden_execution)
    stage = tmp_path / "must-not-exist"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "policy_error"
    assert result.error_type == "CompilerInputError"
    assert result.error == "source admission policy failed closed: NameError"
    assert not executed
    assert not stage.exists()


def test_fifo_recipe_path_fails_without_blocking_or_creating_stage(
    tmp_path: Path,
) -> None:
    recipe = tmp_path / "recipe.py"
    os.mkfifo(recipe)
    stage = tmp_path / "must-not-exist"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "policy_error"
    assert result.error_type == "CompilerInputError"
    assert "regular file" in (result.error or "")
    assert not stage.exists()


def test_symlink_recipe_path_is_rejected_without_reading_target(tmp_path: Path) -> None:
    target = _write_recipe(
        tmp_path,
        '    return cq.Workplane("XY").box(1, 1, 1)\n',
    )
    recipe = tmp_path / "linked.py"
    recipe.symlink_to(target)
    stage = tmp_path / "must-not-exist"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "policy_error"
    assert result.error_type == "CompilerInputError"
    assert "non-symlink" in (result.error or "")
    assert not stage.exists()


def test_recipe_mutation_during_admission_is_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(
        tmp_path,
        '    return cq.Workplane("XY").box(1, 1, 1)\n'
        + ("# padding\n" * 10_000),
    )
    real_read = os.read
    mutated = False

    def racing_read(descriptor, size):
        nonlocal mutated
        chunk = real_read(descriptor, size)
        if chunk and not mutated:
            with recipe.open("ab") as target:
                target.write(b"# changed\n")
                target.flush()
                os.fsync(target.fileno())
            mutated = True
        return chunk

    monkeypatch.setattr(compiler.os, "read", racing_read)
    stage = tmp_path / "must-not-exist"

    result = compile_recipe(recipe, {}, stage)

    assert mutated
    assert result.status == "policy_error"
    assert result.error_type == "CompilerInputError"
    assert "changed while" in (result.error or "")
    assert not stage.exists()


def test_crashing_recipe_returns_exec_error_and_discards_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _local_containment)
    recipe = _write_recipe(
        tmp_path,
        '    return cq.Workplane("XY").box(params["missing"], 1, 1)\n',
    )
    stage = tmp_path / "failed"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "exec_error", result.as_dict()
    assert result.error_type == "KeyError"
    assert "missing" in (result.error or "")
    assert not stage.exists()


def test_multiface_workplane_failure_returns_actionable_exec_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _local_containment)
    recipe = _write_recipe(
        tmp_path,
        '    part = cq.Workplane("XY").cylinder(10, 5)\n'
        "    return part.faces().workplane()\n",
    )
    stage = tmp_path / "failed"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "exec_error", result.as_dict()
    assert result.error_type == "CadQueryWorkplaneSelectionError"
    assert "selector `.faces()` feeding `.workplane()`" in (result.error or "")
    assert "one intended planar face" in (result.error or "")
    assert not stage.exists()


def test_containment_unavailable_fails_closed_and_discards_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')

    def unavailable(*args, **kwargs):
        assert kwargs["trust_mode"] == "untrusted_recipe"
        raise ContainmentUnavailable("strong isolation unavailable")

    monkeypatch.setattr(compiler, "_run_contained", unavailable)
    stage = tmp_path / "failed"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "containment_error"
    assert result.error_type == "ContainmentUnavailable"
    assert not stage.exists()


@pytest.mark.parametrize("failure", [OSError("fork failed"), RuntimeError("boom")])
def test_unexpected_containment_failure_is_structured_and_discards_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')

    def fail_after_partial_output(*args, writable_paths, **kwargs):
        stage = Path(writable_paths[0])
        (stage / "partial-output").write_text("discard", encoding="utf-8")
        raise failure

    monkeypatch.setattr(compiler, "_run_contained", fail_after_partial_output)
    stage = tmp_path / "failed"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "containment_error"
    assert result.error_type == type(failure).__name__
    assert str(failure) in (result.error or "")
    assert not stage.exists()


def test_timeout_is_structured_and_discards_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')
    monkeypatch.setattr(
        compiler,
        "_run_contained",
        lambda *args, **kwargs: _process("", timed_out=True),
    )
    stage = tmp_path / "timed-out"

    result = compile_recipe(recipe, {}, stage, timeout_s=1)

    assert result.status == "timeout"
    assert result.error_type == "WallTimeout"
    assert not stage.exists()


@pytest.mark.parametrize(
    ("process", "expected_type"),
    [
        (_process("not-json\n"), "BadJSON"),
        (_process("{}\n"), "InvalidProtocol"),
        (
            _process(
                '{"outputs":{"step":"elsewhere.step","stl":"raw_geometry.stl"},'
                '"status":"ok"}\n'
            ),
            "InvalidProtocol",
        ),
        (_process("{}\n", stderr="noise"), "UnexpectedStderr"),
        (
            _process("", stderr="containment setup failed", returncode=78),
            "ContainmentSetupError",
        ),
        (_process("", returncode=-9), "ProcessSignal9"),
        (
            _process(
                "",
                returncode=-9,
                resource_limit_exceeded="cpu",
                resource_limit_configured_value=120,
                resource_limit_observed_value=119.6,
                resource_limit_attribution="inferred",
                resource_limit_inference_threshold=119.5,
            ),
            "CpuLimitExceeded",
        ),
        (_process("x" * 4097, output_truncated=True), "OutputTooLarge"),
    ],
    ids=[
        "bad-json",
        "missing-fields",
        "wrong-output-name",
        "stderr",
        "containment-setup",
        "signal",
        "cpu-limit",
        "too-large",
    ],
)
def test_protocol_failures_are_closed_and_discard_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    process: ContainedProcessResult,
    expected_type: str,
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')
    monkeypatch.setattr(
        compiler,
        "_run_contained",
        lambda *args, **kwargs: process,
    )
    stage = tmp_path / "bad-protocol"

    result = compile_recipe(recipe, {}, stage)

    assert not result.ok
    assert result.error_type == expected_type
    if expected_type == "CpuLimitExceeded":
        assert "inferred:" in (result.error or "")
        assert "inference_threshold_cpu_seconds=119.5" in (result.error or "")
    assert not stage.exists()


def test_claimed_success_without_exact_artifacts_fails_and_discards_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')
    success = _process(
        '{"outputs":{"step":"raw_geometry.step","stl":"raw_geometry.stl"},'
        '"status":"ok"}\n'
    )
    monkeypatch.setattr(
        compiler,
        "_run_contained",
        lambda *args, **kwargs: success,
    )
    stage = tmp_path / "missing-artifacts"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "artifact_error"
    assert result.error_type == "ArtifactFinalizationError"
    assert not stage.exists()


def test_rejected_hardlink_output_cleanup_preserves_external_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')
    outside = tmp_path / "outside.step"
    outside.write_bytes(b"ISO-10303-21;\nexternal\nEND-ISO-10303-21;\n")
    outside.chmod(0o444)
    original_mode = stat.S_IMODE(outside.stat().st_mode)
    success = _process(
        '{"outputs":{"step":"raw_geometry.step","stl":"raw_geometry.stl"},'
        '"status":"ok"}\n'
    )

    def create_hardlink(*args, writable_paths, **kwargs):
        stage = Path(writable_paths[0])
        os.link(outside, stage / "raw_geometry.step")
        (stage / "raw_geometry.stl").write_bytes(b"solid raw\nendsolid raw\n")
        return success

    monkeypatch.setattr(compiler, "_run_contained", create_hardlink)
    stage = tmp_path / "hardlink-stage"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "artifact_error"
    assert result.error_type == "ArtifactFinalizationError"
    assert not stage.exists()
    assert outside.read_bytes() == b"ISO-10303-21;\nexternal\nEND-ISO-10303-21;\n"
    assert stat.S_IMODE(outside.stat().st_mode) == original_mode
    assert outside.stat().st_nlink == 1


def test_finalizer_failure_after_full_freeze_still_discards_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')
    success = _process(
        '{"outputs":{"step":"raw_geometry.step","stl":"raw_geometry.stl"},'
        '"status":"ok"}\n'
    )

    def create_outputs(*args, writable_paths, **kwargs):
        stage = Path(writable_paths[0])
        (stage / "raw_geometry.step").write_bytes(b"step")
        (stage / "raw_geometry.stl").write_bytes(b"stl")
        return success

    def fail_after_freeze(stage, **kwargs):
        stage = Path(stage)
        metadata = stage / "compilation_metadata.json"
        metadata.write_text("partial metadata", encoding="utf-8")
        for path in stage.iterdir():
            path.chmod(0o444)
        stage.chmod(0o555)
        raise compiler.ArtifactFinalizationError("simulated post-freeze failure")

    monkeypatch.setattr(compiler, "_run_contained", create_outputs)
    monkeypatch.setattr(
        compiler,
        "finalize_compilation_artifacts",
        fail_after_freeze,
    )
    stage = tmp_path / "fully-frozen-stage"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "artifact_error"
    assert result.error_type == "ArtifactFinalizationError"
    assert "post-freeze" in (result.error or "")
    assert not stage.exists()


def test_unexpected_finalizer_failure_is_structured_and_discards_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')
    success = _process(
        '{"outputs":{"step":"raw_geometry.step","stl":"raw_geometry.stl"},'
        '"status":"ok"}\n'
    )

    def create_outputs(*args, writable_paths, **kwargs):
        stage = Path(writable_paths[0])
        (stage / "raw_geometry.step").write_bytes(b"step")
        (stage / "raw_geometry.stl").write_bytes(b"stl")
        return success

    def unexpected_failure(stage, **kwargs):
        (Path(stage) / "partial-metadata").write_text("discard", encoding="utf-8")
        raise RuntimeError("unexpected finalizer failure")

    monkeypatch.setattr(compiler, "_run_contained", create_outputs)
    monkeypatch.setattr(
        compiler,
        "finalize_compilation_artifacts",
        unexpected_failure,
    )
    stage = tmp_path / "unexpected-finalizer"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "artifact_error"
    assert result.error_type == "RuntimeError"
    assert "unexpected finalizer failure" in (result.error or "")
    assert result.containment_backend == "test-boundary"
    assert not stage.exists()


def test_stage_cleanup_failure_is_explicitly_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')
    stage = tmp_path / "cleanup-failure-stage"
    monkeypatch.setattr(
        compiler,
        "_run_contained",
        lambda *args, **kwargs: _process("", timed_out=True),
    )
    real_rmtree = compiler.shutil.rmtree

    def fail_stage_cleanup(path, *args, **kwargs):
        if Path(path) == stage:
            raise OSError("simulated cleanup failure")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(compiler.shutil, "rmtree", fail_stage_cleanup)

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "artifact_error"
    assert result.error_type == "StageCleanupError"
    assert "cleanup failure" in (result.error or "")
    assert stage.is_dir()


def test_stage_cleanup_symlink_swap_never_chmods_external_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = tmp_path / "stage"
    child = stage / "child"
    child.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("preserve", encoding="utf-8")
    outside.chmod(0o711)
    original_mode = stat.S_IMODE(outside.stat().st_mode)
    real_chmod = os.chmod
    swapped = False

    def racing_chmod(path, mode, *, dir_fd=None, follow_symlinks=True):
        nonlocal swapped
        if path == "child" and dir_fd is not None and not swapped:
            child.rmdir()
            child.symlink_to(outside, target_is_directory=True)
            swapped = True
        return real_chmod(
            path,
            mode,
            dir_fd=dir_fd,
            follow_symlinks=follow_symlinks,
        )

    monkeypatch.setattr(compiler.os, "chmod", racing_chmod)

    with pytest.raises(compiler.ArtifactFinalizationError):
        compiler._discard_stage(stage)

    assert swapped
    assert marker.read_text(encoding="utf-8") == "preserve"
    assert stat.S_IMODE(outside.stat().st_mode) == original_mode


def test_stage_cleanup_wraps_unsupported_descriptor_nofollow_chmod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = tmp_path / "stage"
    (stage / "child").mkdir(parents=True)

    def unsupported_chmod(*args, **kwargs):
        raise ValueError("chmod: cannot use dir_fd and follow_symlinks together")

    monkeypatch.setattr(compiler.os, "chmod", unsupported_chmod)

    with pytest.raises(
        compiler.ArtifactFinalizationError,
        match="dir_fd and follow_symlinks",
    ):
        compiler._discard_stage(stage)

    assert (stage / "child").is_dir()


def test_unexpected_locked_output_tree_is_discarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')
    success = _process(
        '{"outputs":{"step":"raw_geometry.step","stl":"raw_geometry.stl"},'
        '"status":"ok"}\n'
    )

    def create_unexpected_tree(*args, writable_paths, **kwargs):
        nested = Path(writable_paths[0]) / "unexpected" / "nested"
        nested.mkdir(parents=True)
        locked = nested / "locked.txt"
        locked.write_text("discard", encoding="utf-8")
        locked.chmod(0)
        nested.chmod(0)
        nested.parent.chmod(0)
        return success

    monkeypatch.setattr(compiler, "_run_contained", create_unexpected_tree)
    stage = tmp_path / "unexpected-tree"

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "artifact_error"
    assert result.error_type == "ArtifactFinalizationError"
    assert not stage.exists()


def test_preexisting_stage_is_never_modified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')
    stage = tmp_path / "owned-by-caller"
    stage.mkdir()
    marker = stage / "keep.txt"
    marker.write_text("preserve", encoding="utf-8")
    monkeypatch.setattr(
        compiler,
        "_run_contained",
        lambda *args, **kwargs: pytest.fail("must not execute"),
    )

    result = compile_recipe(recipe, {}, stage)

    assert result.status == "policy_error"
    assert result.error_type == "CompilerInputError"
    assert marker.read_text(encoding="utf-8") == "preserve"


@pytest.mark.parametrize(
    "params",
    [
        {"bad": float("nan")},
        {"bad": object()},
        {1: "non-string key"},
        {"too-deep": [[[[[[[[[[[[[[[[[0]]]]]]]]]]]]]]]]]},
    ],
    ids=["nan", "object", "key", "depth"],
)
def test_invalid_params_fail_before_stage_creation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    params: dict,
) -> None:
    recipe = _write_recipe(tmp_path, '    return cq.Workplane("XY").box(1, 1, 1)\n')
    monkeypatch.setattr(
        compiler,
        "_run_contained",
        lambda *args, **kwargs: pytest.fail("must not execute"),
    )
    stage = tmp_path / "invalid-params"

    result = compile_recipe(recipe, params, stage)

    assert result.status == "policy_error"
    assert not stage.exists()


@pytest.mark.parametrize(
    "key",
    [
        "x" * (compiler.MAX_STRING_BYTES + 1),
        "☃" * (compiler.MAX_STRING_BYTES // 3 + 1),
    ],
    ids=["ascii", "multibyte"],
)
def test_parameter_keys_obey_string_byte_limit(key: str) -> None:
    with pytest.raises(compiler.CompilerInputError, match="key exceeds"):
        compiler._canonical_params({key: 0})


def test_parameter_validation_has_global_traversal_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared: object = [0]
    for _ in range(3):
        shared = [shared] * compiler.MAX_COLLECTION_ITEMS
    monkeypatch.setattr(
        compiler.json,
        "dumps",
        lambda *args, **kwargs: pytest.fail("must reject before serialization"),
    )

    with pytest.raises(compiler.CompilerInputError, match="traversal limit"):
        compiler._canonical_params({"shared": shared})


def test_cli_emits_json_and_returns_nonzero_on_compilation_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        compiler,
        "compile_recipe",
        lambda *args, **kwargs: CompilationResult(
            status="exec_error",
            error_type="RuntimeError",
            error="failed",
        ),
    )

    exit_code = compiler.main(["recipe.py", "stage", "--params-json", '{"x":1}'])

    assert exit_code == 1
    assert json.loads(capsys.readouterr().out) == {
        "error": "failed",
        "error_type": "RuntimeError",
        "status": "exec_error",
    }
