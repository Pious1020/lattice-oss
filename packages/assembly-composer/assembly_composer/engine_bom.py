"""Single-cylinder engine BOM projected from the generated-CAD assembly contract.

This module does not define body poses, artifact identities, or an assembly digest.
Those remain owned by ``lattice.generated-cad-assembly/1``.  It consumes the
contract's fail-closed validators and projects the validated body occurrences into
the canonical design-state BOM model.
"""

from __future__ import annotations

import math

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from agent_orchestrator.cad_verification import (
    assembly_bodies_by_id,
    assembly_step_paths_by_part,
)
from design_state import BOMItem


ENGINE_REQUIRED_CRANK_CYCLE_DEG = 720.0


class ArtifactEvidencePath(StrEnum):
    """How far an occurrence's bytes progressed through the real system."""

    ABSTRACT = "abstract"
    CONTRACT_VALIDATION_ONLY = "contract_validation_only"


MOTION_PART_IDS = frozenset(
    {
        "piston",
        "connecting_rod",
        "crankshaft_throw",
        "cylinder_liner",
        "wrist_pin",
    }
)


@dataclass(frozen=True, slots=True)
class EngineBOMRequirement:
    """One part definition and its required physical occurrences."""

    part_id: str
    semantic_role: str
    instance_ids: tuple[str, ...]
    description: str
    source_kind: Literal["machine", "buy"]
    shared_artifact_required: bool = False

    def __post_init__(self) -> None:
        if not self.part_id or not self.semantic_role or not self.description:
            raise ValueError("engine BOM requirement fields must not be empty")
        if not self.instance_ids or len(self.instance_ids) != len(set(self.instance_ids)):
            raise ValueError("engine BOM physical instance ids must be unique and non-empty")
        if any(not instance_id for instance_id in self.instance_ids):
            raise ValueError("engine BOM physical instance ids must not be empty")
        if self.shared_artifact_required and len(self.instance_ids) < 2:
            raise ValueError("shared-artifact requirement needs at least two physical instances")

    @property
    def quantity(self) -> int:
        return len(self.instance_ids)


@dataclass(frozen=True, slots=True)
class EngineBOMInstance:
    instance_id: str
    part_id: str
    semantic_role: str
    step_sha256: str | None
    step_path: str | None
    construction_record_sha256: str | None
    evidence_path: ArtifactEvidencePath | str

    def __post_init__(self) -> None:
        path = ArtifactEvidencePath(self.evidence_path)
        object.__setattr__(self, "evidence_path", path)
        if (self.step_sha256 is None) != (path is ArtifactEvidencePath.ABSTRACT):
            raise ValueError("artifact evidence path does not match hash-binding state")

    @property
    def hash_bound(self) -> bool:
        return self.step_sha256 is not None


@dataclass(frozen=True, slots=True)
class EngineBOMAssessment:
    """Raw physical-inventory coverage; verification claims are counted elsewhere."""

    assembly_id: str
    assembly_sha256: str
    requirements: tuple[EngineBOMRequirement, ...]
    instances: tuple[EngineBOMInstance, ...]
    unexpected_body_ids: tuple[str, ...] = ()
    # How far the mechanism must be swept before clearance is proven. A four-stroke
    # needs 720 deg because the valve train completes its cycle over two revolutions;
    # a plain rotating shaft needs 360; a robot joint needs its range of travel. That
    # is a property of the MECHANISM, so the assembly declares it rather than
    # inheriting an engine's number.
    motion_cycle_deg: float | None = None

    @property
    def instances_by_id(self) -> Mapping[str, EngineBOMInstance]:
        return MappingProxyType({item.instance_id: item for item in self.instances})

    @property
    def artifact_sha256_by_component(self) -> Mapping[str, str]:
        return MappingProxyType(
            {
                item.instance_id: item.step_sha256
                for item in self.instances
                if item.step_sha256 is not None
            }
        )

    @property
    def hash_bound_instance_ids(self) -> tuple[str, ...]:
        return tuple(sorted(item.instance_id for item in self.instances if item.hash_bound))

    @property
    def abstract_instance_ids(self) -> tuple[str, ...]:
        return tuple(sorted(item.instance_id for item in self.instances if not item.hash_bound))

    @property
    def shared_artifact_groups(self) -> Mapping[str, tuple[str, ...]]:
        return MappingProxyType(
            {
                requirement.part_id: requirement.instance_ids
                for requirement in self.requirements
                if requirement.shared_artifact_required
            }
        )

    @property
    def raw_counts(self) -> Mapping[str, int]:
        by_id = self.instances_by_id
        fully_bound_parts = {
            requirement.part_id
            for requirement in self.requirements
            if all(by_id[instance_id].hash_bound for instance_id in requirement.instance_ids)
        }
        not_fully_bound_parts = {
            requirement.part_id for requirement in self.requirements
        } - fully_bound_parts
        shared_bound = 0
        for requirement in self.requirements:
            if not requirement.shared_artifact_required:
                continue
            if all(by_id[instance_id].hash_bound for instance_id in requirement.instance_ids):
                shared_bound += 1
        return MappingProxyType(
            {
                "physical_instances_total": len(self.instances),
                "hash_bound_instances": len(self.hash_bound_instance_ids),
                "contract_validation_only_instances": sum(
                    item.evidence_path is ArtifactEvidencePath.CONTRACT_VALIDATION_ONLY
                    for item in self.instances
                ),
                "production_executor_published_instances": 0,
                "abstract_instances": len(self.abstract_instance_ids),
                "part_definitions_total": len(self.requirements),
                "hash_bound_part_definitions": len(fully_bound_parts),
                "abstract_part_definitions": len(not_fully_bound_parts),
                "shared_part_definitions_total": sum(
                    requirement.shared_artifact_required for requirement in self.requirements
                ),
                "hash_bound_shared_part_definitions": shared_bound,
                "unexpected_contract_bodies": len(self.unexpected_body_ids),
            }
        )

    @property
    def fully_hash_bound(self) -> bool:
        return not self.abstract_instance_ids and not self.unexpected_body_ids

    @property
    def required_motion_cycle_deg(self) -> float:
        """Sweep this assembly declares it needs before clearance is proven."""

        if self.motion_cycle_deg is None:
            return ENGINE_REQUIRED_CRANK_CYCLE_DEG
        if not math.isfinite(self.motion_cycle_deg) or self.motion_cycle_deg <= 0.0:
            raise ValueError("declared motion cycle must be a positive number of degrees")
        return float(self.motion_cycle_deg)

    @property
    def required_crank_cycle_deg(self) -> float:
        """Retained name for the reciprocating-engine caller."""

        return self.required_motion_cycle_deg

    def bom_items(self) -> tuple[BOMItem, ...]:
        """Project inventory lines into the existing canonical BOM item schema."""

        by_id = self.instances_by_id
        items: list[BOMItem] = []
        for index, requirement in enumerate(self.requirements):
            occurrences = [by_id[instance_id] for instance_id in requirement.instance_ids]
            bound = [item for item in occurrences if item.hash_bound]
            notes = [f"physical instances: {', '.join(requirement.instance_ids)}"]
            if bound:
                notes.append(
                    "artifact SHA-256 by instance: "
                    + ", ".join(f"{item.instance_id}={item.step_sha256}" for item in bound)
                )
                notes.append(
                    "artifact evidence path by instance: "
                    + ", ".join(
                        f"{item.instance_id}={ArtifactEvidencePath(item.evidence_path).value}"
                        for item in bound
                    )
                )
            abstract = [item.instance_id for item in occurrences if not item.hash_bound]
            if abstract:
                notes.append("abstract/unbound instances: " + ", ".join(abstract))
            if requirement.shared_artifact_required:
                notes.append("instances require one shared part artifact")
            items.append(
                BOMItem(
                    id=f"bom-engine-{index:03d}",
                    component=requirement.part_id,
                    qty=float(requirement.quantity),
                    description=requirement.description,
                    source_kind=requirement.source_kind,
                    notes="; ".join(notes),
                )
            )
        return tuple(items)


def default_single_cylinder_engine_bom(
    *,
    head_bolt_count: int = 4,
    main_bearing_count: int = 2,
    main_bearing_cap_count: int = 2,
) -> tuple[EngineBOMRequirement, ...]:
    """Return the host-owned minimum physical inventory.

    Counts are explicit inputs so the BOM can be derived from the crankcase/head
    host parameters rather than guessed independently.  The legacy kinematic IDs
    ``piston``, ``rod``, and ``crank`` remain the body occurrence IDs.
    """

    for value, label in (
        (head_bolt_count, "head bolt"),
        (main_bearing_count, "main bearing"),
        (main_bearing_cap_count, "main bearing cap"),
    ):
        if isinstance(value, bool) or value < 1:
            raise ValueError(f"{label} count must be a positive integer")
    requirements = (
        EngineBOMRequirement(
            "crankcase",
            "crankcase",
            ("crankcase",),
            "single-cylinder crankcase",
            "machine",
        ),
        EngineBOMRequirement(
            "cylinder_liner",
            "cylinder_liner",
            ("cylinder_liner",),
            "replaceable cylinder liner",
            "machine",
        ),
        EngineBOMRequirement(
            "cylinder_head",
            "cylinder_head",
            ("cylinder_head",),
            "single-cylinder head",
            "machine",
        ),
        EngineBOMRequirement(
            "piston",
            "piston",
            ("piston",),
            "piston",
            "machine",
        ),
        EngineBOMRequirement(
            "connecting_rod",
            "connecting_rod",
            ("rod",),
            "connecting rod",
            "machine",
        ),
        EngineBOMRequirement(
            "wrist_pin",
            "wrist_pin",
            ("wrist_pin",),
            "floating wrist pin",
            "machine",
        ),
        EngineBOMRequirement(
            "crankshaft_throw",
            "crankshaft_throw",
            ("crank",),
            "single-cylinder crankshaft throw",
            "machine",
        ),
        EngineBOMRequirement(
            "bearing_cap",
            "main_bearing_cap",
            tuple(f"main_bearing_cap_{index + 1}" for index in range(main_bearing_cap_count)),
            "main-bearing cap",
            "machine",
            shared_artifact_required=main_bearing_cap_count > 1,
        ),
        EngineBOMRequirement(
            "intake_camshaft_lobe",
            "intake_camshaft_lobe",
            ("intake_camshaft_lobe",),
            "intake camshaft lobe",
            "machine",
        ),
        EngineBOMRequirement(
            "exhaust_camshaft_lobe",
            "exhaust_camshaft_lobe",
            ("exhaust_camshaft_lobe",),
            "exhaust camshaft lobe",
            "machine",
        ),
        EngineBOMRequirement(
            "crank_timing_gear",
            "crank_timing_gear",
            ("crank_timing_gear",),
            "crankshaft timing gear",
            "machine",
        ),
        EngineBOMRequirement(
            "cam_timing_gear",
            "cam_timing_gear",
            ("cam_timing_gear",),
            "camshaft timing gear",
            "machine",
        ),
        EngineBOMRequirement(
            "main_bearing",
            "main_bearing",
            tuple(f"main_bearing_{index + 1}" for index in range(main_bearing_count)),
            "main bearing",
            "buy",
            shared_artifact_required=main_bearing_count > 1,
        ),
        EngineBOMRequirement(
            "head_bolt",
            "cylinder_head_fastener",
            tuple(f"head_bolt_{index + 1}" for index in range(head_bolt_count)),
            "cylinder-head fastener selected from the host bolt-hole contract",
            "buy",
            shared_artifact_required=head_bolt_count > 1,
        ),
    )
    instance_ids = [
        instance_id for requirement in requirements for instance_id in requirement.instance_ids
    ]
    if len(instance_ids) != len(set(instance_ids)):
        raise ValueError("engine BOM instance ids must be globally unique")
    return requirements


def assess_single_cylinder_engine_bom(
    assembly_model: object,
    *,
    workspace_root: str | Path | None = None,
    requirements: tuple[EngineBOMRequirement, ...] | None = None,
) -> EngineBOMAssessment:
    """Bind the BOM to validated ``lattice.generated-cad-assembly/1`` bodies.

    Contract validation proves byte identity, construction-record attribution,
    and posed body identity. It does not prove the production executor's freeze
    graph and publication gate ran, so every bound occurrence is deliberately
    labeled ``contract_validation_only`` rather than production-verified.
    """

    plan = requirements or default_single_cylinder_engine_bom()
    expected_by_instance = {
        instance_id: requirement for requirement in plan for instance_id in requirement.instance_ids
    }
    if len(expected_by_instance) != sum(item.quantity for item in plan):
        raise ValueError("engine BOM requirements repeat a physical instance id")

    bodies = assembly_bodies_by_id(
        assembly_model,
        workspace_root=workspace_root,
    )
    unexpected = tuple(sorted(set(bodies) - set(expected_by_instance)))
    instances: list[EngineBOMInstance] = []
    for instance_id, requirement in expected_by_instance.items():
        body = bodies.get(instance_id)
        if body is None:
            instances.append(
                EngineBOMInstance(
                    instance_id,
                    requirement.part_id,
                    requirement.semantic_role,
                    None,
                    None,
                    None,
                    ArtifactEvidencePath.ABSTRACT,
                )
            )
            continue
        if body["part_id"] != requirement.part_id:
            raise ValueError(
                f"{instance_id}: contract part_id {body['part_id']!r} does not match "
                f"BOM part {requirement.part_id!r}"
            )
        if body["semantic_role"] != requirement.semantic_role:
            raise ValueError(
                f"{instance_id}: contract semantic role {body['semantic_role']!r} "
                f"does not match BOM role {requirement.semantic_role!r}"
            )
        instances.append(
            EngineBOMInstance(
                instance_id,
                requirement.part_id,
                requirement.semantic_role,
                str(body["step_sha256"]),
                str(body["step_path"]),
                str(body["construction_record_sha256"]),
                ArtifactEvidencePath.CONTRACT_VALIDATION_ONLY,
            )
        )

    by_instance = {item.instance_id: item for item in instances}
    for requirement in plan:
        if not requirement.shared_artifact_required:
            continue
        group = [
            by_instance[instance_id]
            for instance_id in requirement.instance_ids
            if by_instance[instance_id].hash_bound
        ]
        hashes = {item.step_sha256 for item in group}
        if len(hashes) > 1:
            raise ValueError(
                f"{requirement.part_id}: repeated instances do not share one STEP artifact"
            )

    if not isinstance(assembly_model, Mapping):
        raise TypeError("validated assembly model must be a mapping")
    return EngineBOMAssessment(
        assembly_id=str(assembly_model["assembly_id"]),
        assembly_sha256=str(assembly_model["assembly_sha256"]),
        requirements=plan,
        instances=tuple(instances),
        unexpected_body_ids=unexpected,
    )


def motion_step_paths(
    assembly_model: object,
    *,
    required_part_ids: frozenset[str] | None = None,
    workspace_root: str | Path | None = None,
) -> Mapping[str, str]:
    """Resolve the STEP path of every moving part in an assembly.

    `required_part_ids` is the CALLER's declaration of which parts must be present.
    Supplying it keeps the guarantee that a partial assembly cannot be swept as if it
    were complete; omitting it accepts whatever the assembly contains. Either way the
    part names come from the caller, never from this module -- the previous version
    demanded exactly five engine parts and so could not sweep any other mechanism.
    """

    paths = assembly_step_paths_by_part(
        assembly_model,
        workspace_root=workspace_root,
    )
    actual = set(paths)
    if required_part_ids is not None and actual != required_part_ids:
        missing = sorted(required_part_ids - actual)
        extra = sorted(actual - required_part_ids)
        raise ValueError(
            "motion assembly does not contain the parts it declares; "
            f"missing={missing}, extra={extra}"
        )
    return MappingProxyType(dict(sorted(paths.items())))


def engine_motion_step_paths(
    assembly_model: object,
    *,
    workspace_root: str | Path | None = None,
) -> Mapping[str, str]:
    """The reciprocating-engine preset: the five motion parts, declared."""

    return motion_step_paths(
        assembly_model,
        required_part_ids=MOTION_PART_IDS,
        workspace_root=workspace_root,
    )


__all__ = [
    "ArtifactEvidencePath",
    "motion_step_paths",
    "EngineBOMAssessment",
    "EngineBOMInstance",
    "EngineBOMRequirement",
    "ENGINE_REQUIRED_CRANK_CYCLE_DEG",
    "MOTION_PART_IDS",
    "assess_single_cylinder_engine_bom",
    "default_single_cylinder_engine_bom",
    "engine_motion_step_paths",
]
