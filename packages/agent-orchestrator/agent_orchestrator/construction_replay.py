"""Hash-bound construction records and verifier-owned generated-CAD replay."""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any, Literal

from cad_runner import run_generated_part_source
from cad_runner.runner import verify_generated_step_artifact_with_declared_structure
from virtual_cad.stl_scene import StlSceneError, parse_stl


CONSTRUCTION_RECORD_CONTRACT_VERSION = "lattice.cad-construction-record/2"
_CONSTRUCTION_RECORD_CONTRACT_VERSION_V1 = "lattice.cad-construction-record/1"
CONSTRUCTION_REPLAY_HAUSDORFF_TOLERANCE_MM = 0.01
_MAX_RECORD_BYTES = 512 * 1024
_MAX_SOURCE_BYTES = 256 * 1024
_MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
_MAX_HAUSDORFF_POINTS = 20_000
_MAX_EXPECTED_SOLID_COUNT = 64
_SHA256_LENGTH = 64
_LIBRARY_DISTRIBUTIONS = (
    "cadquery",
    "cadquery-ocp",
    "numpy",
    "scipy",
    "lattice-cad-runner",
    "lattice-virtual-cad",
)

ReplayOutcomeName = Literal[
    "exact_digest_match",
    "tessellated_hausdorff_match",
    "artifact_binding_mismatch",
    "kernel_version_mismatch",
    "library_version_mismatch",
    "invalid_construction_record",
    "replay_execution_failed",
    "replay_digest_mismatch",
]


class ConstructionRecordError(ValueError):
    """A construction record is malformed or cannot be pinned."""


@dataclass(frozen=True, slots=True)
class ConstructionReplayResult:
    """Admissibility result for one verifier-owned construction replay."""

    outcome: ReplayOutcomeName
    admissible: bool
    claim_verdict: str
    comparison_strength: str | None
    recorded_step_sha256: str | None
    replayed_step_sha256: str | None = None
    recorded_kernel_version: str | None = None
    available_kernel_version: str | None = None
    canonical_digest_match: bool = False
    hausdorff_distance_mm: float | None = None
    hausdorff_tolerance_mm: float = CONSTRUCTION_REPLAY_HAUSDORFF_TOLERANCE_MM
    detail: str | None = None

    def to_mapping(self) -> dict[str, object]:
        return {
            "admissible": self.admissible,
            "available_kernel_version": self.available_kernel_version,
            "canonical_digest_match": self.canonical_digest_match,
            "claim_verdict": self.claim_verdict,
            "comparison_strength": self.comparison_strength,
            "detail": self.detail,
            "hausdorff_distance_mm": self.hausdorff_distance_mm,
            "hausdorff_tolerance_mm": self.hausdorff_tolerance_mm,
            "outcome": self.outcome,
            "recorded_kernel_version": self.recorded_kernel_version,
            "recorded_step_sha256": self.recorded_step_sha256,
            "replayed_step_sha256": self.replayed_step_sha256,
        }


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == _SHA256_LENGTH
        and all(character in "0123456789abcdef" for character in value)
    )


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _json_value(value: object, *, path: str = "parameters", depth: int = 0) -> None:
    if depth > 16:
        raise ConstructionRecordError(f"{path} exceeds the nesting bound")
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ConstructionRecordError(f"{path} contains a non-finite number")
        return
    if isinstance(value, list):
        if len(value) > 10_000:
            raise ConstructionRecordError(f"{path} exceeds the sequence bound")
        for index, item in enumerate(value):
            _json_value(item, path=f"{path}[{index}]", depth=depth + 1)
        return
    if isinstance(value, dict):
        if len(value) > 10_000 or not all(
            isinstance(key, str) and key and "\x00" not in key for key in value
        ):
            raise ConstructionRecordError(f"{path} has invalid object keys")
        for key, item in value.items():
            _json_value(item, path=f"{path}.{key}", depth=depth + 1)
        return
    raise ConstructionRecordError(f"{path} is not JSON data")


def current_construction_runtime() -> dict[str, object]:
    """Return the exact CAD-kernel and library versions available to replay."""

    versions: dict[str, str] = {}
    for distribution in _LIBRARY_DISTRIBUTIONS:
        try:
            version = importlib_metadata.version(distribution)
        except importlib_metadata.PackageNotFoundError as exc:
            raise ConstructionRecordError(
                f"construction runtime distribution {distribution!r} is unavailable"
            ) from exc
        if not version or len(version) > 128 or "\x00" in version:
            raise ConstructionRecordError(
                f"construction runtime distribution {distribution!r} is unpinned"
            )
        versions[distribution] = version
    return {
        "cad_kernel": {
            "distribution": "cadquery-ocp",
            "name": "OpenCascade",
            "version": versions["cadquery-ocp"],
        },
        "libraries": versions,
    }


def create_construction_record(
    *,
    source: str,
    parameters: Mapping[str, Any],
    artifact_sha256: str,
    artifact_size_bytes: int,
    runtime: Mapping[str, object] | None = None,
    declared_output_structure: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Create a v2 record with a strict host-derived output declaration."""

    structure = (
        {"expected_solid_count": 1}
        if declared_output_structure is None
        else dict(declared_output_structure)
    )
    record = {
        "artifact": {
            "kind": "step",
            "sha256": artifact_sha256,
            "size_bytes": artifact_size_bytes,
        },
        "contract_version": CONSTRUCTION_RECORD_CONTRACT_VERSION,
        "declared_output_structure": structure,
        "parameters": dict(parameters),
        "recipe": {
            "entrypoint": "build",
            "language": "python",
            "source": source,
            "source_sha256": (
                hashlib.sha256(source.encode("utf-8")).hexdigest()
                if isinstance(source, str)
                else ""
            ),
        },
        "runtime": dict(runtime) if runtime is not None else current_construction_runtime(),
    }
    validate_construction_record(record)
    return record


def validate_construction_record(record: Mapping[str, object]) -> None:
    """Validate the complete v1 schema without accepting unknown fields."""

    if not isinstance(record, Mapping):
        raise ConstructionRecordError("construction record has an invalid schema")
    contract_version = record.get("contract_version")
    expected_fields = {
        "artifact",
        "contract_version",
        "parameters",
        "recipe",
        "runtime",
    }
    if contract_version == CONSTRUCTION_RECORD_CONTRACT_VERSION:
        expected_fields.add("declared_output_structure")
    elif contract_version != _CONSTRUCTION_RECORD_CONTRACT_VERSION_V1:
        raise ConstructionRecordError("construction record contract is unsupported")
    if set(record) != expected_fields:
        raise ConstructionRecordError("construction record has an invalid schema")
    if contract_version == CONSTRUCTION_RECORD_CONTRACT_VERSION:
        structure = record.get("declared_output_structure")
        expected_solid_count = (
            structure.get("expected_solid_count")
            if isinstance(structure, Mapping)
            else None
        )
        if (
            not isinstance(structure, Mapping)
            or set(structure) != {"expected_solid_count"}
            or isinstance(expected_solid_count, bool)
            or not isinstance(expected_solid_count, int)
            or not 1 <= expected_solid_count <= _MAX_EXPECTED_SOLID_COUNT
        ):
            raise ConstructionRecordError(
                "construction record output structure declaration is invalid"
            )

    artifact = record.get("artifact")
    if not isinstance(artifact, Mapping) or set(artifact) != {
        "kind",
        "sha256",
        "size_bytes",
    }:
        raise ConstructionRecordError("construction record artifact binding is invalid")
    size = artifact.get("size_bytes")
    if (
        artifact.get("kind") != "step"
        or not _is_sha256(artifact.get("sha256"))
        or isinstance(size, bool)
        or not isinstance(size, int)
        or not 0 < size <= _MAX_ARTIFACT_BYTES
    ):
        raise ConstructionRecordError("construction record STEP binding is invalid")

    recipe = record.get("recipe")
    if not isinstance(recipe, Mapping) or set(recipe) != {
        "entrypoint",
        "language",
        "source",
        "source_sha256",
    }:
        raise ConstructionRecordError("construction record recipe is invalid")
    source = recipe.get("source")
    if (
        recipe.get("entrypoint") != "build"
        or recipe.get("language") != "python"
        or not isinstance(source, str)
        or not source
        or "\x00" in source
        or len(source.encode("utf-8")) > _MAX_SOURCE_BYTES
        or recipe.get("source_sha256")
        != hashlib.sha256(source.encode("utf-8")).hexdigest()
    ):
        raise ConstructionRecordError("construction record recipe binding is invalid")

    parameters = record.get("parameters")
    if not isinstance(parameters, dict):
        raise ConstructionRecordError("construction record parameters must be an object")
    _json_value(parameters)

    runtime = record.get("runtime")
    if not isinstance(runtime, Mapping) or set(runtime) != {
        "cad_kernel",
        "libraries",
    }:
        raise ConstructionRecordError("construction record runtime is invalid")
    kernel = runtime.get("cad_kernel")
    libraries = runtime.get("libraries")
    if (
        not isinstance(kernel, Mapping)
        or set(kernel) != {"distribution", "name", "version"}
        or kernel.get("distribution") != "cadquery-ocp"
        or kernel.get("name") != "OpenCascade"
        or not isinstance(kernel.get("version"), str)
        or not kernel.get("version")
        or not isinstance(libraries, Mapping)
        or set(libraries) != set(_LIBRARY_DISTRIBUTIONS)
        or any(
            not isinstance(libraries.get(name), str) or not libraries.get(name)
            for name in _LIBRARY_DISTRIBUTIONS
        )
        or libraries.get("cadquery-ocp") != kernel.get("version")
    ):
        raise ConstructionRecordError("construction record kernel pin is invalid")
    if len(_canonical(record)) > _MAX_RECORD_BYTES:
        raise ConstructionRecordError("construction record exceeds its byte bound")


def construction_record_bytes(record: Mapping[str, object]) -> bytes:
    validate_construction_record(record)
    return _canonical(dict(record)) + b"\n"


def _file_bytes(
    path: Path,
    *,
    maximum_bytes: int,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
) -> tuple[bytes, str, int]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(path, flags)
    chunks: list[bytes] = []
    size = 0
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= maximum_bytes:
            raise OSError("artifact is not a bounded regular file")
        while size <= maximum_bytes:
            chunk = os.read(descriptor, min(1024 * 1024, maximum_bytes + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    payload = b"".join(chunks)
    digest = hashlib.sha256(payload).hexdigest()

    def identity(info: os.stat_result) -> tuple[int, ...]:
        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    if (
        size > maximum_bytes
        or size != before.st_size
        or identity(before) != identity(after)
        or (expected_sha256 is not None and digest != expected_sha256)
        or (expected_size is not None and size != expected_size)
    ):
        raise OSError("artifact changed or did not match its binding")
    return payload, digest, size


@dataclass(frozen=True, slots=True)
class _KdNode:
    point: tuple[float, float, float]
    axis: int
    left: _KdNode | None
    right: _KdNode | None


def _build_kd(
    points: list[tuple[float, float, float]], depth: int = 0
) -> _KdNode | None:
    if not points:
        return None
    axis = depth % 3
    points.sort(key=lambda point: (point[axis], point[(axis + 1) % 3], point[(axis + 2) % 3]))
    middle = len(points) // 2
    return _KdNode(
        point=points[middle],
        axis=axis,
        left=_build_kd(points[:middle], depth + 1),
        right=_build_kd(points[middle + 1 :], depth + 1),
    )


def _nearest_squared(
    node: _KdNode | None,
    target: tuple[float, float, float],
    best: float = math.inf,
) -> float:
    if node is None:
        return best
    distance = sum((target[index] - node.point[index]) ** 2 for index in range(3))
    best = min(best, distance)
    delta = target[node.axis] - node.point[node.axis]
    near, far = (node.left, node.right) if delta < 0.0 else (node.right, node.left)
    best = _nearest_squared(near, target, best)
    if delta * delta < best:
        best = _nearest_squared(far, target, best)
    return best


def _mesh_points(payload: bytes) -> tuple[tuple[float, float, float], ...]:
    mesh = parse_stl(payload)
    points: list[tuple[float, float, float]] = []
    for triangle in mesh.triangles:
        a, b, c = triangle.vertices
        points.extend(
            (
                a,
                b,
                c,
                tuple((a[index] + b[index]) / 2.0 for index in range(3)),
                tuple((b[index] + c[index]) / 2.0 for index in range(3)),
                tuple((c[index] + a[index]) / 2.0 for index in range(3)),
                tuple((a[index] + b[index] + c[index]) / 3.0 for index in range(3)),
            )
        )
    unique = tuple(dict.fromkeys(points))
    if len(unique) <= _MAX_HAUSDORFF_POINTS:
        return unique
    stride = math.ceil(len(unique) / _MAX_HAUSDORFF_POINTS)
    sampled = unique[::stride]
    return sampled[:_MAX_HAUSDORFF_POINTS]


def _tessellated_hausdorff_distance(first_stl: bytes, second_stl: bytes) -> float:
    first = _mesh_points(first_stl)
    second = _mesh_points(second_stl)
    first_tree = _build_kd(list(first))
    second_tree = _build_kd(list(second))
    directed_first = max(math.sqrt(_nearest_squared(second_tree, point)) for point in first)
    directed_second = max(math.sqrt(_nearest_squared(first_tree, point)) for point in second)
    return max(directed_first, directed_second)


def _result(
    outcome: ReplayOutcomeName,
    *,
    admissible: bool,
    recorded_step_sha256: str | None,
    replayed_step_sha256: str | None = None,
    recorded_kernel_version: str | None = None,
    available_kernel_version: str | None = None,
    canonical_digest_match: bool = False,
    hausdorff_distance_mm: float | None = None,
    detail: str | None = None,
) -> ConstructionReplayResult:
    return ConstructionReplayResult(
        outcome=outcome,
        admissible=admissible,
        claim_verdict="replay_verified" if admissible else "could_not_verify",
        comparison_strength=(
            "exact_canonical_step_digest"
            if outcome == "exact_digest_match"
            else "weaker_tessellated_hausdorff"
            if outcome == "tessellated_hausdorff_match"
            else None
        ),
        recorded_step_sha256=recorded_step_sha256,
        replayed_step_sha256=replayed_step_sha256,
        recorded_kernel_version=recorded_kernel_version,
        available_kernel_version=available_kernel_version,
        canonical_digest_match=canonical_digest_match,
        hausdorff_distance_mm=hausdorff_distance_mm,
        detail=detail,
    )


def replay_construction_record(
    record: Mapping[str, object],
    artifact_path: str | Path,
    *,
    timeout_s: int = 120,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
    runtime_provider: Callable[[], Mapping[str, object]] = current_construction_runtime,
    replay_runner: Callable[..., Any] = run_generated_part_source,
    artifact_verifier: Callable[..., Any] = verify_generated_step_artifact_with_declared_structure,
) -> ConstructionReplayResult:
    """Replay a record in the verifier's generated-CAD sandbox and compare STEP."""

    recorded_digest: str | None = None
    recorded_kernel: str | None = None
    recorded_libraries: Mapping[str, object] | None = None
    try:
        validate_construction_record(record)
        artifact = record["artifact"]
        recipe = record["recipe"]
        recorded_runtime = record["runtime"]
        assert isinstance(artifact, Mapping)
        assert isinstance(recipe, Mapping)
        assert isinstance(recorded_runtime, Mapping)
        recorded_digest = str(artifact["sha256"])
        structure = record.get("declared_output_structure")
        expected_solid_count = (
            int(structure["expected_solid_count"])
            if isinstance(structure, Mapping)
            else 1
        )
        kernel = recorded_runtime["cad_kernel"]
        recorded_libraries = recorded_runtime["libraries"]
        assert isinstance(kernel, Mapping)
        assert isinstance(recorded_libraries, Mapping)
        recorded_kernel = str(kernel["version"])
    except (AssertionError, ConstructionRecordError, KeyError, TypeError, ValueError) as exc:
        return _result(
            "invalid_construction_record",
            admissible=False,
            recorded_step_sha256=recorded_digest,
            detail=str(exc)[:1_000],
        )

    try:
        bound_path = Path(artifact_path)
        _, actual_digest, actual_size = _file_bytes(
            bound_path,
            maximum_bytes=_MAX_ARTIFACT_BYTES,
        )
    except (OSError, TypeError, ValueError) as exc:
        return _result(
            "artifact_binding_mismatch",
            admissible=False,
            recorded_step_sha256=recorded_digest,
            recorded_kernel_version=recorded_kernel,
            detail=f"bound STEP could not be read: {str(exc)[:500]}",
        )
    if actual_digest != recorded_digest or actual_size != artifact["size_bytes"]:
        return _result(
            "artifact_binding_mismatch",
            admissible=False,
            recorded_step_sha256=recorded_digest,
            replayed_step_sha256=actual_digest,
            recorded_kernel_version=recorded_kernel,
            detail="bound STEP SHA-256 or size does not match the construction record",
        )

    try:
        available_runtime = runtime_provider()
        available_kernel_value = available_runtime["cad_kernel"]
        available_libraries = available_runtime["libraries"]
        if not isinstance(available_kernel_value, Mapping) or not isinstance(
            available_libraries, Mapping
        ):
            raise ConstructionRecordError("available CAD runtime identity is invalid")
        available_kernel = str(available_kernel_value["version"])
    except (ConstructionRecordError, KeyError, TypeError, ValueError) as exc:
        return _result(
            "replay_execution_failed",
            admissible=False,
            recorded_step_sha256=recorded_digest,
            recorded_kernel_version=recorded_kernel,
            detail=f"verifier runtime could not be identified: {str(exc)[:500]}",
        )
    if available_kernel != recorded_kernel:
        return _result(
            "kernel_version_mismatch",
            admissible=False,
            recorded_step_sha256=recorded_digest,
            recorded_kernel_version=recorded_kernel,
            available_kernel_version=available_kernel,
            detail="recorded and verifier OpenCascade versions differ",
        )
    assert recorded_libraries is not None
    if dict(available_libraries) != dict(recorded_libraries):
        mismatched = sorted(
            name
            for name in set(available_libraries) | set(recorded_libraries)
            if available_libraries.get(name) != recorded_libraries.get(name)
        )
        return _result(
            "library_version_mismatch",
            admissible=False,
            recorded_step_sha256=recorded_digest,
            recorded_kernel_version=recorded_kernel,
            available_kernel_version=available_kernel,
            detail="recorded and verifier library versions differ: "
            + ", ".join(mismatched),
        )

    canonical_digests_differ = False
    replayed_digest: str | None = None
    try:
        source = str(recipe["source"])
        parameters = record["parameters"]
        assert isinstance(parameters, dict)
        with tempfile.TemporaryDirectory(prefix="lattice-construction-replay-") as temporary:
            replay_root = Path(temporary).resolve()
            replay = replay_runner(
                source,
                dict(parameters),
                replay_root,
                name="replayed-part",
                timeout_s=timeout_s,
                cancel_probe=cancel_probe,
                deadline=deadline,
            )
            if not getattr(replay, "ok", False):
                return _result(
                    "replay_execution_failed",
                    admissible=False,
                    recorded_step_sha256=recorded_digest,
                    recorded_kernel_version=recorded_kernel,
                    available_kernel_version=available_kernel,
                    detail=(
                        f"{getattr(replay, 'status', 'invalid')}/"
                        f"{getattr(replay, 'error_type', 'InvalidResult')}: "
                        f"{str(getattr(replay, 'error', 'unknown replay failure'))[:500]}"
                    ),
                )
            exports = getattr(replay, "facts", {}).get("exports", {})
            raw_replayed_step = exports.get("step") if isinstance(exports, Mapping) else None
            if not isinstance(raw_replayed_step, str):
                raise ConstructionRecordError("replay omitted its STEP artifact")
            replayed_path = Path(raw_replayed_step).resolve(strict=True)
            if replay_root not in replayed_path.parents or replayed_path.is_symlink():
                raise ConstructionRecordError("replay STEP escaped verifier-owned storage")
            _, replayed_digest, replayed_size = _file_bytes(
                replayed_path,
                maximum_bytes=_MAX_ARTIFACT_BYTES,
            )
            # Keep the large production adapter graph out of generated-CAD import
            # time while reusing its verifier-owned canonical STEP comparison.
            from .verification_adapters import _canonical_step_digest

            recorded_canonical = _canonical_step_digest(
                bound_path,
                expected_sha256=actual_digest,
                expected_size=actual_size,
            )
            replayed_canonical = _canonical_step_digest(
                replayed_path,
                expected_sha256=replayed_digest,
                expected_size=replayed_size,
            )
            if recorded_canonical == replayed_canonical:
                return _result(
                    "exact_digest_match",
                    admissible=True,
                    recorded_step_sha256=recorded_digest,
                    replayed_step_sha256=replayed_digest,
                    recorded_kernel_version=recorded_kernel,
                    available_kernel_version=available_kernel,
                    canonical_digest_match=True,
                )

            canonical_digests_differ = True
            recorded_stl_path = replay_root / "recorded-canonical.stl"
            replayed_stl_path = replay_root / "replayed-canonical.stl"
            recorded_verification = artifact_verifier(
                bound_path,
                expected_sha256=actual_digest,
                expected_size_bytes=actual_size,
                expected_solid_count=expected_solid_count,
                canonical_stl_path=recorded_stl_path,
                timeout_s=timeout_s,
                cancel_probe=cancel_probe,
                deadline=deadline,
            )
            replayed_verification = artifact_verifier(
                replayed_path,
                expected_sha256=replayed_digest,
                expected_size_bytes=replayed_size,
                expected_solid_count=expected_solid_count,
                canonical_stl_path=replayed_stl_path,
                timeout_s=timeout_s,
                cancel_probe=cancel_probe,
                deadline=deadline,
            )
            if not getattr(recorded_verification, "ok", False) or not getattr(
                replayed_verification, "ok", False
            ):
                raise ConstructionRecordError(
                    "canonical tessellation failed for Hausdorff comparison"
                )
            recorded_stl, _, _ = _file_bytes(
                recorded_stl_path,
                maximum_bytes=_MAX_ARTIFACT_BYTES,
            )
            replayed_stl, _, _ = _file_bytes(
                replayed_stl_path,
                maximum_bytes=_MAX_ARTIFACT_BYTES,
            )
            distance = _tessellated_hausdorff_distance(recorded_stl, replayed_stl)
            if distance <= CONSTRUCTION_REPLAY_HAUSDORFF_TOLERANCE_MM:
                return _result(
                    "tessellated_hausdorff_match",
                    admissible=True,
                    recorded_step_sha256=recorded_digest,
                    replayed_step_sha256=replayed_digest,
                    recorded_kernel_version=recorded_kernel,
                    available_kernel_version=available_kernel,
                    hausdorff_distance_mm=distance,
                    detail=(
                        "canonical STEP digests differed; tessellated geometry "
                        "matched only under the explicit weaker fallback"
                    ),
                )
            return _result(
                "replay_digest_mismatch",
                admissible=False,
                recorded_step_sha256=recorded_digest,
                replayed_step_sha256=replayed_digest,
                recorded_kernel_version=recorded_kernel,
                available_kernel_version=available_kernel,
                hausdorff_distance_mm=distance,
                detail="replayed construction did not reproduce the bound STEP geometry",
            )
    except (
        AssertionError,
        ConstructionRecordError,
        OSError,
        StlSceneError,
        TypeError,
        ValueError,
    ) as exc:
        return _result(
            (
                "replay_digest_mismatch"
                if canonical_digests_differ
                else "replay_execution_failed"
            ),
            admissible=False,
            recorded_step_sha256=recorded_digest,
            replayed_step_sha256=replayed_digest,
            recorded_kernel_version=recorded_kernel,
            available_kernel_version=available_kernel,
            detail=(
                "canonical STEP digests differed and the weaker Hausdorff "
                f"fallback could not establish a match: {str(exc)[:800]}"
                if canonical_digests_differ
                else str(exc)[:1_000]
            ),
        )


__all__ = [
    "CONSTRUCTION_RECORD_CONTRACT_VERSION",
    "CONSTRUCTION_REPLAY_HAUSDORFF_TOLERANCE_MM",
    "ConstructionRecordError",
    "ConstructionReplayResult",
    "construction_record_bytes",
    "create_construction_record",
    "current_construction_runtime",
    "replay_construction_record",
    "validate_construction_record",
]
