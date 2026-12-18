"""Strict contracts shared by the CAD-domain handlers.

Authored plans are immutable JSON.  Native geometry, derived measurements, and
artifact paths are deliberately absent from this module so callers can inspect
and hash contracts without importing CadQuery/OpenCascade.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

DOMAIN_PROTOCOL_VERSION = "lattice.cad-domain-invocation.v1"
DOMAIN_RESULT_VERSION = "lattice.cad-domain-result.v1"
DOMAIN_PROVIDER_ID = "lattice.production-cad-kernel"
DOMAIN_TOOL_VERSION = "1.0.0"
DOMAIN_TOOL_IDS = (
    "drafting.document",
    "solid.model",
    "surface.model",
    "assembly.mechanism",
    "drawing.detail",
    "analysis.engineering",
    "sheet_metal.model",
    "data.exchange",
)
DOMAIN_TOOL_VERSIONS = {
    tool_id: "1.0.1" if tool_id == "analysis.engineering" else DOMAIN_TOOL_VERSION
    for tool_id in DOMAIN_TOOL_IDS
}

MAX_DEPTH = 24
MAX_ITEMS = 2_048
MAX_STRING = 16_384
MAX_PLAN_BYTES = 2_000_000
MAX_DIAGNOSTIC = 512
MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")
_GENERATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")

JsonValue = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]


class DomainExecutionError(RuntimeError):
    """Stable, typed provider failure; messages are bounded before publication."""

    def __init__(
        self,
        code: str,
        message: object,
        *,
        path: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = _diagnostic_code(code)
        self.path = None if path is None else _bounded_text(path, 256)
        self.details = canonicalize(dict(details or {}))
        super().__init__(_bounded_text(message, MAX_DIAGNOSTIC))


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    severity: Literal["info", "warning", "error"]
    message: str
    path: str | None = None

    def to_mapping(self) -> dict[str, Any]:
        return {
            "code": _diagnostic_code(self.code),
            "message": _bounded_text(self.message, MAX_DIAGNOSTIC),
            "path": None if self.path is None else _bounded_text(self.path, 256),
            "severity": self.severity,
        }


@dataclass(frozen=True, slots=True)
class ArtifactRecord:
    artifact_id: str
    artifact_type: str
    media_type: str
    sha256: str
    size_bytes: int
    path: Path
    generation: str
    producer: str
    authored_state_sha256: str

    def to_mapping(self) -> dict[str, Any]:
        return {
            "artifact_id": self.artifact_id,
            "artifact_type": self.artifact_type,
            "authored_state_sha256": self.authored_state_sha256,
            "generation": self.generation,
            "media_type": self.media_type,
            "path": str(self.path),
            "producer": self.producer,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }


@dataclass(slots=True)
class HandlerOutput:
    evidence: dict[str, Any]
    diagnostics: list[Diagnostic] = field(default_factory=list)


def _bounded_text(value: object, limit: int) -> str:
    if isinstance(value, BaseException):
        safe = [
            item
            for item in value.args[:4]
            if item is None or isinstance(item, (str, int, float, bool))
        ]
        text = " ".join(str(item) for item in safe) or type(value).__name__
    elif value is None or isinstance(value, (str, int, float, bool)):
        text = str(value)
    else:
        text = type(value).__name__
    return " ".join(text.split())[:limit]


def _diagnostic_code(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9_.-]", "_", str(value).casefold())[:80]
    if not normalized or not normalized[0].isalpha():
        return "execution_error"
    return normalized


def canonicalize(value: Any, *, depth: int = 0) -> JsonValue:
    """Convert strict JSON values into deterministic, finite, sorted data."""

    if depth > MAX_DEPTH:
        raise DomainExecutionError("payload_depth", "payload exceeds maximum depth")
    if value is None or isinstance(value, (str, bool, int)):
        if isinstance(value, str) and len(value) > MAX_STRING:
            raise DomainExecutionError("payload_string", "payload string exceeds limit")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise DomainExecutionError("non_finite_number", "NaN and infinity are forbidden")
        rounded = round(value, 12)
        return 0.0 if rounded == 0.0 else rounded
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        if len(value) > MAX_ITEMS or any(not isinstance(key, str) for key in value):
            raise DomainExecutionError("payload_mapping", "payload mapping is oversized or invalid")
        return {key: canonicalize(value[key], depth=depth + 1) for key in sorted(value)}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        if len(value) > MAX_ITEMS:
            raise DomainExecutionError("payload_array", "payload array exceeds limit")
        return [canonicalize(item, depth=depth + 1) for item in value]
    if hasattr(value, "model_dump"):
        return canonicalize(value.model_dump(mode="json"), depth=depth + 1)
    if hasattr(value, "to_mapping"):
        return canonicalize(value.to_mapping(), depth=depth + 1)
    raise DomainExecutionError(
        "payload_type",
        f"unsupported payload type {type(value).__name__}",
    )


def canonical_json(value: Any) -> str:
    encoded = json.dumps(
        canonicalize(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    if len(encoded.encode("utf-8")) > MAX_PLAN_BYTES:
        raise DomainExecutionError("payload_bytes", "canonical payload exceeds byte limit")
    return encoded


def digest_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def require_mapping(value: Any, *, path: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise DomainExecutionError("invalid_object", f"{path} must be an object", path=path)
    return dict(value)


def require_closed(
    value: Mapping[str, Any],
    *,
    required: set[str] | frozenset[str],
    optional: set[str] | frozenset[str] = frozenset(),
    path: str,
) -> None:
    missing = sorted(required - set(value))
    unknown = sorted(set(value) - required - optional)
    if missing:
        raise DomainExecutionError(
            "missing_field", f"{path} is missing {missing[0]!r}", path=f"{path}.{missing[0]}"
        )
    if unknown:
        raise DomainExecutionError(
            "unknown_field",
            f"{path} contains unsupported {unknown[0]!r}",
            path=f"{path}.{unknown[0]}",
        )


def require_id(value: Any, *, path: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise DomainExecutionError("invalid_id", f"{path} must be a stable identifier", path=path)
    return value


def require_generation(value: Any) -> str:
    if not isinstance(value, str) or not _GENERATION.fullmatch(value):
        raise DomainExecutionError(
            "invalid_generation",
            "generation must be a path-safe stable identifier",
            path="generation",
        )
    return value


def require_number(
    value: Any,
    *,
    path: str,
    minimum: float = -1_000_000.0,
    maximum: float = 1_000_000.0,
    strict_minimum: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise DomainExecutionError("invalid_number", f"{path} must be finite numeric", path=path)
    number = float(value)
    too_low = number <= minimum if strict_minimum else number < minimum
    if too_low or number > maximum:
        raise DomainExecutionError("number_bounds", f"{path} is outside admitted bounds", path=path)
    return number


def require_integer(
    value: Any,
    *,
    path: str,
    minimum: int = 0,
    maximum: int = MAX_ITEMS,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise DomainExecutionError(
            "invalid_integer", f"{path} must be a bounded integer", path=path
        )
    return value


def require_sha256(value: Any, *, path: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise DomainExecutionError("invalid_sha256", f"{path} must be a SHA-256 digest", path=path)
    return value


def require_enum(value: Any, choices: set[str] | frozenset[str], *, path: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise DomainExecutionError("invalid_enum", f"{path} is not an admitted value", path=path)
    return value


def require_vector(
    value: Any,
    *,
    path: str,
    size: int,
    minimum: float = -1_000_000.0,
    maximum: float = 1_000_000.0,
) -> tuple[float, ...]:
    if not isinstance(value, (list, tuple)) or len(value) != size:
        raise DomainExecutionError("invalid_vector", f"{path} must have {size} numbers", path=path)
    return tuple(
        require_number(item, path=f"{path}[{index}]", minimum=minimum, maximum=maximum)
        for index, item in enumerate(value)
    )


def validate_common_call(call: Any) -> dict[str, Any]:
    raw = require_mapping(call, path="$call")
    require_closed(
        raw,
        required={"contract_version", "request_id", "generation", "tool_id", "arguments"},
        path="$call",
    )
    if raw["contract_version"] != DOMAIN_PROTOCOL_VERSION:
        raise DomainExecutionError(
            "protocol_version", "unsupported CAD domain invocation version", path="contract_version"
        )
    request_id = require_id(raw["request_id"], path="request_id")
    generation = require_generation(raw["generation"])
    tool_id = require_enum(raw["tool_id"], set(DOMAIN_TOOL_IDS), path="tool_id")
    arguments = require_mapping(raw["arguments"], path="arguments")
    require_closed(
        arguments,
        required={"document_id", "schema_version", "units", "plan"},
        optional={"input_artifacts"},
        path="arguments",
    )
    document_id = require_id(arguments["document_id"], path="arguments.document_id")
    if arguments["schema_version"] != 1:
        raise DomainExecutionError(
            "schema_version", "arguments.schema_version must be 1", path="arguments.schema_version"
        )
    units = require_enum(arguments["units"], {"mm", "inch"}, path="arguments.units")
    plan = require_mapping(arguments["plan"], path="arguments.plan")
    input_artifacts = arguments.get("input_artifacts", [])
    if not isinstance(input_artifacts, list) or len(input_artifacts) > 64:
        raise DomainExecutionError(
            "input_artifacts",
            "input_artifacts must be a bounded array",
            path="arguments.input_artifacts",
        )
    normalized_inputs: list[dict[str, str]] = []
    for index, artifact in enumerate(input_artifacts):
        item = require_mapping(artifact, path=f"arguments.input_artifacts[{index}]")
        require_closed(
            item,
            required={"artifact_id", "sha256", "media_type"},
            path=f"arguments.input_artifacts[{index}]",
        )
        normalized_inputs.append(
            {
                "artifact_id": require_id(
                    item["artifact_id"], path=f"arguments.input_artifacts[{index}].artifact_id"
                ),
                "media_type": str(item["media_type"]),
                "sha256": require_sha256(
                    item["sha256"], path=f"arguments.input_artifacts[{index}].sha256"
                ),
            }
        )
    normalized = {
        "contract_version": DOMAIN_PROTOCOL_VERSION,
        "request_id": request_id,
        "generation": generation,
        "tool_id": tool_id,
        "arguments": {
            "document_id": document_id,
            "input_artifacts": normalized_inputs,
            "plan": canonicalize(plan),
            "schema_version": 1,
            "units": units,
        },
    }
    canonical_json(normalized)
    return normalized


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_ARTIFACT_BYTES:
                raise DomainExecutionError("artifact_size", "artifact exceeds maximum size")
            digest.update(chunk)
    return digest.hexdigest()
