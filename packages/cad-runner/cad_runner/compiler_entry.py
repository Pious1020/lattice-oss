"""Contained recipe compiler that exports geometry without inspecting it.

Invoked as ``python -m cad_runner.compiler_entry <config.json>`` with an exact
configuration object::

    {
        "script": "/absolute/path/to/recipe.py",
        "params": {},
        "out_dir": "/absolute/path/to/empty/stage"
    }

The parent process is responsible for source admission and OS containment.
This child imports ``build(params)`` from the admitted recipe and freezes its
raw CadQuery output as ``raw_geometry.step`` and ``raw_geometry.stl``.  It must
not calculate geometry facts; those belong to the separately isolated
verifier.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from cad_runner.runtime_diagnostics import diagnose_cadquery_exception

MAX_CONFIG_BYTES = 2 * 1024 * 1024
MAX_PROTOCOL_BYTES = 4096
MAX_ERROR_BYTES = 1024
_CONFIG_KEYS = {"script", "params", "out_dir"}
_STEP_NAME = "raw_geometry.step"
_STL_NAME = "raw_geometry.stl"
_STDOUT_FD = 1
_STDERR_FD = 2
_ERROR_TYPE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,127}$")
_ENVIRONMENT_ALLOWLIST = ("LANG", "LC_ALL", "LC_CTYPE", "TZ", "SYSTEMROOT")


class CompilerInputError(ValueError):
    """The trusted parent supplied a malformed compiler configuration."""


class RecipeContractError(TypeError):
    """The recipe did not expose the required callable/output contract."""


def _bounded_text(value: object, limit: int = MAX_ERROR_BYTES) -> str:
    encoded = str(value).encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return encoded.decode("utf-8", errors="replace")
    return encoded[:limit].decode("utf-8", errors="replace")


def _error_payload(
    exc: BaseException, *, recipe_path: Path | None = None
) -> dict[str, str]:
    """Render an untrusted exception into inert protocol primitives."""

    try:
        cadquery_diagnostic = diagnose_cadquery_exception(exc, recipe_path)
    except BaseException:
        cadquery_diagnostic = None
    if cadquery_diagnostic is not None:
        error_type, error = cadquery_diagnostic
        return {
            "status": "error",
            "error_type": error_type,
            "error": _bounded_text(error),
        }

    try:
        raw_error_type = type(exc).__name__
        if (
            type(raw_error_type) is str
            and _ERROR_TYPE.fullmatch(raw_error_type) is not None
        ):
            error_type = raw_error_type
        else:
            error_type = "CompilerError"
    except BaseException:
        error_type = "CompilerError"
    try:
        error = _bounded_text(exc) or "compiler failed"
    except BaseException:
        error = "compiler failed"
    return {
        "status": "error",
        "error_type": error_type,
        "error": error,
    }


def _emit(payload: dict[str, Any]) -> None:
    """Write one bounded JSON record without relying on recipe-mutated stdout."""

    encoded = (
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        + "\n"
    ).encode("ascii")
    if len(encoded) > MAX_PROTOCOL_BYTES:
        encoded = (
            '{"error":"compiler error","error_type":"ProtocolTooLarge",'
            '"status":"error"}\n'
        ).encode("ascii")
    view = memoryview(encoded)
    while view:
        written = os.write(_STDOUT_FD, view)
        view = view[written:]


@contextlib.contextmanager
def _silence_process_output() -> Iterator[None]:
    """Suppress Python and native output while untrusted recipe code runs."""

    sys.stdout.flush()
    sys.stderr.flush()
    saved_stdout = os.dup(_STDOUT_FD)
    saved_stderr = os.dup(_STDERR_FD)
    try:
        with open(os.devnull, "w", encoding="utf-8") as sink:
            with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                os.dup2(sink.fileno(), _STDOUT_FD)
                os.dup2(sink.fileno(), _STDERR_FD)
                try:
                    yield
                finally:
                    sink.flush()
    finally:
        os.dup2(saved_stdout, _STDOUT_FD)
        os.dup2(saved_stderr, _STDERR_FD)
        os.close(saved_stdout)
        os.close(saved_stderr)


@contextlib.contextmanager
def _scrub_untrusted_environment() -> Iterator[None]:
    """Expose only locale/runtime basics while recipe code is executing."""

    environment = os.environ
    original = dict(environment)
    preserved = {
        key: original[key] for key in _ENVIRONMENT_ALLOWLIST if key in original
    }
    environment.clear()
    environment.update(preserved)
    try:
        yield
    finally:
        environment.clear()
        environment.update(original)


def _load_config(config_arg: str) -> dict[str, Any]:
    config_path = Path(config_arg)
    if not config_path.is_absolute():
        raise CompilerInputError("config path must be absolute")
    if config_path.is_symlink():
        raise CompilerInputError("config path must not be a symlink")
    try:
        info = config_path.stat()
    except OSError as exc:
        raise CompilerInputError("config path is not a readable file") from exc
    if not stat.S_ISREG(info.st_mode):
        raise CompilerInputError("config path must be a regular file")
    if info.st_size > MAX_CONFIG_BYTES:
        raise CompilerInputError(
            f"config exceeds the {MAX_CONFIG_BYTES}-byte input limit"
        )

    try:
        raw_config = config_path.read_bytes()
        config = json.loads(
            raw_config,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError(f"non-standard JSON constant {value}")
            ),
        )
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise CompilerInputError("config must contain bounded standard JSON") from exc

    if not isinstance(config, dict) or set(config) != _CONFIG_KEYS:
        raise CompilerInputError(
            "config must contain exactly script, params, and out_dir"
        )
    if not isinstance(config["params"], dict):
        raise CompilerInputError("params must be a JSON object")

    script_path = Path(config["script"]) if isinstance(config["script"], str) else None
    if script_path is None or not script_path.is_absolute():
        raise CompilerInputError("script must be an absolute path")
    if script_path.suffix.lower() != ".py" or script_path.is_symlink():
        raise CompilerInputError("script must be a non-symlink .py file")
    try:
        script_info = script_path.stat()
    except OSError as exc:
        raise CompilerInputError("script is not a readable file") from exc
    if not stat.S_ISREG(script_info.st_mode):
        raise CompilerInputError("script must be a regular file")

    out_dir = Path(config["out_dir"]) if isinstance(config["out_dir"], str) else None
    if out_dir is None or not out_dir.is_absolute():
        raise CompilerInputError("out_dir must be an absolute path")
    if out_dir.is_symlink():
        raise CompilerInputError("out_dir must not be a symlink")
    try:
        out_info = out_dir.stat()
    except OSError as exc:
        raise CompilerInputError("out_dir must already exist") from exc
    if not stat.S_ISDIR(out_info.st_mode):
        raise CompilerInputError("out_dir must be a directory")

    return {
        "script": script_path,
        "params": config["params"],
        "out_dir": out_dir,
    }


def _load_build(script_path: Path):
    spec = importlib.util.spec_from_file_location(
        "lattice_untrusted_recipe", str(script_path)
    )
    if spec is None or spec.loader is None:
        raise RecipeContractError("recipe could not be imported")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    build = getattr(module, "build", None)
    if not callable(build):
        raise RecipeContractError("recipe must define callable build(params)")
    return build


def _checked_exportable(
    result: object,
    *,
    workplane_type,
    shape_types: tuple[type, type],
    workplane_values,
):
    """Accept raw CadQuery values using structural checks only."""

    if result is None:
        raise RecipeContractError("build(params) returned None")
    if isinstance(result, workplane_type):
        values = workplane_values(result)
        if not values:
            raise RecipeContractError("build(params) returned an empty Workplane")
        if not all(isinstance(value, shape_types) for value in values):
            raise RecipeContractError(
                "build(params) must return only Solid or Compound objects"
            )
        shapes = values
        exportable = result
    elif isinstance(result, shape_types):
        shapes = [result]
        exportable = result
    else:
        raise RecipeContractError(
            "build(params) must return a CadQuery Solid, Compound, or 3D Workplane"
        )

    for shape in shapes:
        wrapped = getattr(shape, "wrapped", None)
        if wrapped is None or wrapped.IsNull():
            raise RecipeContractError("build(params) returned null geometry")
    return exportable


def _require_cadquery_bindings(
    cq,
    *,
    workplane_type,
    shape_types: tuple[type, type],
    workplane_values,
    exporters_module,
    export_geometry,
) -> None:
    if (
        cq.Workplane is not workplane_type
        or cq.Solid is not shape_types[0]
        or cq.Compound is not shape_types[1]
        or workplane_type.vals is not workplane_values
        or cq.exporters is not exporters_module
        or exporters_module.export is not export_geometry
    ):
        raise RecipeContractError("recipe mutated CadQuery runtime bindings")


def _require_new_artifact(path: Path) -> None:
    if path.exists() or path.is_symlink():
        raise CompilerInputError(f"output {path.name} must not pre-exist")


def _require_regular_artifact(path: Path) -> None:
    if path.is_symlink():
        raise OSError(f"exporter produced a symlink for {path.name}")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
        raise OSError(f"exporter did not produce a non-empty {path.name}")


def _discard(paths: tuple[Path, ...]) -> None:
    for path in paths:
        try:
            if path.is_file() or path.is_symlink():
                path.unlink()
        except OSError:
            pass


def _compile(config: dict[str, Any]) -> None:
    import cadquery as cq

    workplane_type = cq.Workplane
    shape_types = (cq.Solid, cq.Compound)
    workplane_values = workplane_type.vals
    exporters_module = cq.exporters
    export_geometry = exporters_module.export

    step_path = config["out_dir"] / _STEP_NAME
    stl_path = config["out_dir"] / _STL_NAME
    outputs = (step_path, stl_path)
    for path in outputs:
        _require_new_artifact(path)

    try:
        with _scrub_untrusted_environment():
            build = _load_build(config["script"])
            result = build(config["params"])
            _require_cadquery_bindings(
                cq,
                workplane_type=workplane_type,
                shape_types=shape_types,
                workplane_values=workplane_values,
                exporters_module=exporters_module,
                export_geometry=export_geometry,
            )
            exportable = _checked_exportable(
                result,
                workplane_type=workplane_type,
                shape_types=shape_types,
                workplane_values=workplane_values,
            )
            export_geometry(exportable, str(step_path))
            _require_cadquery_bindings(
                cq,
                workplane_type=workplane_type,
                shape_types=shape_types,
                workplane_values=workplane_values,
                exporters_module=exporters_module,
                export_geometry=export_geometry,
            )
            export_geometry(exportable, str(stl_path))
            _require_cadquery_bindings(
                cq,
                workplane_type=workplane_type,
                shape_types=shape_types,
                workplane_values=workplane_values,
                exporters_module=exporters_module,
                export_geometry=export_geometry,
            )
        for path in outputs:
            _require_regular_artifact(path)
    except BaseException:
        _discard(outputs)
        raise


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    recipe_path: Path | None = None
    try:
        with _silence_process_output():
            try:
                if len(args) != 1:
                    raise CompilerInputError(
                        "expected exactly one config path argument"
                    )
                config = _load_config(args[0])
                recipe_path = config["script"]
                _compile(config)
            except BaseException as exc:
                payload = _error_payload(exc, recipe_path=recipe_path)
            else:
                payload = {
                    "status": "ok",
                    "outputs": {"step": _STEP_NAME, "stl": _STL_NAME},
                }
    except BaseException:
        payload = {
            "status": "error",
            "error_type": "CompilerError",
            "error": "compiler failed",
        }
    _emit(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
