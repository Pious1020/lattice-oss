"""Complete, model-authored CAD build-plan contract.

``BuildPlan`` is the whole-part authoring seam.  It deliberately carries every
requested feature in one dependency-addressable artifact instead of relying on
the natural-language capability planner to select a bounded subset of tools.
"""

from __future__ import annotations

import hashlib
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from ._parametric_common import (
    FrozenModel,
    canonical_data,
    canonical_json as encode_canonical_json,
    validate_stable_id,
)
from .parametric import FeatureNode

BUILD_PLAN_SCHEMA_VERSION = 1


class RequestedFeature(FrozenModel):
    """One independently checkable feature extracted from the user's request."""

    id: str
    description: str
    acceptable_kinds: tuple[str, ...]
    minimum_count: int = Field(default=1, ge=0, le=10_000)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return validate_stable_id(value, label="requested feature ID")

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        value = value.strip()
        if not value or len(value) > 1_000:
            raise ValueError("requested feature description must be bounded text")
        return value

    @field_validator("acceptable_kinds")
    @classmethod
    def _acceptable_kinds(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(sorted({value.strip() for value in values if value.strip()}))
        if any(len(value) > 128 for value in normalized):
            raise ValueError("requested feature kinds must be bounded")
        return normalized


class FeatureChecklistItem(FrozenModel):
    """Explicit disposition for an object-specific checklist entry."""

    id: str
    description: str
    requested: bool
    status: Literal["present", "unmet", "not_requested"]
    node_ids: tuple[str, ...] = ()

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return validate_stable_id(value, label="checklist item ID")

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        value = value.strip()
        if not value or len(value) > 1_000:
            raise ValueError("checklist description must be bounded text")
        return value

    @field_validator("node_ids")
    @classmethod
    def _node_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(sorted(validate_stable_id(value) for value in values))
        if len(normalized) != len(set(normalized)):
            raise ValueError("checklist node IDs must be unique")
        return normalized

    @model_validator(mode="after")
    def _consistent_disposition(self) -> "FeatureChecklistItem":
        if self.requested and self.status == "not_requested":
            raise ValueError("a requested checklist item cannot be not_requested")
        if not self.requested and self.status != "not_requested":
            raise ValueError("an unrequested checklist item must be not_requested")
        if self.status == "present" and not self.node_ids:
            raise ValueError("a present checklist item requires at least one node")
        return self


class UnmetRequirement(FrozenModel):
    """A requested feature that cannot truthfully be represented or executed."""

    id: str
    requirement_id: str
    code: Literal[
        "contradictory_spec",
        "helper_unimplemented",
        "invalid_feature",
        "missing_feature_node",
        "unsupported_feature",
    ]
    message: str
    node_ids: tuple[str, ...] = ()

    @field_validator("id", "requirement_id")
    @classmethod
    def _ids(cls, value: str) -> str:
        return validate_stable_id(value)

    @field_validator("message")
    @classmethod
    def _message(cls, value: str) -> str:
        value = value.strip()
        if not value or len(value) > 2_000:
            raise ValueError("unmet-requirement message must be bounded text")
        return value

    @field_validator("node_ids")
    @classmethod
    def _node_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(sorted(validate_stable_id(value) for value in values))
        if len(normalized) != len(set(normalized)):
            raise ValueError("unmet-requirement node IDs must be unique")
        return normalized


class ReferencedObject(FrozenModel):
    """An external or stand-in object referenced by plan nodes."""

    id: str
    role: str
    parameters: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return validate_stable_id(value, label="referenced object ID")

    @field_validator("role")
    @classmethod
    def _role(cls, value: str) -> str:
        value = value.strip()
        if not value or len(value) > 128:
            raise ValueError("referenced object role must be bounded text")
        return value

    @field_validator("parameters")
    @classmethod
    def _parameters(cls, value: dict[str, Any]) -> dict[str, Any]:
        return canonical_data(value)


def _node_quantity(node: FeatureNode) -> int:
    count = node.parameters.get("count")
    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
        return count
    for key in ("positions", "positions_mm", "centers", "centers_mm", "ports"):
        values = node.parameters.get(key)
        if isinstance(values, list) and values:
            return len(values)
    return 1


class BuildPlan(FrozenModel):
    """One complete, directly executable whole-part CAD program artifact."""

    id: str
    schema_version: Literal[1] = BUILD_PLAN_SCHEMA_VERSION
    object_type: str
    request_sha256: str
    nodes: tuple[FeatureNode, ...]
    requested_features: tuple[RequestedFeature, ...]
    checklist: tuple[FeatureChecklistItem, ...]
    unmet_requirements: tuple[UnmetRequirement, ...] = ()
    referenced_objects: tuple[ReferencedObject, ...] = ()
    output_targets: tuple[Literal["step", "stl"], ...] = ("step", "stl")
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return validate_stable_id(value, label="build plan ID")

    @field_validator("object_type")
    @classmethod
    def _object_type(cls, value: str) -> str:
        value = value.strip().casefold().replace(" ", "_")
        if not value or len(value) > 128:
            raise ValueError("object_type must be bounded text")
        return value

    @field_validator("request_sha256")
    @classmethod
    def _request_hash(cls, value: str) -> str:
        value = value.casefold()
        if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
            raise ValueError("request_sha256 must be a full SHA-256 digest")
        return value

    @field_validator("metadata")
    @classmethod
    def _metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        return canonical_data(value)

    @field_validator("output_targets")
    @classmethod
    def _targets(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(sorted(set(values)))
        if normalized != ("step", "stl"):
            raise ValueError("whole-part BuildPlans must target both STEP and STL")
        return normalized

    @model_validator(mode="after")
    def _complete_coverage(self) -> "BuildPlan":
        collections = {
            "node": [item.id for item in self.nodes],
            "requested feature": [item.id for item in self.requested_features],
            "checklist item": [item.id for item in self.checklist],
            "unmet requirement": [item.id for item in self.unmet_requirements],
            "referenced object": [item.id for item in self.referenced_objects],
        }
        for label, values in collections.items():
            if len(values) != len(set(values)):
                raise ValueError(f"BuildPlan contains duplicate {label} IDs")
        node_by_id = {item.id: item for item in self.nodes}
        incoming: dict[str, set[str]] = {}
        for node in self.nodes:
            missing = sorted(set(node.dependencies) - set(node_by_id))
            if missing:
                raise ValueError(f"BuildPlan node {node.id!r} has missing dependencies: {missing}")
            incoming[node.id] = set(node.dependencies)
        ready = sorted(node_id for node_id, dependencies in incoming.items() if not dependencies)
        visited: set[str] = set()
        while ready:
            node_id = ready.pop(0)
            visited.add(node_id)
            for candidate in sorted(incoming):
                if node_id in incoming[candidate]:
                    incoming[candidate].remove(node_id)
                    if not incoming[candidate] and candidate not in visited and candidate not in ready:
                        ready.append(candidate)
                        ready.sort()
        if len(visited) != len(node_by_id):
            raise ValueError(
                "BuildPlan feature dependency graph contains a cycle: "
                f"{sorted(set(node_by_id) - visited)}"
            )
        requested_by_id = {item.id: item for item in self.requested_features}
        unmet_by_requirement: dict[str, list[UnmetRequirement]] = {}
        for unmet in self.unmet_requirements:
            if unmet.requirement_id not in requested_by_id:
                raise ValueError(
                    f"unmet requirement {unmet.id!r} references an unknown requested feature"
                )
            if any(node_id not in node_by_id for node_id in unmet.node_ids):
                raise ValueError(f"unmet requirement {unmet.id!r} references an unknown node")
            unmet_by_requirement.setdefault(unmet.requirement_id, []).append(unmet)

        checklist_by_id = {item.id: item for item in self.checklist}
        for requested in self.requested_features:
            item = checklist_by_id.get(requested.id)
            if item is None or not item.requested:
                raise ValueError(
                    f"requested feature {requested.id!r} is absent from the checklist"
                )
            matching_nodes = [
                node
                for node in self.nodes
                if requested.id in node.provenance.requirement_ids
                and (
                    not requested.acceptable_kinds
                    or node.kind in requested.acceptable_kinds
                )
            ]
            quantity = sum(_node_quantity(node) for node in matching_nodes)
            unmet = unmet_by_requirement.get(requested.id, [])
            if quantity < requested.minimum_count and not unmet:
                raise ValueError(
                    f"requested feature {requested.id!r} is neither fully represented nor unmet"
                )
            expected_status = "unmet" if unmet else "present"
            if item.status != expected_status:
                raise ValueError(
                    f"checklist status for {requested.id!r} must be {expected_status!r}"
                )
            if set(item.node_ids) != {node.id for node in matching_nodes}:
                raise ValueError(
                    f"checklist node binding for {requested.id!r} is incomplete"
                )

        all_feature_ids = set(requested_by_id)
        for item in self.checklist:
            if item.requested != (item.id in all_feature_ids):
                raise ValueError(f"checklist requested flag for {item.id!r} is inconsistent")
            if any(node_id not in node_by_id for node_id in item.node_ids):
                raise ValueError(f"checklist item {item.id!r} references an unknown node")
        return self

    def to_dict(self) -> dict[str, Any]:
        return canonical_data(self.model_dump(mode="json"))

    def canonical_json(self) -> str:
        return encode_canonical_json(self.to_dict())

    def content_sha256(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    @property
    def executable_node_ids(self) -> tuple[str, ...]:
        blocked = {
            node_id
            for unmet in self.unmet_requirements
            for node_id in unmet.node_ids
        }
        return tuple(node.id for node in self.nodes if node.id not in blocked)


__all__ = [
    "BUILD_PLAN_SCHEMA_VERSION",
    "BuildPlan",
    "FeatureChecklistItem",
    "ReferencedObject",
    "RequestedFeature",
    "UnmetRequirement",
]
