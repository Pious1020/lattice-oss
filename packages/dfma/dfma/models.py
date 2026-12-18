"""Input and output contracts for the DFM/DFA rules service."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Sequence


class Status(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    WARNING = "warning"
    NOT_APPLICABLE = "not_applicable"
    NOT_EVALUATED = "not_evaluated"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    EXECUTION_ERROR = "execution_error"


class FindingClassification(str, Enum):
    DETERMINISTIC = "deterministic"
    MEASUREMENT_BACKED = "measurement_backed"
    HEURISTIC = "heuristic"
    HUMAN_PROCESS_EVIDENCE_REQUIRED = "human_process_evidence_required"


@dataclass(frozen=True)
class MaterialInput:
    name: str
    standard: bool | None = None
    recyclable: bool | None = None
    density_kg_m3: float | None = None
    unit_cost: float | None = None
    evidence_ref: str | None = None


@dataclass(frozen=True)
class ProcessInput:
    name: str
    capability_tolerance: float | None = None
    setup_cost: float | None = None
    unit_cost: float | None = None
    near_net_shape: bool | None = None
    automation_suitable: bool | None = None
    standard: bool | None = None
    evidence_ref: str | None = None


@dataclass(frozen=True)
class ToleranceInput:
    feature: str
    nominal: float | None = None
    plus: float | None = None
    minus: float | None = None
    functional_min: float | None = None
    functional_max: float | None = None
    capability: float | None = None
    evidence_ref: str | None = None

    @property
    def width(self) -> float | None:
        if self.plus is None or self.minus is None:
            return None
        return float(self.plus) + float(self.minus)


@dataclass(frozen=True)
class ToleranceStackInput:
    name: str
    members: tuple[float, ...] = ()
    required_min: float | None = None
    required_max: float | None = None
    worst_case: bool = True
    evidence_ref: str | None = None

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ToleranceStackInput":
        members = value.get("members", value.get("tolerances", ()))
        return cls(
            name=str(value.get("name", "tolerance_stack")),
            members=tuple(float(v) for v in members),
            required_min=value.get("required_min"),
            required_max=value.get("required_max"),
            worst_case=bool(value.get("worst_case", True)),
            evidence_ref=value.get("evidence_ref"),
        )


@dataclass(frozen=True)
class PartInput:
    id: str
    name: str = ""
    material: str | None = None
    material_standard: bool | None = None
    geometry: str | None = None
    process: str | None = None
    process_capability_tolerance: float | None = None
    volume: float | None = None
    unit_cost: float | None = None
    quantity: int = 1
    function: str | None = None
    tolerance: ToleranceInput | None = None
    standard_part: bool | None = None
    standard_hardware: bool | None = None
    is_fastener: bool | None = None
    fastener_type: str | None = None
    thread_designation: str | None = None
    thread_engagement_mm: float | None = None
    bolt_yield_strength_mpa: float | None = None
    mating_material_shear_strength_mpa: float | None = None
    relative_motion_required: bool | None = None
    fundamentally_different_material_required: bool | None = None
    separate_for_assembly_or_service: bool | None = None
    multifunctional: bool | None = None
    near_net_shape: bool | None = None
    self_locating: bool | None = None
    lead_in_chamfer: bool | None = None
    access_visibility: bool | None = None
    gravity_assisted: bool | None = None
    single_axis_assembly: bool | None = None
    mistake_proofed: bool | None = None
    symmetric: bool | None = None
    emphasized_asymmetry: bool | None = None
    nests_or_tangles: bool | None = None
    sharp_edges: bool | None = None
    mass_kg: float | None = None
    worker_safe: bool | None = None
    connector_type: str | None = None
    connector_evidence_ref: str | None = None
    flex_interconnect: bool | None = None
    modular: bool | None = None
    serviceable: bool | None = None
    disassemblable: bool | None = None
    repairable: bool | None = None
    gripper_suitable: bool | None = None
    fixture_suitable: bool | None = None
    attributes: Mapping[str, Any] = field(default_factory=dict)
    evidence_ref: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.quantity, bool) or self.quantity < 1:
            raise ValueError("part quantity must be a positive integer")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any], index: int = 0) -> "PartInput":
        data = dict(value)
        data.setdefault("id", data.get("part_id", f"part-{index + 1}"))
        tol = data.get("tolerance")
        if isinstance(tol, Mapping):
            data["tolerance"] = ToleranceInput(**tol)
        known = {f.name for f in cls.__dataclass_fields__.values()}
        extras = {k: data.pop(k) for k in list(data) if k not in known}
        attrs = dict(data.pop("attributes", {}) or {})
        attrs.update(extras)
        data["attributes"] = attrs
        return cls(**data)


@dataclass(frozen=True)
class OperationInput:
    name: str
    part_id: str | None = None
    handling_time_s: float | None = None
    insertion_time_s: float | None = None
    positive_time_evidence: bool = False
    time_evidence_ref: str | None = None
    axis: str | None = None
    human_evidence: bool | None = None
    attributes: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any], index: int = 0) -> "OperationInput":
        data = dict(value)
        data.setdefault("name", f"operation-{index + 1}")
        known = {f.name for f in cls.__dataclass_fields__.values()}
        extras = {k: data.pop(k) for k in list(data) if k not in known}
        attrs = dict(data.pop("attributes", {}) or {})
        attrs.update(extras)
        data["attributes"] = attrs
        return cls(**data)


@dataclass(frozen=True)
class DesignInput:
    parts: tuple[PartInput, ...] = ()
    operations: tuple[OperationInput, ...] = ()
    tolerance_stacks: tuple[ToleranceStackInput, ...] = ()
    materials: tuple[MaterialInput, ...] = ()
    processes: tuple[ProcessInput, ...] = ()
    target_volume: float | None = None
    target_cost: float | None = None
    theoretical_min_part_count: int | None = None
    theoretical_min_part_count_evidence_ref: str | None = None
    manual_efficiency_min: float | None = None
    max_part_types: int | None = None
    handling_mass_limit_kg: float | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "DesignInput":
        return cls(
            parts=tuple(p if isinstance(p, PartInput) else PartInput.from_mapping(p, i) for i, p in enumerate(value.get("parts", ()))),
            operations=tuple(o if isinstance(o, OperationInput) else OperationInput.from_mapping(o, i) for i, o in enumerate(value.get("operations", ()))),
            tolerance_stacks=tuple(s if isinstance(s, ToleranceStackInput) else ToleranceStackInput.from_mapping(s) for s in value.get("tolerance_stacks", ())),
            materials=tuple(m if isinstance(m, MaterialInput) else MaterialInput(**m) for m in value.get("materials", ())),
            processes=tuple(p if isinstance(p, ProcessInput) else ProcessInput(**p) for p in value.get("processes", ())),
            target_volume=value.get("target_volume"), target_cost=value.get("target_cost"),
            theoretical_min_part_count=value.get("theoretical_min_part_count"),
            theoretical_min_part_count_evidence_ref=value.get(
                "theoretical_min_part_count_evidence_ref"
            ),
            manual_efficiency_min=value.get("manual_efficiency_min"),
            max_part_types=value.get("max_part_types"),
            handling_mass_limit_kg=value.get("handling_mass_limit_kg"),
            metadata=value.get("metadata", {}),
        )


@dataclass(frozen=True)
class Finding:
    rule_id: str
    title: str
    status: Status
    classification: FindingClassification
    message: str
    evidence: Mapping[str, Any] = field(default_factory=dict)
    source_pages: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if self.status == Status.PASS and not self.evidence:
            raise ValueError("pass findings require explicit evidence")

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "title": self.title,
            "status": self.status.value,
            "classification": self.classification.value,
            "message": self.message,
            "evidence": dict(self.evidence),
            "source_pages": list(self.source_pages),
        }


@dataclass(frozen=True)
class EvaluationResult:
    status: Status
    findings: tuple[Finding, ...]
    theoretical_min_part_count: int | None = None
    manual_efficiency: float | None = None
    summary: Mapping[str, Any] = field(default_factory=dict)

    def by_rule(self, rule_id: str) -> Finding | None:
        return next((f for f in self.findings if f.rule_id == rule_id), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "findings": [f.to_dict() for f in self.findings],
            "theoretical_min_part_count": self.theoretical_min_part_count,
            "manual_efficiency": self.manual_efficiency,
            "summary": dict(self.summary),
        }


def coerce_design(value: DesignInput | Mapping[str, Any]) -> DesignInput:
    return value if isinstance(value, DesignInput) else DesignInput.from_mapping(value)


def as_tuple(value: Sequence[Any] | None) -> tuple[Any, ...]:
    return tuple(value or ())
