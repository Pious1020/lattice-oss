"""Planner result models built around canonical :mod:`design_state` entities."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Literal

from design_state import (
    Assumption,
    Component,
    DesignBrief,
    Envelope,
    FastenerSpec,
    Frame,
    InputArtifact,
    Interface,
    Mate,
    PartSpec,
    Project,
    Transform,
)
from generation_loop import PartBrief
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class PlanningRequest(BaseModel):
    """Free-text design request plus optional user-supplied evidence."""

    model_config = ConfigDict(extra="forbid")

    brief: str = Field(min_length=1)
    dimensions_mm: dict[str, float] = Field(default_factory=dict)
    artifacts: list[InputArtifact] = Field(default_factory=list)

    @field_validator("brief")
    @classmethod
    def _brief_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("brief must not be blank")
        return value

    @field_validator("dimensions_mm")
    @classmethod
    def _dimensions_are_physical(cls, value: dict[str, float]) -> dict[str, float]:
        for name, dimension in value.items():
            if not name.strip():
                raise ValueError("dimension names must not be blank")
            if not math.isfinite(dimension) or dimension <= 0:
                raise ValueError(f"dimension {name!r} must be finite and positive")
        return value


class PlannedComponent(Component):
    """A canonical component with the small amount of planning metadata requested."""

    model_config = ConfigDict(extra="forbid")

    role: str = Field(min_length=1)
    approximate_envelope: Envelope
    quantity: int = Field(default=1, ge=1, le=100)
    generation_brief_id: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$",
    )


class PlannedInterface(BaseModel):
    """Two canonical interfaces and their canonical mate contract."""

    model_config = ConfigDict(extra="forbid")

    a: Interface
    b: Interface
    mate: Mate
    fastener: FastenerSpec | None = None
    clearance_mm: float = Field(ge=0)
    notes: str = ""


class AssemblyPose(BaseModel):
    """Explicit face-to-face assembly instruction with a canonical transform."""

    model_config = ConfigDict(extra="forbid")

    mate_id: str = Field(pattern=r"^mate-[a-z0-9]+(?:-[a-z0-9]+)*$")
    a_face: str = Field(min_length=1)
    b_face: str = Field(min_length=1)
    transform: Transform
    insertion_direction: Literal["+X", "-X", "+Y", "-Y", "+Z", "-Z"]
    notes: str = ""


class DesignPlan(BaseModel):
    """Buildable design plan whose persisted records are design-state entities.

    ``part_briefs`` contains the exact executable ``generation_loop.PartBrief``
    contract. ``state_entities`` projects each executable brief into the
    canonical ``design_state.PartSpec`` used by the persistent state graph.
    ``role``, ``quantity``, interface clearance, and face names are transient
    planner metadata around those canonical entities.
    """

    model_config = ConfigDict(extra="forbid")

    project: Project
    brief: DesignBrief
    frames: list[Frame] = Field(min_length=1, max_length=100)
    components: list[PlannedComponent] = Field(min_length=1, max_length=50)
    interfaces: list[PlannedInterface] = Field(default_factory=list, max_length=200)
    part_briefs: list[PartBrief] = Field(min_length=1, max_length=50)
    assembly_pose_plan: list[AssemblyPose] = Field(default_factory=list, max_length=200)
    assumptions: list[Assumption] = Field(default_factory=list, max_length=100)
    bounded_scope: bool = False
    scope_notes: str = ""

    def part_specs(self) -> list[PartSpec]:
        """Return canonical state records corresponding to executable briefs."""

        briefs = {brief.brief_id: brief for brief in self.part_briefs}
        process_names = {
            "FDM": "FDM",
            "machined": "CNC",
            "injection_molded": "none",
        }
        specs: list[PartSpec] = []
        # One spec per DEFINITION. The id is derived from the brief, so repeated
        # occurrences of one part used to emit the same id more than once and the
        # later copy silently replaced the earlier one on disk. Which occurrence a
        # generated artifact belongs to is carried by Attempt.component instead;
        # `component` here names the first occurrence as the spec's representative.
        seen_briefs: set[str] = set()
        for component in self.components:
            brief_id = component.generation_brief_id
            if brief_id is None or brief_id not in briefs:
                continue
            if brief_id in seen_briefs:
                continue
            seen_briefs.add(brief_id)
            brief = briefs[brief_id]
            specs.append(
                PartSpec(
                    id=f"spec-{brief.brief_id}",
                    component=component.id,
                    description=brief.description,
                    must_satisfy_interfaces=list(component.interfaces),
                    parameters={
                        **brief.parameters,
                        "generation_assertions": [
                            assertion.to_dict() for assertion in brief.assertions
                        ],
                        "generation_brief_id": brief.brief_id,
                    },
                    envelope_bbox_mm=component.approximate_envelope,
                    material=component.material,
                    process=process_names[brief.process],
                    cad_backend="cadquery",
                    postconditions=[
                        "watertight",
                        "positive_volume",
                        *(assertion.fact for assertion in brief.assertions),
                    ],
                )
            )
        return specs

    def state_entities(self) -> list[Any]:
        """Return canonical entities ready for a design-state store."""
        entities: list[Any] = [
            self.project,
            self.brief,
            *self.frames,
            *self.components,
            *self.part_specs(),
        ]
        for relationship in self.interfaces:
            entities.extend((relationship.a, relationship.b, relationship.mate))
        entities.extend(pose.transform for pose in self.assembly_pose_plan)
        entities.extend(self.assumptions)
        return entities

    def executable_part_briefs(
        self,
        *,
        output_root: str | Path,
        recipe_db_path: str | Path | None = None,
    ) -> tuple[PartBrief, ...]:
        """Bind safe caller-owned runtime paths for direct ``generate_part`` calls."""

        return tuple(
            brief.with_runtime_paths(
                output_root=output_root,
                recipe_db_path=recipe_db_path,
            )
            for brief in self.part_briefs
        )


class RefusalReport(BaseModel):
    """Graceful, actionable result for an unsafe, ambiguous, or invalid plan."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["refusal"] = "refusal"
    brief: str
    reasons: list[str] = Field(min_length=1)
    ambiguous: list[str] = Field(min_length=1)
    questions: list[str] = Field(min_length=1)
    validation_errors: list[str] = Field(default_factory=list)
    suggested_scope: str | None = None


class PlannerResponse(BaseModel):
    """Structured-output wire envelope; callers receive its contained result."""

    model_config = ConfigDict(extra="forbid")

    result_type: Literal["plan", "refusal"]
    plan: DesignPlan | None = None
    refusal: RefusalReport | None = None

    @model_validator(mode="after")
    def _exactly_one_result(self) -> PlannerResponse:
        if self.result_type == "plan" and (self.plan is None or self.refusal is not None):
            raise ValueError("result_type='plan' requires only plan")
        if self.result_type == "refusal" and (self.refusal is None or self.plan is not None):
            raise ValueError("result_type='refusal' requires only refusal")
        return self


PlanResult = DesignPlan | RefusalReport
