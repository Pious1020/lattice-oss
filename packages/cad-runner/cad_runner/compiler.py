"""Public isolated recipe compiler for split verification.

This module admits an untrusted ``build(params)`` recipe, executes it behind
the host containment boundary, and freezes only its raw STEP/STL bytes.  It
does not import CadQuery, the measurement runner, or verifier code and does not
derive geometry facts.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cad_runner.compiler_artifacts import (
    ArtifactFinalizationError,
    finalize_compilation_artifacts,
)
from cad_runner.containment import (
    ContainedProcessResult,
    ContainmentUnavailable,
    _run_contained,
    resource_limit_diagnostic,
)
from cad_runner.source_policy import MAX_SOURCE_BYTES, SourcePolicyError, validate_source
from cad_runner.subprocess_entry import CONTAINMENT_SETUP_EXIT

DEFAULT_COMPILATION_TIMEOUT_S = 120
MAX_CONFIG_BYTES = 2 * 1024 * 1024
MAX_COLLECTION_ITEMS = 4096
MAX_JSON_DEPTH = 16
MAX_JSON_NODES = 65_536
MAX_PROTOCOL_BYTES = 4096
MAX_STRING_BYTES = 256 * 1024
_SUCCESS_OUTPUTS = {
    "step": "raw_geometry.step",
    "stl": "raw_geometry.stl",
}
_ERROR_TYPE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,127}$")
_RMTREE_AVOIDS_SYMLINK_ATTACKS = shutil.rmtree.avoids_symlink_attacks


class CompilerInputError(ValueError):
    """The caller supplied a recipe, parameter set, or stage that is unsafe."""


@dataclass(frozen=True, slots=True)
class CompilationResult:
    """Structured result from one isolated compilation attempt."""

    # ok | exec_error | timeout | policy_error | containment_error |
    # protocol_error | artifact_error
    status: str
    stage_dir: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)
    error_type: str | None = None
    error: str | None = None
    containment_backend: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def as_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"status": self.status}
        if self.stage_dir is not None:
            payload["stage_dir"] = self.stage_dir
        if self.metadata:
            payload["metadata"] = self.metadata
        if self.error_type is not None:
            payload["error_type"] = self.error_type
        if self.error is not None:
            payload["error"] = self.error
        if self.containment_backend is not None:
            payload["containment_backend"] = self.containment_backend
        return payload


def _bounded_text(value: object, limit: int = MAX_PROTOCOL_BYTES) -> str:
    encoded = str(value or "").encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return encoded.decode("utf-8", errors="replace")
    return encoded[:limit].decode("utf-8", errors="replace")


def _validate_json_value(
    value: object,
    *,
    path: str,
    depth: int = 0,
    node_budget: list[int] | None = None,
) -> None:
    if node_budget is None:
        node_budget = [0]
    node_budget[0] += 1
    if node_budget[0] > MAX_JSON_NODES:
        raise CompilerInputError(
            f"params exceed the global {MAX_JSON_NODES}-node traversal limit"
        )
    if depth > MAX_JSON_DEPTH:
        raise CompilerInputError(
            f"{path} exceeds maximum nesting depth {MAX_JSON_DEPTH}"
        )
    if value is None or isinstance(value, (bool, int, str)):
        if isinstance(value, str) and len(value.encode("utf-8")) > MAX_STRING_BYTES:
            raise CompilerInputError(f"{path} string exceeds {MAX_STRING_BYTES} bytes")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CompilerInputError(f"{path} must contain only finite numbers")
        return
    if isinstance(value, list):
        if len(value) > MAX_COLLECTION_ITEMS:
            raise CompilerInputError(f"{path} exceeds {MAX_COLLECTION_ITEMS} items")
        for index, item in enumerate(value):
            _validate_json_value(
                item,
                path=f"{path}[{index}]",
                depth=depth + 1,
                node_budget=node_budget,
            )
        return
    if isinstance(value, dict):
        if len(value) > MAX_COLLECTION_ITEMS:
            raise CompilerInputError(f"{path} exceeds {MAX_COLLECTION_ITEMS} keys")
        for key, item in value.items():
            if not isinstance(key, str):
                raise CompilerInputError(f"{path} keys must be strings")
            if len(key.encode("utf-8")) > MAX_STRING_BYTES:
                raise CompilerInputError(
                    f"{path} key exceeds {MAX_STRING_BYTES} bytes"
                )
            _validate_json_value(
                item,
                path=f"{path}.{key}",
                depth=depth + 1,
                node_budget=node_budget,
            )
        return
    raise CompilerInputError(
        f"{path} contains unsupported value type {type(value).__name__}"
    )


def _canonical_params(params: object) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise CompilerInputError("params must be a JSON object")
    _validate_json_value(params, path="params")
    try:
        encoded = json.dumps(
            params,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise CompilerInputError("params must be bounded standard JSON") from exc
    if len(encoded) > MAX_CONFIG_BYTES:
        raise CompilerInputError(
            f"serialized params exceed the {MAX_CONFIG_BYTES}-byte limit"
        )
    return json.loads(encoded)


def _read_admitted_recipe(script: str | os.PathLike[str]) -> bytes:
    try:
        candidate = Path(script)
    except TypeError as exc:
        raise CompilerInputError("recipe path must be a filesystem path") from exc
    if candidate.is_symlink() or candidate.suffix.lower() != ".py":
        raise CompilerInputError("recipe must be a non-symlink .py file")

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(candidate, flags)
    except OSError as exc:
        raise CompilerInputError("recipe is not a readable regular file") from exc

    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise CompilerInputError("recipe must be a regular file")
        if before.st_size > MAX_SOURCE_BYTES:
            raise SourcePolicyError(
                "source_too_large",
                f"source exceeds the {MAX_SOURCE_BYTES}-byte admission limit",
            )
        source = bytearray()
        while chunk := os.read(descriptor, 64 * 1024):
            source.extend(chunk)
            if len(source) > MAX_SOURCE_BYTES:
                raise SourcePolicyError(
                    "source_too_large",
                    f"source exceeds the {MAX_SOURCE_BYTES}-byte admission limit",
                )
        after = os.fstat(descriptor)
        at_path = os.stat(candidate, follow_symlinks=False)
    finally:
        os.close(descriptor)

    identity_before = (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
        before.st_ctime_ns,
    )
    identity_after = (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    )
    if (
        identity_before != identity_after
        or len(source) != after.st_size
        or not stat.S_ISREG(at_path.st_mode)
        or (at_path.st_dev, at_path.st_ino) != (after.st_dev, after.st_ino)
    ):
        raise CompilerInputError("recipe changed while it was being admitted")
    try:
        decoded = bytes(source).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CompilerInputError("recipe must be valid UTF-8") from exc
    try:
        validate_source(decoded, policy="untrusted_recipe")
    except SourcePolicyError:
        raise
    except Exception as exc:
        raise CompilerInputError(
            "source admission policy failed closed: "
            f"{type(exc).__name__}"
        ) from exc
    return bytes(source)


def _prepare_stage(path: str | os.PathLike[str]) -> Path:
    try:
        candidate = Path(path)
    except TypeError as exc:
        raise CompilerInputError("stage path must be a filesystem path") from exc
    if candidate.exists() or candidate.is_symlink():
        raise CompilerInputError("stage path must not pre-exist")
    try:
        resolved_parent = candidate.parent.resolve(strict=True)
    except OSError as exc:
        raise CompilerInputError("stage parent directory must exist") from exc
    if not resolved_parent.is_dir():
        raise CompilerInputError("stage parent path must be a directory")
    if Path(os.path.abspath(candidate.parent)) != resolved_parent:
        raise CompilerInputError("stage path must not traverse symlinked directories")
    stage = resolved_parent / candidate.name
    try:
        stage.mkdir(mode=0o700)
    except OSError as exc:
        raise CompilerInputError("stage directory could not be created") from exc
    return stage


def _write_execution_bundle(
    root: Path,
    *,
    recipe_source: bytes,
    params: dict[str, Any],
    stage: Path,
) -> Path:
    recipe_path = root / "recipe.py"
    config_path = root / "compiler_config.json"
    with recipe_path.open("xb") as recipe_file:
        recipe_file.write(recipe_source)
        recipe_file.flush()
        os.fsync(recipe_file.fileno())
    recipe_path.chmod(0o400)
    config = {
        "out_dir": str(stage),
        "params": params,
        "script": str(recipe_path),
    }
    encoded = (
        json.dumps(
            config,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")
    if len(encoded) > MAX_CONFIG_BYTES:
        raise CompilerInputError(
            f"compiler config exceeds the {MAX_CONFIG_BYTES}-byte limit"
        )
    with config_path.open("xb") as config_file:
        config_file.write(encoded)
        config_file.flush()
        os.fsync(config_file.fileno())
    config_path.chmod(0o400)
    root.chmod(0o500)
    return config_path


def _decode_process(process: ContainedProcessResult) -> CompilationResult:
    backend = process.backend
    if process.timed_out:
        detail = resource_limit_diagnostic(process)
        return CompilationResult(
            status="timeout",
            error_type="WallTimeout",
            error=detail or "isolated recipe compilation exceeded its wall-clock deadline",
            containment_backend=backend,
        )
    try:
        stdout_bytes = process.stdout.encode("utf-8")
        stderr_bytes = process.stderr.encode("utf-8")
    except UnicodeError:
        return CompilationResult(
            status="protocol_error",
            error_type="BadEncoding",
            error="compiler protocol must be valid Unicode text",
            containment_backend=backend,
        )
    output_size = len(stdout_bytes) + len(stderr_bytes)
    if (
        process.output_truncated
        or output_size > MAX_PROTOCOL_BYTES
        or len(stdout_bytes) > MAX_PROTOCOL_BYTES
    ):
        return CompilationResult(
            status="protocol_error",
            error_type="OutputTooLarge",
            error=f"compiler protocol exceeded {MAX_PROTOCOL_BYTES} bytes",
            containment_backend=backend,
        )
    if process.resource_limit_exceeded in {"cpu", "memory"}:
        kind = process.resource_limit_exceeded
        detail = resource_limit_diagnostic(process)
        assert detail is not None
        return CompilationResult(
            status="exec_error",
            error_type=(
                "CpuLimitExceeded" if kind == "cpu" else "MemoryLimitExceeded"
            ),
            error=_bounded_text(detail),
            containment_backend=backend,
        )
    if process.returncode != 0:
        if process.returncode == CONTAINMENT_SETUP_EXIT:
            return CompilationResult(
                status="containment_error",
                error_type="ContainmentSetupError",
                error=_bounded_text(process.stderr or "containment setup failed"),
                containment_backend=backend,
            )
        error_type = (
            f"ProcessSignal{-process.returncode}"
            if process.returncode < 0
            else f"ProcessExit{process.returncode}"
        )
        return CompilationResult(
            status="exec_error",
            error_type=error_type,
            error=_bounded_text(process.stderr or "isolated compiler exited abnormally"),
            containment_backend=backend,
        )
    if process.stderr:
        return CompilationResult(
            status="protocol_error",
            error_type="UnexpectedStderr",
            error=_bounded_text(process.stderr),
            containment_backend=backend,
        )
    if not process.stdout.endswith("\n") or process.stdout.count("\n") != 1:
        return CompilationResult(
            status="protocol_error",
            error_type="InvalidProtocol",
            error="compiler must emit exactly one JSON record",
            containment_backend=backend,
        )
    try:
        payload = json.loads(
            process.stdout,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError(f"non-standard JSON constant {value}")
            ),
        )
    except (json.JSONDecodeError, RecursionError, ValueError):
        return CompilationResult(
            status="protocol_error",
            error_type="BadJSON",
            error=_bounded_text(process.stdout),
            containment_backend=backend,
        )
    if not isinstance(payload, dict):
        return CompilationResult(
            status="protocol_error",
            error_type="InvalidProtocol",
            error="compiler protocol must be a JSON object",
            containment_backend=backend,
        )
    canonical_record = (
        json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n"
    )
    if process.stdout != canonical_record:
        return CompilationResult(
            status="protocol_error",
            error_type="InvalidProtocol",
            error="compiler protocol must use canonical JSON encoding",
            containment_backend=backend,
        )
    if payload.get("status") == "error":
        raw_error_type = payload.get("error_type")
        raw_error = payload.get("error")
        if (
            set(payload) != {"status", "error_type", "error"}
            or not isinstance(raw_error_type, str)
            or _ERROR_TYPE.fullmatch(raw_error_type) is None
            or not isinstance(raw_error, str)
            or not raw_error.strip()
        ):
            return CompilationResult(
                status="protocol_error",
                error_type="InvalidProtocol",
                error="compiler error protocol is malformed",
                containment_backend=backend,
            )
        return CompilationResult(
            status="exec_error",
            error_type=raw_error_type,
            error=raw_error,
            containment_backend=backend,
        )
    if (
        set(payload) != {"status", "outputs"}
        or payload.get("status") != "ok"
        or payload.get("outputs") != _SUCCESS_OUTPUTS
    ):
        return CompilationResult(
            status="protocol_error",
            error_type="InvalidProtocol",
            error="compiler success protocol or fixed output names are malformed",
            containment_backend=backend,
        )
    return CompilationResult(status="ok", containment_backend=backend)


def _discard_stage(stage: Path | None) -> None:
    if stage is None:
        return
    try:
        directory_flag = getattr(os, "O_DIRECTORY", 0)
        nofollow_flag = getattr(os, "O_NOFOLLOW", 0)
        if not directory_flag or not nofollow_flag:
            raise OSError("safe descriptor-relative cleanup is unavailable")
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        flags |= directory_flag | nofollow_flag
        try:
            stage_fd = os.open(stage, flags)
        except FileNotFoundError:
            return
        except OSError:
            if stage.is_symlink():
                stage.unlink()
                return
            raise
        try:
            _unlock_directory_tree(stage_fd, flags=flags)
        finally:
            os.close(stage_fd)
        if not _RMTREE_AVOIDS_SYMLINK_ATTACKS:
            raise OSError("symlink-safe recursive removal is unavailable")
        shutil.rmtree(stage)
    except (OSError, NotImplementedError, ValueError) as exc:
        raise ArtifactFinalizationError(
            f"failed to discard compiler stage {stage}: {exc}"
        ) from exc


def _unlock_directory_tree(directory_fd: int, *, flags: int) -> None:
    os.fchmod(directory_fd, 0o700)
    with os.scandir(directory_fd) as entries:
        child_directories = [
            entry.name
            for entry in entries
            if entry.is_dir(follow_symlinks=False)
        ]
    for child_name in child_directories:
        os.chmod(
            child_name,
            0o700,
            dir_fd=directory_fd,
            follow_symlinks=False,
        )
        child_fd = os.open(child_name, flags, dir_fd=directory_fd)
        try:
            if not stat.S_ISDIR(os.fstat(child_fd).st_mode):
                raise OSError("cleanup child changed type")
            _unlock_directory_tree(child_fd, flags=flags)
        finally:
            os.close(child_fd)


def _after_cleanup(
    stage: Path | None, result: CompilationResult
) -> CompilationResult:
    try:
        _discard_stage(stage)
    except ArtifactFinalizationError as exc:
        return CompilationResult(
            status="artifact_error",
            error_type="StageCleanupError",
            error=_bounded_text(exc),
            containment_backend=result.containment_backend,
        )
    return result


def _policy_result(exc: Exception) -> CompilationResult:
    error_type = exc.code if isinstance(exc, SourcePolicyError) else type(exc).__name__
    return CompilationResult(
        status="policy_error",
        error_type=error_type,
        error=_bounded_text(exc),
    )


def compile_recipe(
    script: str | os.PathLike[str],
    params: dict[str, Any],
    stage_dir: str | os.PathLike[str],
    *,
    timeout_s: int = DEFAULT_COMPILATION_TIMEOUT_S,
) -> CompilationResult:
    """Compile one admitted recipe into a new, immutable handoff directory."""

    stage: Path | None = None
    try:
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, int)
            or timeout_s <= 0
        ):
            raise CompilerInputError("timeout_s must be a positive integer")
        recipe_source = _read_admitted_recipe(script)
        canonical_params = _canonical_params(params)
        stage = _prepare_stage(stage_dir)
        started_at_ns = time.time_ns()
        started_monotonic_ns = time.monotonic_ns()
        with tempfile.TemporaryDirectory(
            prefix="lattice-compiler-bundle-"
        ) as temporary:
            bundle_root = Path(temporary).resolve()
            config_path = _write_execution_bundle(
                bundle_root,
                recipe_source=recipe_source,
                params=canonical_params,
                stage=stage,
            )
            try:
                process = _run_contained(
                    [
                        sys.executable,
                        "-I",
                        "-m",
                        "cad_runner.compiler_entry",
                        str(config_path),
                    ],
                    timeout_s=timeout_s,
                    writable_paths=[stage],
                    readable_paths=[bundle_root],
                    trust_mode="untrusted_recipe",
                )
            except ContainmentUnavailable:
                raise
            except Exception as exc:
                # Launch/supervision failures are infrastructure failures, not
                # caller policy rejections, and must never leak a partial stage.
                return _after_cleanup(
                    stage,
                    CompilationResult(
                        status="containment_error",
                        error_type=type(exc).__name__,
                        error=_bounded_text(exc),
                    ),
                )
        finished_at_ns = max(started_at_ns, time.time_ns())
        duration_ns = max(0, time.monotonic_ns() - started_monotonic_ns)
        decoded = _decode_process(process)
        if not decoded.ok:
            return _after_cleanup(stage, decoded)
        try:
            metadata = finalize_compilation_artifacts(
                stage,
                started_at_ns=started_at_ns,
                finished_at_ns=finished_at_ns,
                duration_ns=duration_ns,
            )
        except ArtifactFinalizationError:
            raise
        except Exception as exc:
            return _after_cleanup(
                stage,
                CompilationResult(
                    status="artifact_error",
                    error_type=type(exc).__name__,
                    error=_bounded_text(exc),
                    containment_backend=process.backend,
                ),
            )
        return CompilationResult(
            status="ok",
            stage_dir=str(stage),
            metadata=metadata,
            containment_backend=process.backend,
        )
    except ContainmentUnavailable as exc:
        return _after_cleanup(
            stage,
            CompilationResult(
                status="containment_error",
                error_type=type(exc).__name__,
                error=_bounded_text(exc),
            ),
        )
    except ArtifactFinalizationError as exc:
        return _after_cleanup(
            stage,
            CompilationResult(
                status="artifact_error",
                error_type=type(exc).__name__,
                error=_bounded_text(exc),
            ),
        )
    except (OSError, UnicodeError, ValueError, TypeError, SourcePolicyError) as exc:
        return _after_cleanup(stage, _policy_result(exc))


def _parse_params_json(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(
            raw,
            parse_constant=lambda item: (_ for _ in ()).throw(
                ValueError(f"non-standard JSON constant {item}")
            ),
        )
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise argparse.ArgumentTypeError("--params-json must be standard JSON") from exc
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("--params-json must contain a JSON object")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compile an untrusted CadQuery recipe into frozen raw geometry."
    )
    parser.add_argument("recipe", help="path to a recipe defining build(params)")
    parser.add_argument("stage_dir", help="new directory for the frozen handoff")
    parser.add_argument(
        "--params-json",
        default={},
        type=_parse_params_json,
        help="JSON object injected into build(params) (default: {})",
    )
    parser.add_argument(
        "--timeout-s",
        default=DEFAULT_COMPILATION_TIMEOUT_S,
        type=int,
        help=f"wall timeout in seconds (default: {DEFAULT_COMPILATION_TIMEOUT_S})",
    )
    args = parser.parse_args(argv)
    result = compile_recipe(
        args.recipe,
        args.params_json,
        args.stage_dir,
        timeout_s=args.timeout_s,
    )
    print(
        json.dumps(
            result.as_dict(),
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
    )
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "CompilationResult",
    "CompilerInputError",
    "DEFAULT_COMPILATION_TIMEOUT_S",
    "compile_recipe",
    "main",
]
