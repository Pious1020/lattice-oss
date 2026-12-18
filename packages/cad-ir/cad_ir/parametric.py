"""Versioned parametric CAD document, dependency DAG, and transactional recompute.

This v2 model is additive.  The original :class:`cad_ir.model.PartIR` v1 remains
the compatibility surface for existing code generation and validation callers.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from ._parametric_common import (
    FrozenModel,
    UnitValue,
    as_float_tuple,
    canonical_data,
    canonical_json as encode_canonical_json,
    finite_float,
    validate_stable_id,
)
from .sketch import Sketch

PARAMETRIC_SCHEMA_VERSION = 2
MAX_PAYLOAD_BYTES = 1_000_000
Vec3 = tuple[float, float, float]

__all__ = [
    "PARAMETRIC_SCHEMA_VERSION",
    "Body",
    "BoundedError",
    "CanonicalPayload",
    "CoordinateFrame",
    "DocumentEdit",
    "DocumentEngine",
    "FeatureEvaluator",
    "FeatureExecution",
    "FeatureNode",
    "GenerationSnapshot",
    "OutputRecord",
    "ParametricDocument",
    "ParametricProvenance",
    "RecomputeResult",
    "SelectorDisambiguation",
    "SemanticSelector",
    "UnitValue",
    "migrate_parametric_document",
    "parametric_document_from_json",
]


def _stable_reference(value: str | None, *, label: str) -> str | None:
    return None if value is None else validate_stable_id(value, label=label)


class ParametricProvenance(FrozenModel):
    """Trace a parametric record to product intent and its producing source."""

    source: str = ""
    requirement_ids: tuple[str, ...] = ()
    interface_ids: tuple[str, ...] = ()
    author: str | None = None
    note: str = ""

    @field_validator("requirement_ids", "interface_ids")
    @classmethod
    def _stable_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(validate_stable_id(value) for value in values)
        if len(normalized) != len(set(normalized)):
            raise ValueError("provenance references must be unique")
        return tuple(sorted(normalized))


class CoordinateFrame(FrozenModel):
    """Explicit right-handed workplane/coordinate frame, stored in millimetres."""

    id: str
    parent_id: str | None = None
    origin_mm: Vec3 = (0.0, 0.0, 0.0)
    x_axis: Vec3 = (1.0, 0.0, 0.0)
    y_axis: Vec3 = (0.0, 1.0, 0.0)
    z_axis: Vec3 = (0.0, 0.0, 1.0)
    provenance: ParametricProvenance = Field(default_factory=ParametricProvenance)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return validate_stable_id(value, label="frame ID")

    @field_validator("parent_id")
    @classmethod
    def _parent(cls, value: str | None) -> str | None:
        return _stable_reference(value, label="parent frame ID")

    @field_validator("origin_mm", "x_axis", "y_axis", "z_axis", mode="before")
    @classmethod
    def _vectors(cls, value: Sequence[float]) -> tuple[float, ...]:
        return as_float_tuple(value, size=3, label="frame vector")

    @model_validator(mode="after")
    def _orthonormal_right_handed(self) -> "CoordinateFrame":
        axes = (self.x_axis, self.y_axis, self.z_axis)
        for axis in axes:
            length = math.sqrt(sum(component * component for component in axis))
            if abs(length - 1.0) > 1e-9:
                raise ValueError("frame axes must be unit length")
        for first, second in ((0, 1), (0, 2), (1, 2)):
            product = sum(
                axes[first][index] * axes[second][index] for index in range(3)
            )
            if abs(product) > 1e-9:
                raise ValueError("frame axes must be orthogonal")
        cross_xy = (
            self.x_axis[1] * self.y_axis[2] - self.x_axis[2] * self.y_axis[1],
            self.x_axis[2] * self.y_axis[0] - self.x_axis[0] * self.y_axis[2],
            self.x_axis[0] * self.y_axis[1] - self.x_axis[1] * self.y_axis[0],
        )
        if any(abs(cross_xy[index] - self.z_axis[index]) > 1e-9 for index in range(3)):
            raise ValueError("frame axes must form a right-handed basis")
        if self.parent_id == self.id:
            raise ValueError("a frame cannot parent itself")
        return self


class Body(FrozenModel):
    id: str
    name: str
    frame_id: str
    material: str | None = None
    provenance: ParametricProvenance = Field(default_factory=ParametricProvenance)

    @field_validator("id", "frame_id")
    @classmethod
    def _stable_ids(cls, value: str) -> str:
        return validate_stable_id(value)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip() or len(value) > 200:
            raise ValueError("body name must be non-empty and at most 200 characters")
        return value


class FeatureNode(FrozenModel):
    """One dependency-addressable feature plan node."""

    id: str
    kind: str
    operation: str = "default"
    body_id: str | None = None
    sketch_id: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    dependencies: tuple[str, ...] = ()
    input_refs: tuple[str, ...] = ()
    output_refs: tuple[str, ...] = ()
    suppressed: bool = False
    provenance: ParametricProvenance = Field(default_factory=ParametricProvenance)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return validate_stable_id(value, label="feature ID")

    @field_validator("body_id", "sketch_id")
    @classmethod
    def _optional_refs(cls, value: str | None) -> str | None:
        return _stable_reference(value, label="feature reference")

    @field_validator("dependencies", "input_refs", "output_refs")
    @classmethod
    def _stable_refs(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        validated = tuple(validate_stable_id(value) for value in values)
        if len(validated) != len(set(validated)):
            raise ValueError("feature reference lists must not contain duplicates")
        return tuple(sorted(validated))

    @field_validator("kind", "operation")
    @classmethod
    def _bounded_labels(cls, value: str) -> str:
        if not value.strip() or len(value) > 128:
            raise ValueError("feature kind/operation must be non-empty and bounded")
        return value

    @field_validator("parameters")
    @classmethod
    def _canonical_parameters(cls, value: dict[str, Any]) -> dict[str, Any]:
        normalized = canonical_data(value)
        encoded = encode_canonical_json(normalized).encode("utf-8")
        if len(encoded) > MAX_PAYLOAD_BYTES:
            raise ValueError("feature parameters exceed the canonical payload limit")
        return normalized

    @model_validator(mode="after")
    def _not_self_dependent(self) -> "FeatureNode":
        if self.id in self.dependencies:
            raise ValueError("a feature cannot depend on itself")
        return self

    @property
    def tool_id(self) -> str:
        return self.kind


class SelectorDisambiguation(FrozenModel):
    frame_id: str
    direction: Vec3 | None = None
    order_by: Literal[
        "min_projection", "max_projection", "nearest_origin", "farthest_origin"
    ]
    rank: int = Field(default=1, ge=1)

    @field_validator("frame_id")
    @classmethod
    def _frame(cls, value: str) -> str:
        return validate_stable_id(value, label="selector frame ID")

    @field_validator("direction", mode="before")
    @classmethod
    def _direction(cls, value: Sequence[float] | None) -> tuple[float, ...] | None:
        return None if value is None else as_float_tuple(value, size=3, label="direction")

    @model_validator(mode="after")
    def _valid_direction(self) -> "SelectorDisambiguation":
        if self.order_by in {"min_projection", "max_projection"}:
            if self.direction is None:
                raise ValueError("projection disambiguation requires a direction")
        if self.direction is not None:
            length = math.sqrt(sum(component * component for component in self.direction))
            if length <= 1e-12:
                raise ValueError("selector direction must be non-zero")
        return self


class SemanticSelector(FrozenModel):
    """Persistent topology intent; never a raw OpenCascade list index."""

    id: str
    owner_feature_id: str
    topology_type: Literal["face", "edge", "vertex", "solid", "shell"]
    geometry_class: str
    frame_id: str | None = None
    direction: Vec3 | None = None
    adjacency: tuple[str, ...] = ()
    dimensions: dict[str, float] = Field(default_factory=dict)
    tolerance_mm: float = Field(default=1e-6, gt=0)
    cardinality: Literal["exactly_one", "at_least_one", "all"] = "exactly_one"
    disambiguation: SelectorDisambiguation | None = None

    @field_validator("id", "owner_feature_id")
    @classmethod
    def _ids(cls, value: str) -> str:
        return validate_stable_id(value)

    @field_validator("frame_id")
    @classmethod
    def _frame(cls, value: str | None) -> str | None:
        return _stable_reference(value, label="selector frame ID")

    @field_validator("adjacency")
    @classmethod
    def _adjacency(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(validate_stable_id(value) for value in values)
        if len(normalized) != len(set(normalized)):
            raise ValueError("selector adjacency references must be unique")
        return tuple(sorted(normalized))

    @field_validator("direction", mode="before")
    @classmethod
    def _direction(cls, value: Sequence[float] | None) -> tuple[float, ...] | None:
        return None if value is None else as_float_tuple(value, size=3, label="direction")

    @field_validator("dimensions")
    @classmethod
    def _dimensions(cls, values: dict[str, float]) -> dict[str, float]:
        return {
            key: finite_float(values[key], label=f"selector dimension {key}")
            for key in sorted(values)
        }

    @field_validator("tolerance_mm", mode="before")
    @classmethod
    def _tolerance(cls, value: float) -> float:
        return finite_float(value, label="selector tolerance")

    @field_validator("geometry_class")
    @classmethod
    def _geometry_class(cls, value: str) -> str:
        if not value.strip() or len(value) > 128:
            raise ValueError("selector geometry class must be non-empty and bounded")
        return value

    @model_validator(mode="after")
    def _normalized_direction(self) -> "SemanticSelector":
        if self.direction is not None:
            length = math.sqrt(sum(component * component for component in self.direction))
            if length <= 1e-12:
                raise ValueError("selector direction must be non-zero")
        if self.cardinality != "exactly_one" and self.disambiguation is not None:
            raise ValueError("disambiguation is only meaningful for exactly-one selectors")
        return self

    @property
    def owning_feature_id(self) -> str:
        return self.owner_feature_id


class OutputRecord(FrozenModel):
    """Stable authored output plus observed topology evidence from one generation."""

    id: str
    feature_id: str
    kind: str
    artifact_type: str
    selector_id: str | None = None
    topology_fingerprint: str | None = None
    observed_ordinal: int | None = Field(default=None, ge=0)
    provenance: ParametricProvenance = Field(default_factory=ParametricProvenance)

    @field_validator("id", "feature_id")
    @classmethod
    def _ids(cls, value: str) -> str:
        return validate_stable_id(value)

    @field_validator("selector_id")
    @classmethod
    def _selector(cls, value: str | None) -> str | None:
        return _stable_reference(value, label="selector ID")

    @field_validator("kind", "artifact_type")
    @classmethod
    def _labels(cls, value: str) -> str:
        if not value.strip() or len(value) > 128:
            raise ValueError("output labels must be non-empty and bounded")
        return value


def _topological_features(features: Iterable[FeatureNode]) -> tuple[FeatureNode, ...]:
    feature_by_id = {feature.id: feature for feature in features}
    incoming = {
        feature.id: set(feature.dependencies) for feature in feature_by_id.values()
    }
    ready = sorted(feature_id for feature_id, deps in incoming.items() if not deps)
    ordered: list[FeatureNode] = []
    while ready:
        feature_id = ready.pop(0)
        ordered.append(feature_by_id[feature_id])
        for candidate_id in sorted(incoming):
            if feature_id in incoming[candidate_id]:
                incoming[candidate_id].remove(feature_id)
                if not incoming[candidate_id] and candidate_id not in {
                    feature.id for feature in ordered
                } and candidate_id not in ready:
                    ready.append(candidate_id)
                    ready.sort()
    if len(ordered) != len(feature_by_id):
        cyclic = sorted(set(feature_by_id) - {feature.id for feature in ordered})
        raise ValueError(f"feature dependency graph contains a cycle: {cyclic}")
    return tuple(ordered)


class ParametricDocument(FrozenModel):
    """Canonical schema-v2 parametric document with globally stable records."""

    id: str
    name: str
    schema_version: Literal[2] = PARAMETRIC_SCHEMA_VERSION
    canonical_length_unit: Literal["mm"] = "mm"
    canonical_angle_unit: Literal["deg"] = "deg"
    frames: tuple[CoordinateFrame, ...]
    bodies: tuple[Body, ...] = ()
    sketches: tuple[Sketch, ...] = ()
    features: tuple[FeatureNode, ...] = ()
    selectors: tuple[SemanticSelector, ...] = ()
    outputs: tuple[OutputRecord, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return validate_stable_id(value, label="document ID")

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip() or len(value) > 200:
            raise ValueError("document name must be non-empty and at most 200 characters")
        return value

    @field_validator("metadata")
    @classmethod
    def _metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        normalized = canonical_data(value)
        if len(encode_canonical_json(normalized).encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ValueError("document metadata exceeds the canonical payload limit")
        return normalized

    @model_validator(mode="after")
    def _referential_integrity(self) -> "ParametricDocument":
        if not self.frames:
            raise ValueError("parametric document requires at least one coordinate frame")
        collections: tuple[tuple[str, Iterable[Any]], ...] = (
            ("frame", self.frames),
            ("body", self.bodies),
            ("sketch", self.sketches),
            ("feature", self.features),
            ("selector", self.selectors),
            ("output", self.outputs),
        )
        global_ids: dict[str, str] = {self.id: "document"}
        for label, records in collections:
            for record in records:
                if record.id in global_ids:
                    raise ValueError(
                        f"stable ID {record.id!r} is shared by {global_ids[record.id]} and {label}"
                    )
                global_ids[record.id] = label
                if isinstance(record, Sketch):
                    for nested in (*record.entities, *record.dimensions, *record.constraints):
                        if nested.id in global_ids:
                            raise ValueError(f"stable ID {nested.id!r} is not globally unique")
                        global_ids[nested.id] = "sketch record"
        frame_ids = {frame.id for frame in self.frames}
        frame_parent = {frame.id: frame.parent_id for frame in self.frames}
        for frame in self.frames:
            if frame.parent_id is not None and frame.parent_id not in frame_ids:
                raise ValueError(f"frame {frame.id!r} has missing parent {frame.parent_id!r}")
            visited: set[str] = set()
            current: str | None = frame.id
            while current is not None:
                if current in visited:
                    raise ValueError(f"coordinate frame graph contains a cycle at {current!r}")
                visited.add(current)
                current = frame_parent[current]
        body_ids = {body.id for body in self.bodies}
        for body in self.bodies:
            if body.frame_id not in frame_ids:
                raise ValueError(f"body {body.id!r} references missing frame {body.frame_id!r}")
        sketch_ids = {sketch.id for sketch in self.sketches}
        for sketch in self.sketches:
            if sketch.frame_id not in frame_ids:
                raise ValueError(
                    f"sketch {sketch.id!r} references missing frame {sketch.frame_id!r}"
                )
            if sketch.body_id is not None and sketch.body_id not in body_ids:
                raise ValueError(
                    f"sketch {sketch.id!r} references missing body {sketch.body_id!r}"
                )
        feature_ids = {feature.id for feature in self.features}
        for feature in self.features:
            missing = sorted(set(feature.dependencies) - feature_ids)
            if missing:
                raise ValueError(f"feature {feature.id!r} has missing dependencies: {missing}")
            if feature.body_id is not None and feature.body_id not in body_ids:
                raise ValueError(
                    f"feature {feature.id!r} references missing body {feature.body_id!r}"
                )
            if feature.sketch_id is not None and feature.sketch_id not in sketch_ids:
                raise ValueError(
                    f"feature {feature.id!r} references missing sketch {feature.sketch_id!r}"
                )
        ordered_features = _topological_features(self.features)
        selector_ids = {selector.id for selector in self.selectors}
        for selector in self.selectors:
            if selector.owner_feature_id not in feature_ids:
                raise ValueError(
                    f"selector {selector.id!r} references missing owner feature"
                )
            if selector.frame_id is not None and selector.frame_id not in frame_ids:
                raise ValueError(f"selector {selector.id!r} references missing frame")
            if (
                selector.disambiguation is not None
                and selector.disambiguation.frame_id not in frame_ids
            ):
                raise ValueError(
                    f"selector {selector.id!r} disambiguation references missing frame"
                )
        for output in self.outputs:
            if output.feature_id not in feature_ids:
                raise ValueError(f"output {output.id!r} references missing feature")
            if output.selector_id is not None and output.selector_id not in selector_ids:
                raise ValueError(f"output {output.id!r} references missing selector")
        object.__setattr__(self, "frames", tuple(sorted(self.frames, key=lambda item: item.id)))
        object.__setattr__(self, "bodies", tuple(sorted(self.bodies, key=lambda item: item.id)))
        object.__setattr__(self, "sketches", tuple(sorted(self.sketches, key=lambda item: item.id)))
        object.__setattr__(self, "features", ordered_features)
        object.__setattr__(
            self, "selectors", tuple(sorted(self.selectors, key=lambda item: item.id))
        )
        object.__setattr__(self, "outputs", tuple(sorted(self.outputs, key=lambda item: item.id)))
        return self

    def dependency_order(self) -> tuple[str, ...]:
        return tuple(feature.id for feature in self.features)

    def feature(self, feature_id: str) -> FeatureNode:
        for feature in self.features:
            if feature.id == feature_id:
                return feature
        raise KeyError(feature_id)

    def sketch(self, sketch_id: str) -> Sketch:
        for sketch in self.sketches:
            if sketch.id == sketch_id:
                return sketch
        raise KeyError(sketch_id)

    def to_dict(self) -> dict[str, Any]:
        return canonical_data(self.model_dump(mode="json"))

    def canonical_json(self) -> str:
        return encode_canonical_json(self.to_dict())

    def graph_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    def with_parameter_edit(
        self, feature_id: str, parameter: str, value: Any
    ) -> "ParametricDocument":
        if not parameter or len(parameter) > 128:
            raise ValueError("parameter name must be non-empty and bounded")
        features = []
        found = False
        for feature in self.features:
            if feature.id != feature_id:
                features.append(feature)
                continue
            found = True
            parameters = dict(feature.parameters)
            parameters[parameter] = canonical_data(value)
            features.append(
                FeatureNode.model_validate(
                    {**feature.model_dump(mode="python"), "parameters": parameters}
                )
            )
        if not found:
            raise KeyError(feature_id)
        return ParametricDocument.model_validate(
            {**self.model_dump(mode="python"), "features": tuple(features)}
        )

    def with_feature_suppression(
        self, feature_id: str, suppressed: bool = True
    ) -> "ParametricDocument":
        features = []
        found = False
        for feature in self.features:
            if feature.id == feature_id:
                found = True
                features.append(
                    FeatureNode.model_validate(
                        {**feature.model_dump(mode="python"), "suppressed": suppressed}
                    )
                )
            else:
                features.append(feature)
        if not found:
            raise KeyError(feature_id)
        return ParametricDocument.model_validate(
            {**self.model_dump(mode="python"), "features": tuple(features)}
        )

    def with_sketch(self, replacement: Sketch) -> "ParametricDocument":
        sketches = []
        found = False
        for sketch in self.sketches:
            if sketch.id == replacement.id:
                found = True
                sketches.append(replacement)
            else:
                sketches.append(sketch)
        if not found:
            sketches.append(replacement)
        return ParametricDocument.model_validate(
            {**self.model_dump(mode="python"), "sketches": tuple(sketches)}
        )


def migrate_parametric_document(data: Mapping[str, Any]) -> dict[str, Any]:
    """Migrate a legacy parametric schema mapping to the current v2 shape."""

    source = canonical_data(dict(data))
    version = source.get("schema_version")
    if version is None:
        version = 1 if "document_id" in source else PARAMETRIC_SCHEMA_VERSION
    if version == PARAMETRIC_SCHEMA_VERSION:
        return source
    if version != 1:
        raise ValueError(f"unsupported parametric document schema version {version!r}")
    migrated: dict[str, Any] = {
        "id": source.get("id", source.get("document_id")),
        "name": source.get("name", "Migrated parametric document"),
        "schema_version": PARAMETRIC_SCHEMA_VERSION,
        "canonical_length_unit": "mm",
        "canonical_angle_unit": "deg",
    }
    frames = source.get("frames", source.get("workplanes", ()))
    if not frames:
        frames = ({"id": "frame-world"},)
    migrated["frames"] = frames
    migrated["bodies"] = source.get("bodies", ())
    migrated_sketches = []
    default_frame_id = sorted(frame["id"] for frame in frames)[0]
    for raw_sketch in source.get("sketches", ()):
        sketch = dict(raw_sketch)
        sketch["id"] = sketch.pop("sketch_id", sketch.get("id"))
        sketch.setdefault("frame_id", default_frame_id)
        migrated_sketches.append(sketch)
    migrated["sketches"] = migrated_sketches
    migrated_features = []
    for raw_feature in source.get("features", ()):
        feature = dict(raw_feature)
        feature["id"] = feature.pop("feature_id", feature.get("id"))
        feature["kind"] = feature.pop(
            "type", feature.pop("tool_id", feature.get("kind", "unknown"))
        )
        feature["operation"] = feature.pop(
            "mode", feature.get("operation", "default")
        )
        feature["dependencies"] = feature.pop(
            "depends_on", feature.get("dependencies", ())
        )
        feature.setdefault("parameters", {})
        feature.setdefault("input_refs", ())
        feature.setdefault("output_refs", ())
        feature.setdefault("suppressed", False)
        migrated_features.append(feature)
    migrated["features"] = migrated_features
    migrated["selectors"] = source.get("selectors", ())
    migrated["outputs"] = source.get("outputs", ())
    metadata = dict(source.get("metadata", {}))
    metadata["migrated_from_schema"] = 1
    if "units" in source:
        metadata["original_default_units"] = source["units"]
    migrated["metadata"] = metadata
    return canonical_data(migrated)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key, value in pairs:
        if key in output:
            raise ValueError(f"duplicate JSON object key {key!r}")
        output[key] = value
    return output


def parametric_document_from_json(
    data: Mapping[str, Any] | str | bytes,
) -> ParametricDocument:
    """Load, migrate, and validate a mapping or strict JSON document."""

    if isinstance(data, bytes):
        data = data.decode("utf-8")
    if isinstance(data, str):
        parsed = json.loads(
            data,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError(f"non-finite JSON number {value!r} is forbidden")
            ),
        )
    else:
        parsed = dict(data)
    if not isinstance(parsed, Mapping):
        raise ValueError("parametric document JSON root must be an object")
    return ParametricDocument.model_validate(migrate_parametric_document(parsed))


class BoundedError(FrozenModel):
    code: str
    message: str
    feature_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @field_validator("message")
    @classmethod
    def _bounded_message(cls, value: str) -> str:
        return value[:500]

    @field_validator("feature_id")
    @classmethod
    def _feature_id(cls, value: str | None) -> str | None:
        return _stable_reference(value, label="feature ID")

    @field_validator("details")
    @classmethod
    def _details(cls, value: dict[str, Any]) -> dict[str, Any]:
        normalized = canonical_data(value)
        if len(encode_canonical_json(normalized).encode("utf-8")) > 16_384:
            raise ValueError("bounded error details exceed 16 KiB")
        return normalized


class CanonicalPayload(FrozenModel):
    json_text: str

    @classmethod
    def from_value(cls, value: Any) -> "CanonicalPayload":
        encoded = encode_canonical_json(value)
        if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise ValueError("feature output exceeds the canonical payload limit")
        return cls(json_text=encoded)

    def to_dict(self) -> dict[str, Any]:
        decoded = json.loads(self.json_text)
        if not isinstance(decoded, dict):
            raise ValueError("feature output payload is not an object")
        return decoded


class FeatureExecution(FrozenModel):
    feature_id: str
    status: Literal["success", "failed", "blocked", "suppressed"]
    output: CanonicalPayload | None = None
    error: BoundedError | None = None

    @field_validator("feature_id")
    @classmethod
    def _feature_id(cls, value: str) -> str:
        return validate_stable_id(value, label="feature ID")

    @model_validator(mode="after")
    def _consistent(self) -> "FeatureExecution":
        if self.status == "success" and self.output is None:
            raise ValueError("successful feature execution requires an output")
        if self.status in {"failed", "blocked"} and self.error is None:
            raise ValueError("failed/blocked feature execution requires a bounded error")
        if self.status == "suppressed" and (self.output is not None or self.error is not None):
            raise ValueError("suppressed feature execution has no output or error")
        return self


class GenerationSnapshot(FrozenModel):
    generation_id: str
    parent_generation_id: str | None = None
    document_id: str
    status: Literal["success", "failed"]
    graph_hash: str
    document_json: str
    feature_results: tuple[FeatureExecution, ...] = ()
    diagnostics: tuple[BoundedError, ...] = ()

    @field_validator("generation_id", "document_id")
    @classmethod
    def _ids(cls, value: str) -> str:
        return validate_stable_id(value)

    @field_validator("parent_generation_id")
    @classmethod
    def _parent(cls, value: str | None) -> str | None:
        return _stable_reference(value, label="generation ID")

    @property
    def document(self) -> ParametricDocument:
        return parametric_document_from_json(self.document_json)


class RecomputeResult(FrozenModel):
    promoted: bool
    active_generation_id: str
    attempt: GenerationSnapshot


class DocumentEdit(FrozenModel):
    kind: Literal["set_parameter", "suppress_feature", "unsuppress_feature", "replace_sketch"]
    target_id: str
    parameter: str | None = None
    value: Any = None

    @field_validator("target_id")
    @classmethod
    def _target(cls, value: str) -> str:
        return validate_stable_id(value, label="edit target ID")

    @model_validator(mode="after")
    def _shape(self) -> "DocumentEdit":
        if self.kind == "set_parameter":
            if self.parameter is None or not self.parameter:
                raise ValueError("set_parameter edit requires a parameter name")
            canonical_data(self.value)
        elif self.kind == "replace_sketch" and not isinstance(self.value, (Sketch, dict)):
            raise ValueError("replace_sketch edit requires a Sketch or sketch mapping")
        return self


FeatureEvaluator = Callable[[FeatureNode, Mapping[str, dict[str, Any]]], Mapping[str, Any]]


def _default_evaluator(
    feature: FeatureNode, dependencies: Mapping[str, dict[str, Any]]
) -> Mapping[str, Any]:
    return {
        "feature_id": feature.id,
        "kind": feature.kind,
        "operation": feature.operation,
        "parameters": feature.parameters,
        "dependency_ids": sorted(dependencies),
        "output_refs": list(feature.output_refs),
    }


class DocumentEngine:
    """In-memory immutable-generation manager with atomic promotion and rollback."""

    def __init__(
        self,
        document: ParametricDocument,
        *,
        evaluator: FeatureEvaluator | None = None,
    ) -> None:
        self._evaluator = evaluator or _default_evaluator
        initial_results, diagnostics = self._evaluate(document, self._evaluator)
        if diagnostics:
            raise ValueError(
                "initial document is not a valid generation: "
                + "; ".join(diagnostic.message for diagnostic in diagnostics)
            )
        generation_id = self._generation_id(None, document, initial_results, diagnostics)
        snapshot = GenerationSnapshot(
            generation_id=generation_id,
            document_id=document.id,
            status="success",
            graph_hash=document.graph_hash(),
            document_json=document.canonical_json(),
            feature_results=initial_results,
        )
        self._snapshots: dict[str, GenerationSnapshot] = {generation_id: snapshot}
        self._active_generation_id = generation_id

    @property
    def active_generation_id(self) -> str:
        return self._active_generation_id

    @property
    def current_snapshot(self) -> GenerationSnapshot:
        return self._snapshots[self._active_generation_id]

    @property
    def current_document(self) -> ParametricDocument:
        return self.current_snapshot.document

    @property
    def snapshots(self) -> tuple[GenerationSnapshot, ...]:
        return tuple(self._snapshots[key] for key in sorted(self._snapshots))

    @staticmethod
    def _generation_id(
        parent_generation_id: str | None,
        document: ParametricDocument,
        results: tuple[FeatureExecution, ...],
        diagnostics: tuple[BoundedError, ...],
    ) -> str:
        payload = encode_canonical_json(
            {
                "parent_generation_id": parent_generation_id,
                "document": document.to_dict(),
                "results": [result.model_dump(mode="json") for result in results],
                "diagnostics": [item.model_dump(mode="json") for item in diagnostics],
            }
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
        return f"generation-{digest}"

    @staticmethod
    def _sketch_is_unsolved(sketch: Sketch) -> bool:
        requires_solution = bool(sketch.constraints) or any(
            dimension.driving for dimension in sketch.dimensions
        )
        return requires_solution and sketch.solver_status != "fully_constrained"

    def _evaluate(
        self,
        document: ParametricDocument,
        evaluator: FeatureEvaluator,
    ) -> tuple[tuple[FeatureExecution, ...], tuple[BoundedError, ...]]:
        unsolved_sketch_ids = {
            sketch.id for sketch in document.sketches if self._sketch_is_unsolved(sketch)
        }
        results: list[FeatureExecution] = []
        result_by_id: dict[str, FeatureExecution] = {}
        outputs: dict[str, dict[str, Any]] = {}
        diagnostics: list[BoundedError] = []
        for feature in document.features:
            if feature.suppressed:
                result = FeatureExecution(feature_id=feature.id, status="suppressed")
            else:
                bad_dependencies = [
                    dependency
                    for dependency in feature.dependencies
                    if result_by_id[dependency].status != "success"
                ]
                if bad_dependencies:
                    error = BoundedError(
                        code="dependency_not_available",
                        message=f"dependencies are not available: {sorted(bad_dependencies)}",
                        feature_id=feature.id,
                        details={"dependency_ids": sorted(bad_dependencies)},
                    )
                    diagnostics.append(error)
                    result = FeatureExecution(
                        feature_id=feature.id, status="blocked", error=error
                    )
                elif feature.sketch_id in unsolved_sketch_ids:
                    error = BoundedError(
                        code="sketch_not_fully_constrained",
                        message=(
                            f"sketch {feature.sketch_id!r} is not fully constrained; "
                            "solver status must be explicit before execution"
                        ),
                        feature_id=feature.id,
                        details={"sketch_id": feature.sketch_id},
                    )
                    diagnostics.append(error)
                    result = FeatureExecution(
                        feature_id=feature.id, status="failed", error=error
                    )
                else:
                    try:
                        dependency_outputs = {
                            dependency: outputs[dependency]
                            for dependency in feature.dependencies
                        }
                        raw_output = evaluator(feature, dependency_outputs)
                        if not isinstance(raw_output, Mapping):
                            raise TypeError("feature evaluator must return a mapping")
                        payload = CanonicalPayload.from_value(dict(raw_output))
                    except Exception as exc:  # evaluator is an explicit isolation boundary
                        error = BoundedError(
                            code="feature_evaluation_failed",
                            message=f"{type(exc).__name__}: {str(exc)[:400]}",
                            feature_id=feature.id,
                        )
                        diagnostics.append(error)
                        result = FeatureExecution(
                            feature_id=feature.id, status="failed", error=error
                        )
                    else:
                        result = FeatureExecution(
                            feature_id=feature.id,
                            status="success",
                            output=payload,
                        )
                        outputs[feature.id] = payload.to_dict()
            results.append(result)
            result_by_id[feature.id] = result
        return tuple(results), tuple(diagnostics)

    @staticmethod
    def _apply_edit(document: ParametricDocument, edit: DocumentEdit) -> ParametricDocument:
        if edit.kind == "set_parameter":
            return document.with_parameter_edit(
                edit.target_id, edit.parameter or "", edit.value
            )
        if edit.kind == "suppress_feature":
            return document.with_feature_suppression(edit.target_id, True)
        if edit.kind == "unsuppress_feature":
            return document.with_feature_suppression(edit.target_id, False)
        replacement = (
            edit.value
            if isinstance(edit.value, Sketch)
            else Sketch.model_validate(edit.value)
        )
        if replacement.id != edit.target_id:
            raise ValueError("replacement sketch ID must match the edit target ID")
        return document.with_sketch(replacement)

    def recompute(
        self,
        *,
        document: ParametricDocument | None = None,
        edits: Sequence[DocumentEdit] = (),
        evaluator: FeatureEvaluator | None = None,
    ) -> RecomputeResult:
        """Evaluate a copy and promote it only when every active branch succeeds."""

        parent_generation_id = self._active_generation_id
        candidate = document or self.current_document
        try:
            for edit in edits:
                candidate = self._apply_edit(candidate, edit)
            results, diagnostics = self._evaluate(candidate, evaluator or self._evaluator)
        except Exception as exc:
            diagnostics = (
                BoundedError(
                    code="document_edit_failed",
                    message=f"{type(exc).__name__}: {str(exc)[:400]}",
                ),
            )
            results = ()
            # The failed edit never existed as valid state.  Snapshot the last
            # valid document and record the bounded failure for auditability.
            candidate = self.current_document
        promoted = not diagnostics
        generation_id = self._generation_id(
            parent_generation_id, candidate, results, diagnostics
        )
        snapshot = GenerationSnapshot(
            generation_id=generation_id,
            parent_generation_id=parent_generation_id,
            document_id=candidate.id,
            status="success" if promoted else "failed",
            graph_hash=candidate.graph_hash(),
            document_json=candidate.canonical_json(),
            feature_results=results,
            diagnostics=diagnostics,
        )
        self._snapshots[generation_id] = snapshot
        if promoted:
            self._active_generation_id = generation_id
        return RecomputeResult(
            promoted=promoted,
            active_generation_id=self._active_generation_id,
            attempt=snapshot,
        )

    def rollback(self, generation_id: str) -> GenerationSnapshot:
        """Select a prior immutable successful snapshot; no inverse mutation is used."""

        validate_stable_id(generation_id, label="generation ID")
        if generation_id not in self._snapshots:
            raise KeyError(generation_id)
        snapshot = self._snapshots[generation_id]
        if snapshot.status != "success":
            raise ValueError("cannot roll back to a failed generation attempt")
        self._active_generation_id = generation_id
        return snapshot
