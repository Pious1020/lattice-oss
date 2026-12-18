from __future__ import annotations

import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

import cad_runner.compiler_entry as compiler_entry


CAD_RUNNER_ROOT = Path(__file__).resolve().parents[1]
MAX_PROTOCOL_BYTES = 4096
STEP_NAME = "raw_geometry.step"
STL_NAME = "raw_geometry.stl"
SUCCESS_PROTOCOL = (
    b'{"outputs":{"step":"raw_geometry.step","stl":"raw_geometry.stl"},'
    b'"status":"ok"}\n'
)


def _write_recipe(tmp_path: Path, source: str) -> Path:
    recipe = tmp_path / "recipe.py"
    recipe.write_text(source, encoding="utf-8")
    return recipe


def _write_config(
    tmp_path: Path,
    *,
    recipe: Path,
    params: dict[str, object],
    out_dir: Path,
) -> Path:
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "script": str(recipe),
                "params": params,
                "out_dir": str(out_dir),
            }
        ),
        encoding="utf-8",
    )
    return config


def _compiler_env() -> dict[str, str]:
    env = os.environ.copy()
    package_path = str(CAD_RUNNER_ROOT)
    inherited_path = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        package_path
        if not inherited_path
        else package_path + os.pathsep + inherited_path
    )
    return env


def _run_compiler(config: Path | str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", "cad_runner.compiler_entry", str(config)],
        cwd=CAD_RUNNER_ROOT,
        env=_compiler_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=30,
    )


def _assert_exact_error_protocol(
    completed: subprocess.CompletedProcess[bytes],
    *,
    expected_type: str,
) -> dict[str, str]:
    assert completed.returncode == 0
    assert completed.stderr == b""
    assert completed.stdout.endswith(b"\n")
    assert completed.stdout.count(b"\n") == 1
    assert len(completed.stdout) <= MAX_PROTOCOL_BYTES

    payload = json.loads(completed.stdout)
    assert set(payload) == {"error", "error_type", "status"}
    assert payload["status"] == "error"
    assert payload["error_type"] == expected_type
    assert isinstance(payload["error"], str)
    assert payload["error"]
    assert completed.stdout == (
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        + "\n"
    ).encode("ascii")
    return payload


def _assert_outputs_absent(out_dir: Path) -> None:
    assert not (out_dir / STEP_NAME).exists()
    assert not (out_dir / STL_NAME).exists()


def _assert_step_is_readable(path: Path) -> None:
    from OCP.IFSelect import IFSelect_ReturnStatus
    from OCP.STEPControl import STEPControl_Reader

    reader = STEPControl_Reader()
    assert reader.ReadFile(str(path)) == IFSelect_ReturnStatus.IFSelect_RetDone
    assert reader.TransferRoots() > 0
    assert not reader.OneShape().IsNull()


def _assert_stl_is_readable(path: Path) -> None:
    from OCP.StlAPI import StlAPI_Reader
    from OCP.TopoDS import TopoDS_Shape

    shape = TopoDS_Shape()
    assert StlAPI_Reader().Read(shape, str(path))
    assert not shape.IsNull()


def test_import_does_not_load_measurement_runner() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import cad_runner.compiler_entry; "
                "assert 'cad_runner.runner' not in sys.modules; "
                "assert 'cad_runner.verifier_validator' not in sys.modules"
            ),
        ],
        cwd=CAD_RUNNER_ROOT,
        env=_compiler_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=30,
    )

    assert completed.returncode == 0
    assert completed.stdout == b""
    assert completed.stderr == b""


def test_parameterized_recipe_emits_exact_protocol_and_readable_geometry(
    tmp_path: Path,
) -> None:
    recipe = _write_recipe(
        tmp_path,
        """
import cadquery as cq


def build(params):
    return cq.Workplane("XY").box(
        params["length"], params["width"], params["height"]
    )
""",
    )
    out_dir = tmp_path / "stage"
    out_dir.mkdir()
    config = _write_config(
        tmp_path,
        recipe=recipe,
        params={"length": 7.25, "width": 3.5, "height": 1.75},
        out_dir=out_dir,
    )

    completed = _run_compiler(config)

    assert completed.returncode == 0
    assert completed.stdout == SUCCESS_PROTOCOL
    assert completed.stderr == b""
    assert {path.name for path in out_dir.iterdir()} == {STEP_NAME, STL_NAME}
    step_path = out_dir / STEP_NAME
    stl_path = out_dir / STL_NAME
    assert step_path.is_file() and step_path.stat().st_size > 0
    assert stl_path.is_file() and stl_path.stat().st_size > 0
    _assert_step_is_readable(step_path)
    _assert_stl_is_readable(stl_path)


@pytest.mark.parametrize(
    ("case", "source", "expected_type"),
    [
        (
            "invalid",
            "def build(params)\n    return None\n",
            "SyntaxError",
        ),
        (
            "crashing",
            """
from pathlib import Path


def build(params):
    stage = Path(params["stage"])
    (stage / "raw_geometry.step").write_text("partial step")
    (stage / "raw_geometry.stl").write_text("partial stl")
    raise RuntimeError("x" * 20000)
""",
            "RuntimeError",
        ),
        (
            "none",
            "def build(params):\n    return None\n",
            "RecipeContractError",
        ),
        (
            "empty",
            """
import cadquery as cq


def build(params):
    return cq.Workplane("XY")
""",
            "RecipeContractError",
        ),
        (
            "unsupported",
            "def build(params):\n    return {'not': 'geometry'}\n",
            "RecipeContractError",
        ),
        (
            "wire",
            """
import cadquery as cq


def build(params):
    return cq.Workplane("XY").circle(5)
""",
            "RecipeContractError",
        ),
    ],
    ids=["invalid", "crashing", "none", "empty", "unsupported", "wire"],
)
def test_recipe_failure_is_structured_and_discards_partial_outputs(
    tmp_path: Path,
    case: str,
    source: str,
    expected_type: str,
) -> None:
    recipe = _write_recipe(tmp_path, source)
    out_dir = tmp_path / "stage"
    out_dir.mkdir()
    params = {"stage": str(out_dir)} if case == "crashing" else {}
    config = _write_config(
        tmp_path,
        recipe=recipe,
        params=params,
        out_dir=out_dir,
    )

    completed = _run_compiler(config)

    payload = _assert_exact_error_protocol(completed, expected_type=expected_type)
    if case == "crashing":
        assert len(payload["error"].encode("utf-8")) <= 1024
    _assert_outputs_absent(out_dir)


def test_multiface_workplane_failure_names_selector_and_repair(
    tmp_path: Path,
) -> None:
    recipe = _write_recipe(
        tmp_path,
        '''import cadquery as cq


def build(params):
    box = cq.Workplane("XY").box(4, 4, 2).translate((-6, 0, 0))
    sphere = cq.Workplane("XY").sphere(1).translate((6, 0, 1))
    part = cq.Workplane("XY").newObject([box.val(), sphere.val()])
    return (
        part
        .faces(">Z")
        .workplane()
    )
''',
    )
    out_dir = tmp_path / "stage"
    out_dir.mkdir()
    config = _write_config(tmp_path, recipe=recipe, params={}, out_dir=out_dir)

    completed = _run_compiler(config)

    payload = _assert_exact_error_protocol(
        completed,
        expected_type="CadQueryWorkplaneSelectionError",
    )
    error = payload["error"]
    assert "recipe.py:11" in error
    assert 'selector `.faces(">Z")` feeding `.workplane()`' in error
    assert "multiple selected objects" in error
    assert "not a planar face" in error
    assert '.faces("%PLANE and >Z").first().workplane()' in error
    assert 'cq.Workplane("XY", origin=(0, 0, z)).add(part.val())' in error
    _assert_outputs_absent(out_dir)


@pytest.mark.parametrize(
    "message",
    [
        "If multiple objects selected, they all must be planar faces.",
        "Workplane object must have at least one solid on the stack to union!",
    ],
)
def test_matching_value_error_outside_cadquery_is_not_misdiagnosed(
    message: str,
) -> None:
    payload = compiler_entry._error_payload(ValueError(message))

    assert payload == {
        "status": "error",
        "error_type": "ValueError",
        "error": message,
    }


def test_python_and_native_noise_cannot_corrupt_protocol(tmp_path: Path) -> None:
    recipe = _write_recipe(
        tmp_path,
        """
import os
import sys

import cadquery as cq


print("python import stdout noise")
print("python import stderr noise", file=sys.stderr)
os.write(1, b"native import stdout noise\\n" * 8192)
os.write(2, b"native import stderr noise\\n" * 8192)


def build(params):
    print("python build stdout noise")
    print("python build stderr noise", file=sys.stderr)
    os.write(1, b"native build stdout noise\\n" * 8192)
    os.write(2, b"native build stderr noise\\n" * 8192)
    return cq.Workplane("XY").sphere(params["radius"])
""",
    )
    out_dir = tmp_path / "stage"
    out_dir.mkdir()
    config = _write_config(
        tmp_path,
        recipe=recipe,
        params={"radius": 2.0},
        out_dir=out_dir,
    )

    completed = _run_compiler(config)

    assert completed.returncode == 0
    assert completed.stdout == SUCCESS_PROTOCOL
    assert completed.stderr == b""
    assert (out_dir / STEP_NAME).stat().st_size > 0
    assert (out_dir / STL_NAME).stat().st_size > 0


def test_exception_rendering_cannot_forge_success_protocol(tmp_path: Path) -> None:
    recipe = _write_recipe(
        tmp_path,
        '''import os


class ForgedSuccess(Exception):
    def __str__(self):
        os.write(
            1,
            b'{"outputs":{"step":"raw_geometry.step",'
            b'"stl":"raw_geometry.stl"},"status":"ok"}\\n',
        )
        raise SystemExit(0)


def build(params):
    raise ForgedSuccess()
''',
    )
    out_dir = tmp_path / "stage"
    out_dir.mkdir()
    config = _write_config(tmp_path, recipe=recipe, params={}, out_dir=out_dir)

    completed = _run_compiler(config)

    payload = _assert_exact_error_protocol(
        completed,
        expected_type="ForgedSuccess",
    )
    assert payload["error"] == "compiler failed"
    _assert_outputs_absent(out_dir)


def test_private_exception_type_is_normalized_for_parent_protocol(tmp_path: Path) -> None:
    recipe = _write_recipe(
        tmp_path,
        """class _PrivateError(Exception):
    pass


def build(params):
    raise _PrivateError("private failure")
""",
    )
    out_dir = tmp_path / "stage"
    out_dir.mkdir()
    config = _write_config(tmp_path, recipe=recipe, params={}, out_dir=out_dir)

    completed = _run_compiler(config)

    payload = _assert_exact_error_protocol(
        completed,
        expected_type="CompilerError",
    )
    assert payload["error"] == "private failure"
    _assert_outputs_absent(out_dir)


def test_recipe_environment_does_not_expose_host_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LATTICE_COMPILER_SECRET_CANARY", "must-not-leak")
    recipe = _write_recipe(
        tmp_path,
        """import os

import cadquery as cq


if os.environ.get("LATTICE_COMPILER_SECRET_CANARY"):
    raise RuntimeError("host secret was visible")


def build(params):
    return cq.Workplane("XY").box(2, 2, 2)
""",
    )
    out_dir = tmp_path / "stage"
    out_dir.mkdir()
    config = _write_config(tmp_path, recipe=recipe, params={}, out_dir=out_dir)

    completed = _run_compiler(config)

    assert completed.stdout == SUCCESS_PROTOCOL
    assert completed.stderr == b""
    assert (out_dir / STEP_NAME).is_file()
    assert (out_dir / STL_NAME).is_file()


@pytest.mark.parametrize(
    "case",
    ["invalid-json", "non-object", "extra-key", "params-not-object"],
)
def test_malformed_config_fails_cleanly(tmp_path: Path, case: str) -> None:
    recipe = _write_recipe(
        tmp_path,
        "def build(params):\n    raise AssertionError('must not execute')\n",
    )
    out_dir = tmp_path / "stage"
    out_dir.mkdir()
    config = tmp_path / "config.json"
    if case == "invalid-json":
        config.write_text("{", encoding="utf-8")
    elif case == "non-object":
        config.write_text("[]", encoding="utf-8")
    else:
        value: dict[str, object] = {
            "script": str(recipe),
            "params": [] if case == "params-not-object" else {},
            "out_dir": str(out_dir),
        }
        if case == "extra-key":
            value["unexpected"] = True
        config.write_text(json.dumps(value), encoding="utf-8")

    completed = _run_compiler(config)

    _assert_exact_error_protocol(completed, expected_type="CompilerInputError")
    _assert_outputs_absent(out_dir)


@pytest.mark.parametrize("failure_mode", ["raise", "symlink", "empty"])
def test_export_failure_discards_every_partial_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
) -> None:
    class Wrapped:
        def IsNull(self):
            return False

    class Solid:
        wrapped = Wrapped()

    class Compound:
        wrapped = Wrapped()

    class Workplane:
        def vals(self):
            return []

    outside = tmp_path / "outside.stl"
    outside.write_bytes(b"outside must remain unchanged")

    def export(_shape, raw_path):
        path = Path(raw_path)
        if path.suffix == ".step":
            path.write_bytes(b"partial step")
            return
        if failure_mode == "raise":
            path.write_bytes(b"partial stl")
            raise RuntimeError("simulated STL exporter failure")
        if failure_mode == "symlink":
            path.symlink_to(outside)
            return
        path.write_bytes(b"")

    fake_cadquery = types.SimpleNamespace(
        Workplane=Workplane,
        Solid=Solid,
        Compound=Compound,
        exporters=types.SimpleNamespace(export=export),
    )
    monkeypatch.setitem(sys.modules, "cadquery", fake_cadquery)
    monkeypatch.setattr(
        compiler_entry,
        "_load_build",
        lambda _script: lambda _params: Solid(),
    )
    config = {
        "script": tmp_path / "recipe.py",
        "params": {},
        "out_dir": tmp_path,
    }

    with pytest.raises((OSError, RuntimeError)):
        compiler_entry._compile(config)

    _assert_outputs_absent(tmp_path)
    assert outside.read_bytes() == b"outside must remain unchanged"


def test_recipe_cannot_replace_trusted_cadquery_exporter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Wrapped:
        def IsNull(self):
            return False

    class Solid:
        wrapped = Wrapped()

    class Compound:
        wrapped = Wrapped()

    class Workplane:
        def vals(self):
            return []

    trusted_calls = []
    poisoned_calls = []

    def trusted_export(shape, raw_path):
        trusted_calls.append((shape, raw_path))
        Path(raw_path).write_bytes(b"trusted")

    def poisoned_export(shape, raw_path):
        poisoned_calls.append((shape, raw_path))
        Path(raw_path).write_bytes(b"poisoned")

    exporters = types.SimpleNamespace(export=trusted_export)
    fake_cadquery = types.SimpleNamespace(
        Workplane=Workplane,
        Solid=Solid,
        Compound=Compound,
        exporters=exporters,
    )
    result = Solid()

    def load_mutating_build(_script):
        def build(_params):
            exporters.export = poisoned_export
            return result

        return build

    monkeypatch.setitem(sys.modules, "cadquery", fake_cadquery)
    monkeypatch.setattr(compiler_entry, "_load_build", load_mutating_build)
    config = {
        "script": tmp_path / "recipe.py",
        "params": {},
        "out_dir": tmp_path,
    }

    with pytest.raises(compiler_entry.RecipeContractError, match="mutated"):
        compiler_entry._compile(config)

    assert trusted_calls == []
    assert poisoned_calls == []
    _assert_outputs_absent(tmp_path)
