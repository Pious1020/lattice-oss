"""Owned validation helpers over the package-wide artifact/process protocols."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..artifacts import (
    ArtifactPublisher,
    ArtifactRef,
    ArtifactResolver,
    ResolvedArtifact,
)
from ..contained_executor import ContainedExecutor, ExecutionResult


MAX_INPUT_BYTES = 64 * 1024 * 1024
MAX_PROCESS_OUTPUT_BYTES = 4 * 1024 * 1024
_ARTIFACT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,255}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class EngineeringBoundaryError(ValueError):
    """A host-owned artifact or process boundary rejected an operation."""


def validate_artifact_id(value: Any) -> str:
    """Reject URLs and path-shaped values at the model-facing boundary."""

    if not isinstance(value, str) or not _ARTIFACT_ID.fullmatch(value):
        raise EngineeringBoundaryError("artifact ID must be bounded opaque text")
    if ".." in value or "://" in value or "/" in value or "\\" in value:
        raise EngineeringBoundaryError("artifact ID must not contain a path or URL")
    return value


def validate_sha256(value: Any, label: str = "artifact SHA-256") -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise EngineeringBoundaryError(f"{label} must be a lowercase full SHA-256 digest")
    return value


def sha256_file(path: Path, *, max_bytes: int = MAX_INPUT_BYTES) -> str:
    digest = hashlib.sha256()
    total = 0
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise EngineeringBoundaryError("artifact exceeds its byte bound")
                digest.update(chunk)
    except OSError as exc:
        raise EngineeringBoundaryError("artifact could not be read") from exc
    return digest.hexdigest()


def verify_resolved_artifact(
    value: ResolvedArtifact,
    *,
    expected_id: str,
    expected_sha256: str,
    generation: str,
    max_bytes: int = MAX_INPUT_BYTES,
) -> ArtifactRef:
    """Validate only the opaque binding; content is read through the resolver."""

    validate_artifact_id(expected_id)
    validate_sha256(expected_sha256)
    if not isinstance(value, ResolvedArtifact):
        raise EngineeringBoundaryError("resolver returned an invalid artifact record")
    ref = value.ref
    if ref.id != expected_id or ref.sha256 != expected_sha256 or ref.generation != generation:
        raise EngineeringBoundaryError("resolved artifact binding does not match the request")
    if ref.size_bytes > max_bytes:
        raise EngineeringBoundaryError("resolved artifact exceeds its byte bound")
    return ref


def read_resolved_bytes(
    resolver: ArtifactResolver,
    value: ResolvedArtifact,
    *,
    expected_id: str,
    expected_sha256: str,
    generation: str,
    max_bytes: int = MAX_INPUT_BYTES,
) -> tuple[ArtifactRef, bytes]:
    """Read once through the resolver and verify that exact returned buffer."""

    ref = verify_resolved_artifact(
        value,
        expected_id=expected_id,
        expected_sha256=expected_sha256,
        generation=generation,
        max_bytes=max_bytes,
    )
    content = resolver.read_bytes(ref)
    if not isinstance(content, bytes):
        raise EngineeringBoundaryError("resolver returned non-byte artifact content")
    if len(content) != ref.size_bytes or len(content) > max_bytes:
        raise EngineeringBoundaryError("resolved artifact content size does not match metadata")
    if hashlib.sha256(content).hexdigest() != ref.sha256:
        raise EngineeringBoundaryError("resolved artifact content digest does not match metadata")
    return ref, content


def validate_published_ref(value: ArtifactRef | Mapping[str, Any], *, generation: str) -> dict[str, Any]:
    mapping = value.to_mapping() if isinstance(value, ArtifactRef) else dict(value)
    expected = {"id", "kind", "media_type", "sha256", "size_bytes", "generation"}
    if set(mapping) != expected:
        raise EngineeringBoundaryError("publisher returned an invalid artifact reference")
    validate_artifact_id(mapping["id"])
    validate_sha256(mapping["sha256"], "published artifact SHA-256")
    if mapping["generation"] != generation:
        raise EngineeringBoundaryError("publisher returned an artifact for another generation")
    size = mapping["size_bytes"]
    if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= MAX_INPUT_BYTES:
        raise EngineeringBoundaryError("publisher returned an invalid artifact size")
    return mapping


def publish_file(
    publisher: ArtifactPublisher,
    path: Path,
    *,
    kind: str,
    media_type: str,
    generation: str,
) -> dict[str, Any]:
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise EngineeringBoundaryError("artifact could not be read for publication") from exc
    if len(content) > MAX_INPUT_BYTES:
        raise EngineeringBoundaryError("artifact exceeds its byte bound")
    expected_sha = hashlib.sha256(content).hexdigest()
    reference = validate_published_ref(
        publisher.publish_bytes(
            kind=kind,
            media_type=media_type,
            content=content,
            generation=generation,
            suffix=path.suffix.casefold(),
        ),
        generation=generation,
    )
    if reference["sha256"] != expected_sha or reference["size_bytes"] != len(content):
        raise EngineeringBoundaryError("publisher metadata does not match the frozen file")
    return reference


def invocation_checkpoint(invocation: Mapping[str, Any]) -> None:
    checkpoint = getattr(invocation, "checkpoint", None)
    if checkpoint is not None:
        checkpoint()


def invocation_generation(invocation: Mapping[str, Any]) -> str:
    generation = getattr(invocation, "generation", None)
    if not isinstance(generation, str) or not generation:
        raise EngineeringBoundaryError("tool invocation lacks a concrete generation")
    return generation


__all__ = [
    "ArtifactPublisher",
    "ArtifactResolver",
    "ContainedExecutor",
    "EngineeringBoundaryError",
    "ExecutionResult",
    "MAX_PROCESS_OUTPUT_BYTES",
    "invocation_checkpoint",
    "invocation_generation",
    "publish_file",
    "read_resolved_bytes",
    "sha256_file",
    "validate_artifact_id",
    "validate_published_ref",
    "validate_sha256",
    "verify_resolved_artifact",
]
