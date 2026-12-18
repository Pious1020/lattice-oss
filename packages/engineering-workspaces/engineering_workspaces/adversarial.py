"""Deterministic compositional fixtures for provider-free workbench acceptance.

The corpus deliberately describes anonymous mechanical compositions rather
than named products.  Each case combines geometry, interfaces, manufacturing,
verification, and optional plugin needs from a stable seed.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, Mapping, Sequence


def _hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


class BaseSolidKind(StrEnum):
    PRISMATIC = "prismatic"
    REVOLVED = "revolved"
    SWEPT = "swept"
    LOFTED = "lofted"


class FeatureKind(StrEnum):
    SHELL = "shell"
    RIB = "rib"
    DRAFT = "draft"
    FILLET = "fillet"
    CHAMFER = "chamfer"
    PATTERN = "pattern"
    MIRROR = "mirror"
    HOLE = "hole"
    SLOT = "slot"
    THREAD = "thread"
    GROOVE = "groove"


class ManufacturingKind(StrEnum):
    MACHINING = "machining"
    SHEET_METAL = "sheet_metal"
    ADDITIVE = "additive"
    CASTING = "casting"
    WELDED_FABRICATION = "welded_fabrication"


class InterfaceKind(StrEnum):
    PLANAR_MATE = "planar_mate"
    CYLINDRICAL_MATE = "cylindrical_mate"
    SLIDING_MATE = "sliding_mate"
    REVOLUTE_MATE = "revolute_mate"


class RequirementDomain(StrEnum):
    GEOMETRY = "geometry"
    DIMENSIONAL = "dimensional"
    ASSEMBLY = "assembly"
    MATERIAL = "material"
    MANUFACTURING = "manufacturing"
    ANALYSIS = "analysis"
    VISUAL = "visual"
    PROVENANCE = "provenance"
    PLUGIN = "plugin"


class EvidenceKind(StrEnum):
    CANONICAL_GEOMETRY = "canonical_geometry"
    MEASUREMENT_REPORT = "measurement_report"
    ASSEMBLY_REPORT = "assembly_report"
    MATERIAL_REPORT = "material_report"
    MANUFACTURING_REPORT = "manufacturing_report"
    SOLVER_REPORT = "solver_report"
    VIEWPORT_CAPTURE = "viewport_capture"
    IMPORT_PROVENANCE = "import_provenance"
    PLUGIN_ACCEPTANCE = "plugin_acceptance"


class FailureKind(StrEnum):
    INVALID_SOURCE = "invalid_source"
    WRONG_OUTPUT_SCHEMA = "wrong_output_schema"
    STALE_PATCH_BASE = "stale_patch_base"
    SOURCE_POLICY = "source_policy"
    REPOSITORY_WRITE = "repository_write"
    NETWORK_ATTEMPT = "network_attempt"
    SUBPROCESS_ATTEMPT = "subprocess_attempt"
    INFINITE_LOOP = "infinite_loop"
    TIMEOUT = "timeout"
    MEMORY_OVERUSE = "memory_overuse"
    EXCESSIVE_OUTPUT = "excessive_output"
    KERNEL_EXCEPTION = "kernel_exception"
    EMPTY_GEOMETRY = "empty_geometry"
    WRONG_BODY_COUNT = "wrong_body_count"
    WRONG_DIMENSION = "wrong_dimension"
    WRONG_UNITS = "wrong_units"
    VISUAL_OMISSION = "visual_omission"
    MISSING_MATE = "missing_mate"
    INSUFFICIENT_CLEARANCE = "insufficient_clearance"
    ASSEMBLY_COLLISION = "assembly_collision"
    MANUFACTURING_RULE = "manufacturing_rule"
    PLUGIN_FAILURE = "plugin_failure"
    PLUGIN_POLICY_REJECTION = "plugin_policy_rejection"
    SOLVER_NON_CONVERGENCE = "solver_non_convergence"
    MISSING_EVIDENCE = "missing_evidence"
    NONDETERMINISTIC_ARTIFACT = "nondeterministic_artifact"
    PROVIDER_INTERRUPTION = "provider_interruption"
    APPLICATION_RESTART = "application_restart"
    CORRUPTED_CHECKPOINT = "corrupted_checkpoint"
    STALE_CACHE = "stale_cache"


class FaultBoundary(StrEnum):
    AUTHORING_SCHEMA = "authoring_schema"
    PATCH_APPLICATION = "patch_application"
    SOURCE_POLICY = "source_policy"
    CONTAINED_EXECUTION = "contained_execution"
    GEOMETRY_VALIDATION = "geometry_validation"
    ASSEMBLY_VALIDATION = "assembly_validation"
    EXECUTION_CHECKPOINT = "execution_checkpoint"
    CACHE_BINDING = "cache_binding"
    PLUGIN_POLICY = "plugin_policy"


class ScenarioStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


_EVIDENCE_BY_DOMAIN = {
    RequirementDomain.GEOMETRY: EvidenceKind.CANONICAL_GEOMETRY,
    RequirementDomain.DIMENSIONAL: EvidenceKind.MEASUREMENT_REPORT,
    RequirementDomain.ASSEMBLY: EvidenceKind.ASSEMBLY_REPORT,
    RequirementDomain.MATERIAL: EvidenceKind.MATERIAL_REPORT,
    RequirementDomain.MANUFACTURING: EvidenceKind.MANUFACTURING_REPORT,
    RequirementDomain.ANALYSIS: EvidenceKind.SOLVER_REPORT,
    RequirementDomain.VISUAL: EvidenceKind.VIEWPORT_CAPTURE,
    RequirementDomain.PROVENANCE: EvidenceKind.IMPORT_PROVENANCE,
    RequirementDomain.PLUGIN: EvidenceKind.PLUGIN_ACCEPTANCE,
}


_UNIT_TO_MM = {
    "mm": 1.0,
    "cm": 10.0,
    "in": 25.4,
}


def _require_sha256(value: str, *, field_name: str) -> None:
    if (
        len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{field_name} must be a lowercase SHA-256 digest")


def _require_finite(value: float, *, field_name: str) -> None:
    if isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"{field_name} must be finite")


@dataclass(frozen=True, slots=True)
class AssemblyComponent:
    body_id: str
    parent_body_id: str | None
    transform_mm: tuple[float, float, float]

    def __post_init__(self) -> None:
        if not self.body_id:
            raise ValueError("assembly component body ID must be non-empty")
        if self.parent_body_id == self.body_id:
            raise ValueError("assembly component cannot parent itself")
        if len(self.transform_mm) != 3:
            raise ValueError("assembly transform must contain three coordinates")
        for coordinate in self.transform_mm:
            _require_finite(coordinate, field_name="assembly transform coordinate")


@dataclass(frozen=True, slots=True)
class InterfaceConstraint:
    interface_id: str
    kind: InterfaceKind
    body_a: str
    body_b: str
    clearance_mm: float
    tolerance_mm: float
    orientation_degrees: float

    def __post_init__(self) -> None:
        if not self.interface_id:
            raise ValueError("interface ID must be non-empty")
        if self.body_a == self.body_b:
            raise ValueError("an interface must connect two different bodies")
        _require_finite(self.clearance_mm, field_name="interface clearance")
        _require_finite(self.tolerance_mm, field_name="interface tolerance")
        _require_finite(
            self.orientation_degrees,
            field_name="interface orientation",
        )
        if self.clearance_mm < 0.0:
            raise ValueError("interface clearance cannot be negative")
        if self.tolerance_mm <= 0.0:
            raise ValueError("interface tolerance must be positive")


@dataclass(frozen=True, slots=True)
class MaterialProperties:
    family: str
    density_kg_per_mm3: float
    elastic_modulus_mpa: float
    yield_strength_mpa: float

    def __post_init__(self) -> None:
        if not self.family:
            raise ValueError("material family must be non-empty")
        for name, value in (
            ("material density", self.density_kg_per_mm3),
            ("elastic modulus", self.elastic_modulus_mpa),
            ("yield strength", self.yield_strength_mpa),
        ):
            _require_finite(value, field_name=name)
            if value <= 0.0:
                raise ValueError(f"{name} must be positive")


@dataclass(frozen=True, slots=True)
class LoadCase:
    load_id: str
    body_id: str
    magnitude: float
    unit: str
    direction: tuple[float, float, float]

    def __post_init__(self) -> None:
        if not self.load_id or not self.body_id:
            raise ValueError("load and body IDs must be non-empty")
        _require_finite(self.magnitude, field_name="load magnitude")
        if self.magnitude <= 0.0:
            raise ValueError("load magnitude must be positive")
        if self.unit not in {"N", "N_mm", "MPa"}:
            raise ValueError("load unit is unsupported")
        if len(self.direction) != 3 or not any(self.direction):
            raise ValueError("load direction must be a non-zero three-vector")
        for coordinate in self.direction:
            _require_finite(coordinate, field_name="load direction coordinate")


@dataclass(frozen=True, slots=True)
class ImportedReference:
    reference_id: str
    content_sha256: str
    provenance_sha256: str
    affected_module_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.reference_id:
            raise ValueError("imported reference ID must be non-empty")
        _require_sha256(self.content_sha256, field_name="import content hash")
        _require_sha256(
            self.provenance_sha256,
            field_name="import provenance hash",
        )
        if not self.affected_module_ids:
            raise ValueError("imported reference must affect at least one module")


@dataclass(frozen=True, slots=True)
class VisualRequirement:
    view_id: str
    camera_direction: tuple[float, float, float]
    visible_body_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.view_id:
            raise ValueError("visual requirement ID must be non-empty")
        if len(self.camera_direction) != 3 or not any(self.camera_direction):
            raise ValueError("camera direction must be a non-zero three-vector")
        for coordinate in self.camera_direction:
            _require_finite(coordinate, field_name="camera direction coordinate")
        if not self.visible_body_ids:
            raise ValueError("visual requirement must name visible bodies")


@dataclass(frozen=True, slots=True)
class ManufacturingRule:
    rule_id: str
    value: float
    unit: str

    def __post_init__(self) -> None:
        if not self.rule_id or not self.unit:
            raise ValueError("manufacturing rule ID and unit must be non-empty")
        _require_finite(self.value, field_name="manufacturing rule value")
        if self.value <= 0.0:
            raise ValueError("manufacturing rule value must be positive")


@dataclass(frozen=True, slots=True)
class ResourceBudget:
    max_model_calls: int = 16
    max_repair_attempts: int = 6
    max_execution_steps: int = 64
    max_artifact_bytes: int = 16_384

    def __post_init__(self) -> None:
        values = (
            self.max_model_calls,
            self.max_repair_attempts,
            self.max_execution_steps,
            self.max_artifact_bytes,
        )
        if any(
            not isinstance(value, int)
            or isinstance(value, bool)
            or value < 0
            for value in values
        ):
            raise ValueError("resource budget values must be non-negative integers")
        if self.max_execution_steps > 512 or self.max_artifact_bytes > 10_000_000:
            raise ValueError("resource budget is outside the corpus bound")


@dataclass(frozen=True, slots=True)
class RequirementContract:
    requirement_id: str
    domain: RequirementDomain
    evidence_kind: EvidenceKind
    input_hash: str
    dependency_node_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.requirement_id:
            raise ValueError("requirement ID must be non-empty")
        if self.evidence_kind is not _EVIDENCE_BY_DOMAIN[self.domain]:
            raise ValueError("requirement evidence kind does not match its domain")
        _require_sha256(self.input_hash, field_name="requirement input hash")
        if not self.dependency_node_ids:
            raise ValueError("requirement must have execution dependencies")


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    requirement_id: str
    kind: EvidenceKind
    input_hash: str
    succeeded: bool = True


@dataclass(frozen=True, slots=True)
class PublicationAssessment:
    allowed: bool
    statuses: tuple[tuple[str, str], ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProviderFreeFaultCase:
    """One deterministic payload routed through a real host boundary in tests."""

    case_id: str
    kind: FailureKind
    boundary: FaultBoundary
    payload: str
    expected_failure: str
    publication_forbidden: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.kind, FailureKind):
            raise ValueError("fault case kind must be a FailureKind")
        if not isinstance(self.boundary, FaultBoundary):
            raise ValueError("fault case boundary must be a FaultBoundary")
        for field_name, value in (
            ("case_id", self.case_id),
            ("payload", self.payload),
            ("expected_failure", self.expected_failure),
        ):
            if not isinstance(value, str) or not value or "\x00" in value:
                raise ValueError(f"fault case {field_name} must be bounded text")
            if len(value.encode("utf-8")) > 2 * 1024 * 1024:
                raise ValueError(f"fault case {field_name} exceeds its byte bound")
        if not isinstance(self.publication_forbidden, bool):
            raise ValueError("publication_forbidden must be a boolean")


@dataclass(frozen=True, slots=True)
class CompositionParameter:
    parameter_id: str
    value: float
    unit: str
    minimum_mm: float
    maximum_mm: float
    affected_module_ids: tuple[str, ...]
    tolerance_mm: float = 0.05

    @property
    def canonical_mm(self) -> float:
        if self.unit not in _UNIT_TO_MM:
            raise ValueError(f"unsupported corpus unit {self.unit!r}")
        value = self.value * _UNIT_TO_MM[self.unit]
        _require_finite(value, field_name=self.parameter_id)
        if not self.minimum_mm <= value <= self.maximum_mm:
            raise ValueError(f"{self.parameter_id} is outside its declared range")
        _require_finite(
            self.tolerance_mm,
            field_name=f"{self.parameter_id} tolerance",
        )
        if self.tolerance_mm <= 0.0:
            raise ValueError(f"{self.parameter_id} tolerance must be positive")
        return value


@dataclass(frozen=True, slots=True)
class CompositionSpec:
    composition_id: str
    base_solids: tuple[BaseSolidKind, ...]
    body_ids: tuple[str, ...]
    features: tuple[FeatureKind, ...]
    parameters: tuple[CompositionParameter, ...]
    assembly_depth: int
    interfaces: tuple[InterfaceKind, ...]
    manufacturing: ManufacturingKind
    material_family: str
    required_checks: tuple[str, ...]
    display_unit: str
    required_plugin_capability: str | None = None
    assembly_components: tuple[AssemblyComponent, ...] = ()
    interface_constraints: tuple[InterfaceConstraint, ...] = ()
    manufacturing_rules: tuple[ManufacturingRule, ...] = ()
    material_properties: MaterialProperties | None = None
    load_cases: tuple[LoadCase, ...] = ()
    calculation_kinds: tuple[str, ...] = ()
    imported_references: tuple[ImportedReference, ...] = ()
    visual_requirements: tuple[VisualRequirement, ...] = ()
    plugin_content_sha256: str | None = None
    resource_budget: ResourceBudget = ResourceBudget()

    def __post_init__(self) -> None:
        if not 1 <= len(self.base_solids) <= len(self.body_ids):
            raise ValueError("composition requires one base solid per represented body")
        if not 1 <= self.assembly_depth <= 4:
            raise ValueError("assembly depth is outside the corpus bound")
        if len(self.body_ids) != len(set(self.body_ids)):
            raise ValueError("composition body IDs must be unique")
        if self.display_unit not in _UNIT_TO_MM:
            raise ValueError("display unit is unsupported")
        for parameter in self.parameters:
            parameter.canonical_mm
            if not parameter.affected_module_ids:
                raise ValueError("parameters must affect at least one module")
            self._require_known_bodies(
                parameter.affected_module_ids,
                subject=parameter.parameter_id,
            )
        if len(self.assembly_components) != len(
            {component.body_id for component in self.assembly_components}
        ):
            raise ValueError("assembly component body IDs must be unique")
        if self.assembly_components:
            component_ids = tuple(
                component.body_id for component in self.assembly_components
            )
            if set(component_ids) != set(self.body_ids):
                raise ValueError("assembly hierarchy must represent every body exactly once")
            self._validate_assembly_hierarchy()
        for constraint in self.interface_constraints:
            self._require_known_bodies(
                (constraint.body_a, constraint.body_b),
                subject=constraint.interface_id,
            )
        for load_case in self.load_cases:
            self._require_known_bodies(
                (load_case.body_id,),
                subject=load_case.load_id,
            )
        for reference in self.imported_references:
            self._require_known_bodies(
                reference.affected_module_ids,
                subject=reference.reference_id,
            )
        for visual_requirement in self.visual_requirements:
            self._require_known_bodies(
                visual_requirement.visible_body_ids,
                subject=visual_requirement.view_id,
            )
        if self.material_properties is not None:
            if self.material_properties.family != self.material_family:
                raise ValueError("material properties must match material family")
        if (
            self.required_plugin_capability is None
            and self.plugin_content_sha256 is not None
        ):
            raise ValueError("plugin content hash requires a plugin capability")
        if self.plugin_content_sha256 is not None:
            _require_sha256(
                self.plugin_content_sha256,
                field_name="plugin content hash",
            )

    def _require_known_bodies(
        self,
        body_ids: Sequence[str],
        *,
        subject: str,
    ) -> None:
        unknown = sorted(set(body_ids).difference(self.body_ids))
        if unknown:
            raise ValueError(f"{subject} references unknown bodies: {unknown}")

    def _validate_assembly_hierarchy(self) -> None:
        parents = {
            component.body_id: component.parent_body_id
            for component in self.assembly_components
        }
        roots = tuple(
            body_id for body_id, parent_id in parents.items() if parent_id is None
        )
        if not roots:
            raise ValueError("assembly hierarchy requires at least one root")
        for body_id, parent_id in parents.items():
            if parent_id is not None and parent_id not in parents:
                raise ValueError(f"{body_id} has an unknown assembly parent")
            visited: set[str] = set()
            cursor: str | None = body_id
            while cursor is not None:
                if cursor in visited:
                    raise ValueError("assembly hierarchy contains a cycle")
                visited.add(cursor)
                cursor = parents[cursor]
        if self.actual_assembly_depth() != self.assembly_depth:
            raise ValueError("declared assembly depth does not match hierarchy")

    def actual_assembly_depth(self) -> int:
        if not self.assembly_components:
            return self.assembly_depth
        parents = {
            component.body_id: component.parent_body_id
            for component in self.assembly_components
        }
        maximum = 0
        for body_id in parents:
            depth = 1
            cursor = parents[body_id]
            while cursor is not None:
                depth += 1
                cursor = parents[cursor]
            maximum = max(maximum, depth)
        return maximum

    def geometry_input_hash(self) -> str:
        """Hash physical inputs while excluding presentation-only unit choices."""

        return _hash(
            {
                "base_solids": [item.value for item in self.base_solids],
                "body_ids": list(self.body_ids),
                "features": [item.value for item in self.features],
                "parameters_mm": {
                    item.parameter_id: item.canonical_mm
                    for item in sorted(
                        self.parameters,
                        key=lambda parameter: parameter.parameter_id,
                    )
                },
                "import_content": {
                    item.reference_id: item.content_sha256
                    for item in sorted(
                        self.imported_references,
                        key=lambda reference: reference.reference_id,
                    )
                },
            }
        )

    def module_input_hashes(self) -> dict[str, str]:
        values: dict[str, dict[str, float]] = {
            module_id: {} for module_id in self.body_ids
        }
        for parameter in self.parameters:
            for module_id in parameter.affected_module_ids:
                if module_id in values:
                    values[module_id][parameter.parameter_id] = parameter.canonical_mm
        imports: dict[str, dict[str, str]] = {
            module_id: {} for module_id in self.body_ids
        }
        for reference in self.imported_references:
            for module_id in reference.affected_module_ids:
                imports[module_id][reference.reference_id] = reference.content_sha256
        return {
            module_id: _hash(
                {
                    "body_id": module_id,
                    "parameters_mm": dict(sorted(parameters.items())),
                    "import_content": dict(sorted(imports[module_id].items())),
                }
            )
            for module_id, parameters in values.items()
        }

    def dimensional_input_hash(self) -> str:
        return _hash(
            {
                "geometry_input_hash": self.geometry_input_hash(),
                "tolerances_mm": {
                    item.parameter_id: item.tolerance_mm
                    for item in sorted(
                        self.parameters,
                        key=lambda parameter: parameter.parameter_id,
                    )
                },
            }
        )

    def assembly_input_hash(self) -> str:
        return _hash(
            {
                "geometry_input_hash": self.geometry_input_hash(),
                "components": [
                    {
                        "body_id": component.body_id,
                        "parent_body_id": component.parent_body_id,
                        "transform_mm": list(component.transform_mm),
                    }
                    for component in sorted(
                        self.assembly_components,
                        key=lambda item: item.body_id,
                    )
                ],
                "interfaces": [
                    {
                        "body_a": constraint.body_a,
                        "body_b": constraint.body_b,
                        "clearance_mm": constraint.clearance_mm,
                        "interface_id": constraint.interface_id,
                        "kind": constraint.kind.value,
                        "orientation_degrees": constraint.orientation_degrees,
                        "tolerance_mm": constraint.tolerance_mm,
                    }
                    for constraint in sorted(
                        self.interface_constraints,
                        key=lambda item: item.interface_id,
                    )
                ],
            }
        )

    def material_input_hash(self) -> str:
        properties = self.material_properties
        return _hash(
            {
                "family": self.material_family,
                "properties": (
                    None
                    if properties is None
                    else {
                        "density_kg_per_mm3": properties.density_kg_per_mm3,
                        "elastic_modulus_mpa": properties.elastic_modulus_mpa,
                        "yield_strength_mpa": properties.yield_strength_mpa,
                    }
                ),
            }
        )

    def manufacturing_input_hash(self) -> str:
        return _hash(
            {
                "geometry_input_hash": self.geometry_input_hash(),
                "manufacturing": self.manufacturing.value,
                "rules": [
                    {
                        "rule_id": rule.rule_id,
                        "unit": rule.unit,
                        "value": rule.value,
                    }
                    for rule in sorted(
                        self.manufacturing_rules,
                        key=lambda item: item.rule_id,
                    )
                ],
            }
        )

    def analysis_input_hash(self) -> str:
        return _hash(
            {
                "assembly_input_hash": self.assembly_input_hash(),
                "calculation_kinds": sorted(self.calculation_kinds),
                "load_cases": [
                    {
                        "body_id": load_case.body_id,
                        "direction": list(load_case.direction),
                        "load_id": load_case.load_id,
                        "magnitude": load_case.magnitude,
                        "unit": load_case.unit,
                    }
                    for load_case in sorted(
                        self.load_cases,
                        key=lambda item: item.load_id,
                    )
                ],
                "material_input_hash": self.material_input_hash(),
            }
        )

    def visual_input_hash(self) -> str:
        return _hash(
            {
                "assembly_input_hash": self.assembly_input_hash(),
                "views": [
                    {
                        "camera_direction": list(requirement.camera_direction),
                        "view_id": requirement.view_id,
                        "visible_body_ids": sorted(requirement.visible_body_ids),
                    }
                    for requirement in sorted(
                        self.visual_requirements,
                        key=lambda item: item.view_id,
                    )
                ],
            }
        )

    def provenance_input_hash(self) -> str:
        return _hash(
            [
                {
                    "affected_module_ids": sorted(reference.affected_module_ids),
                    "content_sha256": reference.content_sha256,
                    "provenance_sha256": reference.provenance_sha256,
                    "reference_id": reference.reference_id,
                }
                for reference in sorted(
                    self.imported_references,
                    key=lambda item: item.reference_id,
                )
            ]
        )

    def plugin_input_hash(self) -> str:
        return _hash(
            {
                "capability": self.required_plugin_capability,
                "content_sha256": self.plugin_content_sha256,
                "geometry_input_hash": self.geometry_input_hash(),
            }
        )

    def with_display_unit(self, unit: str) -> CompositionSpec:
        return replace(self, display_unit=unit)

    def revise_parameter_mm(
        self,
        parameter_id: str,
        value_mm: float,
    ) -> CompositionSpec:
        revised: list[CompositionParameter] = []
        found = False
        for parameter in self.parameters:
            if parameter.parameter_id != parameter_id:
                revised.append(parameter)
                continue
            found = True
            revised.append(replace(parameter, value=value_mm, unit="mm"))
        if not found:
            raise KeyError(parameter_id)
        return replace(self, parameters=tuple(revised))

    def revise_tolerance_mm(
        self,
        parameter_id: str,
        tolerance_mm: float,
    ) -> CompositionSpec:
        revised: list[CompositionParameter] = []
        found = False
        for parameter in self.parameters:
            if parameter.parameter_id != parameter_id:
                revised.append(parameter)
                continue
            found = True
            revised.append(replace(parameter, tolerance_mm=tolerance_mm))
        if not found:
            raise KeyError(parameter_id)
        return replace(self, parameters=tuple(revised))

    def with_material(self, material: MaterialProperties) -> CompositionSpec:
        return replace(
            self,
            material_family=material.family,
            material_properties=material,
        )

    def with_camera(
        self,
        view_id: str,
        direction: tuple[float, float, float],
    ) -> CompositionSpec:
        revised: list[VisualRequirement] = []
        found = False
        for requirement in self.visual_requirements:
            if requirement.view_id != view_id:
                revised.append(requirement)
                continue
            found = True
            revised.append(replace(requirement, camera_direction=direction))
        if not found:
            raise KeyError(view_id)
        return replace(self, visual_requirements=tuple(revised))

    def with_plugin_content_hash(self, content_sha256: str) -> CompositionSpec:
        if self.required_plugin_capability is None:
            raise ValueError("composition does not require a plugin")
        return replace(self, plugin_content_sha256=content_sha256)

    def requirement_contracts(self) -> tuple[RequirementContract, ...]:
        build_nodes = tuple(f"build:{body_id}" for body_id in self.body_ids)
        contracts = [
            RequirementContract(
                requirement_id="requirement-geometry",
                domain=RequirementDomain.GEOMETRY,
                evidence_kind=EvidenceKind.CANONICAL_GEOMETRY,
                input_hash=self.geometry_input_hash(),
                dependency_node_ids=build_nodes,
            ),
            RequirementContract(
                requirement_id="requirement-dimensional",
                domain=RequirementDomain.DIMENSIONAL,
                evidence_kind=EvidenceKind.MEASUREMENT_REPORT,
                input_hash=self.dimensional_input_hash(),
                dependency_node_ids=build_nodes,
            ),
            RequirementContract(
                requirement_id="requirement-assembly",
                domain=RequirementDomain.ASSEMBLY,
                evidence_kind=EvidenceKind.ASSEMBLY_REPORT,
                input_hash=self.assembly_input_hash(),
                dependency_node_ids=("assemble",),
            ),
            RequirementContract(
                requirement_id="requirement-material",
                domain=RequirementDomain.MATERIAL,
                evidence_kind=EvidenceKind.MATERIAL_REPORT,
                input_hash=self.material_input_hash(),
                dependency_node_ids=build_nodes,
            ),
            RequirementContract(
                requirement_id="requirement-manufacturing",
                domain=RequirementDomain.MANUFACTURING,
                evidence_kind=EvidenceKind.MANUFACTURING_REPORT,
                input_hash=self.manufacturing_input_hash(),
                dependency_node_ids=build_nodes,
            ),
        ]
        contracts.extend(
            RequirementContract(
                requirement_id=f"requirement-analysis-{calculation_kind}",
                domain=RequirementDomain.ANALYSIS,
                evidence_kind=EvidenceKind.SOLVER_REPORT,
                input_hash=self.analysis_input_hash(),
                dependency_node_ids=("assemble",),
            )
            for calculation_kind in sorted(set(self.calculation_kinds))
        )
        if self.visual_requirements:
            contracts.append(
                RequirementContract(
                    requirement_id="requirement-visual",
                    domain=RequirementDomain.VISUAL,
                    evidence_kind=EvidenceKind.VIEWPORT_CAPTURE,
                    input_hash=self.visual_input_hash(),
                    dependency_node_ids=("assemble",),
                )
            )
        if self.imported_references:
            contracts.append(
                RequirementContract(
                    requirement_id="requirement-import-provenance",
                    domain=RequirementDomain.PROVENANCE,
                    evidence_kind=EvidenceKind.IMPORT_PROVENANCE,
                    input_hash=self.provenance_input_hash(),
                    dependency_node_ids=tuple(
                        sorted(
                            {
                                f"build:{body_id}"
                                for reference in self.imported_references
                                for body_id in reference.affected_module_ids
                            }
                        )
                    ),
                )
            )
        if self.required_plugin_capability is not None:
            contracts.append(
                RequirementContract(
                    requirement_id="requirement-plugin",
                    domain=RequirementDomain.PLUGIN,
                    evidence_kind=EvidenceKind.PLUGIN_ACCEPTANCE,
                    input_hash=self.plugin_input_hash(),
                    dependency_node_ids=("plugin",),
                )
            )
        return tuple(contracts)

    def expected_evidence(self) -> dict[str, EvidenceRecord]:
        return {
            contract.requirement_id: EvidenceRecord(
                requirement_id=contract.requirement_id,
                kind=contract.evidence_kind,
                input_hash=contract.input_hash,
            )
            for contract in self.requirement_contracts()
        }

    def assess_publication(
        self,
        evidence: Mapping[str, EvidenceRecord],
        *,
        solver_converged: bool = True,
        available_plugin_capabilities: tuple[str, ...] = (),
    ) -> PublicationAssessment:
        statuses: list[tuple[str, str]] = []
        reasons: list[str] = []
        for contract in self.requirement_contracts():
            status = "passed"
            record = evidence.get(contract.requirement_id)
            if (
                contract.domain is RequirementDomain.PLUGIN
                and self.required_plugin_capability
                not in available_plugin_capabilities
            ):
                status = "unsupported"
                reasons.append(
                    f"{contract.requirement_id}: required plugin is unavailable"
                )
            elif (
                contract.domain is RequirementDomain.ANALYSIS
                and not solver_converged
            ):
                status = "failed"
                reasons.append(
                    f"{contract.requirement_id}: solver did not converge"
                )
            elif record is None:
                status = "unverified"
                reasons.append(f"{contract.requirement_id}: evidence is missing")
            elif not record.succeeded:
                status = "failed"
                reasons.append(f"{contract.requirement_id}: evidence reports failure")
            elif record.requirement_id != contract.requirement_id:
                status = "failed"
                reasons.append(
                    f"{contract.requirement_id}: evidence binding is incorrect"
                )
            elif record.kind is not contract.evidence_kind:
                status = "failed"
                reasons.append(
                    f"{contract.requirement_id}: evidence type is incorrect"
                )
            elif record.input_hash != contract.input_hash:
                status = "failed"
                reasons.append(
                    f"{contract.requirement_id}: evidence input hash is stale"
                )
            statuses.append((contract.requirement_id, status))
        return PublicationAssessment(
            allowed=all(status == "passed" for _, status in statuses),
            statuses=tuple(statuses),
            reasons=tuple(reasons),
        )

    def execution_graph(self) -> dict[str, tuple[str, ...]]:
        graph: dict[str, tuple[str, ...]] = {
            f"build:{body_id}": () for body_id in self.body_ids
        }
        build_nodes = tuple(graph)
        graph["assemble"] = build_nodes
        if self.required_plugin_capability is not None:
            graph["plugin"] = build_nodes
        for contract in self.requirement_contracts():
            graph[f"verify:{contract.requirement_id}"] = (
                contract.dependency_node_ids
            )
        graph["publish"] = tuple(
            f"verify:{contract.requirement_id}"
            for contract in self.requirement_contracts()
        )
        return graph

    def execution_order(self) -> tuple[str, ...]:
        graph = self.execution_graph()
        remaining = set(graph)
        completed: set[str] = set()
        order: list[str] = []
        while remaining:
            ready = sorted(
                node_id
                for node_id in remaining
                if set(graph[node_id]).issubset(completed)
            )
            if not ready:
                raise ValueError("composition execution graph contains a cycle")
            order.extend(ready)
            completed.update(ready)
            remaining.difference_update(ready)
        return tuple(order)

    def canonical_execution_artifacts(
        self,
        *,
        node_order: Sequence[str] | None = None,
    ) -> dict[str, str]:
        graph = self.execution_graph()
        order = self.execution_order() if node_order is None else tuple(node_order)
        if len(order) != len(set(order)) or set(order) != set(graph):
            raise ValueError("node order must contain every execution node exactly once")
        contracts = {
            f"verify:{contract.requirement_id}": contract
            for contract in self.requirement_contracts()
        }
        artifacts: dict[str, str] = {}
        module_hashes = self.module_input_hashes()
        for node_id in order:
            missing = sorted(set(graph[node_id]).difference(artifacts))
            if missing:
                raise ValueError(
                    f"node order schedules {node_id} before dependencies {missing}"
                )
            if node_id.startswith("build:"):
                input_hash = module_hashes[node_id.removeprefix("build:")]
            elif node_id == "assemble":
                input_hash = self.assembly_input_hash()
            elif node_id == "plugin":
                input_hash = self.plugin_input_hash()
            elif node_id in contracts:
                input_hash = contracts[node_id].input_hash
            else:
                input_hash = _hash(
                    {
                        "evidence": sorted(
                            artifact_hash
                            for dependency, artifact_hash in artifacts.items()
                            if dependency.startswith("verify:")
                        )
                    }
                )
            artifacts[node_id] = _hash(
                {
                    "dependencies": {
                        dependency: artifacts[dependency]
                        for dependency in sorted(graph[node_id])
                    },
                    "input_hash": input_hash,
                    "node_id": node_id,
                }
            )
        return artifacts

    def as_mapping(self) -> dict[str, Any]:
        return {
            "analysis_input_hash": self.analysis_input_hash(),
            "assembly_components": [
                {
                    "body_id": item.body_id,
                    "parent_body_id": item.parent_body_id,
                    "transform_mm": list(item.transform_mm),
                }
                for item in self.assembly_components
            ],
            "assembly_depth": self.assembly_depth,
            "assembly_input_hash": self.assembly_input_hash(),
            "base_solids": [item.value for item in self.base_solids],
            "body_ids": list(self.body_ids),
            "calculation_kinds": list(self.calculation_kinds),
            "composition_id": self.composition_id,
            "dimensional_input_hash": self.dimensional_input_hash(),
            "display_unit": self.display_unit,
            "features": [item.value for item in self.features],
            "geometry_input_hash": self.geometry_input_hash(),
            "imported_references": [
                {
                    "affected_module_ids": list(item.affected_module_ids),
                    "content_sha256": item.content_sha256,
                    "provenance_sha256": item.provenance_sha256,
                    "reference_id": item.reference_id,
                }
                for item in self.imported_references
            ],
            "interface_constraints": [
                {
                    "body_a": item.body_a,
                    "body_b": item.body_b,
                    "clearance_mm": item.clearance_mm,
                    "interface_id": item.interface_id,
                    "kind": item.kind.value,
                    "orientation_degrees": item.orientation_degrees,
                    "tolerance_mm": item.tolerance_mm,
                }
                for item in self.interface_constraints
            ],
            "interfaces": [item.value for item in self.interfaces],
            "load_cases": [
                {
                    "body_id": item.body_id,
                    "direction": list(item.direction),
                    "load_id": item.load_id,
                    "magnitude": item.magnitude,
                    "unit": item.unit,
                }
                for item in self.load_cases
            ],
            "manufacturing": self.manufacturing.value,
            "manufacturing_input_hash": self.manufacturing_input_hash(),
            "manufacturing_rules": [
                {
                    "rule_id": item.rule_id,
                    "unit": item.unit,
                    "value": item.value,
                }
                for item in self.manufacturing_rules
            ],
            "material_family": self.material_family,
            "material_input_hash": self.material_input_hash(),
            "material_properties": (
                None
                if self.material_properties is None
                else {
                    "density_kg_per_mm3": (
                        self.material_properties.density_kg_per_mm3
                    ),
                    "elastic_modulus_mpa": (
                        self.material_properties.elastic_modulus_mpa
                    ),
                    "family": self.material_properties.family,
                    "yield_strength_mpa": (
                        self.material_properties.yield_strength_mpa
                    ),
                }
            ),
            "module_input_hashes": self.module_input_hashes(),
            "parameters": [
                {
                    "affected_module_ids": list(item.affected_module_ids),
                    "maximum_mm": item.maximum_mm,
                    "minimum_mm": item.minimum_mm,
                    "parameter_id": item.parameter_id,
                    "tolerance_mm": item.tolerance_mm,
                    "unit": item.unit,
                    "value": item.value,
                }
                for item in self.parameters
            ],
            "plugin_content_sha256": self.plugin_content_sha256,
            "provenance_input_hash": self.provenance_input_hash(),
            "required_checks": list(self.required_checks),
            "required_plugin_capability": self.required_plugin_capability,
            "requirements": [
                {
                    "dependency_node_ids": list(item.dependency_node_ids),
                    "domain": item.domain.value,
                    "evidence_kind": item.evidence_kind.value,
                    "input_hash": item.input_hash,
                    "requirement_id": item.requirement_id,
                }
                for item in self.requirement_contracts()
            ],
            "resource_budget": {
                "max_artifact_bytes": self.resource_budget.max_artifact_bytes,
                "max_execution_steps": self.resource_budget.max_execution_steps,
                "max_model_calls": self.resource_budget.max_model_calls,
                "max_repair_attempts": (
                    self.resource_budget.max_repair_attempts
                ),
            },
            "visual_input_hash": self.visual_input_hash(),
            "visual_requirements": [
                {
                    "camera_direction": list(item.camera_direction),
                    "view_id": item.view_id,
                    "visible_body_ids": list(item.visible_body_ids),
                }
                for item in self.visual_requirements
            ],
        }


@dataclass(frozen=True, slots=True)
class FailureInjection:
    kind: FailureKind
    target_node_id: str
    attempt: int = 1
    recoverable: bool = True

    def __post_init__(self) -> None:
        if not self.target_node_id:
            raise ValueError("failure target node must be non-empty")
        if (
            not isinstance(self.attempt, int)
            or isinstance(self.attempt, bool)
            or self.attempt < 1
        ):
            raise ValueError("failure attempt must be a positive integer")


@dataclass(frozen=True, slots=True)
class ScenarioCheckpoint:
    composition_hash: str
    completed_node_ids: tuple[str, ...] = ()
    artifact_hashes: tuple[tuple[str, str], ...] = ()
    attempts_by_node: tuple[tuple[str, int], ...] = ()
    model_calls_used: int = 0
    repair_attempts_used: int = 0
    execution_steps_used: int = 0
    artifact_bytes_used: int = 0
    event_log: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_sha256(
            self.composition_hash,
            field_name="checkpoint composition hash",
        )
        if len(self.completed_node_ids) != len(set(self.completed_node_ids)):
            raise ValueError("checkpoint completed nodes must be unique")
        artifact_ids = tuple(node_id for node_id, _ in self.artifact_hashes)
        attempt_ids = tuple(node_id for node_id, _ in self.attempts_by_node)
        if len(artifact_ids) != len(set(artifact_ids)):
            raise ValueError("checkpoint artifact node IDs must be unique")
        if len(attempt_ids) != len(set(attempt_ids)):
            raise ValueError("checkpoint attempt node IDs must be unique")
        for _node_id, artifact_hash in self.artifact_hashes:
            _require_sha256(
                artifact_hash,
                field_name="checkpoint artifact hash",
            )
        if any(attempt < 1 for _node_id, attempt in self.attempts_by_node):
            raise ValueError("checkpoint attempt counts must be positive")
        counters = (
            self.model_calls_used,
            self.repair_attempts_used,
            self.execution_steps_used,
            self.artifact_bytes_used,
        )
        if any(
            not isinstance(value, int)
            or isinstance(value, bool)
            or value < 0
            for value in counters
        ):
            raise ValueError("checkpoint counters must be non-negative integers")

    def checkpoint_hash(self) -> str:
        return _hash(
            {
                "artifact_bytes_used": self.artifact_bytes_used,
                "artifact_hashes": list(self.artifact_hashes),
                "attempts_by_node": list(self.attempts_by_node),
                "completed_node_ids": list(self.completed_node_ids),
                "composition_hash": self.composition_hash,
                "event_log": list(self.event_log),
                "execution_steps_used": self.execution_steps_used,
                "model_calls_used": self.model_calls_used,
                "repair_attempts_used": self.repair_attempts_used,
            }
        )


@dataclass(frozen=True, slots=True)
class ScenarioResult:
    status: ScenarioStatus
    checkpoint: ScenarioCheckpoint
    published: bool
    failure_kind: FailureKind | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class AdversarialScenario:
    composition: CompositionSpec
    failures: tuple[FailureInjection, ...] = ()
    cancellation_after_node: str | None = None
    solver_available: bool = True
    available_plugin_capabilities: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        graph = self.composition.execution_graph()
        seen_failures: set[tuple[str, int]] = set()
        for failure in self.failures:
            if failure.target_node_id not in graph:
                raise ValueError(
                    f"failure targets unknown node {failure.target_node_id}"
                )
            key = (failure.target_node_id, failure.attempt)
            if key in seen_failures:
                raise ValueError("failure schedule contains duplicate node attempts")
            seen_failures.add(key)
        if (
            self.cancellation_after_node is not None
            and self.cancellation_after_node not in graph
        ):
            raise ValueError("cancellation point is not an execution node")

    def _composition_hash(self) -> str:
        return _hash(self.composition.as_mapping())

    def empty_checkpoint(self) -> ScenarioCheckpoint:
        return ScenarioCheckpoint(composition_hash=self._composition_hash())

    def execute(
        self,
        checkpoint: ScenarioCheckpoint | None = None,
    ) -> ScenarioResult:
        state = checkpoint or self.empty_checkpoint()
        if state.composition_hash != self._composition_hash():
            raise ValueError("checkpoint belongs to stale composition inputs")

        graph = self.composition.execution_graph()
        completed = set(state.completed_node_ids)
        if not completed.issubset(graph):
            raise ValueError("checkpoint contains unknown completed nodes")
        artifacts = dict(state.artifact_hashes)
        if set(artifacts) != completed:
            raise ValueError("checkpoint artifacts do not match completed nodes")
        attempts = dict(state.attempts_by_node)
        if not set(attempts).issubset(graph):
            raise ValueError("checkpoint contains attempts for unknown nodes")
        for node_id in completed:
            if not set(graph[node_id]).issubset(completed):
                raise ValueError("checkpoint violates execution dependencies")
        events = list(state.event_log)
        model_calls = state.model_calls_used
        repairs = state.repair_attempts_used
        steps = state.execution_steps_used
        artifact_bytes = state.artifact_bytes_used
        budget = self.composition.resource_budget
        contracts = {
            f"verify:{contract.requirement_id}": contract
            for contract in self.composition.requirement_contracts()
        }
        expected_evidence = self.composition.expected_evidence()

        module_hashes = self.composition.module_input_hashes()

        def input_hash_for(
            node_id: str,
            contract: RequirementContract | None,
        ) -> str:
            if node_id.startswith("build:"):
                return module_hashes[node_id.removeprefix("build:")]
            if node_id == "assemble":
                return self.composition.assembly_input_hash()
            if node_id == "plugin":
                return self.composition.plugin_input_hash()
            if contract is not None:
                return contract.input_hash
            return _hash(
                {
                    "composition": state.composition_hash,
                    "node_id": node_id,
                }
            )

        for node_id in self.composition.execution_order():
            if node_id not in completed:
                continue
            dependency_hashes = {
                dependency: artifacts[dependency]
                for dependency in sorted(graph[node_id])
            }
            expected_hash = _hash(
                {
                    "dependencies": dependency_hashes,
                    "input_hash": input_hash_for(
                        node_id,
                        contracts.get(node_id),
                    ),
                    "node_id": node_id,
                }
            )
            if artifacts[node_id] != expected_hash:
                raise ValueError("checkpoint contains a corrupted artifact hash")

        def snapshot() -> ScenarioCheckpoint:
            return ScenarioCheckpoint(
                composition_hash=state.composition_hash,
                completed_node_ids=tuple(sorted(completed)),
                artifact_hashes=tuple(sorted(artifacts.items())),
                attempts_by_node=tuple(sorted(attempts.items())),
                model_calls_used=model_calls,
                repair_attempts_used=repairs,
                execution_steps_used=steps,
                artifact_bytes_used=artifact_bytes,
                event_log=tuple(events),
            )

        def fail(
            *,
            status: ScenarioStatus,
            reason: str,
            failure_kind: FailureKind | None = None,
        ) -> ScenarioResult:
            events.append(f"{status.value}:{reason}")
            return ScenarioResult(
                status=status,
                checkpoint=snapshot(),
                published=False,
                failure_kind=failure_kind,
                reason=reason,
            )

        for node_id in self.composition.execution_order():
            if node_id in completed:
                continue
            if not set(graph[node_id]).issubset(completed):
                return fail(
                    status=ScenarioStatus.FAILED,
                    reason=f"{node_id}: dependency checkpoint is incomplete",
                )
            while True:
                if steps >= budget.max_execution_steps:
                    return fail(
                        status=ScenarioStatus.FAILED,
                        reason=f"{node_id}: execution-step budget exhausted",
                    )
                if node_id.startswith("build:") or node_id == "plugin":
                    if model_calls >= budget.max_model_calls:
                        return fail(
                            status=ScenarioStatus.FAILED,
                            reason=f"{node_id}: model-call budget exhausted",
                        )
                    model_calls += 1
                steps += 1
                attempt = attempts.get(node_id, 0) + 1
                attempts[node_id] = attempt
                failure = next(
                    (
                        item
                        for item in self.failures
                        if item.target_node_id == node_id
                        and item.attempt == attempt
                    ),
                    None,
                )
                if failure is not None:
                    events.append(
                        f"failed:{node_id}:{attempt}:{failure.kind.value}"
                    )
                    if failure.kind in {
                        FailureKind.PROVIDER_INTERRUPTION,
                        FailureKind.APPLICATION_RESTART,
                    }:
                        return fail(
                            status=ScenarioStatus.INTERRUPTED,
                            reason=f"{node_id}: external interruption",
                            failure_kind=failure.kind,
                        )
                    if (
                        not failure.recoverable
                        or repairs >= budget.max_repair_attempts
                    ):
                        return fail(
                            status=ScenarioStatus.FAILED,
                            reason=f"{node_id}: injected failure was not repaired",
                            failure_kind=failure.kind,
                        )
                    repairs += 1
                    events.append(
                        f"repaired:{node_id}:{attempt}:{failure.kind.value}"
                    )
                    continue
                if node_id == "plugin":
                    capability = self.composition.required_plugin_capability
                    if capability not in self.available_plugin_capabilities:
                        return fail(
                            status=ScenarioStatus.FAILED,
                            reason=f"{node_id}: required plugin is unavailable",
                            failure_kind=FailureKind.PLUGIN_FAILURE,
                        )
                contract = contracts.get(node_id)
                if (
                    contract is not None
                    and contract.domain is RequirementDomain.ANALYSIS
                    and not self.solver_available
                ):
                    return fail(
                        status=ScenarioStatus.FAILED,
                        reason=f"{node_id}: solver is unavailable",
                        failure_kind=FailureKind.SOLVER_NON_CONVERGENCE,
                    )
                if node_id == "publish":
                    evidence = {
                        requirement_id: record
                        for requirement_id, record in expected_evidence.items()
                        if f"verify:{requirement_id}" in completed
                    }
                    assessment = self.composition.assess_publication(
                        evidence,
                        solver_converged=self.solver_available,
                        available_plugin_capabilities=(
                            self.available_plugin_capabilities
                        ),
                    )
                    if not assessment.allowed:
                        return fail(
                            status=ScenarioStatus.FAILED,
                            reason="publication evidence gate rejected candidate",
                        )
                dependency_hashes = {
                    dependency: artifacts[dependency]
                    for dependency in sorted(graph[node_id])
                }
                input_hash = input_hash_for(node_id, contract)
                artifact_hash = _hash(
                    {
                        "dependencies": dependency_hashes,
                        "input_hash": input_hash,
                        "node_id": node_id,
                    }
                )
                artifact_cost = len(bytes.fromhex(artifact_hash))
                if artifact_bytes + artifact_cost > budget.max_artifact_bytes:
                    return fail(
                        status=ScenarioStatus.FAILED,
                        reason=f"{node_id}: artifact-byte budget exhausted",
                    )
                artifact_bytes += artifact_cost
                artifacts[node_id] = artifact_hash
                completed.add(node_id)
                events.append(f"completed:{node_id}:{attempt}")
                if (
                    self.cancellation_after_node == node_id
                    and node_id not in state.completed_node_ids
                ):
                    return fail(
                        status=ScenarioStatus.CANCELLED,
                        reason=f"{node_id}: cancellation requested",
                    )
                break

        return ScenarioResult(
            status=ScenarioStatus.SUCCEEDED,
            checkpoint=snapshot(),
            published="publish" in completed,
        )


class CompositionGrammar:
    """Generate reproducible anonymous compositions from SHA-256 selection."""

    def __init__(self, seed: str) -> None:
        if not isinstance(seed, str) or not seed.strip():
            raise ValueError("composition grammar seed must be non-empty")
        self.seed = seed

    def _bytes(self, index: int) -> bytes:
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            raise ValueError("composition index must be a non-negative integer")
        return hashlib.sha256(f"{self.seed}:{index}".encode("utf-8")).digest()

    def generate(self, index: int) -> CompositionSpec:
        entropy = self._bytes(index)
        body_count = 2 + entropy[0] % 4
        bodies = tuple(f"body-{ordinal + 1}" for ordinal in range(body_count))
        solid_values = tuple(BaseSolidKind)
        feature_values = tuple(FeatureKind)
        interface_values = tuple(InterfaceKind)
        manufacturing_values = tuple(ManufacturingKind)
        units = tuple(_UNIT_TO_MM)
        base_solids = tuple(
            solid_values[(index + ordinal) % len(solid_values)]
            for ordinal in range(body_count)
        )
        feature_count = 4 + entropy[5] % 4
        features = tuple(
            dict.fromkeys(
                feature_values[
                    (entropy[6] + index + ordinal) % len(feature_values)
                ]
                for ordinal in range(feature_count)
            )
        )
        unit = units[index % len(units)]
        first_length_mm = float(20 + entropy[15] % 81)
        second_length_mm = float(10 + entropy[16] % 61)
        parameters = (
            CompositionParameter(
                parameter_id="parameter-primary-span",
                value=first_length_mm / _UNIT_TO_MM[unit],
                unit=unit,
                minimum_mm=5.0,
                maximum_mm=200.0,
                affected_module_ids=(bodies[0],),
                tolerance_mm=0.02 + float(entropy[28] % 5) * 0.01,
            ),
            CompositionParameter(
                parameter_id="parameter-interface-offset",
                value=second_length_mm / _UNIT_TO_MM[units[(index + 1) % 3]],
                unit=units[(index + 1) % 3],
                minimum_mm=1.0,
                maximum_mm=100.0,
                affected_module_ids=(bodies[-1],),
                tolerance_mm=0.05 + float(entropy[29] % 6) * 0.01,
            ),
            CompositionParameter(
                parameter_id="parameter-shared-thickness",
                value=float(2 + entropy[17] % 10),
                unit="mm",
                minimum_mm=1.0,
                maximum_mm=20.0,
                affected_module_ids=bodies,
                tolerance_mm=0.03,
            ),
        )
        assembly_depth = 2 + entropy[25] % min(3, body_count - 1)
        components: list[AssemblyComponent] = []
        for ordinal, body_id in enumerate(bodies):
            if ordinal == 0:
                parent_id = None
            elif ordinal < assembly_depth:
                parent_id = bodies[ordinal - 1]
            else:
                parent_id = bodies[0]
            components.append(
                AssemblyComponent(
                    body_id=body_id,
                    parent_body_id=parent_id,
                    transform_mm=(
                        float(ordinal) * second_length_mm,
                        float((entropy[ordinal + 1] % 5) - 2),
                        float(entropy[ordinal + 7] % 4),
                    ),
                )
            )
        interface_count = body_count - 1
        interfaces = tuple(
            interface_values[(index + entropy[19] + ordinal) % len(interface_values)]
            for ordinal in range(interface_count)
        )
        interface_constraints = tuple(
            InterfaceConstraint(
                interface_id=f"interface-{ordinal + 1}",
                kind=interfaces[ordinal],
                body_a=(
                    components[ordinal + 1].parent_body_id
                    or components[0].body_id
                ),
                body_b=components[ordinal + 1].body_id,
                clearance_mm=0.1 + float(entropy[20 + ordinal] % 8) * 0.05,
                tolerance_mm=0.02 + float(entropy[22 + ordinal] % 5) * 0.01,
                orientation_degrees=float(
                    (entropy[24 + ordinal] % 4) * 90
                ),
            )
            for ordinal in range(interface_count)
        )
        plugin = (
            "curve_offset_measurement"
            if index % 3 == 0
            else None
        )
        manufacturing = manufacturing_values[index % len(manufacturing_values)]
        manufacturing_rules = {
            ManufacturingKind.MACHINING: (
                ManufacturingRule("minimum-tool-radius", 0.5, "mm"),
                ManufacturingRule("maximum-depth-ratio", 8.0, "ratio"),
            ),
            ManufacturingKind.SHEET_METAL: (
                ManufacturingRule("minimum-bend-radius", 1.0, "mm"),
                ManufacturingRule("maximum-bend-angle", 170.0, "degrees"),
            ),
            ManufacturingKind.ADDITIVE: (
                ManufacturingRule("minimum-wall", 0.8, "mm"),
                ManufacturingRule("maximum-overhang", 50.0, "degrees"),
            ),
            ManufacturingKind.CASTING: (
                ManufacturingRule("minimum-draft", 1.0, "degrees"),
                ManufacturingRule("minimum-wall", 2.0, "mm"),
            ),
            ManufacturingKind.WELDED_FABRICATION: (
                ManufacturingRule("minimum-weld-throat", 2.0, "mm"),
                ManufacturingRule("maximum-gap", 0.5, "mm"),
            ),
        }[manufacturing]
        materials = (
            MaterialProperties("metallic-light", 2.70e-6, 69_000.0, 240.0),
            MaterialProperties("metallic-ferrous", 7.85e-6, 200_000.0, 355.0),
            MaterialProperties("polymeric-rigid", 1.20e-6, 2_400.0, 58.0),
            MaterialProperties("polymeric-flexible", 1.10e-6, 80.0, 12.0),
        )
        material = materials[index % len(materials)]
        imported_references = (
            (
                ImportedReference(
                    reference_id="reference-1",
                    content_sha256=_hash(
                        {
                            "composition_index": index,
                            "seed": self.seed,
                            "type": "reference-content",
                        }
                    ),
                    provenance_sha256=_hash(
                        {
                            "composition_index": index,
                            "seed": self.seed,
                            "type": "reference-provenance",
                        }
                    ),
                    affected_module_ids=(bodies[entropy[30] % body_count],),
                ),
            )
            if index % 2 == 0
            else ()
        )
        visual_requirements = (
            VisualRequirement(
                view_id="view-primary",
                camera_direction=(1.0, 1.0, 1.0),
                visible_body_ids=bodies,
            ),
            VisualRequirement(
                view_id="view-interface",
                camera_direction=(0.0, 1.0, 0.0),
                visible_body_ids=(bodies[0], bodies[-1]),
            ),
        )
        return CompositionSpec(
            composition_id=f"composition-{index:03d}-{_hash(entropy.hex())[:10]}",
            base_solids=base_solids,
            body_ids=bodies,
            features=features,
            parameters=parameters,
            assembly_depth=assembly_depth,
            interfaces=interfaces,
            manufacturing=manufacturing,
            material_family=material.family,
            required_checks=(
                "topology",
                "dimensions",
                "interface_clearance",
                "material_properties",
                "manufacturing",
                "static_stress",
                "canonical_views",
                "import_provenance",
            ),
            display_unit=unit,
            required_plugin_capability=plugin,
            assembly_components=tuple(components),
            interface_constraints=interface_constraints,
            manufacturing_rules=manufacturing_rules,
            material_properties=material,
            load_cases=(
                LoadCase(
                    load_id="load-primary",
                    body_id=bodies[-1],
                    magnitude=float(100 + entropy[31] % 900),
                    unit="N",
                    direction=(0.0, 0.0, -1.0),
                ),
            ),
            calculation_kinds=(
                "interface_clearance",
                "mass_properties",
                "static_stress",
            ),
            imported_references=imported_references,
            visual_requirements=visual_requirements,
            plugin_content_sha256=(
                _hash(
                    {
                        "capability": plugin,
                        "composition_index": index,
                        "seed": self.seed,
                    }
                )
                if plugin is not None
                else None
            ),
            resource_budget=ResourceBudget(
                max_model_calls=body_count + 4,
                max_repair_attempts=2 + entropy[1] % 3,
                max_execution_steps=32 + entropy[2] % 16,
                max_artifact_bytes=4_096 + int(entropy[3]) * 16,
            ),
        )

    def corpus(self, count: int) -> tuple[CompositionSpec, ...]:
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 256:
            raise ValueError("corpus count must be between 1 and 256")
        return tuple(self.generate(index) for index in range(count))

    def fault_corpus(self) -> tuple[ProviderFreeFaultCase, ...]:
        """Return bounded payloads for real provider-free boundary integration."""

        definitions = (
            (
                FailureKind.WRONG_OUTPUT_SCHEMA,
                FaultBoundary.AUTHORING_SCHEMA,
                '{"protocol_version":"1.0.0","operations":[]}',
                "PatchBundle fields are invalid",
            ),
            (
                FailureKind.STALE_PATCH_BASE,
                FaultBoundary.PATCH_APPLICATION,
                "source/parts/body.py",
                "revision hash is stale",
            ),
            (
                FailureKind.NETWORK_ATTEMPT,
                FaultBoundary.SOURCE_POLICY,
                "import socket\n\n"
                "def build(params):\n"
                "    return socket.socket()\n",
                "import_not_allowed",
            ),
            (
                FailureKind.SUBPROCESS_ATTEMPT,
                FaultBoundary.SOURCE_POLICY,
                "import subprocess\n\n"
                "def build(params):\n"
                "    return subprocess.run(('true',))\n",
                "import_not_allowed",
            ),
            (
                FailureKind.REPOSITORY_WRITE,
                FaultBoundary.SOURCE_POLICY,
                "import cadquery as cq\n\n"
                "def build(params):\n"
                "    open('../pyproject.toml', 'w')\n"
                "    return cq.Workplane('XY').box(1, 1, 1)\n",
                "builtin_not_allowed",
            ),
            (
                FailureKind.INFINITE_LOOP,
                FaultBoundary.SOURCE_POLICY,
                "import cadquery as cq\n\n"
                "def build(params):\n"
                "    while True:\n"
                "        pass\n"
                "    return cq.Workplane('XY').box(1, 1, 1)\n",
                "node_not_allowed",
            ),
            (
                FailureKind.TIMEOUT,
                FaultBoundary.CONTAINED_EXECUTION,
                "timeout",
                "contained execution timed out",
            ),
            (
                FailureKind.MEMORY_OVERUSE,
                FaultBoundary.CONTAINED_EXECUTION,
                "memory",
                "contained execution exceeded memory",
            ),
            (
                FailureKind.EXCESSIVE_OUTPUT,
                FaultBoundary.CONTAINED_EXECUTION,
                "output",
                "contained execution output was truncated",
            ),
            (
                FailureKind.EMPTY_GEOMETRY,
                FaultBoundary.GEOMETRY_VALIDATION,
                "empty",
                "geometry output is empty",
            ),
            (
                FailureKind.WRONG_BODY_COUNT,
                FaultBoundary.GEOMETRY_VALIDATION,
                "body-count",
                "geometry body count is incorrect",
            ),
            (
                FailureKind.MISSING_MATE,
                FaultBoundary.ASSEMBLY_VALIDATION,
                "missing-mate",
                "assembly has an unplaced body",
            ),
            (
                FailureKind.INSUFFICIENT_CLEARANCE,
                FaultBoundary.ASSEMBLY_VALIDATION,
                "clearance",
                "assembly clearance is insufficient",
            ),
            (
                FailureKind.CORRUPTED_CHECKPOINT,
                FaultBoundary.EXECUTION_CHECKPOINT,
                "{corrupt-checkpoint",
                "execution checkpoint is unreadable",
            ),
            (
                FailureKind.STALE_CACHE,
                FaultBoundary.CACHE_BINDING,
                "plugin-content-v2",
                "stale cache entry must not be reused",
            ),
            (
                FailureKind.PLUGIN_POLICY_REJECTION,
                FaultBoundary.PLUGIN_POLICY,
                "network-required",
                "network access is forbidden",
            ),
        )
        return tuple(
            ProviderFreeFaultCase(
                case_id=(
                    f"fault-{index:02d}-"
                    f"{_hash({'seed': self.seed, 'kind': kind.value})[:10]}"
                ),
                kind=kind,
                boundary=boundary,
                payload=payload,
                expected_failure=expected_failure,
            )
            for index, (
                kind,
                boundary,
                payload,
                expected_failure,
            ) in enumerate(definitions)
        )

    def scenario(
        self,
        index: int,
        *,
        permutation_index: int = 0,
    ) -> AdversarialScenario:
        if (
            not isinstance(permutation_index, int)
            or isinstance(permutation_index, bool)
            or permutation_index < 0
        ):
            raise ValueError("permutation index must be a non-negative integer")
        composition = self.generate(index)
        first_build = f"build:{composition.body_ids[0]}"
        restart_build = f"build:{composition.body_ids[-1]}"
        plugin_capabilities = (
            (composition.required_plugin_capability,)
            if composition.required_plugin_capability is not None
            else ()
        )
        profile = permutation_index % 8
        failures: tuple[FailureInjection, ...] = ()
        cancellation_after_node: str | None = None
        solver_available = True
        available_plugins = plugin_capabilities
        if profile == 1:
            failures = (
                FailureInjection(FailureKind.INVALID_SOURCE, first_build),
                FailureInjection(
                    FailureKind.WRONG_UNITS,
                    "verify:requirement-dimensional",
                ),
            )
        elif profile == 2:
            failures = (
                FailureInjection(
                    FailureKind.PROVIDER_INTERRUPTION,
                    restart_build,
                    recoverable=False,
                ),
            )
        elif profile == 3:
            cancellation_after_node = first_build
        elif profile == 4:
            solver_available = False
        elif profile == 5:
            if composition.required_plugin_capability is not None:
                available_plugins = ()
            else:
                failures = (
                    FailureInjection(
                        FailureKind.MANUFACTURING_RULE,
                        "verify:requirement-manufacturing",
                        recoverable=False,
                    ),
                )
        elif profile == 6:
            failures = (
                FailureInjection(
                    FailureKind.APPLICATION_RESTART,
                    "assemble",
                    recoverable=False,
                ),
            )
        elif profile == 7:
            failures = (
                FailureInjection(
                    FailureKind.NONDETERMINISTIC_ARTIFACT,
                    "publish",
                    recoverable=False,
                ),
            )
        return AdversarialScenario(
            composition=composition,
            failures=failures,
            cancellation_after_node=cancellation_after_node,
            solver_available=solver_available,
            available_plugin_capabilities=available_plugins,
        )

    def scenario_corpus(
        self,
        count: int,
        *,
        permutations_per_composition: int = 8,
    ) -> tuple[AdversarialScenario, ...]:
        if not 1 <= permutations_per_composition <= 8:
            raise ValueError("permutation count must be between 1 and 8")
        compositions = self.corpus(count)
        return tuple(
            self.scenario(
                index,
                permutation_index=permutation_index,
            )
            for index, _composition in enumerate(compositions)
            for permutation_index in range(permutations_per_composition)
        )
