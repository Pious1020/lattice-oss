from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

import cad_runner.compiler as compiler
import cad_runner.containment as containment
from cad_runner.containment import ContainmentCapabilities


CONTROLLED_TEST_CAPABILITIES = ContainmentCapabilities(
    platform="test",
    backend="test-controlled-process",
    resource_limits=True,
    network_enforced=True,
    filesystem_write_enforced=True,
    process_limit_enforced=True,
    strong_untrusted=True,
)


def _controlled_process_boundary(
    command,
    *,
    timeout_s,
    writable_paths,
    readable_paths,
    trust_mode,
):
    """Use the real process launcher for controlled test recipes only."""

    assert trust_mode == "untrusted_recipe"
    return containment._run_contained(
        command,
        timeout_s=timeout_s,
        writable_paths=writable_paths,
        readable_paths=readable_paths,
        trust_mode=trust_mode,
        capabilities=CONTROLLED_TEST_CAPABILITIES,
    )


def _write_recipe(tmp_path: Path, name: str, source: str) -> Path:
    recipe = tmp_path / f"{name}.py"
    recipe.write_text(source, encoding="utf-8")
    return recipe


def _assert_step_and_stl_readable(stage: Path) -> None:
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


@pytest.mark.parametrize(
    ("name", "source", "params"),
    [
        (
            "vented_enclosure",
            """import cadquery as cq


def build(params):
    length = 72.0
    width = 48.0
    height = 24.0
    wall = 2.4
    boss_radius = 3.5
    outer = cq.Workplane("XY").box(length, width, height)
    inner = cq.Workplane("XY").box(
        length - 2 * wall,
        width - 2 * wall,
        height - wall,
    ).translate((0, 0, wall / 2))
    shell = outer.cut(inner)
    points = [
        (-length / 2 + 3 * wall, -width / 2 + 3 * wall),
        (length / 2 - 3 * wall, -width / 2 + 3 * wall),
        (-length / 2 + 3 * wall, width / 2 - 3 * wall),
        (length / 2 - 3 * wall, width / 2 - 3 * wall),
    ]
    bosses = cq.Workplane("XY").pushPoints(points).circle(boss_radius).extrude(
        height / 2
    )
    return shell.union(bosses).faces(">Z").workplane().pushPoints(points).hole(
        float(params["hole_diameter"])
    )
""",
            {
                "hole_diameter": 2.8,
            },
        ),
        (
            "lofted_adapter",
            """import cadquery as cq


def build(params):
    body = (
        cq.Workplane("XY")
        .circle(18.0)
        .workplane(offset=14.7)
        .polygon(8, 14.76)
        .workplane(offset=27.3)
        .circle(8.64)
        .loft(combine=True)
    )
    return body.faces(">Z").workplane().hole(float(params["bore"]))
""",
            {"bore": 8.0},
        ),
    ],
    ids=["vented-enclosure", "lofted-adapter"],
)
def test_complex_geometry_survives_compile_freeze_and_reimport(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    source: str,
    params: dict[str, float],
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _controlled_process_boundary)
    recipe = _write_recipe(tmp_path, name, source)
    stage = tmp_path / f"{name}-stage"

    result = compiler.compile_recipe(recipe, params, stage, timeout_s=30)

    assert result.ok, result.as_dict()
    assert result.containment_backend == "test-controlled-process"
    assert result.metadata["measurements_performed"] is False
    assert result.metadata["bounding_box_mm"] is None
    assert result.metadata["artifacts"]["raw_geometry.step"]["size_bytes"] > 1_000
    assert result.metadata["artifacts"]["raw_geometry.stl"]["size_bytes"] > 500
    _assert_step_and_stl_readable(stage)


def test_parameter_change_changes_frozen_geometry_footprints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _controlled_process_boundary)
    recipe = _write_recipe(
        tmp_path,
        "parameterized",
        """import cadquery as cq


def build(params):
    return cq.Workplane("XY").box(
        float(params["length"]),
        float(params["width"]),
        float(params["height"]),
    )
""",
    )

    first = compiler.compile_recipe(
        recipe,
        {"length": 10.0, "width": 8.0, "height": 4.0},
        tmp_path / "first",
        timeout_s=30,
    )
    second = compiler.compile_recipe(
        recipe,
        {"length": 13.0, "width": 8.0, "height": 4.0},
        tmp_path / "second",
        timeout_s=30,
    )

    assert first.ok and second.ok
    first_hashes = {
        name: facts["sha256"]
        for name, facts in first.metadata["artifacts"].items()
    }
    second_hashes = {
        name: facts["sha256"]
        for name, facts in second.metadata["artifacts"].items()
    }
    assert first_hashes.keys() == second_hashes.keys()
    assert all(first_hashes[name] != second_hashes[name] for name in first_hashes)


def test_raw_solid_root_is_rejected_by_untrusted_recipe_policy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _controlled_process_boundary)
    recipe = _write_recipe(
        tmp_path,
        "raw-solid",
        """import cadquery as cq


def build(params):
    return cq.Solid.makeBox(12, 9, float(params["height"]))
""",
    )
    stage = tmp_path / "raw-solid-stage"

    result = compiler.compile_recipe(recipe, {"height": 6.0}, stage, timeout_s=30)

    assert not result.ok
    assert result.status == "policy_error"
    # The RETURN contract refuses this now, not the call allowlist. `cq.Solid.makeBox`
    # became a legal call when the policy stopped withholding the geometry classes --
    # makeLoft, makeHelix and every other low-level constructor live there, and a
    # bolt cannot be threaded without one. What a build may RETURN did not change: a
    # raw Solid is still rejected, and `invalid_recipe_result` says so more precisely
    # than `api_not_allowed` did, because the call is fine and the result is not.
    assert result.error_type == "invalid_recipe_result"
    assert not stage.exists()


def test_multibody_workplane_is_exportable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _controlled_process_boundary)
    recipe = _write_recipe(
        tmp_path,
        "multi-body",
        """import cadquery as cq


def build(params):
    points = [(-12, 0), (12, 0)]
    return cq.Workplane("XY").pushPoints(points).box(8, 8, 8)
""",
    )
    stage = tmp_path / "multi-body-stage"

    result = compiler.compile_recipe(recipe, {}, stage, timeout_s=30)

    assert result.ok, result.as_dict()
    _assert_step_and_stl_readable(stage)


def test_patterned_geometry_compiles_with_generous_performance_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _controlled_process_boundary)
    recipe = _write_recipe(
        tmp_path,
        "patterned_plate",
        """import cadquery as cq


def build(params):
    points = [
        (x * 8.0, y * 8.0)
        for x in range(-3, 4)
        for y in range(-3, 4)
    ]
    return (
        cq.Workplane("XY")
        .box(64.0, 64.0, 3.0)
        .faces(">Z")
        .workplane()
        .pushPoints(points)
        .hole(float(params["hole_diameter"]))
    )
""",
    )
    stage = tmp_path / "patterned-stage"
    started = time.perf_counter()

    result = compiler.compile_recipe(
        recipe,
        {
            "hole_diameter": 3.2,
        },
        stage,
        timeout_s=30,
    )
    elapsed = time.perf_counter() - started

    assert result.ok, result.as_dict()
    assert elapsed < 30
    duration_seconds = result.metadata["timing"]["duration_ns"] / 1_000_000_000
    assert 0 < duration_seconds <= elapsed < 30
    assert elapsed - duration_seconds < 5
    assert result.metadata["artifacts"]["raw_geometry.step"]["size_bytes"] > 10_000
    assert result.metadata["artifacts"]["raw_geometry.stl"]["size_bytes"] > 5_000


def test_real_process_group_timeout_is_bounded_and_cleans_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _controlled_process_boundary)
    recipe = _write_recipe(
        tmp_path,
        "never_finishes",
        """import cadquery as cq


def build(params):
    for index in range(int(params["iterations"])):
        pass
    return cq.Workplane("XY").box(1, 1, 1)
""",
    )
    stage = tmp_path / "timed-out-stage"
    started = time.perf_counter()

    result = compiler.compile_recipe(
        recipe,
        {"iterations": 1_000_000_000_000},
        stage,
        timeout_s=1,
    )
    elapsed = time.perf_counter() - started

    assert result.status == "timeout", result.as_dict()
    assert result.error_type == "WallTimeout"
    assert result.containment_backend == "test-controlled-process"
    assert elapsed < 10
    assert not stage.exists()


def test_cli_success_payload_matches_frozen_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(compiler, "_run_contained", _controlled_process_boundary)
    recipe = _write_recipe(
        tmp_path,
        "cli_box",
        """import cadquery as cq


def build(params):
    return cq.Workplane("XY").box(
        float(params["x"]), float(params["y"]), float(params["z"])
    )
""",
    )
    stage = tmp_path / "cli-stage"

    exit_code = compiler.main(
        [
            str(recipe),
            str(stage),
            "--params-json",
            '{"x":9,"y":7,"z":5}',
            "--timeout-s",
            "30",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["status"] == "ok"
    assert payload["stage_dir"] == str(stage)
    assert payload["metadata"] == json.loads(
        (stage / "compilation_metadata.json").read_text()
    )
