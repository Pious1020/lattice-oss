"""Independent verification coordinator for hash-frozen compiler geometry.

The compiler process is intentionally absent from this module.  A verification run
admits only the frozen STEP/metadata pair, loads that exact geometry through CadQuery,
measures it, evaluates run-config physical postconditions, and records the decision.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from cad_runner.physical_checks import evaluate_physical_postconditions
from cad_runner.step_measurements import measure_loaded_shape
from cad_runner.validation_audit import (
    VerifiedGeometry,
    load_verified_geometry,
    write_validation_outcome,
)


_RAW_GEOMETRY_FILENAME = "raw_geometry.step"
_METADATA_FILENAME = "compilation_metadata.json"
_REPORT_FILENAME = "validation_report.json"
_LEDGER_FILENAME = "validation_ledger.jsonl"
_RUN_CONFIG_KEYS = {"constraints", "hole_probes", "wall_probes"}
_REPORT_KEYS = {
    "approved",
    "checks",
    "decision",
    "measurements",
    "report_schema_version",
    "signature_links",
    "visualization",
}
_MEASUREMENT_SUCCESS_RESULT_KEYS = {"facts", "status"}
_MEASUREMENT_ERROR_RESULT_KEYS = {"error", "status"}
_MEASUREMENT_REQUIRED_FACT_KEYS = {
    "bounding_box_mm",
    "center_of_mass_mm",
    "coordinate_convention",
    "is_valid",
    "kind",
    "length_unit",
    "solid_count",
    "volume_mm3",
}
_MEASUREMENT_OPTIONAL_FACT_KEYS = {
    # Bounded scalar censuses of geometry the measurement pass already loads.
    # Optional rather than required so a measurement taken before these existed
    # still validates -- the reader treats an absent scalar as undecidable, which
    # is the honest outcome, not a failure of the artifact.
    "cylindrical_surface_count",
    "cylindrical_surfaces",
    # A shaft's OUTSIDE diameter. Declared here rather than smuggled in, per the contract
    # note above. Measured 2026-08-06: the Geneva's driven shaft carried three cylindrical
    # faces, every one is_internal=False, and reached the placer with no mating feature, so
    # every pose in that assembly was guessed and 9 of 16 pairs shared solid volume.
    "external_cylindrical_surfaces",
    "hole_count",
    "hole_probe_results",
    "holes",
    "scalar_measurements",
    "measurement_method_version",
    "minimum_wall_solid_id",
    "minimum_wall_thickness_coordinate_mm",
    "minimum_wall_thickness_mm",
    "oriented_bounding_box_mm",
    "solid_policy",
    "solids",
    "topology_duplicate_groups",
    "wall_thickness_evidence_complete",
    "wall_thickness_probes",
    "wall_thickness_scope",
    "wall_thickness_solid_summaries",
}
_HOLE_MEASUREMENT_FACT_KEYS = {"hole_probe_results", "holes"}
_WALL_MEASUREMENT_FACT_KEYS = {
    "minimum_wall_thickness_coordinate_mm",
    "minimum_wall_thickness_mm",
    "wall_thickness_evidence_complete",
    "wall_thickness_probes",
    "wall_thickness_scope",
}
_WALL_THICKNESS_SCOPES = {
    "complete_axis_aligned_box_face_centers",
    "complete_axis_aligned_z_prismatic_boundary_pairs",
    "configured_critical_zones",
    "configured_probes",
    "incomplete_configured_sampling",
    "incomplete_automatic_face_centers",
}
_HOLE_RECORD_KEYS = {
    "axis",
    "center_mm",
    "diameter_mm",
    "face_index",
    "feature_kind",
    "is_internal",
    "length_mm",
}
_RICH_HOLE_RECORD_KEYS = {
    "artifact_sha256",
    "axis",
    "blind",
    "center_mm",
    "circumferential_coverage_complete",
    "depth_mm",
    "diameter_mm",
    "face_index",
    "face_indices",
    "feature_kind",
    "is_internal",
    "length_mm",
    "measurement_method",
    "measurement_method_version",
    "openness",
    "radius_mm",
    "solid_id",
    "through",
    "topology_refs",
    "uncertainty_mm",
}
_LIVE_HOLE_RECORD_KEYS = _RICH_HOLE_RECORD_KEYS - {
    "artifact_sha256",
    "solid_id",
    "topology_refs",
}
_HOLE_PROBE_RESULT_KEYS = {
    "actual",
    "axial_tolerance_mm",
    "center_error_mm",
    "expected_center_mm",
    "expected_diameter_mm",
    "id",
    "matched",
}
_WALL_PROBE_MEASURED_KEYS = {
    "end_mm",
    "id",
    "normal",
    "point_mm",
    "source",
    "status",
    "thickness_mm",
}
_WALL_PROBE_NOT_EVALUABLE_KEYS = {
    "error",
    "id",
    "normal",
    "point_mm",
    "source",
    "status",
}
_WALL_PROBE_SOURCES = {
    "automatic_brep_boundary_pair",
    "automatic_face_normal",
    "run_config",
}
_RICH_WALL_PROBE_COMMON_KEYS = {
    "coverage_fraction",
    "critical_zone_id",
    "measurement_method",
    "measurement_method_version",
    "required_coverage_fraction",
    "sample_spacing_mm",
    "uncertainty_mm",
}
_WALL_SUMMARY_KEYS = {
    "coverage",
    "measurement_method_version",
    "minimum_wall_thickness_coordinate_mm",
    "minimum_wall_thickness_mm",
    "solid_id",
    "uncertainty_mm",
    "wall_thickness_coverage",
    "wall_thickness_evidence_complete",
    "wall_thickness_measurement_method_version",
    "wall_thickness_probes",
    "wall_thickness_scope",
    "wall_thickness_uncertainty_mm",
}
_WALL_SUMMARY_COVERAGE_KEYS = {
    "adequate",
    "bounded",
    "method",
    "sample_count",
}
_WALL_DETAIL_COVERAGE_KEYS = {
    "adequate",
    "bounded",
    "coverage_fraction",
    "critical_zone_ids",
    "evaluated_sample_count",
    "maximum_sample_spacing_mm",
    "requested_sample_count",
    "required_coverage_fraction",
    "scope",
}
_RICH_MEASUREMENT_FACT_KEYS = (
    _MEASUREMENT_REQUIRED_FACT_KEYS | _MEASUREMENT_OPTIONAL_FACT_KEYS
)
_RICH_MEASUREMENT_ONLY_FACT_KEYS = {
    "cylindrical_surfaces",
    # A shaft's OUTSIDE diameter. Declared here rather than smuggled in, per the contract
    # note above. Measured 2026-08-06: the Geneva's driven shaft carried three cylindrical
    # faces, every one is_internal=False, and reached the placer with no mating feature, so
    # every pose in that assembly was guessed and 9 of 16 pairs shared solid volume.
    "external_cylindrical_surfaces",
    "measurement_method_version",
    "minimum_wall_solid_id",
    "oriented_bounding_box_mm",
    "solid_policy",
    "solids",
    "topology_duplicate_groups",
    "wall_thickness_solid_summaries",
}
_MEASUREMENT_METHOD_VERSION = "occ-step-measurement/v2"
_MEASUREMENT_UNCERTAINTY_MM = 1e-7
_MEASUREMENT_ALLOWED_FACT_KEYS = (
    _MEASUREMENT_REQUIRED_FACT_KEYS | _MEASUREMENT_OPTIONAL_FACT_KEYS
)
_MEASUREMENT_PROTOCOL_STRINGS = {
    "coordinate_convention": "right-handed-z-up",
    "kind": "verified_step_measurements",
    "length_unit": "mm",
}
_BOUNDING_BOX_KEYS = {
    "x_max",
    "x_min",
    "x_size",
    "y_max",
    "y_min",
    "y_size",
    "z_max",
    "z_min",
    "z_size",
}
_PHYSICAL_CHECK_KEYS = {
    "fail_coordinate_mm",
    "id",
    "kind",
    "measured",
    "requirement",
    "severity",
    "status",
    "target",
}
_PHYSICAL_CHECK_KINDS = {
    "boundary",
    "bounding_box",
    "clash_clearance",
    "hole",
    "validation_error",
    "volume",
    "wall_thickness",
}
_CHECK_BOUNDING_BOX_REQUIREMENT_KEYS = {"max_mm", "min_mm"}
_CHECK_VOLUME_REQUIREMENT_KEYS = {"max_mm3", "min_mm3"}
_CHECK_HOLE_REQUIREMENT_KEYS = {
    "axial_tolerance_mm",
    "center_tolerance_mm",
    "diameter_mm",
    "diameter_tolerance_mm",
    "maximum_axis_error_degrees",
    "minimum_length_mm",
}
_CHECK_HOLE_NEAREST_KEYS = {
    "axis",
    "center_mm",
    "diameter_mm",
    "index",
    "length_mm",
}
_CHECK_REFERENCE_REQUIREMENT_KEYS = {
    "clearance_comparison_tolerance_mm",
    "maximum_common_volume_mm3",
    "minimum_clearance_mm",
}
_RUN_CONFIG_CANONICALIZATION = "lattice-run-config-json-v1"
_MAX_CONFIG_DEPTH = 32
_MAX_CONFIG_NODES = 20_000
_MAX_CONFIG_CONTAINER_ITEMS = 4_096
_MAX_CONFIG_STRING_BYTES = 4_096
_MAX_CONFIG_TOTAL_BYTES = 256 * 1024
_MAX_CONFIG_ABS_NUMBER = 1.0e18
_MAX_PROBES_PER_KIND = 256
_MAX_PHYSICAL_CHECKS = 4_096
_MAX_EVIDENCE_DEPTH = 32
_MAX_EVIDENCE_NODES = 200_000
_MAX_EVIDENCE_CONTAINER_ITEMS = 4_096
_MAX_EVIDENCE_STRING_BYTES = 64 * 1024
_MAX_EVIDENCE_TOTAL_BYTES = 8 * 1024 * 1024
_MAX_EVIDENCE_ABS_NUMBER = 1.0e18
_MAX_ERROR_ARGS_INSPECTED = 8
_MAX_ERROR_MESSAGE_BYTES = 2_048
_MAX_ERROR_TYPE_BYTES = 128
_BUILTIN_PATH_TYPE = type(Path())


@dataclass(frozen=True, slots=True)
class VerificationRunResult:
    """Safe public result from one verifier-validator run."""

    status: str
    approved: bool
    measurements: dict[str, Any] | None = None
    checks: tuple[dict[str, Any], ...] = ()
    report: dict[str, Any] | None = None
    error_type: str | None = None
    error: str | None = None


class VerifierValidatorError(ValueError):
    """The verifier pipeline received invalid evidence or configuration."""


def _is_finite_real(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _default_loader(path: Path) -> Any:
    import cadquery as cq

    return cq.importers.importStep(str(path))


def _bounded_exact_text(value: object, *, limit: int) -> str | None:
    """Decode one bounded built-in text prefix without invoking user code."""

    if type(limit) is not int or limit <= 0:
        return None
    if type(value) is str:
        if not value:
            return None
        encoded = value[:limit].encode("utf-8", errors="replace")[:limit]
    elif type(value) is bytes:
        if not value:
            return None
        encoded = value[:limit]
    else:
        return None
    decoded = encoded.decode("utf-8", errors="ignore")
    return decoded or None


def _bounded_error(
    error: BaseException,
    *,
    limit: int = _MAX_ERROR_MESSAGE_BYTES,
) -> str:
    """Extract a bounded message without calling an exception's ``__str__``."""

    try:
        arguments = BaseException.args.__get__(error, BaseException)
        if type(arguments) is tuple:
            argument_count = min(
                tuple.__len__(arguments),
                _MAX_ERROR_ARGS_INSPECTED,
            )
            for index in range(argument_count):
                message = _bounded_exact_text(
                    tuple.__getitem__(arguments, index),
                    limit=limit,
                )
                if message is not None:
                    return message
    except BaseException:
        pass
    return _bounded_exact_text(
        "exception details were not printable",
        limit=limit,
    ) or ""


def _bounded_error_type(
    error: BaseException,
    *,
    limit: int = _MAX_ERROR_TYPE_BYTES,
) -> str:
    """Return a bounded exact class name without invoking a custom metaclass."""

    try:
        name = type.__getattribute__(type(error), "__name__")
        bounded_name = _bounded_exact_text(name, limit=limit)
        if bounded_name is not None:
            return bounded_name
    except BaseException:
        pass
    return _bounded_exact_text("Exception", limit=limit) or ""


def _validated_run_directory(value: str | Path) -> Path:
    if type(value) is str:
        run_directory = Path(value)
    elif type(value) is _BUILTIN_PATH_TYPE:
        run_directory = value
    else:
        raise VerifierValidatorError(
            "run directory must be a built-in string or concrete Path"
        )
    try:
        is_symlink = run_directory.is_symlink()
    except (OSError, ValueError) as exc:
        raise VerifierValidatorError(
            "run directory cannot be safely inspected"
        ) from exc
    if is_symlink:
        raise VerifierValidatorError("run directory must not be a symlink")
    try:
        resolved = run_directory.resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise VerifierValidatorError("run directory does not exist") from exc
    if not resolved.is_dir():
        raise VerifierValidatorError("run directory must be a directory")
    return resolved


def _admit_directory_identity(
    path: Path,
    *,
    label: str,
) -> tuple[tuple[int, int], int]:
    """Pin one admitted directory inode until publication completes."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor: int | None = None
    try:
        descriptor = os.open(path, flags)
        opened = os.fstat(descriptor)
        named = os.stat(path, follow_symlinks=False)
    except OSError as exc:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        raise VerifierValidatorError(
            f"{label} cannot be securely admitted"
        ) from exc
    if (
        not stat.S_ISDIR(opened.st_mode)
        or not stat.S_ISDIR(named.st_mode)
        or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)
    ):
        os.close(descriptor)
        raise VerifierValidatorError(f"{label} changed while it was admitted")
    return (opened.st_dev, opened.st_ino), descriptor


def _add_config_bytes(byte_count: list[int], amount: int) -> None:
    byte_count[0] += amount
    if byte_count[0] > _MAX_CONFIG_TOTAL_BYTES:
        raise VerifierValidatorError("run config exceeds its aggregate byte limit")


def _canonical_json_bytes(value: Any, *, label: str) -> bytes:
    """Encode canonical JSON without leaking serializer implementation errors."""

    try:
        return json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (OverflowError, RecursionError, TypeError, ValueError) as exc:
        raise VerifierValidatorError(
            f"{label} cannot be encoded as canonical UTF-8 JSON"
        ) from exc


def _encoded_json_size(
    value: str | int | float | None,
    *,
    label: str,
) -> int:
    return len(_canonical_json_bytes(value, label=label))


def _bounded_config_string_size(value: str) -> int:
    """Return canonical size without encoding an unbounded input string."""

    if len(value) > _MAX_CONFIG_STRING_BYTES:
        raise VerifierValidatorError("run config string exceeds its byte limit")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as exc:
        raise VerifierValidatorError(
            "run config string is not valid UTF-8"
        ) from exc
    if len(encoded) > _MAX_CONFIG_STRING_BYTES:
        raise VerifierValidatorError("run config string exceeds its byte limit")
    return _encoded_json_size(value, label="run config string")


def _normalize_bounded_config_tree(
    value: Any,
    *,
    depth: int = 0,
    node_count: list[int] | None = None,
    byte_count: list[int] | None = None,
    active_containers: set[int] | None = None,
) -> Any:
    if depth > _MAX_CONFIG_DEPTH:
        raise VerifierValidatorError("run config exceeds its nesting limit")
    if node_count is None:
        node_count = [0]
    if byte_count is None:
        byte_count = [0]
    if active_containers is None:
        active_containers = set()
    node_count[0] += 1
    if node_count[0] > _MAX_CONFIG_NODES:
        raise VerifierValidatorError("run config exceeds its node limit")
    value_type = type(value)
    if value_type is dict:
        if len(value) > _MAX_CONFIG_CONTAINER_ITEMS:
            raise VerifierValidatorError("run config mapping exceeds its item limit")
        identity = id(value)
        if identity in active_containers:
            raise VerifierValidatorError("run config contains a container cycle")
        active_containers.add(identity)
        normalized: dict[str, Any] = {}
        _add_config_bytes(byte_count, 2)
        try:
            for index, (key, item) in enumerate(value.items()):
                if index >= _MAX_CONFIG_CONTAINER_ITEMS:
                    raise VerifierValidatorError(
                        "run config mapping exceeds its item limit"
                    )
                if type(key) is not str:
                    raise VerifierValidatorError(
                        "run config keys must be built-in bounded non-empty strings"
                    )
                normalized_key = key
                if not normalized_key:
                    raise VerifierValidatorError(
                        "run config keys must be built-in bounded non-empty strings"
                    )
                try:
                    key_size = _bounded_config_string_size(normalized_key)
                except VerifierValidatorError as exc:
                    raise VerifierValidatorError(
                        "run config keys must be built-in bounded non-empty strings"
                    ) from exc
                if normalized_key in normalized:
                    raise VerifierValidatorError(
                        "run config contains a duplicate normalized key"
                    )
                _add_config_bytes(
                    byte_count,
                    key_size + 1 + (1 if index else 0),
                )
                normalized[normalized_key] = _normalize_bounded_config_tree(
                    item,
                    depth=depth + 1,
                    node_count=node_count,
                    byte_count=byte_count,
                    active_containers=active_containers,
                )
        finally:
            active_containers.remove(identity)
        return normalized
    if value_type is list or value_type is tuple:
        if len(value) > _MAX_CONFIG_CONTAINER_ITEMS:
            raise VerifierValidatorError("run config list exceeds its item limit")
        identity = id(value)
        if identity in active_containers:
            raise VerifierValidatorError("run config contains a container cycle")
        active_containers.add(identity)
        normalized_list: list[Any] = []
        _add_config_bytes(byte_count, 2)
        try:
            for index, item in enumerate(value):
                if index >= _MAX_CONFIG_CONTAINER_ITEMS:
                    raise VerifierValidatorError(
                        "run config list exceeds its item limit"
                    )
                if index:
                    _add_config_bytes(byte_count, 1)
                normalized_list.append(
                    _normalize_bounded_config_tree(
                        item,
                        depth=depth + 1,
                        node_count=node_count,
                        byte_count=byte_count,
                        active_containers=active_containers,
                    )
                )
        finally:
            active_containers.remove(identity)
        return normalized_list
    if value is None:
        _add_config_bytes(
            byte_count,
            _encoded_json_size(None, label="run config scalar"),
        )
        return None
    if value_type is bool:
        raise VerifierValidatorError("run config booleans are not physical evidence")
    if value_type is str:
        _add_config_bytes(byte_count, _bounded_config_string_size(value))
        return value
    if value_type is int:
        if abs(value) > _MAX_CONFIG_ABS_NUMBER:
            raise VerifierValidatorError("run config number is outside its safe range")
        _add_config_bytes(
            byte_count,
            _encoded_json_size(value, label="run config number"),
        )
        return value
    if value_type is float:
        if (
            not math.isfinite(value)
            or abs(value) > _MAX_CONFIG_ABS_NUMBER
        ):
            raise VerifierValidatorError("run config number is outside its safe range")
        _add_config_bytes(
            byte_count,
            _encoded_json_size(value, label="run config number"),
        )
        return value
    raise VerifierValidatorError(
        "run config contains a custom container or unsupported value"
    )


def _validated_run_config(value: Mapping[str, Any]) -> bytes:
    if type(value) is not dict:
        raise VerifierValidatorError("run config must be a built-in mapping")
    config = _normalize_bounded_config_tree(value)
    unknown = set(config) - _RUN_CONFIG_KEYS
    if unknown:
        names = ", ".join(sorted(str(item) for item in unknown))
        raise VerifierValidatorError(f"run config has unsupported fields: {names}")

    constraints = config.get("constraints", {})
    hole_probes = config.get("hole_probes", ())
    wall_probes = config.get("wall_probes", ())
    if type(constraints) is not dict:
        raise VerifierValidatorError("run config constraints must be a mapping")
    if type(hole_probes) not in {list, tuple} or not all(
        type(probe) is dict for probe in hole_probes
    ):
        raise VerifierValidatorError("hole_probes must contain only mappings")
    if len(hole_probes) > _MAX_PROBES_PER_KIND:
        raise VerifierValidatorError("hole_probes count exceeds its limit")
    if type(wall_probes) not in {list, tuple} or not all(
        type(probe) is dict for probe in wall_probes
    ):
        raise VerifierValidatorError("wall_probes must contain only mappings")
    if len(wall_probes) > _MAX_PROBES_PER_KIND:
        raise VerifierValidatorError("wall_probes count exceeds its limit")
    normalized = {
        "constraints": dict(constraints),
        "hole_probes": [dict(probe) for probe in hole_probes],
        "wall_probes": [dict(probe) for probe in wall_probes],
    }
    snapshot = _canonical_json_bytes(normalized, label="run config")
    if len(snapshot) > _MAX_CONFIG_TOTAL_BYTES:
        raise VerifierValidatorError("run config exceeds its aggregate byte limit")
    return snapshot


def _decode_config_snapshot(snapshot: bytes) -> dict[str, Any]:
    config = json.loads(snapshot)
    if not isinstance(config, dict):
        raise VerifierValidatorError("normalized run config is not an object")
    return config


def _copy_bounded_worker_object(
    value: dict[Any, Any],
    *,
    label: str,
) -> dict[str, Any]:
    """Copy exact-string keys without hashing or comparing untrusted keys."""

    if dict.__len__(value) > _MAX_EVIDENCE_CONTAINER_ITEMS:
        raise VerifierValidatorError(f"{label} exceeds the evidence item limit")
    normalized: dict[str, Any] = {}
    for key, item in dict.items(value):
        if type(key) is not str:
            raise VerifierValidatorError(
                f"{label} keys must be built-in strings"
            )
        normalized[key] = item
    return normalized


def _copy_optional_object_list(value: Any, *, label: str) -> list[dict[str, Any]]:
    """Admit one bounded list of built-in JSON evidence objects."""

    if type(value) is not list:
        raise VerifierValidatorError(f"{label} must be a built-in list")
    if list.__len__(value) > _MAX_EVIDENCE_CONTAINER_ITEMS:
        raise VerifierValidatorError(f"{label} exceeds the evidence item limit")
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if type(item) is not dict:
            raise VerifierValidatorError(
                f"{label} item {index} must be a built-in object"
            )
        normalized_item = _normalize_bounded_evidence_tree(
            item,
            label=f"{label} item {index}",
        )
        if type(normalized_item) is not dict:
            raise VerifierValidatorError(
                f"{label} item {index} must normalize to an object"
            )
        normalized.append(normalized_item)
    return normalized


def _optional_measurement_coordinate(value: Any, *, label: str) -> list[Any] | None:
    if value is None:
        return None
    if type(value) not in {list, tuple} or len(value) != 3:
        raise VerifierValidatorError(
            f"{label} must be null or contain three coordinates"
        )
    coordinate = list(value)
    if any(
        type(component) not in {int, float}
        or not _is_finite_real(component)
        or abs(component) > 1_000_000.0
        for component in coordinate
    ):
        raise VerifierValidatorError(f"{label} contains an invalid coordinate")
    return coordinate


def _measurement_record_text(
    value: Any,
    *,
    label: str,
    limit: int = _MAX_CONFIG_STRING_BYTES,
) -> str:
    if type(value) is not str or not value:
        raise VerifierValidatorError(f"{label} must be non-empty built-in text")
    if len(value) > limit:
        raise VerifierValidatorError(f"{label} string exceeds its byte limit")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as exc:
        raise VerifierValidatorError(
            f"{label} string is not valid UTF-8"
        ) from exc
    if len(encoded) > limit:
        raise VerifierValidatorError(f"{label} string exceeds its byte limit")
    return value


def _measurement_coordinate(value: Any, *, label: str) -> list[Any]:
    coordinate = _optional_measurement_coordinate(value, label=label)
    if coordinate is None:
        raise VerifierValidatorError(f"{label} must contain three coordinates")
    return coordinate


def _measurement_unit_vector(value: Any, *, label: str) -> list[Any]:
    vector = _measurement_coordinate(value, label=label)
    magnitude = math.sqrt(sum(component * component for component in vector))
    if not math.isclose(magnitude, 1.0, rel_tol=1e-9, abs_tol=1e-7):
        raise VerifierValidatorError(f"{label} must be a unit vector")
    return vector


def _positive_measurement_number(
    value: Any,
    *,
    label: str,
    maximum: float = 2_000_000.0,
) -> int | float:
    if (
        type(value) not in {int, float}
        or not _is_finite_real(value)
        or value <= 0.0
        or value > maximum
    ):
        raise VerifierValidatorError(f"{label} must be a bounded positive number")
    return value


def _nonnegative_measurement_number(
    value: Any,
    *,
    label: str,
    maximum: float,
) -> int | float:
    if (
        type(value) not in {int, float}
        or not _is_finite_real(value)
        or value < 0.0
        or value > maximum
    ):
        raise VerifierValidatorError(
            f"{label} must be a bounded non-negative number"
        )
    return value


def _validated_hole_record(
    value: Any,
    *,
    label: str,
    require_internal: bool = True,
) -> dict[str, Any]:
    if type(value) is not dict:
        raise VerifierValidatorError(f"{label} must be a built-in object")
    record = _copy_bounded_worker_object(value, label=label)
    record_keys = set(record)
    is_rich = record_keys == _RICH_HOLE_RECORD_KEYS
    if record_keys != _HOLE_RECORD_KEYS and record_keys != _RICH_HOLE_RECORD_KEYS:
        raise VerifierValidatorError(
            f"{label} has missing or unexpected fields"
        )
    feature_kind = dict.get(record, "feature_kind")
    allowed_feature_kinds = (
        {
            "blind_hole",
            "closed_internal_bore",
            "open_cylindrical_profile",
            "open_profile_blind_bore",
            "open_profile_through_bore",
            "through_hole",
        }
        if is_rich
        else {"cylindrical_hole_candidate"}
    )
    if type(feature_kind) is not str or feature_kind not in allowed_feature_kinds:
        raise VerifierValidatorError(f"{label} has an invalid feature kind")
    face_index = dict.get(record, "face_index")
    if type(face_index) is not int or not 0 <= face_index <= 2_147_483_647:
        raise VerifierValidatorError(f"{label} has an invalid face index")
    if require_internal and dict.get(record, "is_internal") is not True:
        raise VerifierValidatorError(f"{label} must describe an internal hole")
    if not require_internal and type(dict.get(record, "is_internal")) is not bool:
        raise VerifierValidatorError(f"{label} has an invalid internal flag")
    record["axis"] = _measurement_unit_vector(
        dict.get(record, "axis"),
        label=f"{label} axis",
    )
    record["center_mm"] = _measurement_coordinate(
        dict.get(record, "center_mm"),
        label=f"{label} center",
    )
    record["diameter_mm"] = _positive_measurement_number(
        dict.get(record, "diameter_mm"),
        label=f"{label} diameter",
    )
    record["length_mm"] = _positive_measurement_number(
        dict.get(record, "length_mm"),
        label=f"{label} length",
    )
    if is_rich:
        solid_id = dict.get(record, "solid_id")
        if (
            type(solid_id) is not str
            or re.fullmatch(r"solid-[0-9a-f]{20}", solid_id) is None
        ):
            raise VerifierValidatorError(f"{label} has an invalid solid id")
        artifact_sha256 = dict.get(record, "artifact_sha256")
        if artifact_sha256 is not None and (
            type(artifact_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", artifact_sha256) is None
        ):
            raise VerifierValidatorError(
                f"{label} has an invalid artifact hash"
            )
        if (
            dict.get(record, "measurement_method")
            != "BREP cylinder and end material classification"
            or dict.get(record, "measurement_method_version")
            != _MEASUREMENT_METHOD_VERSION
        ):
            raise VerifierValidatorError(
                f"{label} has invalid measurement provenance"
            )
        record["radius_mm"] = _positive_measurement_number(
            dict.get(record, "radius_mm"),
            label=f"{label} radius",
        )
        record["depth_mm"] = _positive_measurement_number(
            dict.get(record, "depth_mm"),
            label=f"{label} depth",
        )
        if not math.isclose(
            record["diameter_mm"],
            2.0 * record["radius_mm"],
            rel_tol=1e-9,
            abs_tol=1e-7,
        ) or not math.isclose(
            record["length_mm"],
            record["depth_mm"],
            rel_tol=1e-9,
            abs_tol=1e-7,
        ):
            raise VerifierValidatorError(
                f"{label} cylindrical dimensions are inconsistent"
            )
        through = dict.get(record, "through")
        blind = dict.get(record, "blind")
        if (
            type(through) is not bool
            or type(blind) is not bool
            or through is blind
            or (
                through
                and feature_kind
                not in {"open_profile_through_bore", "through_hole"}
            )
            or (
                blind
                and feature_kind
                not in {"blind_hole", "open_profile_blind_bore"}
            )
            or type(
                dict.get(record, "circumferential_coverage_complete")
            )
            is not bool
        ):
            raise VerifierValidatorError(
                f"{label} has inconsistent hole classification"
            )
        uncertainty = _nonnegative_measurement_number(
            dict.get(record, "uncertainty_mm"),
            label=f"{label} uncertainty",
            maximum=1.0,
        )
        if not math.isclose(
            uncertainty,
            1e-6,
            rel_tol=0.0,
            abs_tol=1e-15,
        ):
            raise VerifierValidatorError(
                f"{label} has invalid measurement uncertainty"
            )
        face_indices = dict.get(record, "face_indices")
        if (
            type(face_indices) is not list
            or not face_indices
            or any(
                type(index) is not int or not 0 <= index <= 2_147_483_647
                for index in face_indices
            )
            or len(set(face_indices)) != len(face_indices)
            or face_index not in face_indices
        ):
            raise VerifierValidatorError(f"{label} has invalid face indices")
        topology_refs = dict.get(record, "topology_refs")
        if (
            type(topology_refs) is not list
            or len(topology_refs) != len(face_indices)
        ):
            raise VerifierValidatorError(
                f"{label} has invalid topology references"
            )
        linked_indices: set[int] = set()
        for reference in topology_refs:
            if (
                type(reference) is not dict
                or set(reference) != {"index", "kind", "solid_id"}
                or dict.get(reference, "kind") != "face"
                or dict.get(reference, "solid_id") != solid_id
                or type(dict.get(reference, "index")) is not int
                or not 0 <= dict.get(reference, "index") <= 2_147_483_647
            ):
                raise VerifierValidatorError(
                    f"{label} has invalid topology references"
                )
            linked_indices.add(dict.get(reference, "index"))
        if linked_indices != set(face_indices):
            raise VerifierValidatorError(
                f"{label} topology references do not match its faces"
            )
        openness = dict.get(record, "openness")
        if type(openness) is not dict or set(openness) != {
            "classification_offset_mm",
            "end_points_mm",
            "negative_axis_end",
            "positive_axis_end",
        }:
            raise VerifierValidatorError(f"{label} has invalid openness evidence")
        _positive_measurement_number(
            dict.get(openness, "classification_offset_mm"),
            label=f"{label} openness offset",
        )
        endpoints = dict.get(openness, "end_points_mm")
        if type(endpoints) is not list or len(endpoints) != 2:
            raise VerifierValidatorError(f"{label} has invalid openness endpoints")
        normalized_endpoints = [
            _measurement_coordinate(endpoint, label=f"{label} openness endpoint")
            for endpoint in endpoints
        ]
        for key in ("negative_axis_end", "positive_axis_end"):
            if dict.get(openness, key) not in {"closed_by_material", "open"}:
                raise VerifierValidatorError(
                    f"{label} has invalid openness classification"
                )
        if through and (
            dict.get(openness, "negative_axis_end") != "open"
            or dict.get(openness, "positive_axis_end") != "open"
        ):
            raise VerifierValidatorError(
                f"{label} through-hole openness is inconsistent"
            )
        span = [
            right - left
            for left, right in zip(*normalized_endpoints, strict=True)
        ]
        axial_span = sum(
            component * axis
            for component, axis in zip(span, record["axis"], strict=True)
        )
        radial_span = [
            component - axial_span * axis
            for component, axis in zip(span, record["axis"], strict=True)
        ]
        midpoint = [
            (left + right) / 2.0
            for left, right in zip(*normalized_endpoints, strict=True)
        ]
        if (
            not math.isclose(
                abs(axial_span),
                record["length_mm"],
                rel_tol=1e-9,
                abs_tol=1e-7,
            )
            or math.sqrt(sum(component * component for component in radial_span))
            > 1e-7
            or any(
                not math.isclose(
                    actual,
                    expected,
                    rel_tol=1e-9,
                    abs_tol=1e-7,
                )
                for actual, expected in zip(
                    midpoint,
                    record["center_mm"],
                    strict=True,
                )
            )
        ):
            raise VerifierValidatorError(
                f"{label} openness endpoints are inconsistent"
            )
    return record


def _validated_hole_records(value: Any) -> list[dict[str, Any]]:
    records = _copy_optional_object_list(value, label="measurement holes")
    validated: list[dict[str, Any]] = []
    face_indices: set[int] = set()
    for index, record in enumerate(records):
        hole = _validated_hole_record(
            record,
            label=f"measurement hole {index}",
        )
        face_index = hole["face_index"]
        if face_index in face_indices:
            raise VerifierValidatorError(
                "measurement holes must have unique face indices"
            )
        face_indices.add(face_index)
        validated.append(hole)
    return validated


def _validated_cylindrical_surfaces(value: Any) -> list[dict[str, Any]]:
    records = _copy_optional_object_list(
        value,
        label="measurement cylindrical surfaces",
    )
    validated: list[dict[str, Any]] = []
    identities: set[tuple[str, int]] = set()
    for index, record in enumerate(records):
        surface = _validated_hole_record(
            record,
            label=f"measurement cylindrical surface {index}",
            require_internal=False,
        )
        identity = (surface["solid_id"], surface["face_index"])
        if identity in identities:
            raise VerifierValidatorError(
                "measurement cylindrical surfaces must have unique identities"
            )
        identities.add(identity)
        validated.append(surface)
    return validated


def _validated_hole_probe_results(
    value: Any,
    *,
    holes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    records = _copy_optional_object_list(
        value,
        label="measurement hole probe results",
    )
    validated: list[dict[str, Any]] = []
    identifiers: set[str] = set()
    matched_faces: set[int] = set()
    for index, record in enumerate(records):
        label = f"measurement hole probe result {index}"
        if set(record) != _HOLE_PROBE_RESULT_KEYS:
            raise VerifierValidatorError(
                f"{label} has missing or unexpected fields"
            )
        record["id"] = _measurement_record_text(
            dict.get(record, "id"),
            label=f"{label} id",
        )
        if record["id"] in identifiers:
            raise VerifierValidatorError(
                "measurement hole probe result IDs must be unique"
            )
        identifiers.add(record["id"])
        matched = dict.get(record, "matched")
        if type(matched) is not bool:
            raise VerifierValidatorError(f"{label} has an invalid matched flag")
        record["expected_center_mm"] = _measurement_coordinate(
            dict.get(record, "expected_center_mm"),
            label=f"{label} expected center",
        )
        record["expected_diameter_mm"] = _positive_measurement_number(
            dict.get(record, "expected_diameter_mm"),
            label=f"{label} expected diameter",
        )
        record["axial_tolerance_mm"] = _nonnegative_measurement_number(
            dict.get(record, "axial_tolerance_mm"),
            label=f"{label} axial tolerance",
            maximum=2_000_000.0,
        )
        actual_value = dict.get(record, "actual")
        center_error_value = dict.get(record, "center_error_mm")
        if actual_value is None:
            if center_error_value is not None or matched:
                raise VerifierValidatorError(
                    f"{label} null actual requires null error and unmatched status"
                )
        else:
            actual = _validated_hole_record(
                actual_value,
                label=f"{label} actual",
            )
            center_error = _nonnegative_measurement_number(
                center_error_value,
                label=f"{label} center error",
                maximum=4_000_000.0,
            )
            center_delta = [
                expected - measured
                for expected, measured in zip(
                    record["expected_center_mm"],
                    actual["center_mm"],
                    strict=True,
                )
            ]
            axial_offset = sum(
                delta * axis
                for delta, axis in zip(
                    center_delta,
                    actual["axis"],
                    strict=True,
                )
            )
            radial_offset = [
                delta - axial_offset * axis
                for delta, axis in zip(
                    center_delta,
                    actual["axis"],
                    strict=True,
                )
            ]
            expected_error = math.sqrt(
                sum(component * component for component in radial_offset)
            )
            if not math.isclose(
                center_error,
                expected_error,
                rel_tol=1e-9,
                abs_tol=1e-7,
            ):
                raise VerifierValidatorError(
                    f"{label} center error is geometrically inconsistent"
                )
            if actual not in holes:
                raise VerifierValidatorError(
                    f"{label} actual must reference a measured hole"
                )
            axial_overrun = max(
                0.0,
                abs(axial_offset) - actual["length_mm"] / 2.0,
            )
            if matched and axial_overrun > record["axial_tolerance_mm"] + 1e-7:
                raise VerifierValidatorError(
                    f"{label} matched status exceeds its axial tolerance"
                )
            if matched:
                face_index = actual["face_index"]
                if face_index in matched_faces:
                    raise VerifierValidatorError(
                        "matched hole probe results must reference unique holes"
                    )
                matched_faces.add(face_index)
            record["actual"] = actual
            record["center_error_mm"] = center_error
        validated.append(record)
    return validated


def _validated_wall_probe_records(
    value: Any,
    *,
    allow_solid_id: bool = False,
) -> list[dict[str, Any]]:
    records = _copy_optional_object_list(
        value,
        label="measurement wall thickness probes",
    )
    validated: list[dict[str, Any]] = []
    identifiers: set[str] = set()
    for index, record in enumerate(records):
        label = f"measurement wall thickness probe {index}"
        status = dict.get(record, "status")
        if type(status) is not str or status not in {"measured", "not_evaluable"}:
            raise VerifierValidatorError(f"{label} has an invalid status")
        expected_keys = (
            _WALL_PROBE_MEASURED_KEYS
            if status == "measured"
            else _WALL_PROBE_NOT_EVALUABLE_KEYS
        )
        rich_keys = expected_keys | _RICH_WALL_PROBE_COMMON_KEYS
        if allow_solid_id:
            rich_keys = rich_keys | {"solid_id"}
            expected_keys = expected_keys | {"solid_id"}
        record_keys = set(record)
        is_rich = record_keys == rich_keys
        if record_keys != expected_keys and record_keys != rich_keys:
            raise VerifierValidatorError(
                f"{label} has missing or unexpected fields"
            )
        record["id"] = _measurement_record_text(
            dict.get(record, "id"),
            label=f"{label} id",
        )
        if record["id"] in identifiers:
            raise VerifierValidatorError(
                "measurement wall thickness probe IDs must be unique"
            )
        identifiers.add(record["id"])
        source = dict.get(record, "source")
        if type(source) is not str or source not in _WALL_PROBE_SOURCES:
            raise VerifierValidatorError(f"{label} has an invalid source")
        if allow_solid_id:
            solid_id = dict.get(record, "solid_id")
            if (
                type(solid_id) is not str
                or re.fullmatch(r"solid-[0-9a-f]{20}", solid_id) is None
            ):
                raise VerifierValidatorError(
                    f"{label} has an invalid solid id"
                )
        if is_rich:
            if source != "run_config":
                raise VerifierValidatorError(
                    f"{label} configured metadata requires run-config provenance"
                )
            if (
                dict.get(record, "measurement_method")
                != "exact BREP line/face intersections"
                or dict.get(record, "measurement_method_version")
                != _MEASUREMENT_METHOD_VERSION
                or dict.get(record, "uncertainty_mm")
                != _MEASUREMENT_UNCERTAINTY_MM
            ):
                raise VerifierValidatorError(
                    f"{label} has invalid measurement provenance"
                )
            critical_zone_id = dict.get(record, "critical_zone_id")
            if critical_zone_id is not None:
                record["critical_zone_id"] = _measurement_record_text(
                    critical_zone_id,
                    label=f"{label} critical zone id",
                )
            coverage_fraction = dict.get(record, "coverage_fraction")
            if coverage_fraction is not None:
                coverage_fraction = _nonnegative_measurement_number(
                    coverage_fraction,
                    label=f"{label} coverage fraction",
                    maximum=1.0,
                )
            required_coverage_fraction = _positive_measurement_number(
                dict.get(record, "required_coverage_fraction"),
                label=f"{label} required coverage fraction",
                maximum=1.0,
            )
            sample_spacing = dict.get(record, "sample_spacing_mm")
            if sample_spacing is not None:
                sample_spacing = _positive_measurement_number(
                    sample_spacing,
                    label=f"{label} sample spacing",
                )
            record["coverage_fraction"] = coverage_fraction
            record["required_coverage_fraction"] = required_coverage_fraction
            record["sample_spacing_mm"] = sample_spacing
        point_value = dict.get(record, "point_mm")
        normal_value = dict.get(record, "normal")
        if point_value is None or normal_value is None:
            if (
                status != "not_evaluable"
                or source != "automatic_face_normal"
                or point_value is not None
                or normal_value is not None
            ):
                raise VerifierValidatorError(
                    f"{label} point and normal must be a coherent pair"
                )
        else:
            record["point_mm"] = _measurement_coordinate(
                point_value,
                label=f"{label} point",
            )
            record["normal"] = _measurement_unit_vector(
                normal_value,
                label=f"{label} normal",
            )
        if status == "measured":
            record["end_mm"] = _measurement_coordinate(
                dict.get(record, "end_mm"),
                label=f"{label} end",
            )
            record["thickness_mm"] = _positive_measurement_number(
                dict.get(record, "thickness_mm"),
                label=f"{label} thickness",
            )
            expected_end = [
                point + normal * record["thickness_mm"]
                for point, normal in zip(
                    record["point_mm"],
                    record["normal"],
                    strict=True,
                )
            ]
            if any(
                not math.isclose(
                    actual,
                    expected,
                    rel_tol=1e-9,
                    abs_tol=1e-7,
                )
                for actual, expected in zip(
                    record["end_mm"],
                    expected_end,
                    strict=True,
                )
            ):
                raise VerifierValidatorError(
                    f"{label} endpoint is geometrically inconsistent"
                )
        else:
            record["error"] = _measurement_record_text(
                dict.get(record, "error"),
                label=f"{label} error",
                limit=_MAX_ERROR_MESSAGE_BYTES,
            )
        validated.append(record)
    return validated


def _validated_oriented_box(value: Any, *, label: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise VerifierValidatorError(f"{label} must be a built-in object")
    box = _copy_bounded_worker_object(value, label=label)
    if set(box) != {
        "axes",
        "center_mm",
        "method",
        "method_version",
        "size_mm",
        "uncertainty_mm",
    }:
        raise VerifierValidatorError(
            f"{label} has missing or unexpected fields"
        )
    axes = dict.get(box, "axes")
    if type(axes) is not list or len(axes) != 3:
        raise VerifierValidatorError(f"{label} axes are invalid")
    normalized_axes = [
        _measurement_unit_vector(axis, label=f"{label} axis {index}")
        for index, axis in enumerate(axes)
    ]
    if any(
        not math.isclose(
            sum(left * right for left, right in zip(first, second, strict=True)),
            0.0,
            rel_tol=0.0,
            abs_tol=1e-7,
        )
        for first_index, first in enumerate(normalized_axes)
        for second in normalized_axes[first_index + 1 :]
    ):
        raise VerifierValidatorError(f"{label} axes are not orthogonal")
    box["axes"] = normalized_axes
    box["center_mm"] = _measurement_coordinate(
        dict.get(box, "center_mm"),
        label=f"{label} center",
    )
    size = dict.get(box, "size_mm")
    if type(size) is not list or len(size) != 3:
        raise VerifierValidatorError(f"{label} size is invalid")
    box["size_mm"] = [
        _positive_measurement_number(component, label=f"{label} size")
        for component in size
    ]
    if (
        dict.get(box, "method") != "OpenCascade.BRepBndLib.AddOBB(optimal=true)"
        or dict.get(box, "method_version") != _MEASUREMENT_METHOD_VERSION
        or dict.get(box, "uncertainty_mm") != _MEASUREMENT_UNCERTAINTY_MM
    ):
        raise VerifierValidatorError(f"{label} provenance is invalid")
    return box


def _validated_rich_solid(
    value: Any,
    *,
    bounding_box: dict[str, Any],
    center: list[Any],
    oriented_box: dict[str, Any],
    volume: Any,
) -> dict[str, Any]:
    if type(value) is not dict:
        raise VerifierValidatorError(
            "measurement solid 0 must be a built-in object"
        )
    solid = _copy_bounded_worker_object(value, label="measurement solid 0")
    if set(solid) != {
        "aabb_mm",
        "artifact_sha256",
        "center_of_mass_mm",
        "geometry_fingerprint",
        "is_valid",
        "obb_mm",
        "solid_id",
        "source_transform",
        "topology_ordinal",
        "topology_path",
        "volume_mm3",
    }:
        raise VerifierValidatorError(
            "measurement solid 0 has missing or unexpected fields"
        )
    solid_id = dict.get(solid, "solid_id")
    if (
        type(solid_id) is not str
        or re.fullmatch(r"solid-[0-9a-f]{20}", solid_id) is None
        or type(dict.get(solid, "geometry_fingerprint")) is not str
        or re.fullmatch(
            r"[0-9a-f]{64}",
            dict.get(solid, "geometry_fingerprint"),
        )
        is None
        or dict.get(solid, "artifact_sha256") is not None
        or dict.get(solid, "is_valid") is not True
        or dict.get(solid, "topology_ordinal") != 0
        or type(dict.get(solid, "topology_path")) is not str
        or re.fullmatch(
            r"root(?:/[0-9]+)+",
            dict.get(solid, "topology_path"),
        )
        is None
    ):
        raise VerifierValidatorError("measurement solid 0 identity is invalid")
    solid_box = dict.get(solid, "aabb_mm")
    solid_center = _measurement_coordinate(
        dict.get(solid, "center_of_mass_mm"),
        label="measurement solid 0 center",
    )
    solid_obb = _validated_oriented_box(
        dict.get(solid, "obb_mm"),
        label="measurement solid 0 oriented box",
    )
    solid_volume = dict.get(solid, "volume_mm3")
    if (
        solid_box != bounding_box
        or any(
            not math.isclose(
                actual,
                expected,
                rel_tol=1e-9,
                abs_tol=1e-7,
            )
            for actual, expected in zip(solid_center, center, strict=True)
        )
        or solid_obb != oriented_box
        or type(solid_volume) not in {int, float}
        or not _is_finite_real(solid_volume)
        or not math.isclose(
            solid_volume,
            volume,
            rel_tol=1e-9,
            abs_tol=1e-7,
        )
    ):
        raise VerifierValidatorError(
            "measurement solid 0 geometry is inconsistent"
        )
    transform = dict.get(solid, "source_transform")
    if type(transform) is not dict or set(transform) != {
        "coordinate_convention",
        "length_unit",
        "matrix_3x4",
    }:
        raise VerifierValidatorError(
            "measurement solid 0 source transform is invalid"
        )
    if (
        dict.get(transform, "coordinate_convention") != "right-handed-z-up"
        or dict.get(transform, "length_unit") != "mm"
        or dict.get(transform, "matrix_3x4")
        != [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
        ]
    ):
        raise VerifierValidatorError(
            "measurement solid 0 source transform is not identity"
        )
    return solid


def _validated_wall_summaries(
    value: Any,
    *,
    solid_id: str,
    flat_records: list[dict[str, Any]],
    scope: str,
    complete: bool,
    minimum: Any,
    coordinate: list[Any] | None,
) -> list[dict[str, Any]]:
    summaries = _copy_optional_object_list(
        value,
        label="measurement wall thickness solid summaries",
    )
    if len(summaries) != 1:
        raise VerifierValidatorError(
            "measurement requires exactly one wall summary for its one solid"
        )
    summary = summaries[0]
    if set(summary) != _WALL_SUMMARY_KEYS:
        raise VerifierValidatorError(
            "measurement wall summary 0 has missing or unexpected fields"
        )
    if dict.get(summary, "solid_id") != solid_id:
        raise VerifierValidatorError(
            "measurement wall summary 0 cites the wrong solid"
        )
    summary_scope = dict.get(summary, "wall_thickness_scope")
    summary_complete = dict.get(summary, "wall_thickness_evidence_complete")
    if (
        type(summary_scope) is not str
        or summary_scope not in _WALL_THICKNESS_SCOPES
        or type(summary_complete) is not bool
        or summary_scope != scope
        or summary_complete is not complete
    ):
        raise VerifierValidatorError(
            "measurement wall summary 0 aggregate claims are inconsistent"
        )
    summary_records = _validated_wall_probe_records(
        dict.get(summary, "wall_thickness_probes")
    )
    expected_flat = [
        {**record, "solid_id": solid_id} for record in summary_records
    ]
    if flat_records != expected_flat:
        raise VerifierValidatorError(
            "measurement flat wall evidence does not match its solid summary"
        )
    if (
        dict.get(summary, "measurement_method_version")
        != _MEASUREMENT_METHOD_VERSION
        or dict.get(summary, "wall_thickness_measurement_method_version")
        != _MEASUREMENT_METHOD_VERSION
        or dict.get(summary, "uncertainty_mm") != _MEASUREMENT_UNCERTAINTY_MM
        or dict.get(summary, "wall_thickness_uncertainty_mm")
        != _MEASUREMENT_UNCERTAINTY_MM
    ):
        raise VerifierValidatorError(
            "measurement wall summary 0 provenance is invalid"
        )
    coverage = dict.get(summary, "coverage")
    if type(coverage) is not dict or set(coverage) != _WALL_SUMMARY_COVERAGE_KEYS:
        raise VerifierValidatorError(
            "measurement wall summary 0 coverage has missing or unexpected fields"
        )
    measured_count = sum(
        record["status"] == "measured" for record in summary_records
    )
    configured_records = [
        record
        for record in summary_records
        if _RICH_WALL_PROBE_COMMON_KEYS <= set(record)
    ]
    configured_scopes = {
        "configured_critical_zones",
        "incomplete_configured_sampling",
    }
    if summary_scope in configured_scopes:
        if len(configured_records) != len(summary_records) or any(
            record["source"] != "run_config" for record in summary_records
        ):
            raise VerifierValidatorError(
                "measurement configured wall summary requires rich run-config records"
            )
    elif summary_scope == "configured_probes":
        raise VerifierValidatorError(
            "rich measurement summaries cannot use the legacy configured-probes scope"
        )
    elif configured_records:
        raise VerifierValidatorError(
            "measurement automatic wall summary cannot carry configured metadata"
        )
    configured_complete = bool(summary_records) and all(
        record["status"] == "measured"
        and record["critical_zone_id"] is not None
        and record["sample_spacing_mm"] is not None
        and record["coverage_fraction"] is not None
        and record["coverage_fraction"]
        >= record["required_coverage_fraction"]
        for record in configured_records
    ) and len(configured_records) == len(summary_records)
    if (
        summary_scope == "configured_critical_zones"
        and (not summary_complete or not configured_complete)
    ) or (
        summary_scope == "incomplete_configured_sampling"
        and (summary_complete or configured_complete)
    ):
        raise VerifierValidatorError(
            "measurement wall summary 0 configured coverage is inconsistent"
        )
    if (
        dict.get(coverage, "adequate") is not complete
        or dict.get(coverage, "bounded") is not True
        or dict.get(coverage, "method") != scope
        or type(dict.get(coverage, "sample_count")) is not int
        or dict.get(coverage, "sample_count") != len(summary_records)
    ):
        raise VerifierValidatorError(
            "measurement wall summary 0 coverage is inconsistent"
        )
    detail = dict.get(summary, "wall_thickness_coverage")
    if type(detail) is not dict or set(detail) != _WALL_DETAIL_COVERAGE_KEYS:
        raise VerifierValidatorError(
            "measurement wall summary 0 detailed coverage has missing or unexpected fields"
        )
    critical_zone_ids = sorted(
        {
            record["critical_zone_id"]
            for record in configured_records
            if record["critical_zone_id"] is not None
        }
    )
    configured_coverage = [
        record["coverage_fraction"]
        for record in configured_records
        if record["coverage_fraction"] is not None
    ]
    configured_requirements = [
        record["required_coverage_fraction"] for record in configured_records
    ]
    configured_spacing = [
        record["sample_spacing_mm"]
        for record in configured_records
        if record["sample_spacing_mm"] is not None
    ]
    expected_coverage_fraction = (
        min(configured_coverage) if configured_coverage else 0.0
    )
    expected_required_fraction = (
        max(configured_requirements) if configured_requirements else 1.0
    )
    expected_maximum_spacing = (
        max(configured_spacing) if configured_spacing else None
    )
    detail_critical_zone_ids = dict.get(detail, "critical_zone_ids")
    if (
        type(detail_critical_zone_ids) is not list
        or detail_critical_zone_ids != sorted(detail_critical_zone_ids)
        or len(detail_critical_zone_ids) != len(set(detail_critical_zone_ids))
        or any(
            type(identifier) is not str or not identifier
            for identifier in detail_critical_zone_ids
        )
    ):
        raise VerifierValidatorError(
            "measurement wall summary 0 detailed coverage has invalid zone identities"
        )
    detail_coverage_fraction = _nonnegative_measurement_number(
        dict.get(detail, "coverage_fraction"),
        label="measurement wall summary 0 coverage fraction",
        maximum=1.0,
    )
    detail_required_fraction = _positive_measurement_number(
        dict.get(detail, "required_coverage_fraction"),
        label="measurement wall summary 0 required coverage fraction",
        maximum=1.0,
    )
    detail_maximum_spacing = dict.get(detail, "maximum_sample_spacing_mm")
    if detail_maximum_spacing is not None:
        detail_maximum_spacing = _positive_measurement_number(
            detail_maximum_spacing,
            label="measurement wall summary 0 maximum sample spacing",
        )
    if (
        dict.get(detail, "adequate") is not complete
        or dict.get(detail, "bounded") is not True
        or detail_coverage_fraction != expected_coverage_fraction
        or detail_critical_zone_ids != critical_zone_ids
        or type(dict.get(detail, "evaluated_sample_count")) is not int
        or dict.get(detail, "evaluated_sample_count") != measured_count
        or detail_maximum_spacing != expected_maximum_spacing
        or type(dict.get(detail, "requested_sample_count")) is not int
        or dict.get(detail, "requested_sample_count") != len(summary_records)
        or detail_required_fraction != expected_required_fraction
        or dict.get(detail, "scope") != scope
    ):
        raise VerifierValidatorError(
            "measurement wall summary 0 detailed coverage is inconsistent"
        )
    summary_minimum = dict.get(summary, "minimum_wall_thickness_mm")
    summary_coordinate = _optional_measurement_coordinate(
        dict.get(summary, "minimum_wall_thickness_coordinate_mm"),
        label="measurement wall summary 0 minimum coordinate",
    )
    if summary_minimum != minimum or summary_coordinate != coordinate:
        raise VerifierValidatorError(
            "measurement wall summary 0 minimum does not match the aggregate"
        )
    return summaries


def _physical_measurement_projection(
    measurements: dict[str, Any],
) -> dict[str, Any]:
    """Project rich hole provenance onto the physical-checker's selected-solid schema."""

    projected = dict(measurements)
    holes = []
    rich_to_compact: dict[tuple[str, int], dict[str, Any]] = {}
    for hole in measurements.get("holes", []):
        if set(hole) == _RICH_HOLE_RECORD_KEYS:
            compact = {
                key: value
                for key, value in hole.items()
                if key in _LIVE_HOLE_RECORD_KEYS
            }
            rich_to_compact[(hole["solid_id"], hole["face_index"])] = compact
            holes.append(compact)
        else:
            holes.append(hole)
    projected["holes"] = holes
    projected_results = []
    for probe_result in measurements.get("hole_probe_results", []):
        copied = dict(probe_result)
        actual = copied.get("actual")
        if type(actual) is dict and set(actual) == _RICH_HOLE_RECORD_KEYS:
            copied["actual"] = rich_to_compact[
                (actual["solid_id"], actual["face_index"])
            ]
        projected_results.append(copied)
    projected["hole_probe_results"] = projected_results
    return projected


def _measurement_facts(result: Any) -> dict[str, Any]:
    """Normalize the measurement worker's safe result protocol."""

    if type(result) is not dict:
        raise VerifierValidatorError("measurement engine returned a non-object result")
    normalized_result = _copy_bounded_worker_object(
        result,
        label="measurement result",
    )
    status = dict.get(normalized_result, "status")
    result_keys = set(normalized_result)
    if type(status) is not str:
        raise VerifierValidatorError(
            "measurement engine returned a result with an invalid status"
        )
    if status != "ok":
        if not result_keys <= _MEASUREMENT_ERROR_RESULT_KEYS:
            raise VerifierValidatorError(
                "measurement error result has missing or unexpected fields"
            )
        error = _bounded_exact_text(
            dict.get(normalized_result, "error"),
            limit=_MAX_ERROR_MESSAGE_BYTES,
        )
        raise VerifierValidatorError(
            error or "measurement engine rejected the verified geometry"
        )
    if result_keys != _MEASUREMENT_SUCCESS_RESULT_KEYS:
        raise VerifierValidatorError(
            "measurement success result has missing or unexpected fields"
        )
    facts_value = dict.get(normalized_result, "facts")
    if type(facts_value) is not dict:
        raise VerifierValidatorError(
            "measurement success result facts must be a built-in object"
        )
    facts = _copy_bounded_worker_object(
        facts_value,
        label="measurement facts",
    )
    fact_keys = set(facts)
    rich_measurements = bool(
        fact_keys & _RICH_MEASUREMENT_ONLY_FACT_KEYS
    )
    if (
        not _MEASUREMENT_REQUIRED_FACT_KEYS <= fact_keys
        or not fact_keys <= _MEASUREMENT_ALLOWED_FACT_KEYS
    ):
        raise VerifierValidatorError(
            "measurement facts have missing or unexpected fields"
        )
    for field, expected in _MEASUREMENT_PROTOCOL_STRINGS.items():
        actual = dict.get(facts, field)
        if type(actual) is not str or actual != expected:
            raise VerifierValidatorError(
                f"measurement facts have an invalid {field}"
            )
    bounding_box_value = dict.get(facts, "bounding_box_mm")
    if type(bounding_box_value) is not dict:
        raise VerifierValidatorError(
            "measurement bounding box must be a built-in object"
        )
    bounding_box = _copy_bounded_worker_object(
        bounding_box_value,
        label="measurement bounding box",
    )
    if set(bounding_box) != _BOUNDING_BOX_KEYS:
        raise VerifierValidatorError(
            "measurement bounding box has missing or unexpected fields"
        )
    for key in _BOUNDING_BOX_KEYS:
        component = dict.get(bounding_box, key)
        limit = 2_000_000.0 if key.endswith("_size") else 1_000_000.0
        if (
            type(component) not in {int, float}
            or not _is_finite_real(component)
            or abs(component) > limit
        ):
            raise VerifierValidatorError(
                "measurement bounding box contains an invalid component"
            )
    for axis in "xyz":
        minimum = dict.get(bounding_box, f"{axis}_min")
        maximum = dict.get(bounding_box, f"{axis}_max")
        size = dict.get(bounding_box, f"{axis}_size")
        if (
            minimum >= maximum
            or size <= 0.0
            or not math.isclose(
                size,
                maximum - minimum,
                rel_tol=1e-9,
                abs_tol=1e-7,
            )
        ):
            raise VerifierValidatorError(
                "measurement bounding box is geometrically inconsistent"
            )
    center_value = dict.get(facts, "center_of_mass_mm")
    if type(center_value) not in {list, tuple} or len(center_value) != 3:
        raise VerifierValidatorError(
            "measurement center of mass must contain three coordinates"
        )
    center = list(center_value)
    for index, (coordinate, axis) in enumerate(zip(center, "xyz", strict=True)):
        if (
            type(coordinate) not in {int, float}
            or not _is_finite_real(coordinate)
            or abs(coordinate) > 1_000_000.0
        ):
            raise VerifierValidatorError(
                "measurement center of mass contains an invalid coordinate"
            )
        minimum = dict.get(bounding_box, f"{axis}_min")
        maximum = dict.get(bounding_box, f"{axis}_max")
        size = dict.get(bounding_box, f"{axis}_size")
        tolerance = max(1e-7, size * 1e-9)
        if coordinate < minimum - tolerance or coordinate > maximum + tolerance:
            raise VerifierValidatorError(
                f"measurement center of mass coordinate {index} is outside the box"
            )
    facts["bounding_box_mm"] = bounding_box
    facts["center_of_mass_mm"] = center
    volume = dict.get(facts, "volume_mm3")
    is_valid = dict.get(facts, "is_valid")
    solid_count = dict.get(facts, "solid_count")
    if (
        is_valid is not True
        or type(solid_count) is not int
        or solid_count != 1
        or type(volume) not in {int, float}
        or not _is_finite_real(volume)
        or volume <= 0.0
    ):
        raise VerifierValidatorError(
            "measurement engine did not prove one valid positive-volume solid"
        )
    present_hole_fields = fact_keys & _HOLE_MEASUREMENT_FACT_KEYS
    if present_hole_fields and present_hole_fields != _HOLE_MEASUREMENT_FACT_KEYS:
        raise VerifierValidatorError(
            "measurement hole evidence must be wholly present or absent"
        )
    if present_hole_fields:
        facts["holes"] = _validated_hole_records(dict.get(facts, "holes"))
        facts["hole_probe_results"] = _validated_hole_probe_results(
            dict.get(facts, "hole_probe_results"),
            holes=facts["holes"],
        )
    present_wall_fields = fact_keys & _WALL_MEASUREMENT_FACT_KEYS
    if present_wall_fields and present_wall_fields != _WALL_MEASUREMENT_FACT_KEYS:
        raise VerifierValidatorError(
            "measurement wall evidence must be wholly present or absent"
        )
    if present_wall_fields:
        facts["wall_thickness_probes"] = _validated_wall_probe_records(
            dict.get(facts, "wall_thickness_probes"),
            allow_solid_id=rich_measurements,
        )
        wall_records = facts["wall_thickness_probes"]
        complete = dict.get(facts, "wall_thickness_evidence_complete")
        if type(complete) is not bool:
            raise VerifierValidatorError(
                "measurement wall evidence completeness must be boolean"
            )
        scope = dict.get(facts, "wall_thickness_scope")
        if type(scope) is not str or scope not in _WALL_THICKNESS_SCOPES:
            raise VerifierValidatorError(
                "measurement wall evidence has an invalid scope"
            )
        expected_source = {
            "complete_axis_aligned_z_prismatic_boundary_pairs": (
                "automatic_brep_boundary_pair"
            ),
            "configured_critical_zones": "run_config",
            "configured_probes": "run_config",
            "incomplete_configured_sampling": "run_config",
        }.get(scope, "automatic_face_normal")
        if any(record["source"] != expected_source for record in wall_records):
            raise VerifierValidatorError(
                "measurement wall probe sources do not match their scope"
            )
        minimum = dict.get(facts, "minimum_wall_thickness_mm")
        if minimum is not None and (
            type(minimum) not in {int, float}
            or not _is_finite_real(minimum)
            or minimum <= 0.0
            or minimum > 2_000_000.0
        ):
            raise VerifierValidatorError(
                "measurement minimum wall thickness is invalid"
            )
        coordinate = _optional_measurement_coordinate(
            dict.get(facts, "minimum_wall_thickness_coordinate_mm"),
            label="measurement minimum wall thickness coordinate",
        )
        if (minimum is None) is not (coordinate is None):
            raise VerifierValidatorError(
                "measurement minimum wall thickness and coordinate must be paired"
            )
        if complete and minimum is None:
            raise VerifierValidatorError(
                "complete measurement wall evidence requires a measured minimum"
            )
        if complete and (
            not wall_records
            or any(record["status"] != "measured" for record in wall_records)
        ):
            raise VerifierValidatorError(
                "complete measurement wall evidence requires measured probe records"
            )
        if not complete and minimum is not None:
            raise VerifierValidatorError(
                "incomplete measurement wall evidence cannot claim a minimum"
            )
        if complete:
            minimum_record = min(
                wall_records,
                key=lambda record: record["thickness_mm"],
            )
            if not math.isclose(
                minimum,
                minimum_record["thickness_mm"],
                rel_tol=1e-9,
                abs_tol=1e-7,
            ) or any(
                not math.isclose(
                    actual,
                    expected,
                    rel_tol=1e-9,
                    abs_tol=1e-7,
                )
                for actual, expected in zip(
                    coordinate,
                    minimum_record["point_mm"],
                    strict=True,
                )
            ):
                raise VerifierValidatorError(
                    "measurement wall minimum is inconsistent with probe records"
                )
        facts["minimum_wall_thickness_coordinate_mm"] = coordinate
    if rich_measurements:
        if fact_keys != _RICH_MEASUREMENT_FACT_KEYS:
            raise VerifierValidatorError(
                "rich measurement facts have missing or unexpected fields"
            )
        if (
            dict.get(facts, "measurement_method_version")
            != _MEASUREMENT_METHOD_VERSION
            or dict.get(facts, "solid_policy") != "all_relevant_solids"
            or dict.get(facts, "topology_duplicate_groups") != []
        ):
            raise VerifierValidatorError(
                "rich measurement facts have invalid provenance or solid policy"
            )
        oriented_box = _validated_oriented_box(
            dict.get(facts, "oriented_bounding_box_mm"),
            label="measurement oriented bounding box",
        )
        facts["oriented_bounding_box_mm"] = oriented_box
        solids = dict.get(facts, "solids")
        if type(solids) is not list or len(solids) != 1:
            raise VerifierValidatorError(
                "rich measurement facts require exactly one solid record"
            )
        solid = _validated_rich_solid(
            solids[0],
            bounding_box=bounding_box,
            center=center,
            oriented_box=oriented_box,
            volume=volume,
        )
        facts["solids"] = [solid]
        facts["cylindrical_surfaces"] = _validated_cylindrical_surfaces(
            dict.get(facts, "cylindrical_surfaces")
        )
        solid_id = solid["solid_id"]
        if any(
            record["solid_id"] != solid_id
            for record in facts["cylindrical_surfaces"]
        ) or any(record["solid_id"] != solid_id for record in facts["holes"]):
            raise VerifierValidatorError(
                "rich measurement features cite an unknown solid"
            )
        if any(
            record not in facts["cylindrical_surfaces"]
            for record in facts["holes"]
        ):
            raise VerifierValidatorError(
                "rich measurement holes are not linked to cylindrical surfaces"
            )
        minimum_solid_id = dict.get(facts, "minimum_wall_solid_id")
        if (minimum is None and minimum_solid_id is not None) or (
            minimum is not None and minimum_solid_id != solid_id
        ):
            raise VerifierValidatorError(
                "rich measurement minimum wall solid identity is inconsistent"
            )
        facts["wall_thickness_solid_summaries"] = (
            _validated_wall_summaries(
                dict.get(facts, "wall_thickness_solid_summaries"),
                solid_id=solid_id,
                flat_records=facts["wall_thickness_probes"],
                scope=scope,
                complete=complete,
                minimum=minimum,
                coordinate=coordinate,
            )
        )
    return facts


def _validated_check_object(
    value: Any,
    *,
    label: str,
) -> dict[str, Any]:
    if type(value) is not dict or dict.__len__(value) == 0:
        raise VerifierValidatorError(f"{label} must be a non-empty built-in object")
    normalized = _normalize_bounded_evidence_tree(value, label=label)
    if type(normalized) is not dict:
        raise VerifierValidatorError(f"{label} must normalize to an object")
    return normalized


def _physical_check_number(
    value: Any,
    *,
    label: str,
    minimum: float,
    maximum: float,
) -> int | float:
    if (
        type(value) not in {int, float}
        or not _is_finite_real(value)
        or value < minimum
        or value > maximum
    ):
        raise VerifierValidatorError(f"{label} is outside its numeric bounds")
    return value


def _require_check_keys(
    value: dict[str, Any],
    expected: set[str],
    *,
    label: str,
) -> None:
    if set(value) != expected:
        raise VerifierValidatorError(f"{label} has missing or unexpected fields")


def _physical_check_within(
    measured: int | float,
    requirement: dict[str, int | float],
    *,
    absolute_tolerance: float = 1e-7,
    maximum_tolerance: float = 1e-5,
) -> bool:
    def tolerance(boundary: int | float) -> float:
        return min(
            max(absolute_tolerance, max(abs(measured), abs(boundary)) * 1e-12),
            maximum_tolerance,
        )

    return (
        "min" not in requirement
        or measured >= requirement["min"] - tolerance(requirement["min"])
    ) and (
        "max" not in requirement
        or measured <= requirement["max"] + tolerance(requirement["max"])
    )


def _require_check_status(
    check: dict[str, Any],
    *,
    passed: bool,
    label: str,
) -> None:
    expected = "pass" if passed else "fail"
    if check["status"] != expected:
        raise VerifierValidatorError(
            f"{label} status is inconsistent with its admitted evidence"
        )


def _validated_physical_check_evidence(
    check: dict[str, Any],
    *,
    label: str,
) -> int | None:
    identifier = check["id"]
    kind = check["kind"]
    measured = check["measured"]
    requirement = check["requirement"]
    target = check["target"]

    if kind == "bounding_box":
        _require_check_keys(target, {"field"}, label=f"{label} target")
        field = dict.get(target, "field")
        if type(field) is not str or field not in _BOUNDING_BOX_KEYS:
            raise VerifierValidatorError(f"{label} has an invalid bounding-box field")
        if identifier != f"bbox-{field.replace('_', '-')}":
            raise VerifierValidatorError(f"{label} identifier does not match its target")
        _require_check_keys(measured, {"value_mm"}, label=f"{label} measured")
        keys = set(requirement)
        if not keys or not keys <= _CHECK_BOUNDING_BOX_REQUIREMENT_KEYS:
            raise VerifierValidatorError(
                f"{label} requirement has missing or unexpected fields"
            )
        is_length = field.endswith("_size")
        minimum = 0.0 if is_length else -1_000_000.0
        maximum = 2_000_000.0 if is_length else 1_000_000.0
        value = _physical_check_number(
            dict.get(measured, "value_mm"),
            label=f"{label} measured value",
            minimum=minimum,
            maximum=maximum,
        )
        normalized_range: dict[str, int | float] = {}
        for range_key in ("min", "max"):
            evidence_key = f"{range_key}_mm"
            if evidence_key in requirement:
                normalized_range[range_key] = _physical_check_number(
                    requirement[evidence_key],
                    label=f"{label} requirement {evidence_key}",
                    minimum=minimum,
                    maximum=maximum,
                )
        if (
            "min" in normalized_range
            and "max" in normalized_range
            and normalized_range["min"] > normalized_range["max"]
        ):
            raise VerifierValidatorError(f"{label} requirement range is inverted")
        _require_check_status(
            check,
            passed=_physical_check_within(value, normalized_range),
            label=label,
        )
        return None

    if kind == "volume":
        _require_check_keys(target, {"geometry"}, label=f"{label} target")
        if dict.get(target, "geometry") != "raw_geometry.step" or type(
            dict.get(target, "geometry")
        ) is not str:
            raise VerifierValidatorError(f"{label} has an invalid geometry target")
        if identifier != "volume":
            raise VerifierValidatorError(f"{label} has an invalid volume identifier")
        _require_check_keys(measured, {"volume_mm3"}, label=f"{label} measured")
        keys = set(requirement)
        if not keys or not keys <= _CHECK_VOLUME_REQUIREMENT_KEYS:
            raise VerifierValidatorError(
                f"{label} requirement has missing or unexpected fields"
            )
        volume = _physical_check_number(
            dict.get(measured, "volume_mm3"),
            label=f"{label} measured volume",
            minimum=0.0,
            maximum=1.0e18,
        )
        normalized_range = {}
        for range_key in ("min", "max"):
            evidence_key = f"{range_key}_mm3"
            if evidence_key in requirement:
                normalized_range[range_key] = _physical_check_number(
                    requirement[evidence_key],
                    label=f"{label} requirement {evidence_key}",
                    minimum=0.0,
                    maximum=1.0e18,
                )
        if (
            "min" in normalized_range
            and "max" in normalized_range
            and normalized_range["min"] > normalized_range["max"]
        ):
            raise VerifierValidatorError(f"{label} requirement range is inverted")
        _require_check_status(
            check,
            passed=_physical_check_within(
                volume,
                normalized_range,
                absolute_tolerance=1e-6,
                maximum_tolerance=1e-3,
            ),
            label=label,
        )
        return None

    if kind == "wall_thickness":
        _require_check_keys(target, {"geometry"}, label=f"{label} target")
        if type(dict.get(target, "geometry")) is not str or target["geometry"] != (
            "raw_geometry.step"
        ):
            raise VerifierValidatorError(f"{label} has an invalid geometry target")
        if identifier != "minimum-wall-thickness":
            raise VerifierValidatorError(f"{label} has an invalid wall identifier")
        _require_check_keys(
            measured,
            {"evidence_complete", "minimum_wall_thickness_mm", "scope"},
            label=f"{label} measured",
        )
        _require_check_keys(requirement, {"minimum_mm"}, label=f"{label} requirement")
        complete = dict.get(measured, "evidence_complete")
        if type(complete) is not bool:
            raise VerifierValidatorError(f"{label} has an invalid completeness flag")
        scope = dict.get(measured, "scope")
        if type(scope) is not str or scope not in _WALL_THICKNESS_SCOPES:
            raise VerifierValidatorError(f"{label} has an invalid wall scope")
        minimum_value = dict.get(measured, "minimum_wall_thickness_mm")
        if complete:
            minimum_value = _physical_check_number(
                minimum_value,
                label=f"{label} measured wall thickness",
                minimum=0.0,
                maximum=1_000_000.0,
            )
        elif minimum_value is not None:
            raise VerifierValidatorError(
                f"{label} incomplete evidence must report a null minimum"
            )
        required = _physical_check_number(
            dict.get(requirement, "minimum_mm"),
            label=f"{label} required wall thickness",
            minimum=0.0,
            maximum=1_000_000.0,
        )
        _require_check_status(
            check,
            passed=bool(complete and minimum_value >= required),
            label=label,
        )
        return None

    if kind == "hole":
        _require_check_keys(
            target,
            {"axis", "center_mm", "hole_id"},
            label=f"{label} target",
        )
        hole_id = _measurement_record_text(
            dict.get(target, "hole_id"),
            label=f"{label} hole id",
        )
        if identifier != f"hole-{hole_id}":
            raise VerifierValidatorError(f"{label} identifier does not match its target")
        target_center = _measurement_coordinate(
            dict.get(target, "center_mm"),
            label=f"{label} target center",
        )
        target_axis_value = dict.get(target, "axis")
        target_axis = (
            None
            if target_axis_value is None
            else _measurement_unit_vector(
                target_axis_value,
                label=f"{label} target axis",
            )
        )
        _require_check_keys(
            requirement,
            _CHECK_HOLE_REQUIREMENT_KEYS,
            label=f"{label} requirement",
        )
        center_tolerance = _physical_check_number(
            requirement["center_tolerance_mm"],
            label=f"{label} center tolerance",
            minimum=0.0,
            maximum=1_000_000.0,
        )
        expected_diameter = _physical_check_number(
            requirement["diameter_mm"],
            label=f"{label} expected diameter",
            minimum=1e-300,
            maximum=1_000_000.0,
        )
        diameter_tolerance = _physical_check_number(
            requirement["diameter_tolerance_mm"],
            label=f"{label} diameter tolerance",
            minimum=0.0,
            maximum=1_000_000.0,
        )
        axial_tolerance = _physical_check_number(
            requirement["axial_tolerance_mm"],
            label=f"{label} axial tolerance",
            minimum=0.0,
            maximum=2_000_000.0,
        )
        maximum_axis_error = _physical_check_number(
            requirement["maximum_axis_error_degrees"],
            label=f"{label} maximum axis error",
            minimum=0.0,
            maximum=90.0,
        )
        minimum_length = _physical_check_number(
            requirement["minimum_length_mm"],
            label=f"{label} minimum length",
            minimum=0.0,
            maximum=1_000_000.0,
        )
        _require_check_keys(
            measured,
            {"center_error_mm", "diameter_error_mm", "nearest_hole"},
            label=f"{label} measured",
        )
        nearest_value = dict.get(measured, "nearest_hole")
        if nearest_value is None:
            if (
                dict.get(measured, "center_error_mm") is not None
                or dict.get(measured, "diameter_error_mm") is not None
                or check["status"] != "fail"
            ):
                raise VerifierValidatorError(
                    f"{label} missing-hole evidence must be null and failing"
                )
            return None
        if type(nearest_value) is not dict:
            raise VerifierValidatorError(f"{label} nearest hole must be an object")
        _require_check_keys(
            nearest_value,
            _CHECK_HOLE_NEAREST_KEYS,
            label=f"{label} nearest hole",
        )
        nearest_axis = _measurement_unit_vector(
            nearest_value["axis"],
            label=f"{label} nearest-hole axis",
        )
        nearest_center = _measurement_coordinate(
            nearest_value["center_mm"],
            label=f"{label} nearest-hole center",
        )
        nearest_diameter = _physical_check_number(
            nearest_value["diameter_mm"],
            label=f"{label} nearest-hole diameter",
            minimum=1e-300,
            maximum=1_000_000.0,
        )
        nearest_length = _physical_check_number(
            nearest_value["length_mm"],
            label=f"{label} nearest-hole length",
            minimum=1e-300,
            maximum=1_000_000.0,
        )
        nearest_index = nearest_value["index"]
        if type(nearest_index) is not int or not 0 <= nearest_index < 4_096:
            raise VerifierValidatorError(f"{label} has an invalid nearest-hole index")
        center_error = _physical_check_number(
            dict.get(measured, "center_error_mm"),
            label=f"{label} center error",
            minimum=0.0,
            maximum=4_000_000.0,
        )
        diameter_error = _physical_check_number(
            dict.get(measured, "diameter_error_mm"),
            label=f"{label} diameter error",
            minimum=0.0,
            maximum=2_000_000.0,
        )
        delta = [
            expected - actual
            for expected, actual in zip(
                target_center,
                nearest_center,
                strict=True,
            )
        ]
        axial_offset = sum(
            component * axis
            for component, axis in zip(delta, nearest_axis, strict=True)
        )
        radial_error = math.sqrt(
            sum(
                (component - axial_offset * axis) ** 2
                for component, axis in zip(delta, nearest_axis, strict=True)
            )
        )
        expected_center_error = (
            radial_error
            if check["status"] == "pass"
            else math.dist(target_center, nearest_center)
        )
        expected_diameter_error = abs(expected_diameter - nearest_diameter)
        if not math.isclose(
            center_error,
            expected_center_error,
            rel_tol=1e-9,
            abs_tol=1e-7,
        ) or not math.isclose(
            diameter_error,
            expected_diameter_error,
            rel_tol=1e-9,
            abs_tol=1e-7,
        ):
            raise VerifierValidatorError(f"{label} errors are geometrically inconsistent")
        if check["status"] == "pass":
            axis_error = (
                math.degrees(
                    math.acos(
                        max(
                            -1.0,
                            min(
                                1.0,
                                abs(
                                    sum(
                                        expected * actual
                                        for expected, actual in zip(
                                            target_axis,
                                            nearest_axis,
                                            strict=True,
                                        )
                                    )
                                ),
                            ),
                        )
                    )
                )
                if target_axis is not None
                else 0.0
            )
            axial_excess = max(
                0.0,
                abs(axial_offset) - nearest_length / 2.0 - axial_tolerance,
            )
            if not (
                radial_error <= center_tolerance
                and diameter_error <= diameter_tolerance
                and axis_error <= maximum_axis_error
                and nearest_length + 1e-9 >= minimum_length
                and axial_excess <= 1e-9
            ):
                raise VerifierValidatorError(
                    f"{label} passing status contradicts its hole evidence"
                )
            return nearest_index
        return None

    if kind == "boundary":
        if identifier != "boundary-envelope":
            raise VerifierValidatorError(f"{label} has an invalid boundary identifier")
        _require_check_keys(target, {"geometry"}, label=f"{label} target")
        if type(dict.get(target, "geometry")) is not str or target["geometry"] != (
            "raw_geometry.step"
        ):
            raise VerifierValidatorError(f"{label} has an invalid geometry target")
        _require_check_keys(measured, {"max_mm", "min_mm"}, label=f"{label} measured")
        _require_check_keys(
            requirement,
            {"max_mm", "min_mm", "tolerance_mm"},
            label=f"{label} requirement",
        )
        measured_min = _measurement_coordinate(
            measured["min_mm"], label=f"{label} measured minimum"
        )
        measured_max = _measurement_coordinate(
            measured["max_mm"], label=f"{label} measured maximum"
        )
        required_min = _measurement_coordinate(
            requirement["min_mm"], label=f"{label} required minimum"
        )
        required_max = _measurement_coordinate(
            requirement["max_mm"], label=f"{label} required maximum"
        )
        tolerance = _physical_check_number(
            requirement["tolerance_mm"],
            label=f"{label} boundary tolerance",
            minimum=0.0,
            maximum=2_000_000.0,
        )
        if any(
            measured_min[index] >= measured_max[index]
            or required_min[index] >= required_max[index]
            for index in range(3)
        ):
            raise VerifierValidatorError(f"{label} has an inverted boundary")
        passed = all(
            measured_min[index] >= required_min[index] - tolerance
            and measured_max[index] <= required_max[index] + tolerance
            for index in range(3)
        )
        _require_check_status(check, passed=passed, label=label)
        return None

    if kind == "clash_clearance":
        reference_id = _measurement_record_text(
            dict.get(target, "reference_id"),
            label=f"{label} reference id",
        )
        if identifier not in {f"clash-{reference_id}", f"keepout-{reference_id}"}:
            raise VerifierValidatorError(f"{label} identifier does not match its target")
        if set(measured) == {"error"}:
            _require_check_keys(target, {"reference_id"}, label=f"{label} target")
            _measurement_record_text(
                measured["error"],
                label=f"{label} error",
                limit=1_024,
            )
            if set(requirement) == {"evaluable"}:
                if requirement["evaluable"] is not True:
                    raise VerifierValidatorError(
                        f"{label} has invalid evaluability evidence"
                    )
            elif set(requirement) == {"minimum_clearance_mm"}:
                _physical_check_number(
                    requirement["minimum_clearance_mm"],
                    label=f"{label} minimum clearance",
                    minimum=0.0,
                    maximum=2_000_000.0,
                )
            else:
                raise VerifierValidatorError(
                    f"{label} requirement has missing or unexpected fields"
                )
            _require_check_status(check, passed=False, label=label)
            return None
        _require_check_keys(
            target,
            {"reference_id", "reference_kind"},
            label=f"{label} target",
        )
        reference_kind = dict.get(target, "reference_kind")
        if type(reference_kind) is not str or reference_kind not in {"box", "cylinder"}:
            raise VerifierValidatorError(f"{label} has an invalid reference kind")
        _require_check_keys(
            measured,
            {"clearance_mm", "common_volume_mm3"},
            label=f"{label} measured",
        )
        _require_check_keys(
            requirement,
            _CHECK_REFERENCE_REQUIREMENT_KEYS,
            label=f"{label} requirement",
        )
        clearance = _physical_check_number(
            measured["clearance_mm"],
            label=f"{label} clearance",
            minimum=0.0,
            maximum=2_000_000.0,
        )
        common_volume = _physical_check_number(
            measured["common_volume_mm3"],
            label=f"{label} common volume",
            minimum=0.0,
            maximum=1.0e18,
        )
        minimum_clearance = _physical_check_number(
            requirement["minimum_clearance_mm"],
            label=f"{label} minimum clearance",
            minimum=0.0,
            maximum=2_000_000.0,
        )
        comparison_tolerance = _physical_check_number(
            requirement["clearance_comparison_tolerance_mm"],
            label=f"{label} clearance comparison tolerance",
            minimum=0.0,
            maximum=2_000_000.0,
        )
        maximum_common = _physical_check_number(
            requirement["maximum_common_volume_mm3"],
            label=f"{label} maximum common volume",
            minimum=0.0,
            maximum=1.0e18,
        )
        if comparison_tolerance != 1e-9 or maximum_common != 0.0:
            raise VerifierValidatorError(
                f"{label} has invalid fixed clearance requirements"
            )
        _require_check_status(
            check,
            passed=(
                common_volume == 0.0
                and clearance + comparison_tolerance >= minimum_clearance
            ),
            label=label,
        )
        return None

    if kind == "validation_error":
        if identifier != "physical-validation-config":
            raise VerifierValidatorError(f"{label} has an invalid error identifier")
        _require_check_keys(target, {"geometry"}, label=f"{label} target")
        if type(dict.get(target, "geometry")) is not str or target["geometry"] != (
            "raw_geometry.step"
        ):
            raise VerifierValidatorError(f"{label} has an invalid geometry target")
        _require_check_keys(
            measured,
            {"error", "error_type"},
            label=f"{label} measured",
        )
        _measurement_record_text(measured["error"], label=f"{label} error", limit=1_024)
        _measurement_record_text(
            measured["error_type"],
            label=f"{label} error type",
            limit=128,
        )
        _require_check_keys(requirement, {"evaluable"}, label=f"{label} requirement")
        if requirement["evaluable"] is not True:
            raise VerifierValidatorError(f"{label} has invalid evaluability evidence")
        _require_check_status(check, passed=False, label=label)
        return None

    raise VerifierValidatorError(f"{label} has an unsupported kind")


def _validated_checks(value: Any) -> tuple[dict[str, Any], ...]:
    if type(value) is not list or not value:
        raise VerifierValidatorError(
            "physical validation produced no checks; approval cannot be vacuous"
        )
    if len(value) > _MAX_PHYSICAL_CHECKS:
        raise VerifierValidatorError("physical validation check count exceeds its limit")
    checks: list[dict[str, Any]] = []
    identifiers: set[str] = set()
    passed_hole_indices: set[int] = set()
    for index, check in enumerate(value):
        label = f"physical check {index}"
        if type(check) is not dict:
            raise VerifierValidatorError(f"{label} is not an object")
        normalized = _copy_bounded_worker_object(check, label=label)
        if set(normalized) != _PHYSICAL_CHECK_KEYS:
            raise VerifierValidatorError(
                f"{label} has missing or unexpected fields"
            )
        identifier = _measurement_record_text(
            dict.get(normalized, "id"),
            label=f"{label} identifier",
            limit=256,
        )
        status = dict.get(normalized, "status")
        if type(status) is not str or status not in {"pass", "fail"}:
            raise VerifierValidatorError(f"{label} has an invalid status")
        severity = dict.get(normalized, "severity")
        if type(severity) is not str or severity != "hard":
            raise VerifierValidatorError(f"{label} has an invalid severity")
        kind = dict.get(normalized, "kind")
        if type(kind) is not str or kind not in _PHYSICAL_CHECK_KINDS:
            raise VerifierValidatorError(f"{label} has an invalid kind")
        normalized["id"] = identifier
        for field in ("measured", "requirement", "target"):
            normalized[field] = _validated_check_object(
                dict.get(normalized, field),
                label=f"{label} {field} evidence",
            )
        hole_index = _validated_physical_check_evidence(normalized, label=label)
        coordinate = dict.get(normalized, "fail_coordinate_mm")
        if coordinate is not None:
            coordinate = _measurement_coordinate(
                coordinate,
                label=f"{label} failure coordinate",
            )
            normalized["fail_coordinate_mm"] = coordinate
        if status == "pass" and coordinate is not None:
            raise VerifierValidatorError(
                f"{label} passing result has a failure coordinate"
            )
        if status == "fail" and kind != "validation_error" and coordinate is None:
            raise VerifierValidatorError(
                f"{label} failure requires a finite coordinate"
            )
        if kind == "validation_error" and coordinate is not None:
            raise VerifierValidatorError(
                "validation_error failure coordinate must be null"
            )
        if identifier in identifiers:
            raise VerifierValidatorError("physical check identifiers must be unique")
        if hole_index is not None:
            if hole_index in passed_hole_indices:
                raise VerifierValidatorError(
                    "passing hole checks must reference unique measured holes"
                )
            passed_hole_indices.add(hole_index)
        identifiers.add(identifier)
        checks.append(normalized)
    return tuple(checks)


def _add_evidence_bytes(byte_count: list[int], amount: int, *, label: str) -> None:
    byte_count[0] += amount
    if byte_count[0] > _MAX_EVIDENCE_TOTAL_BYTES:
        raise VerifierValidatorError(
            f"{label} exceeds the aggregate canonical byte limit"
        )


def _bounded_evidence_string_size(value: str, *, label: str) -> int:
    if len(value) > _MAX_EVIDENCE_STRING_BYTES:
        raise VerifierValidatorError(f"{label} string exceeds its byte limit")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as exc:
        raise VerifierValidatorError(
            f"{label} string is not valid UTF-8"
        ) from exc
    if len(encoded) > _MAX_EVIDENCE_STRING_BYTES:
        raise VerifierValidatorError(f"{label} string exceeds its byte limit")
    return _encoded_json_size(value, label=f"{label} string")


def _normalize_bounded_evidence_tree(
    value: Any,
    *,
    label: str,
    depth: int = 0,
    node_count: list[int] | None = None,
    byte_count: list[int] | None = None,
    active_containers: set[int] | None = None,
) -> Any:
    """Copy only bounded built-in JSON evidence without invoking custom iteration."""

    if depth > _MAX_EVIDENCE_DEPTH:
        raise VerifierValidatorError(f"{label} exceeds its nesting limit")
    if node_count is None:
        node_count = [0]
    if byte_count is None:
        byte_count = [0]
    if active_containers is None:
        active_containers = set()
    node_count[0] += 1
    if node_count[0] > _MAX_EVIDENCE_NODES:
        raise VerifierValidatorError(f"{label} exceeds its node limit")

    value_type = type(value)
    if value_type is dict:
        if len(value) > _MAX_EVIDENCE_CONTAINER_ITEMS:
            raise VerifierValidatorError(f"{label} mapping exceeds its item limit")
        identity = id(value)
        if identity in active_containers:
            raise VerifierValidatorError(f"{label} contains a container cycle")
        active_containers.add(identity)
        normalized: dict[str, Any] = {}
        _add_evidence_bytes(byte_count, 2, label=label)
        try:
            for index, (key, item) in enumerate(value.items()):
                if type(key) is not str:
                    raise VerifierValidatorError(
                        f"{label} mapping keys must be built-in strings"
                    )
                key_size = _bounded_evidence_string_size(key, label=label)
                _add_evidence_bytes(
                    byte_count,
                    key_size + 1 + (1 if index else 0),
                    label=label,
                )
                normalized[key] = _normalize_bounded_evidence_tree(
                    item,
                    label=label,
                    depth=depth + 1,
                    node_count=node_count,
                    byte_count=byte_count,
                    active_containers=active_containers,
                )
        finally:
            active_containers.remove(identity)
        return normalized
    if value_type is list or value_type is tuple:
        if len(value) > _MAX_EVIDENCE_CONTAINER_ITEMS:
            raise VerifierValidatorError(f"{label} list exceeds its item limit")
        identity = id(value)
        if identity in active_containers:
            raise VerifierValidatorError(f"{label} contains a container cycle")
        active_containers.add(identity)
        normalized_list: list[Any] = []
        _add_evidence_bytes(byte_count, 2, label=label)
        try:
            for index, item in enumerate(value):
                if index:
                    _add_evidence_bytes(byte_count, 1, label=label)
                normalized_list.append(
                    _normalize_bounded_evidence_tree(
                        item,
                        label=label,
                        depth=depth + 1,
                        node_count=node_count,
                        byte_count=byte_count,
                        active_containers=active_containers,
                    )
                )
        finally:
            active_containers.remove(identity)
        return normalized_list
    if value is None:
        _add_evidence_bytes(
            byte_count,
            _encoded_json_size(None, label=f"{label} scalar"),
            label=label,
        )
        return None
    if value_type is bool:
        _add_evidence_bytes(
            byte_count,
            _encoded_json_size(value, label=f"{label} scalar"),
            label=label,
        )
        return value
    if value_type is str:
        _add_evidence_bytes(
            byte_count,
            _bounded_evidence_string_size(value, label=label),
            label=label,
        )
        return value
    if value_type is int:
        if abs(value) > _MAX_EVIDENCE_ABS_NUMBER:
            raise VerifierValidatorError(f"{label} number is outside its safe range")
        _add_evidence_bytes(
            byte_count,
            _encoded_json_size(value, label=f"{label} number"),
            label=label,
        )
        return value
    if value_type is float:
        if not math.isfinite(value) or abs(value) > _MAX_EVIDENCE_ABS_NUMBER:
            raise VerifierValidatorError(f"{label} number is outside its safe range")
        _add_evidence_bytes(
            byte_count,
            _encoded_json_size(value, label=f"{label} number"),
            label=label,
        )
        return value
    raise VerifierValidatorError(
        f"{label} contains a custom container or unsupported value"
    )


def _canonical_evidence_snapshot(value: Any, *, label: str) -> bytes:
    """Freeze bounded JSON evidence before crossing a worker boundary."""

    normalized = _normalize_bounded_evidence_tree(value, label=label)

    snapshot = _canonical_json_bytes(normalized, label=label)
    if len(snapshot) > _MAX_EVIDENCE_TOTAL_BYTES:
        raise VerifierValidatorError(
            f"{label} exceeds the aggregate canonical byte limit"
        )
    return snapshot


def _expected_signature_links(
    verified: VerifiedGeometry,
    run_config_snapshot: bytes,
) -> dict[str, Any]:
    """Derive the exact input identities that a returned report must preserve."""

    signature_links = verified.signature_links()
    signature_links["run_config"] = {
        "canonicalization": _RUN_CONFIG_CANONICALIZATION,
        "sha256": hashlib.sha256(run_config_snapshot).hexdigest(),
        "size_bytes": len(run_config_snapshot),
    }
    return signature_links


def _expected_report_visualization(
    measurements: Mapping[str, Any],
    checks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Derive the canonical visualization solely from measured check evidence."""

    by_kind: dict[str, dict[str, int]] = {}
    failure_markers: list[dict[str, Any]] = []
    for check in checks:
        kind = check["kind"]
        status = check["status"]
        counts = by_kind.setdefault(kind, {"failed": 0, "passed": 0})
        counts["passed" if status == "pass" else "failed"] += 1
        coordinate = check.get("fail_coordinate_mm")
        if (
            status == "fail"
            and isinstance(coordinate, (list, tuple))
            and len(coordinate) == 3
            and all(_is_finite_real(value) for value in coordinate)
        ):
            failure_markers.append(
                {
                    "check_id": check["id"],
                    "coordinate_mm": list(coordinate),
                }
            )
    failed = sum(check["status"] == "fail" for check in checks)
    return {
        "bounding_box_mm": measurements.get("bounding_box_mm"),
        "check_summary": {
            "by_kind": {kind: by_kind[kind] for kind in sorted(by_kind)},
            "failed": failed,
            "hard_failed": sum(
                check["status"] == "fail" and check["severity"] == "hard"
                for check in checks
            ),
            "passed": len(checks) - failed,
            "soft_failed": sum(
                check["status"] == "fail" and check["severity"] == "soft"
                for check in checks
            ),
            "total": len(checks),
        },
        "failure_markers": failure_markers,
    }


def _canonical_report_evidence(
    report: Any,
    *,
    expected_approved: bool,
    expected_measurements: bytes,
    expected_checks: bytes,
    expected_signature_links: bytes,
    expected_visualization: bytes,
) -> tuple[dict[str, Any], dict[str, Any], tuple[dict[str, Any], ...]]:
    if type(report) is not dict:
        raise VerifierValidatorError("validation writer returned a non-object report")
    report_snapshot = _canonical_evidence_snapshot(
        report,
        label="validation writer report",
    )
    canonical_report = json.loads(report_snapshot)
    if set(canonical_report) != _REPORT_KEYS:
        raise VerifierValidatorError(
            "validation writer returned a report with an invalid envelope"
        )
    expected_decision = "approved" if expected_approved else "rejected"
    if (
        canonical_report.get("approved") is not expected_approved
        or type(canonical_report.get("approved")) is not bool
    ):
        raise VerifierValidatorError(
            "validation writer returned an approval flag inconsistent with checks"
        )
    if canonical_report.get("decision") != expected_decision:
        raise VerifierValidatorError(
            "validation writer returned a decision inconsistent with physical checks"
        )
    if (
        type(canonical_report.get("report_schema_version")) is not int
        or canonical_report["report_schema_version"] != 1
    ):
        raise VerifierValidatorError(
            "validation writer returned an unsupported report schema"
        )
    measurements = canonical_report.get("measurements")
    if not isinstance(measurements, dict):
        raise VerifierValidatorError(
            "validation writer returned a report without canonical measurements"
        )
    checks = _validated_checks(canonical_report.get("checks"))
    if (
        _canonical_evidence_snapshot(
            measurements,
            label="validation writer measurements",
        )
        != expected_measurements
        or _canonical_evidence_snapshot(
            list(checks),
            label="validation writer checks",
        )
        != expected_checks
    ):
        raise VerifierValidatorError(
            "validation writer returned evidence inconsistent with verified results"
        )
    canonical_approved = all(check["status"] == "pass" for check in checks)
    if canonical_approved is not expected_approved:
        raise VerifierValidatorError(
            "validation writer returned checks inconsistent with the decision"
        )
    if not any(check["severity"] == "hard" for check in checks):
        raise VerifierValidatorError(
            "validation writer returned no canonical hard checks"
        )
    if (
        _canonical_evidence_snapshot(
            canonical_report.get("signature_links"),
            label="validation writer signature links",
        )
        != expected_signature_links
    ):
        raise VerifierValidatorError(
            "validation writer returned signature links inconsistent with inputs"
        )
    if (
        _canonical_evidence_snapshot(
            canonical_report.get("visualization"),
            label="validation writer visualization",
        )
        != expected_visualization
    ):
        raise VerifierValidatorError(
            "validation writer returned visualization inconsistent with evidence"
        )
    return (
        canonical_report,
        json.loads(expected_measurements),
        tuple(json.loads(expected_checks)),
    )


def verify_run(
    run_directory: str | Path,
    run_config: Mapping[str, Any],
    *,
    output_directory: str | Path | None = None,
) -> VerificationRunResult:
    """Verify and approve/reject one frozen compiler output directory.

    Signature and byte-count admission always happens inside
    :func:`load_verified_geometry` before the fixed CadQuery importer is called.
    Signature, parse, import, measurement, or physical-check errors return
    ``verification_error`` and do not write an approval ledger record.
    """

    artifact_directory_descriptor: int | None = None
    output_directory_descriptor: int | None = None
    try:
        root = _validated_run_directory(run_directory)
        artifact_directory_identity, artifact_directory_descriptor = (
            _admit_directory_identity(root, label="artifact directory")
        )
        config_snapshot = _validated_run_config(run_config)
        if output_directory is None:
            raise VerifierValidatorError(
                "an explicit output_directory is required for isolated verification"
            )
        output_root = _validated_run_directory(output_directory)
        try:
            output_root.relative_to(root)
            output_is_inside_artifacts = True
        except ValueError:
            output_is_inside_artifacts = False
        if output_is_inside_artifacts:
            raise VerifierValidatorError(
                "verification outputs must be outside the frozen artifact directory"
            )
        output_directory_identity, output_directory_descriptor = (
            _admit_directory_identity(output_root, label="output directory")
        )
        verified, loaded = load_verified_geometry(
            root / _RAW_GEOMETRY_FILENAME,
            root / _METADATA_FILENAME,
            _default_loader,
            artifact_directory_descriptor=artifact_directory_descriptor,
        )
        if verified.artifact_directory_identity != artifact_directory_identity:
            raise VerifierValidatorError(
                "verified geometry came from a different artifact directory"
            )
        measurement_config = _decode_config_snapshot(config_snapshot)
        measurement_result = measure_loaded_shape(
            loaded,
            hole_probes=measurement_config["hole_probes"],
            wall_probes=measurement_config["wall_probes"],
        )
        measurements = _measurement_facts(measurement_result)
        expected_measurements = _canonical_evidence_snapshot(
            measurements,
            label="verified measurements",
        )
        measurements = json.loads(expected_measurements)
        check_config = _decode_config_snapshot(config_snapshot)
        checks = _validated_checks(
            evaluate_physical_postconditions(
                loaded,
                _physical_measurement_projection(measurements),
                check_config["constraints"],
                wall_probes=check_config["wall_probes"],
            )
        )
        expected_checks = _canonical_evidence_snapshot(
            list(checks),
            label="verified physical checks",
        )
        checks = _validated_checks(json.loads(expected_checks))
        expected_signature_links = _canonical_evidence_snapshot(
            _expected_signature_links(verified, config_snapshot),
            label="expected validation signature links",
        )
        expected_visualization = _canonical_evidence_snapshot(
            _expected_report_visualization(measurements, checks),
            label="expected validation visualization",
        )
        approved = all(check["status"] == "pass" for check in checks)
        if not any(check["severity"] == "hard" for check in checks):
            raise VerifierValidatorError(
                "physical validation produced no hard checks; approval cannot be vacuous"
            )
        report = write_validation_outcome(
            verified,
            checks=json.loads(expected_checks),
            approved=approved,
            report_path=output_root / _REPORT_FILENAME,
            ledger_path=output_root / _LEDGER_FILENAME,
            measurements=json.loads(expected_measurements),
            run_config_snapshot=config_snapshot,
            expected_output_directory_identity=output_directory_identity,
            artifact_directory_descriptor=artifact_directory_descriptor,
        )
        canonical_report, canonical_measurements, canonical_checks = (
            _canonical_report_evidence(
                report,
                expected_approved=approved,
                expected_measurements=expected_measurements,
                expected_checks=expected_checks,
                expected_signature_links=expected_signature_links,
                expected_visualization=expected_visualization,
            )
        )
        return VerificationRunResult(
            status="approved" if approved else "rejected",
            approved=approved,
            measurements=canonical_measurements,
            checks=canonical_checks,
            report=canonical_report,
        )
    except Exception as exc:
        return VerificationRunResult(
            status="verification_error",
            approved=False,
            error_type=_bounded_error_type(exc),
            error=_bounded_error(exc),
        )
    finally:
        if output_directory_descriptor is not None:
            try:
                os.close(output_directory_descriptor)
            except OSError:
                pass
        if artifact_directory_descriptor is not None:
            try:
                os.close(artifact_directory_descriptor)
            except OSError:
                pass


__all__ = [
    "VerificationRunResult",
    "VerifierValidatorError",
    "verify_run",
]
