"""Shared provenance binding for assembly evidence and ledger scope."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from enum import StrEnum

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class EvidenceScope(StrEnum):
    IMPORTED_ARTIFACT = "imported_artifact"
    ARTIFACT_CERTIFIED_DECLARATION = "artifact_certified_declaration"
    ARTIFACT_PLUS_DECLARED_MATERIAL = "artifact_plus_declared_material"
    KINEMATIC_MODEL = "kinematic_model"
    DECLARED_TOLERANCE = "declared_tolerance"
    DECLARED_COLLISION_PROXY = "declared_collision_proxy"
    DECLARED_PLACEMENT = "declared_placement"
    MEASURED_MATING_INTERFACE = "measured_mating_interface"
    UNCLASSIFIED = "unclassified"


@dataclass(frozen=True, slots=True)
class InstanceBinding:
    """One physical assembly instance, allowing repeated artifact geometry."""

    instance_id: str
    artifact_sha256: str | None
    body_id: str | None = None

    def __post_init__(self) -> None:
        if not self.instance_id:
            raise ValueError("evidence instance id must not be empty")
        if self.artifact_sha256 is not None and not _SHA256.fullmatch(
            self.artifact_sha256
        ):
            raise ValueError("evidence artifact SHA-256 is invalid")
        if self.body_id is not None and not self.body_id:
            raise ValueError("evidence body id must not be empty")


def instance_source_sha256(instances: Sequence[InstanceBinding]) -> str:
    payload = [
        {
            "artifact_sha256": item.artifact_sha256,
            "body_id": item.body_id,
            "instance_id": item.instance_id,
        }
        for item in sorted(instances, key=lambda value: value.instance_id)
    ]
    encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def pose_state_sha256(poses: Mapping[str, Any]) -> str:
    payload = [
        {
            "instance_id": instance_id,
            "q": list(pose.q),
            "t": list(pose.t),
        }
        for instance_id, pose in sorted(poses.items())
    ]
    encoded = json.dumps(
        payload,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def drive_pose_state_sha256(samples: Sequence[Any]) -> str:
    payload = [
        {
            "index": sample.index,
            "joint_positions": dict(sorted(sample.joint_positions.items())),
            "parameter": sample.parameter,
            "poses": [
                {
                    "instance_id": instance_id,
                    "q": list(pose.q),
                    "t": list(pose.t),
                }
                for instance_id, pose in sorted(sample.poses.items())
            ],
            "time_s": sample.time_s,
        }
        for sample in samples
    ]
    encoded = json.dumps(
        payload,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class EvidenceProvenance:
    """Identity of the assembly state from which one observation was derived."""

    assembly_revision_id: str
    instances: tuple[InstanceBinding, ...]
    pose_state_sha256: str
    source_sha256: str
    scope: EvidenceScope | str

    def __post_init__(self) -> None:
        object.__setattr__(self, "scope", EvidenceScope(self.scope))
        if not self.assembly_revision_id:
            raise ValueError("evidence assembly revision must not be empty")
        ids = [item.instance_id for item in self.instances]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("evidence instances must be unique and non-empty")
        if not _SHA256.fullmatch(self.pose_state_sha256):
            raise ValueError("evidence pose-state SHA-256 is invalid")
        if not _SHA256.fullmatch(self.source_sha256):
            raise ValueError("evidence source SHA-256 is invalid")
        if self.scope in {
            EvidenceScope.IMPORTED_ARTIFACT,
            EvidenceScope.ARTIFACT_PLUS_DECLARED_MATERIAL,
        }:
            if any(item.artifact_sha256 is None for item in self.instances):
                raise ValueError("artifact-derived evidence requires artifact bindings")
            if self.source_sha256 != instance_source_sha256(self.instances):
                raise ValueError(
                    "artifact-derived evidence source must bind its physical instances"
                )

    @property
    def canonical_sha256(self) -> str:
        payload = {
            "assembly_revision_id": self.assembly_revision_id,
            "instances": [
                {
                    "artifact_sha256": item.artifact_sha256,
                    "body_id": item.body_id,
                    "instance_id": item.instance_id,
                }
                for item in sorted(self.instances, key=lambda value: value.instance_id)
            ],
            "pose_state_sha256": self.pose_state_sha256,
            "scope": self.scope.value,
            "source_sha256": self.source_sha256,
        }
        encoded = json.dumps(
            payload,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


def provenance_problem(
    actual: EvidenceProvenance,
    expected: EvidenceProvenance,
    required_instance_ids: tuple[str, ...],
) -> str | None:
    required = tuple(sorted(required_instance_ids))
    actual_ids = tuple(sorted(item.instance_id for item in actual.instances))
    if actual_ids != required:
        return "evidence provenance does not cover the required physical instances"
    if actual.canonical_sha256 != expected.canonical_sha256:
        return "evidence provenance does not match the current assembly state"
    return None


__all__ = [
    "EvidenceProvenance",
    "EvidenceScope",
    "InstanceBinding",
    "drive_pose_state_sha256",
    "instance_source_sha256",
    "pose_state_sha256",
    "provenance_problem",
]
