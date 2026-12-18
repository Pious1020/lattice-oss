"""Canonical Lattice design-state entities (see lattice_ops/DATA_MODEL.md).

Conventions (ADR-006): millimeters, right-handed Z-up, quaternions [w,x,y,z].
Every entity declares `depends_on()` -> upstream entity IDs; the assembly-graph
package builds the dependency graph and dirty propagation from these.
"""

from __future__ import annotations

import math
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .ids import check_id, check_prefixed_id
from .schema import CURRENT_SCHEMA_VERSION, EngineeringStatus

Vec3 = tuple[float, float, float]
Quat = tuple[float, float, float, float]  # [w, x, y, z]
ProductFamily = str


class Entity(BaseModel):
    """Base for all design-state entities."""

    model_config = ConfigDict(extra="allow")

    id: str
    type: str
    schema_version: Literal[CURRENT_SCHEMA_VERSION] = CURRENT_SCHEMA_VERSION

    @model_validator(mode="after")
    def _check_id(self):
        check_id(self.type, self.id)
        return self

    def depends_on(self) -> list[str]:
        """Upstream entity IDs this entity is derived from."""
        return []


# ---------------------------------------------------------------- requirements

RequirementKind = Literal[
    "geometric", "interface", "material", "manufacturing", "load", "cost", "aesthetic"
]


class Requirement(Entity):
    type: Literal["requirement"] = "requirement"
    text: str
    kind: RequirementKind
    params: dict[str, Any] = Field(default_factory=dict)
    source: Literal["user", "agent_assumption", "derived"] = "user"
    status: Literal["active", "superseded", "rejected"] = "active"
    verified_by: list[str] = Field(default_factory=list)  # check names, or empty+unverifiable
    unverifiable: bool = False
    applies_to: list[str] = Field(default_factory=list)
    revision: int = Field(default=1, ge=1)
    provenance: dict[str, Any] = Field(default_factory=dict)
    generation: str | None = None
    evaluation_status: EngineeringStatus = EngineeringStatus.NOT_EVALUATED
    evidence_ids: list[str] = Field(default_factory=list)


# ----------------------------------------------------------------- geometry refs


class ReferenceDatum(BaseModel):
    """Typed source coordinate system for an approved reference body.

    The fixed STEP importer can currently prove only the exchange file's
    Cartesian origin.  A free-form label would imply a datum that the importer
    never resolved, so the v1 contract deliberately exposes one canonical,
    typed datum and rejects every invented name.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Literal["dat-step-origin"] = "dat-step-origin"
    kind: Literal["step_origin"] = "step_origin"


class GeometryRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["step_ref", "generated", "none"] = "none"
    path: str | None = None
    bbox_mm: Vec3 | None = None
    # Approved reference-STEP binding (``kind == "step_ref"`` only).  The
    # registered input bytes and their SHA-256 are the sole authority; the
    # STEP path and any declared bbox are never engineering proof.  The pose is
    # an explicit named datum plus a solved transform into the target frame.
    input_artifact: str | None = None
    sha256: str | None = None
    source_datum: ReferenceDatum | None = None
    target_frame: str | None = None
    target_interface: str | None = None
    translation_mm: Vec3 | None = None
    rotation_quat_wxyz: Quat | None = None
    units: Literal["mm"] | None = None
    coordinate_convention: Literal["right-handed-z-up"] | None = None
    approval: Literal["user_approved", "catalog_approved"] | None = None

    @field_validator("translation_mm", mode="before")
    @classmethod
    def _strict_translation(cls, value: Any) -> Any:
        if value is None:
            return value
        if (
            not isinstance(value, (list, tuple))
            or len(value) != 3
            or any(
                isinstance(component, bool)
                or not isinstance(component, (int, float))
                for component in value
            )
        ):
            raise ValueError(
                "reference translation_mm must contain exactly three numbers"
            )
        return tuple(float(component) for component in value)

    @field_validator("rotation_quat_wxyz", mode="before")
    @classmethod
    def _strict_rotation(cls, value: Any) -> Any:
        if value is None:
            return value
        if (
            not isinstance(value, (list, tuple))
            or len(value) != 4
            or any(
                isinstance(component, bool)
                or not isinstance(component, (int, float))
                for component in value
            )
        ):
            raise ValueError(
                "reference rotation_quat_wxyz must contain exactly four numbers"
            )
        return tuple(float(component) for component in value)

    @model_validator(mode="after")
    def _reference_binding_is_complete(self):
        reference_fields = {
            "input_artifact": self.input_artifact,
            "sha256": self.sha256,
            "source_datum": self.source_datum,
            "target_frame": self.target_frame,
            "target_interface": self.target_interface,
            "translation_mm": self.translation_mm,
            "rotation_quat_wxyz": self.rotation_quat_wxyz,
            "units": self.units,
            "coordinate_convention": self.coordinate_convention,
            "approval": self.approval,
        }
        if self.kind != "step_ref":
            if any(value is not None for value in reference_fields.values()):
                raise ValueError(
                    "reference-geometry binding fields require kind='step_ref'"
                )
            return self

        if self.path is not None or self.bbox_mm is not None:
            raise ValueError(
                "approved STEP geometry must resolve through its input artifact; "
                "path and declared bbox are not proof"
            )
        missing = [key for key, value in reference_fields.items() if value is None]
        if missing:
            raise ValueError(
                "approved STEP geometry is missing binding fields: " + ", ".join(missing)
            )
        if not self.input_artifact.startswith("inp-") or not self.input_artifact[4:]:
            raise ValueError("reference input_artifact must be a canonical inp- id")
        if (
            not self.target_frame.startswith("frm-")
            or not self.target_frame[4:]
            or not self.target_frame.strip()
        ):
            raise ValueError("reference target_frame must be a canonical frm- id")
        if (
            not self.target_interface.startswith("ifc-")
            or not self.target_interface[4:]
            or not self.target_interface.strip()
        ):
            raise ValueError(
                "reference target_interface must be a canonical ifc- id"
            )
        if (
            len(self.sha256) != 64
            or self.sha256 != self.sha256.lower()
            or any(character not in "0123456789abcdef" for character in self.sha256)
        ):
            raise ValueError("reference sha256 must be 64 lowercase hexadecimal characters")
        if any(
            not math.isfinite(component) or abs(component) > 1_000_000.0
            for component in self.translation_mm
        ):
            raise ValueError(
                "reference translation_mm must contain finite bounded millimeters"
            )
        if any(not math.isfinite(component) for component in self.rotation_quat_wxyz):
            raise ValueError("reference rotation_quat_wxyz must contain finite numbers")
        norm = sum(component * component for component in self.rotation_quat_wxyz) ** 0.5
        if abs(norm - 1.0) > 1e-6:
            raise ValueError(
                f"reference rotation_quat_wxyz must be a unit quaternion (|q|={norm})"
            )
        return self


class JointStackEvidence(BaseModel):
    """Persisted mechanical facts needed to validate one fastener joint.

    The numeric stack is authoritative.  Entity/interface ids are explicit
    provenance and dependency edges; callers must never reconstruct these
    safety-critical values from display strings or generated artifacts.
    """

    layers_mm: list[float]
    thread_engagement_target_mm: float
    layer_entities: list[str] = Field(default_factory=list)
    thread_target: str

    @model_validator(mode="after")
    def _positive_dimensions(self):
        if not self.layers_mm or any(value <= 0 for value in self.layers_mm):
            raise ValueError("joint stack layers_mm must contain positive dimensions")
        if self.thread_engagement_target_mm <= 0:
            raise ValueError("joint stack thread_engagement_target_mm must be positive")
        return self


class FastenerSpec(BaseModel):
    standard: str  # e.g. "ISO 7380", "DIN 912"
    thread: str  # e.g. "M2.5"
    length_mm: float
    head: Literal["cap", "button", "flat", "pan", "none"] = "cap"
    head_dia_mm: float | None = None
    head_h_mm: float | None = None
    drive: str = "hex"
    qty: int = 1
    grip_range_mm: tuple[float, float] | None = None
    joins: list[str] = Field(default_factory=list)  # component ids
    through_interfaces: list[str] = Field(default_factory=list)  # interface ids
    nut_or_thread: dict[str, Any] | None = None
    joint_stack: JointStackEvidence | None = None


class ComponentHeightEvidence(BaseModel):
    """Explicit provenance for a component body's height above its datum.

    A missing value is represented deliberately instead of being guessed.  The
    provenance/value consistency check keeps downstream clearance validation
    from accidentally treating absent evidence as a measured dimension.
    """

    height_mm: float | None = Field(default=None, gt=0)
    provenance: Literal["user", "derived", "assumed", "missing"]
    source: dict[str, Any] = Field(default_factory=dict)
    datum: str

    @field_validator("datum")
    @classmethod
    def _datum_not_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("component height datum must not be empty")
        return value

    @model_validator(mode="after")
    def _value_matches_provenance(self):
        if self.height_mm is None and self.provenance != "missing":
            raise ValueError("missing component height must use provenance='missing'")
        if self.height_mm is not None and self.provenance == "missing":
            raise ValueError("supplied component height cannot use provenance='missing'")
        return self


class Component(Entity):
    type: Literal["component"] = "component"
    name: str
    kind: Literal["reference", "generated", "fastener", "standard"]
    source: dict[str, Any] = Field(default_factory=dict)  # library key, datasheet_url...
    geometry: GeometryRef = Field(default_factory=GeometryRef)
    interfaces: list[str] = Field(default_factory=list)
    frame: str | None = None
    material: str | None = None
    mass_g: float | None = None
    fastener: FastenerSpec | None = None
    height_evidence: ComponentHeightEvidence | None = None

    @model_validator(mode="after")
    def _fastener_consistency(self):
        if self.kind == "fastener" and self.fastener is None:
            raise ValueError(f"{self.id}: kind=fastener requires fastener spec")
        return self

    def depends_on(self) -> list[str]:
        deps = list(self.interfaces)
        if self.frame:
            deps.append(self.frame)
        if self.geometry.kind == "step_ref":
            deps.extend(
                [
                    self.geometry.input_artifact,
                    self.geometry.target_frame,
                    self.geometry.target_interface,
                ]
            )
        if self.fastener:
            deps += self.fastener.through_interfaces
            if self.fastener.joint_stack:
                deps += self.fastener.joint_stack.layer_entities
                deps.append(self.fastener.joint_stack.thread_target)
        return deps


# ----------------------------------------------------------------- interfaces

InterfaceKind = Literal[
    "hole_pattern",
    "boss_pattern",
    "plane_contact",
    "slot",
    "axis",
    "thread",
    "rail_profile",
    "connector_keepout",
    "clearance_envelope",
]


class Interface(Entity):
    """Stable, named attachment contract. The ONLY legal mate target."""

    type: Literal["interface"] = "interface"
    component: str
    kind: InterfaceKind
    frame: str
    spec: dict[str, Any] = Field(default_factory=dict)
    mates_with_kinds: list[str] = Field(default_factory=list)
    stable_key: str  # "<library-key-or-spec-id>/<interface-name>" — never changes on regen

    def depends_on(self) -> list[str]:
        return [self.frame]


# ----------------------------------------------------------------- frames & transforms


class Frame(Entity):
    type: Literal["frame"] = "frame"
    name: str
    parent: str | None = None  # None only for the world frame
    transform_to_parent: str | None = None  # Transform id; None = identity
    datum_note: str = ""

    def depends_on(self) -> list[str]:
        deps = []
        if self.parent:
            deps.append(self.parent)
        if self.transform_to_parent:
            deps.append(self.transform_to_parent)
        return deps


class Transform(Entity):
    type: Literal["transform"] = "transform"
    translation_mm: Vec3 = (0.0, 0.0, 0.0)
    rotation_quat: Quat = (1.0, 0.0, 0.0, 0.0)
    derived_from: dict[str, str] | None = None  # {"mate": mate_id} when solver-owned
    solved: bool = False

    @field_validator("rotation_quat")
    @classmethod
    def _unit_quat(cls, q: Quat) -> Quat:
        n = sum(c * c for c in q) ** 0.5
        if abs(n - 1.0) > 1e-6:
            raise ValueError(f"quaternion not unit norm: {q} (|q|={n})")
        return q

    def depends_on(self) -> list[str]:
        return list(self.derived_from.values()) if self.derived_from else []


# ----------------------------------------------------------------- assembly


class ChildRef(BaseModel):
    node: str  # component or assembly_node id
    frame: str


class AssemblyNode(Entity):
    type: Literal["assembly_node"] = "assembly_node"
    name: str
    children: list[ChildRef] = Field(default_factory=list)
    mates: list[str] = Field(default_factory=list)

    def depends_on(self) -> list[str]:
        return [c.node for c in self.children] + [c.frame for c in self.children] + self.mates


MateKind = Literal[
    "plane_on_plane",
    "axis_coincident",
    "hole_pattern_align",
    "slot_slide",
    "rail_grip",
    "fixed_offset",
    "concentric",
    "fastened",
]


class MateSide(BaseModel):
    component: str
    interface: str


class Mate(Entity):
    type: Literal["mate"] = "mate"
    kind: MateKind
    a: MateSide
    b: MateSide
    params: dict[str, float] = Field(default_factory=dict)  # offset_mm, clocking_deg...
    dof_removed: int = 6
    status: Literal["unsolved", "solved", "conflict"] = "unsolved"

    def depends_on(self) -> list[str]:
        return [self.a.component, self.a.interface, self.b.component, self.b.interface]


# ----------------------------------------------------------------- generated parts


class Envelope(BaseModel):
    min: Vec3
    max: Vec3


class PartSpec(Entity):
    """Contract the CAD Generation Agent must satisfy. Agents edit THIS, not geometry."""

    type: Literal["part_spec"] = "part_spec"
    component: str
    description: str
    must_satisfy_interfaces: list[str]
    template: str | None = None  # cad_ir builder template: plate | enclosure_base | enclosure_lid
    parameters: dict[str, Any] = Field(default_factory=dict)
    envelope_bbox_mm: Envelope | None = None
    material: str | None = None
    process: Literal[
        "FDM", "SLA", "CNC", "sheet", "injection_molded", "none", "unknown"
    ] = "unknown"
    process_source: Literal[
        "explicit", "ambiguous", "unspecified", "legacy", "template"
    ] = (
        "unspecified"
    )
    process_evidence: list[str] = Field(default_factory=list)
    cad_backend: Literal["cadquery", "build123d"] = "cadquery"
    code_artifact: str | None = None
    geometry_artifact: str | None = None
    postconditions: list[str] = Field(default_factory=list)  # check names that must pass

    @model_validator(mode="after")
    def _manufacturing_process_provenance(self):
        if self.process != "unknown" and self.process_source == "unspecified":
            self.process_source = "legacy"
        if self.process == "unknown" and self.process_source == "explicit":
            raise ValueError("an explicit process source must identify a process")
        if self.process != "unknown" and self.process_source == "ambiguous":
            raise ValueError("an ambiguous process source cannot identify a process")
        return self

    def depends_on(self) -> list[str]:
        return list(self.must_satisfy_interfaces)


# ----------------------------------------------------------------- citations


class SourceCitation(Entity):
    type: Literal["source_citation"] = "source_citation"
    source: str
    quote: str = ""
    page: str | None = None
    note: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    def depends_on(self) -> list[str]:
        return [self.source] if self.source.startswith(("src-", "doc-", "art-", "ref-")) else []


# ----------------------------------------------------------------- BOM


class BOMItem(Entity):
    type: Literal["bom_item"] = "bom_item"
    component: str
    qty: float
    unit: str = "ea"
    description: str
    source_kind: Literal["buy", "print", "machine", "provided_by_user"]
    mpn: str | None = None
    vendor: str | None = None
    unit_cost_usd: float | None = None
    notes: str = ""

    def depends_on(self) -> list[str]:
        return [self.component]


# ----------------------------------------------------------------- validation


class ArtifactEvidenceRef(BaseModel):
    """Immutable byte-level support for one geometry-derived validation claim."""

    kind: Literal["artifact"] = "artifact"
    artifact: str
    artifact_kind: Literal["facts", "step", "stl", "other"]
    sha256: str
    run: str
    producer: str
    generation: str | None = None

    @field_validator("sha256")
    @classmethod
    def _full_sha256(cls, value: str) -> str:
        normalized = value.lower()
        if len(normalized) != 64 or not all(c in "0123456789abcdef" for c in normalized):
            raise ValueError("evidence sha256 must be a 64-character hexadecimal string")
        return normalized


class ValidationResult(Entity):
    type: Literal["validation_result"] = "validation_result"
    check: str
    severity: Literal["hard", "soft"]
    target: dict[str, str] = Field(default_factory=dict)  # {"component": id} etc.
    status: Literal[
        "pass",
        "fail",
        "warn",
        "skip",
        "warning",
        "not_applicable",
        "not_evaluated",
        "unsupported",
        "unavailable",
        "execution_error",
    ]
    measured: dict[str, Any] = Field(default_factory=dict)
    message: str = ""
    suggested_fix: str | None = None
    run: str | None = None
    state_version: str | None = None
    producer: str | None = None
    expected: dict[str, Any] = Field(default_factory=dict)
    tolerance: dict[str, Any] = Field(default_factory=dict)
    evidence: list[ArtifactEvidenceRef | dict[str, Any]] = Field(default_factory=list)
    requires_geometry_evidence: bool = False
    engineering_status: EngineeringStatus | None = None

    @model_validator(mode="after")
    def _canonical_status_alias(self):
        if self.engineering_status is None:
            aliases = {
                "pass": EngineeringStatus.PASS,
                "fail": EngineeringStatus.FAIL,
                "warn": EngineeringStatus.WARNING,
                "skip": EngineeringStatus.NOT_EVALUATED,
                "warning": EngineeringStatus.WARNING,
                "not_applicable": EngineeringStatus.NOT_APPLICABLE,
                "not_evaluated": EngineeringStatus.NOT_EVALUATED,
                "unsupported": EngineeringStatus.UNSUPPORTED,
                "unavailable": EngineeringStatus.UNAVAILABLE,
                "execution_error": EngineeringStatus.EXECUTION_ERROR,
            }
            object.__setattr__(self, "engineering_status", aliases[self.status])
        return self

    def depends_on(self) -> list[str]:
        return list(self.target.values())


# ----------------------------------------------------------------- runs & versions


class StageRecord(BaseModel):
    stage: str
    status: str
    model: str | None = None
    attempts: int = 1
    cost_usd: float = 0.0
    wall_s: float = 0.0
    notes: str = ""


class RunCaps(BaseModel):
    max_cost_usd: float = 25.0
    max_repair_attempts: int = 3
    max_model_calls: int = 60


class RunCheckpoint(BaseModel):
    """Immutable controller restart boundary embedded in a generation.

    A checkpoint is authoritative only when it appears inside the exact complete
    generation named by ``generation``.  Mutable events, attempt directories,
    and the API job index are deliberately not part of this contract.
    """

    schema_version: Literal[1] = 1
    phase: Literal["input_seeded", "part_validated", "parts_validated"]
    generation: str
    ordinal: int = Field(ge=0)
    part_spec_order: list[str] = Field(default_factory=list)
    completed_part_specs: list[str] = Field(default_factory=list)
    completed_attempts: dict[str, str] = Field(default_factory=dict)
    validation_results: list[str] = Field(default_factory=list)
    next_part_spec: str | None = None
    next_validation_index: int = Field(default=0, ge=0)
    resumed_from_generation: str | None = None
    resume_count: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _completed_attempts_match_parts(self):
        if len(set(self.part_spec_order)) != len(self.part_spec_order):
            raise ValueError("checkpoint part_spec_order must contain unique IDs")
        if self.completed_part_specs != self.part_spec_order[: len(self.completed_part_specs)]:
            raise ValueError("checkpoint completed parts must be an ordered prefix")
        if list(self.completed_attempts) != self.completed_part_specs:
            raise ValueError(
                "checkpoint completed_attempts keys must match completed_part_specs order"
            )
        return self


class DesignRun(Entity):
    type: Literal["design_run"] = "design_run"
    project: str
    trigger: dict[str, str] = Field(default_factory=dict)
    stages: list[StageRecord] = Field(default_factory=list)
    caps: RunCaps = Field(default_factory=RunCaps)
    totals: dict[str, float] = Field(default_factory=dict)
    result: Literal["pending", "success", "failed", "capped"] = "pending"
    artifacts: list[str] = Field(default_factory=list)
    validation_results: list[str] = Field(default_factory=list)
    final_version: str | None = None
    checkpoint: RunCheckpoint | None = None
    resume_count: int = Field(default=0, ge=0)
    resumed_from_generation: str | None = None


class Version(Entity):
    type: Literal["version"] = "version"
    parent: str | None = None
    created_at: str  # ISO 8601
    author: dict[str, str] = Field(default_factory=dict)
    message: str
    changed_entities: list[str] = Field(default_factory=list)
    state_hash: str
    state_hash_algorithm: Literal["legacy-file-v1", "canonical-json-v2"] = (
        "canonical-json-v2"
    )
    generation_ancestry: list[str] = Field(default_factory=list)


class DirtyNode(Entity):
    type: Literal["dirty_node"] = "dirty_node"
    entity: str
    reason: dict[str, Any] = Field(default_factory=dict)  # {"changed": id, "path": [...]}
    invalidates: list[str] = Field(default_factory=list)
    state_version: str | None = None
    status: Literal["pending", "processing", "resolved"] = "pending"


# ----------------------------------------------------------------- run mechanics


class Attempt(Entity):
    """One CAD generation+execution try for one part, within a run."""

    type: Literal["attempt"] = "attempt"
    run: str
    part_spec: str
    # Which occurrence this attempt staged. One part_spec may be shared by several
    # components when the same part appears more than once in an assembly, so the
    # spec alone no longer identifies where the artifacts belong. Optional because
    # attempts recorded before repeated occurrences existed carry no component.
    component: str | None = None
    index: int  # 1-based
    ir_hash: str | None = None
    ir_artifact: str | None = None
    postconditions_artifact: str | None = None
    script_artifact: str | None = None
    facts_artifact: str | None = None
    geometry_artifacts: list[str] = Field(default_factory=list)
    cad_status: str = "pending"  # CadResult.status
    hard_failures: list[str] = Field(default_factory=list)  # check names
    validation_status: Literal["pending", "validated_pass", "validated_fail"] = "pending"
    validation_results: list[str] = Field(default_factory=list)
    checkpoint_generation: str | None = None
    cost_usd: float = 0.0
    wall_s: float = 0.0

    def depends_on(self) -> list[str]:
        return [
            self.part_spec,
            *([self.ir_artifact] if self.ir_artifact is not None else []),
            *(
                [self.postconditions_artifact]
                if self.postconditions_artifact is not None
                else []
            ),
            *(
                [self.script_artifact]
                if self.script_artifact is not None
                else []
            ),
            *([self.facts_artifact] if self.facts_artifact is not None else []),
            *self.geometry_artifacts,
        ]


class RepairAction(Entity):
    """What the repair loop changed between attempts (IR/state edits, never code text)."""

    type: Literal["repair_action"] = "repair_action"
    run: str
    part_spec: str
    from_attempt: str
    kind: Literal["rebuild_from_state", "ir_patch", "state_edit"]
    detail: dict[str, Any] = Field(default_factory=dict)
    triggered_by: list[str] = Field(default_factory=list)  # validation result ids

    def depends_on(self) -> list[str]:
        return [self.part_spec, self.from_attempt]


InputArtifactKind = Literal["board_outline", "reference_step", "supporting_document"]

INPUT_ARTIFACT_SUFFIXES: dict[InputArtifactKind, frozenset[str]] = {
    "board_outline": frozenset({".csv"}),
    "reference_step": frozenset({".step", ".stp"}),
    "supporting_document": frozenset({".pdf", ".txt", ".md", ".json"}),
}


def normalize_input_artifact_kind(value: Any) -> InputArtifactKind:
    """Return the deliberately narrow v1 input kind.

    Kind spelling is transport-insensitive only for surrounding whitespace and
    case.  Near-miss aliases are rejected so callers cannot silently reinterpret
    an upload's engineering meaning.
    """
    if not isinstance(value, str):
        raise ValueError("input artifact kind must be a string")
    normalized = value.strip().casefold()
    if normalized not in INPUT_ARTIFACT_SUFFIXES:
        allowed = ", ".join(sorted(INPUT_ARTIFACT_SUFFIXES))
        raise ValueError(f"unsupported input artifact kind {value!r}; expected one of: {allowed}")
    return normalized  # type: ignore[return-value]


def validate_input_artifact_filename(kind: InputArtifactKind, path: str) -> None:
    """Validate the persisted path and the kind/suffix semantic binding."""
    if not isinstance(path, str) or not path or "\\" in path:
        raise ValueError("input artifact path must be a safe POSIX path under inputs/")
    relative = PurePosixPath(path)
    if relative.is_absolute() or len(relative.parts) != 2 or relative.parts[0] != "inputs":
        raise ValueError("input artifact path must be a safe POSIX path under inputs/")
    filename = relative.parts[1]
    if filename in {"", ".", ".."} or PurePosixPath(filename).name != filename:
        raise ValueError("input artifact path must contain one safe filename")
    suffix = PurePosixPath(filename).suffix.casefold()
    expected = INPUT_ARTIFACT_SUFFIXES[kind]
    if suffix not in expected:
        expected_text = ", ".join(sorted(expected))
        raise ValueError(
            f"input artifact kind {kind!r} requires suffix {expected_text}; got {suffix or '<none>'}"
        )


class InputArtifact(Entity):
    type: Literal["input_artifact"] = "input_artifact"
    kind: InputArtifactKind
    path: str
    sha256: str
    provenance: dict[str, Any]

    @field_validator("kind", mode="before")
    @classmethod
    def _normalize_kind(cls, value: Any) -> InputArtifactKind:
        return normalize_input_artifact_kind(value)

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, v: str) -> str:
        if len(v) != 64 or not all(c in "0123456789abcdefABCDEF" for c in v):
            raise ValueError("sha256 must be a 64-character hexadecimal string")
        return v.lower()

    @model_validator(mode="after")
    def _validate_upload_contract(self):
        validate_input_artifact_filename(self.kind, self.path)
        source = self.provenance.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ValueError("input artifact provenance.source must be a non-empty string")
        return self


class Artifact(Entity):
    type: Literal["artifact"] = "artifact"
    run: str
    kind: Literal[
        "step",
        "stl",
        "glb",
        "dxf",
        "script",
        "part_ir",
        "facts",
        "postconditions",
        "bom_csv",
        "report_md",
        "scene_json",
        "package_zip",
        "other",
    ]
    path: str  # relative to run dir
    sha256: str | None = None
    producer: str = ""  # stage or attempt id
    stale: bool = False
    size_bytes: int | None = Field(default=None, ge=0)
    source_generation: str | None = None
    producing_node: str | None = None
    input_fingerprint: str | None = None
    tool_id: str | None = None
    tool_version: str | None = None
    source_hashes: dict[str, str] = Field(default_factory=dict)
    reference_hashes: dict[str, str] = Field(default_factory=dict)
    measured_evidence_ids: list[str] = Field(default_factory=list)
    validation_policy_version: str | None = None
    verifier_version: str | None = None
    validation_status: EngineeringStatus = EngineeringStatus.NOT_EVALUATED
    reusable: bool = False

    @model_validator(mode="after")
    def _reusable_artifact_is_fully_sealed(self):
        if not self.reusable:
            return self
        required = {
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "source_generation": self.source_generation,
            "producing_node": self.producing_node,
            "input_fingerprint": self.input_fingerprint,
            "tool_id": self.tool_id,
            "tool_version": self.tool_version,
            "validation_policy_version": self.validation_policy_version,
            "verifier_version": self.verifier_version,
        }
        missing = [name for name, value in required.items() if value is None or value == ""]
        if missing:
            raise ValueError("reusable artifacts are missing sealed provenance: " + ", ".join(missing))
        if self.validation_status != EngineeringStatus.PASS:
            raise ValueError("reusable artifacts require passed validation")
        return self

    def depends_on(self) -> list[str]:
        return [self.producer] if self.producer.startswith(("att-", "spec-", "cmp-")) else []


class ExportPackage(Entity):
    type: Literal["export_package"] = "export_package"
    run: str
    path: str
    manifest_sha256: str | None = None
    contents: list[str] = Field(default_factory=list)  # artifact ids
    onshape_document_url: str | None = None

    def depends_on(self) -> list[str]:
        return list(self.contents)


class UserIteration(Entity):
    """A user's change request against an existing project state."""

    type: Literal["user_iteration"] = "user_iteration"
    project: str
    request_text: str
    edits: list[dict[str, Any]] = Field(default_factory=list)  # [{entity, field, old, new}]
    resulting_version: str | None = None
    triggered_run: str | None = None
    parent_run: str | None = None
    parent_generation: str | None = None
    classification: (
        Literal["param_only", "interface_affecting", "topology"] | None
    ) = None
    dirty_entities: list[str] = Field(default_factory=list)
    dirty_nodes: list[str] = Field(default_factory=list)
    reran_parts: list[str] = Field(default_factory=list)
    would_skip_part_specs: list[str] = Field(default_factory=list)
    reran_nodes: list[str] = Field(default_factory=list)
    reused_nodes: list[str] = Field(default_factory=list)
    reuse_provenance: dict[str, dict[str, Any]] = Field(default_factory=dict)
    invalidated_artifact_classes: list[str] = Field(default_factory=list)
    controller_generation: str | None = None


class Assumption(Entity):
    """Agent-made assumption filling a requirements gap; user-confirmable."""

    type: Literal["assumption"] = "assumption"
    text: str
    reason: str = ""
    confidence: Literal["low", "medium", "high"] = "medium"
    status: Literal["unconfirmed", "confirmed", "rejected", "superseded"] = "unconfirmed"
    affects: list[str] = Field(default_factory=list)  # entity ids
    revision: int = Field(default=1, ge=1)
    generation: str | None = None
    safe_reversible: bool = False
    default_value: Any = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    supersedes: str | None = None


class DesignBrief(Entity):
    type: Literal["design_brief"] = "design_brief"
    project: str
    text: str
    product_family: ProductFamily | None = None
    template_id: str | None = None
    legacy_metadata: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("project")
    @classmethod
    def _project_prefix(cls, v: str) -> str:
        if not v.startswith("prj-"):
            raise ValueError(f"project id must start with 'prj-': {v}")
        return v

    @field_validator("text")
    @classmethod
    def _text_not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("text must not be empty or blank")
        return v

    def depends_on(self) -> list[str]:
        return [self.project]


class ClarificationQuestion(Entity):
    """A question that blocks progress until the user clarifies intent."""

    type: Literal["clarification_question"] = "clarification_question"
    question: str
    context: dict[str, Any] = Field(default_factory=dict)
    options: list[str] = Field(default_factory=list)
    answer: str | None = None
    status: Literal["open", "answered", "dismissed"] = "open"
    related_entities: list[str] = Field(default_factory=list)
    missing_facts: list[str] = Field(default_factory=list)
    contradictory_facts: list[str] = Field(default_factory=list)
    why_needed: str = ""
    affected_tools: list[str] = Field(default_factory=list)
    accepted_units: list[str] = Field(default_factory=list)
    accepted_options: list[str] = Field(default_factory=list)
    blocking: bool = True
    safe_default: Any = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    answer_version: int = Field(default=0, ge=0)
    question_generation: str | None = None
    answer_id: str | None = None

    @model_validator(mode="after")
    def _answer_binding_is_consistent(self):
        if self.status == "answered":
            if self.answer is None:
                raise ValueError("answered clarification requires an answer")
            # v0/v1 questions stored the answer inline without a revision or
            # generation binding.  Keep them readable, but stamp them as
            # explicitly unbound so resume logic can never treat them as fresh.
            if self.answer_version < 1:
                object.__setattr__(self, "answer_version", 1)
            if self.answer_id is None:
                object.__setattr__(self, "answer_id", f"ans-legacy-{self.id.removeprefix('clq-')}")
            if self.question_generation is None:
                object.__setattr__(self, "question_generation", "legacy-unbound")
        if self.safe_default is not None and not self.provenance:
            raise ValueError("safe clarification defaults require provenance")
        return self

    def depends_on(self) -> list[str]:
        return list(self.related_entities)


# ---------------------------------------------------- bounded component planning

HARD_MAX_COMPONENT_PLANNER_EVALUATIONS = 4096


def _planner_vec3(value: Any, *, label: str) -> Vec3:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 3
        or any(
            isinstance(component, bool)
            or not isinstance(component, (int, float))
            for component in value
        )
    ):
        raise ValueError(f"{label} must contain exactly three numbers")
    result = tuple(float(component) for component in value)
    if any(not math.isfinite(component) or abs(component) > 1_000_000.0 for component in result):
        raise ValueError(f"{label} must contain finite bounded millimeters")
    return result  # type: ignore[return-value]


def _planner_quat(value: Any, *, label: str) -> Quat:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 4
        or any(
            isinstance(component, bool)
            or not isinstance(component, (int, float))
            for component in value
        )
    ):
        raise ValueError(f"{label} must contain exactly four numbers")
    result = tuple(float(component) for component in value)
    if any(not math.isfinite(component) for component in result):
        raise ValueError(f"{label} must contain finite numbers")
    norm = sum(component * component for component in result) ** 0.5
    if abs(norm - 1.0) > 1e-6:
        raise ValueError(f"{label} must be a unit quaternion")
    return result  # type: ignore[return-value]


class CatalogProvenance(BaseModel):
    """Approved, content-addressed authority for a catalog fact.

    Paths, filenames, display names, and descriptive prose are intentionally
    absent.  A catalog or geometry fact is usable only through this typed
    source identity, immutable record hash, revision, and approval mode.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_kind: Literal["user_input", "approved_library", "manufacturer_record"]
    source_id: str
    revision_id: str
    record_sha256: str
    approval: Literal["user_approved", "catalog_approved"]

    @field_validator("revision_id")
    @classmethod
    def _revision_id(cls, value: str) -> str:
        return check_prefixed_id("rev", value)

    @field_validator("record_sha256")
    @classmethod
    def _record_sha256(cls, value: str) -> str:
        normalized = value.casefold()
        if len(normalized) != 64 or any(c not in "0123456789abcdef" for c in normalized):
            raise ValueError("record_sha256 must be 64 lowercase hexadecimal characters")
        return normalized

    @model_validator(mode="after")
    def _source_identity_and_approval(self):
        prefixes = {
            "user_input": "inp",
            "approved_library": "lib",
            "manufacturer_record": "mfr",
        }
        check_prefixed_id(prefixes[self.source_kind], self.source_id)
        if self.source_kind == "user_input" and self.approval != "user_approved":
            raise ValueError("user_input provenance requires user_approved approval")
        if self.source_kind == "approved_library" and self.approval != "catalog_approved":
            raise ValueError("approved_library provenance requires catalog_approved approval")
        return self


class ApprovedGeometryBounds(BaseModel):
    """Approved axis-aligned body bounds in the candidate geometry frame."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min_mm: Vec3
    max_mm: Vec3

    @field_validator("min_mm", "max_mm", mode="before")
    @classmethod
    def _strict_bounds(cls, value: Any, info):
        return _planner_vec3(value, label=info.field_name)

    @model_validator(mode="after")
    def _positive_dimensions(self):
        if any(high <= low for low, high in zip(self.min_mm, self.max_mm, strict=True)):
            raise ValueError("approved geometry bounds must have positive dimensions")
        return self

    def dimensions_mm(self) -> Vec3:
        return tuple(
            high - low for low, high in zip(self.min_mm, self.max_mm, strict=True)
        )  # type: ignore[return-value]


class ApprovedDatum(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    kind: Literal["body_origin", "mount", "interface"]
    origin_mm: Vec3
    rotation_quat_wxyz: Quat = (1.0, 0.0, 0.0, 0.0)

    @field_validator("id")
    @classmethod
    def _datum_id(cls, value: str) -> str:
        return check_prefixed_id("dat", value)

    @field_validator("origin_mm", mode="before")
    @classmethod
    def _origin(cls, value: Any) -> Vec3:
        return _planner_vec3(value, label="datum origin_mm")

    @field_validator("rotation_quat_wxyz", mode="before")
    @classmethod
    def _rotation(cls, value: Any) -> Quat:
        return _planner_quat(value, label="datum rotation_quat_wxyz")


class ApprovedCandidateGeometry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    provenance: CatalogProvenance
    bounds: ApprovedGeometryBounds
    datums: tuple[ApprovedDatum, ...] = Field(min_length=1)
    units: Literal["mm"] = "mm"
    coordinate_convention: Literal["right-handed-z-up"] = "right-handed-z-up"
    approval: Literal["approved"] = "approved"

    @field_validator("id")
    @classmethod
    def _geometry_id(cls, value: str) -> str:
        return check_prefixed_id("geo", value)

    @model_validator(mode="after")
    def _unique_datums_and_origin(self):
        datum_ids = [datum.id for datum in self.datums]
        if len(datum_ids) != len(set(datum_ids)):
            raise ValueError("approved geometry datum IDs must be unique")
        if sum(datum.kind == "body_origin" for datum in self.datums) != 1:
            raise ValueError("approved geometry requires exactly one body_origin datum")
        return self


class InterfaceCompatibility(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: InterfaceKind
    compatibility_key: str

    @field_validator("compatibility_key")
    @classmethod
    def _compatibility_key(cls, value: str) -> str:
        return check_prefixed_id("compat", value)


class CandidateInterface(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    role: Literal["functional", "mounting"]
    compatibility: InterfaceCompatibility
    datum_id: str
    approved_orientation_ids: tuple[str, ...] = ()

    @field_validator("id")
    @classmethod
    def _interface_id(cls, value: str) -> str:
        return check_prefixed_id("cif", value)

    @field_validator("datum_id")
    @classmethod
    def _datum_id(cls, value: str) -> str:
        return check_prefixed_id("dat", value)

    @field_validator("approved_orientation_ids")
    @classmethod
    def _orientation_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for orientation_id in value:
            check_prefixed_id("ori", orientation_id)
        if len(value) != len(set(value)):
            raise ValueError("approved orientation IDs must be unique")
        return value

    @model_validator(mode="after")
    def _mounting_requires_orientations(self):
        if self.role == "mounting" and not self.approved_orientation_ids:
            raise ValueError("mounting interfaces require approved orientations")
        if self.role == "functional" and self.approved_orientation_ids:
            raise ValueError("functional interfaces cannot authorize placement orientations")
        return self


class ComponentCatalogCandidate(Entity):
    """Canonical selectable catalog component with approved mechanical facts."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["component_catalog_candidate"] = "component_catalog_candidate"
    family_key: str
    provenance: CatalogProvenance
    geometry: ApprovedCandidateGeometry
    interfaces: tuple[CandidateInterface, ...] = Field(min_length=1)
    preference_rank: int = Field(default=0, ge=0, le=1_000_000)

    @field_validator("family_key")
    @classmethod
    def _family_key(cls, value: str) -> str:
        return check_prefixed_id("fam", value)

    @model_validator(mode="after")
    def _interfaces_reference_approved_datums(self):
        interface_ids = [interface.id for interface in self.interfaces]
        if len(interface_ids) != len(set(interface_ids)):
            raise ValueError("candidate interface IDs must be unique")
        compatibility_ids = [
            (
                interface.role,
                interface.compatibility.kind,
                interface.compatibility.compatibility_key,
            )
            for interface in self.interfaces
        ]
        if len(compatibility_ids) != len(set(compatibility_ids)):
            raise ValueError("candidate interface compatibilities must be unique per role")
        datums = {datum.id: datum for datum in self.geometry.datums}
        for interface in self.interfaces:
            if interface.datum_id not in datums:
                raise ValueError(
                    f"candidate interface {interface.id} references an unknown datum"
                )
            if interface.role == "mounting" and datums[interface.datum_id].kind not in {
                "mount",
                "interface",
            }:
                raise ValueError("mounting interfaces require a mount or interface datum")
        return self


class PlacementOrientation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    rotation_quat_wxyz: Quat
    priority: int = Field(default=0, ge=0, le=1_000_000)

    @field_validator("id")
    @classmethod
    def _orientation_id(cls, value: str) -> str:
        return check_prefixed_id("ori", value)

    @field_validator("rotation_quat_wxyz", mode="before")
    @classmethod
    def _rotation(cls, value: Any) -> Quat:
        return _planner_quat(value, label="orientation rotation_quat_wxyz")


class PlacementRegion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    frame_id: str
    bounds: ApprovedGeometryBounds

    @field_validator("id")
    @classmethod
    def _region_id(cls, value: str) -> str:
        return check_prefixed_id("reg", value)

    @field_validator("frame_id")
    @classmethod
    def _frame_id(cls, value: str) -> str:
        return check_prefixed_id("frm", value)


class KeepoutConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    frame_id: str
    bounds: ApprovedGeometryBounds
    clearance_mm: float = Field(default=0.0, ge=0.0, le=1_000_000.0)

    @field_validator("id")
    @classmethod
    def _keepout_id(cls, value: str) -> str:
        return check_prefixed_id("kpt", value)

    @field_validator("frame_id")
    @classmethod
    def _frame_id(cls, value: str) -> str:
        return check_prefixed_id("frm", value)

    @field_validator("clearance_mm")
    @classmethod
    def _finite_clearance(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("keepout clearance_mm must be finite")
        return value


class ClearanceConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    region_margin_mm: Vec3 = (0.0, 0.0, 0.0)
    keepout_margin_mm: float = Field(default=0.0, ge=0.0, le=1_000_000.0)

    @field_validator("region_margin_mm", mode="before")
    @classmethod
    def _region_margin(cls, value: Any) -> Vec3:
        result = _planner_vec3(value, label="region_margin_mm")
        if any(component < 0 for component in result):
            raise ValueError("region_margin_mm cannot contain negative values")
        return result

    @field_validator("keepout_margin_mm")
    @classmethod
    def _keepout_margin(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("keepout_margin_mm must be finite")
        return value


class MountingConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    required_interface: InterfaceCompatibility
    anchor_mm: Vec3

    @field_validator("anchor_mm", mode="before")
    @classmethod
    def _anchor(cls, value: Any) -> Vec3:
        return _planner_vec3(value, label="mounting anchor_mm")


class PlacementSite(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    frame_id: str
    region_id: str
    mounting: MountingConstraint
    allowed_orientation_ids: tuple[str, ...] = Field(min_length=1)
    keepout_ids: tuple[str, ...] = ()
    priority: int = Field(default=0, ge=0, le=1_000_000)

    @field_validator("id")
    @classmethod
    def _site_id(cls, value: str) -> str:
        return check_prefixed_id("site", value)

    @field_validator("frame_id")
    @classmethod
    def _frame_id(cls, value: str) -> str:
        return check_prefixed_id("frm", value)

    @field_validator("region_id")
    @classmethod
    def _region_id(cls, value: str) -> str:
        return check_prefixed_id("reg", value)

    @field_validator("allowed_orientation_ids")
    @classmethod
    def _orientation_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for orientation_id in value:
            check_prefixed_id("ori", orientation_id)
        if len(value) != len(set(value)):
            raise ValueError("site orientation IDs must be unique")
        return value

    @field_validator("keepout_ids")
    @classmethod
    def _keepout_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for keepout_id in value:
            check_prefixed_id("kpt", keepout_id)
        if len(value) != len(set(value)):
            raise ValueError("site keepout IDs must be unique")
        return value


class DeterministicScoringPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["lexicographic-v1"] = "lexicographic-v1"
    clearance_quantization_um: Literal[1] = 1


class ComponentPlanningRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    family_key: str
    candidates: tuple[ComponentCatalogCandidate, ...] = Field(min_length=1)
    required_interfaces: tuple[InterfaceCompatibility, ...] = ()
    orientations: tuple[PlacementOrientation, ...] = Field(min_length=1)
    regions: tuple[PlacementRegion, ...] = Field(min_length=1)
    keepouts: tuple[KeepoutConstraint, ...] = ()
    sites: tuple[PlacementSite, ...] = Field(min_length=1)
    clearance: ClearanceConstraint = Field(default_factory=ClearanceConstraint)
    scoring: DeterministicScoringPolicy = Field(default_factory=DeterministicScoringPolicy)
    max_evaluations: int = Field(
        default=256,
        ge=1,
        le=HARD_MAX_COMPONENT_PLANNER_EVALUATIONS,
    )

    @field_validator("id")
    @classmethod
    def _request_id(cls, value: str) -> str:
        return check_prefixed_id("pqr", value)

    @field_validator("family_key")
    @classmethod
    def _family_key(cls, value: str) -> str:
        return check_prefixed_id("fam", value)

    @model_validator(mode="after")
    def _references_are_closed(self):
        collections = {
            "candidate": [candidate.id for candidate in self.candidates],
            "orientation": [orientation.id for orientation in self.orientations],
            "region": [region.id for region in self.regions],
            "keepout": [keepout.id for keepout in self.keepouts],
            "site": [site.id for site in self.sites],
        }
        for label, ids in collections.items():
            if len(ids) != len(set(ids)):
                raise ValueError(f"planner {label} IDs must be unique")
        required_keys = [
            (requirement.kind, requirement.compatibility_key)
            for requirement in self.required_interfaces
        ]
        if len(required_keys) != len(set(required_keys)):
            raise ValueError("required interface compatibilities must be unique")

        orientations = set(collections["orientation"])
        regions = {region.id: region for region in self.regions}
        keepouts = {keepout.id: keepout for keepout in self.keepouts}
        for site in self.sites:
            if site.region_id not in regions:
                raise ValueError(f"placement site {site.id} references an unknown region")
            if site.frame_id != regions[site.region_id].frame_id:
                raise ValueError(f"placement site {site.id} frame does not match its region")
            unknown_orientations = set(site.allowed_orientation_ids) - orientations
            if unknown_orientations:
                raise ValueError(f"placement site {site.id} references unknown orientations")
            unknown_keepouts = set(site.keepout_ids) - set(keepouts)
            if unknown_keepouts:
                raise ValueError(f"placement site {site.id} references unknown keepouts")
            if any(keepouts[item].frame_id != site.frame_id for item in site.keepout_ids):
                raise ValueError(f"placement site {site.id} keepout frame mismatch")
        return self


PlannerRejectionCode = Literal[
    "component_family_mismatch",
    "missing_required_interface",
    "mounting_interface_incompatible",
    "orientation_not_approved_for_mount",
    "outside_placement_region",
    "region_clearance_not_met",
    "keepout_overlap",
]


class PlannerRejection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: str
    site_id: str
    orientation_id: str
    codes: tuple[PlannerRejectionCode, ...] = Field(min_length=1)

    @field_validator("candidate_id")
    @classmethod
    def _candidate_id(cls, value: str) -> str:
        return check_prefixed_id("cand", value)

    @field_validator("site_id")
    @classmethod
    def _site_id(cls, value: str) -> str:
        return check_prefixed_id("site", value)

    @field_validator("orientation_id")
    @classmethod
    def _orientation_id(cls, value: str) -> str:
        return check_prefixed_id("ori", value)

    @field_validator("codes")
    @classmethod
    def _unique_codes(
        cls, value: tuple[PlannerRejectionCode, ...]
    ) -> tuple[PlannerRejectionCode, ...]:
        if len(value) != len(set(value)):
            raise ValueError("planner rejection codes must be unique")
        return value


class DeterministicPlannerScore(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_preference_rank: int = Field(ge=0)
    site_priority: int = Field(ge=0)
    orientation_priority: int = Field(ge=0)
    region_slack_um: int = Field(ge=0)

    def ordering_key(self) -> tuple[int, int, int, int]:
        return (
            self.candidate_preference_rank,
            self.site_priority,
            self.orientation_priority,
            -self.region_slack_um,
        )


class ComponentPlacementSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    candidate_id: str
    site_id: str
    orientation_id: str
    mounting_interface_id: str
    frame_id: str
    anchor_mm: Vec3
    rotation_quat_wxyz: Quat
    score: DeterministicPlannerScore
    feasibility: Literal["pre_geometry_feasible"] = "pre_geometry_feasible"
    collision_assessment: Literal["not_claimed"] = "not_claimed"
    required_next_stage: Literal[
        "generate_execute_measure_validate"
    ] = "generate_execute_measure_validate"

    @field_validator("id")
    @classmethod
    def _placement_id(cls, value: str) -> str:
        return check_prefixed_id("plc", value)

    @field_validator("candidate_id")
    @classmethod
    def _candidate_id(cls, value: str) -> str:
        return check_prefixed_id("cand", value)

    @field_validator("site_id")
    @classmethod
    def _site_id(cls, value: str) -> str:
        return check_prefixed_id("site", value)

    @field_validator("orientation_id")
    @classmethod
    def _orientation_id(cls, value: str) -> str:
        return check_prefixed_id("ori", value)

    @field_validator("mounting_interface_id")
    @classmethod
    def _mounting_interface_id(cls, value: str) -> str:
        return check_prefixed_id("cif", value)

    @field_validator("frame_id")
    @classmethod
    def _frame_id(cls, value: str) -> str:
        return check_prefixed_id("frm", value)

    @field_validator("anchor_mm", mode="before")
    @classmethod
    def _anchor(cls, value: Any) -> Vec3:
        return _planner_vec3(value, label="selection anchor_mm")

    @field_validator("rotation_quat_wxyz", mode="before")
    @classmethod
    def _rotation(cls, value: Any) -> Quat:
        return _planner_quat(value, label="selection rotation_quat_wxyz")


class ComponentPlacementPlan(Entity):
    """Bounded planner result; never a collision-free geometry claim."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["component_placement_plan"] = "component_placement_plan"
    request_id: str
    candidate_ids: tuple[str, ...]
    status: Literal["selected", "no_feasible_candidate", "search_limit_reached"]
    evaluation_limit: int = Field(ge=1, le=HARD_MAX_COMPONENT_PLANNER_EVALUATIONS)
    total_search_space: int = Field(ge=0)
    evaluated_count: int = Field(ge=0)
    feasible_evaluated_count: int = Field(ge=0)
    selection: ComponentPlacementSelection | None = None
    rejections: tuple[PlannerRejection, ...] = ()
    assurance_scope: Literal["constraint_screening_only"] = "constraint_screening_only"
    collision_assessment: Literal["not_claimed"] = "not_claimed"
    required_next_stage: Literal[
        "generate_execute_measure_validate"
    ] = "generate_execute_measure_validate"

    @field_validator("request_id")
    @classmethod
    def _request_id(cls, value: str) -> str:
        return check_prefixed_id("pqr", value)

    @field_validator("candidate_ids")
    @classmethod
    def _candidate_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for candidate_id in value:
            check_prefixed_id("cand", candidate_id)
        if not value or len(value) != len(set(value)):
            raise ValueError("plan candidate IDs must be non-empty and unique")
        return value

    @model_validator(mode="after")
    def _status_is_honest(self):
        if self.evaluated_count > self.evaluation_limit:
            raise ValueError("planner evaluated_count exceeds the hard request limit")
        if self.feasible_evaluated_count > self.evaluated_count:
            raise ValueError("feasible_evaluated_count exceeds evaluated_count")
        if self.status == "selected":
            if self.selection is None or self.evaluated_count != self.total_search_space:
                raise ValueError("selected plans require a complete bounded search")
            if self.feasible_evaluated_count < 1:
                raise ValueError("selected plans require a feasible evaluated placement")
        elif self.selection is not None:
            raise ValueError("non-selected plans cannot contain a placement selection")
        if self.status == "no_feasible_candidate":
            if self.evaluated_count != self.total_search_space:
                raise ValueError("no-feasible plans require a complete bounded search")
            if self.feasible_evaluated_count != 0:
                raise ValueError("no-feasible plans cannot hide feasible placements")
        if self.status == "search_limit_reached" and not (
            self.evaluated_count == self.evaluation_limit < self.total_search_space
        ):
            raise ValueError("search-limit plans require a truncated search at the limit")
        return self

    def depends_on(self) -> list[str]:
        return list(self.candidate_ids)


# ----------------------------------------------------------------- project


class Project(Entity):
    type: Literal["project"] = "project"
    title: str
    created_at: str
    job_class: str = "mechanical_design"
    requirements: list[str] = Field(default_factory=list)
    components: list[str] = Field(default_factory=list)
    assembly_root: str | None = None
    runs: list[str] = Field(default_factory=list)
    head_version: str | None = None


ENTITY_TYPES: dict[str, type[Entity]] = {
    "project": Project,
    "requirement": Requirement,
    "component": Component,
    "interface": Interface,
    "frame": Frame,
    "transform": Transform,
    "assembly_node": AssemblyNode,
    "mate": Mate,
    "part_spec": PartSpec,
    "source_citation": SourceCitation,
    "bom_item": BOMItem,
    "validation_result": ValidationResult,
    "design_run": DesignRun,
    "version": Version,
    "dirty_node": DirtyNode,
    "attempt": Attempt,
    "repair_action": RepairAction,
    "input_artifact": InputArtifact,
    "artifact": Artifact,
    "export_package": ExportPackage,
    "user_iteration": UserIteration,
    "assumption": Assumption,
    "design_brief": DesignBrief,
    "clarification_question": ClarificationQuestion,
    "component_catalog_candidate": ComponentCatalogCandidate,
    "component_placement_plan": ComponentPlacementPlan,
}

# Imported only after ``Entity`` and all legacy classes exist.  This preserves
# the stable ``design_state.models`` import path while keeping the universal
# decision records in a focused module.
from .engineering import ENGINEERING_ENTITY_TYPES  # noqa: E402

ENTITY_TYPES.update(ENGINEERING_ENTITY_TYPES)

# The generated universal contract is imported last because it builds on the
# stable Entity base while registering one durable aggregate document.
from .universal import UNIVERSAL_ENTITY_TYPES  # noqa: E402

ENTITY_TYPES.update(UNIVERSAL_ENTITY_TYPES)


def parse_entity(data: dict[str, Any]) -> Entity:
    from .migrate import migrate_entity

    migrated = migrate_entity(data)
    cls = ENTITY_TYPES[migrated["type"]]
    return cls.model_validate(migrated)
