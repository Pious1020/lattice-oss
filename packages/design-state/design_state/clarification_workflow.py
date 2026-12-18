"""Schema-driven clarification, answer revision, and safe-default handling."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .engineering import UserAnswer, utc_now
from .models import Assumption, ClarificationQuestion


Materiality = Literal[
    "geometry",
    "fit",
    "safety",
    "material",
    "process",
    "interface",
    "manufacturability",
    "preference",
    "documentation",
]

_MATERIAL_BLOCKERS: frozenset[Materiality] = frozenset(
    {
        "geometry",
        "fit",
        "safety",
        "material",
        "process",
        "interface",
        "manufacturability",
    }
)


class FactDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    question: str
    why_needed: str
    materiality: Materiality
    affected_tools: list[str] = Field(default_factory=list)
    affected_entities: list[str] = Field(default_factory=list)
    accepted_units: list[str] = Field(default_factory=list)
    accepted_options: list[str] = Field(default_factory=list)
    blocking: bool | None = None
    safe_default: Any = None
    safe_reversible: bool = False
    provenance: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _defaults_must_be_safe_and_reversible(self):
        if self.safe_default is None:
            return self
        if not self.safe_reversible or not self.provenance:
            raise ValueError("defaults require safe_reversible and provenance")
        if self.materiality in _MATERIAL_BLOCKERS:
            raise ValueError(f"{self.materiality} facts cannot receive autopilot defaults")
        return self

    @property
    def is_blocking(self) -> bool:
        if self.blocking is not None:
            return self.blocking
        return self.materiality in _MATERIAL_BLOCKERS


class ClarificationSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_id: str
    facts: list[FactDefinition]

    @model_validator(mode="after")
    def _fact_keys_are_unique(self):
        keys = [fact.key for fact in self.facts]
        if len(keys) != len(set(keys)):
            raise ValueError("clarification schema contains duplicate fact keys")
        return self


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug or "fact"


def plan_schema_clarifications(
    schema: ClarificationSchema,
    facts: dict[str, Any],
    *,
    generation: str,
    contradictions: dict[str, list[str]] | None = None,
) -> list[ClarificationQuestion]:
    """Create deterministic questions for missing or contradictory facts."""

    conflicts = contradictions or {}
    questions: list[ClarificationQuestion] = []
    for definition in schema.facts:
        missing = definition.key not in facts or facts[definition.key] is None
        contradictory = conflicts.get(definition.key, [])
        if not missing and not contradictory:
            continue
        questions.append(
            ClarificationQuestion(
                id=f"clq-{_slug(schema.schema_id)}-{_slug(definition.key)}",
                question=definition.question,
                context={
                    "schema_id": schema.schema_id,
                    "fact_key": definition.key,
                    "materiality": definition.materiality,
                },
                options=list(definition.accepted_options),
                related_entities=list(definition.affected_entities),
                missing_facts=([definition.key] if missing else []),
                contradictory_facts=list(contradictory),
                why_needed=definition.why_needed,
                affected_tools=list(definition.affected_tools),
                accepted_units=list(definition.accepted_units),
                accepted_options=list(definition.accepted_options),
                blocking=definition.is_blocking,
                safe_default=definition.safe_default,
                provenance=dict(definition.provenance),
                question_generation=generation,
            )
        )
    return questions


def apply_safe_defaults(
    questions: list[ClarificationQuestion],
    facts: dict[str, Any],
    *,
    generation: str,
) -> tuple[dict[str, Any], list[Assumption]]:
    """Apply only recorded advisory defaults; material questions remain open."""

    resolved = dict(facts)
    assumptions: list[Assumption] = []
    for question in questions:
        if question.safe_default is None or question.blocking:
            continue
        key = str(question.context["fact_key"])
        resolved[key] = question.safe_default
        assumptions.append(
            Assumption(
                id=f"asu-{_slug(question.id.removeprefix('clq-'))}",
                text=f"Use the recorded safe default for {key}.",
                reason=question.why_needed,
                confidence="high",
                status="unconfirmed",
                affects=list(question.related_entities),
                generation=generation,
                safe_reversible=True,
                default_value=question.safe_default,
                provenance=dict(question.provenance),
            )
        )
    return resolved, assumptions


def answer_question(
    question: ClarificationQuestion,
    value: Any,
    *,
    generation: str,
    provenance: dict[str, Any],
    previous_answers: list[UserAnswer] | None = None,
) -> tuple[ClarificationQuestion, UserAnswer]:
    """Record a new immutable answer revision or reject a stale binding."""

    if question.question_generation != generation:
        raise ValueError(
            "stale clarification answer: question belongs to "
            f"{question.question_generation!r}, not {generation!r}"
        )
    if question.status == "dismissed":
        raise ValueError("dismissed clarification questions cannot be answered")
    if not provenance:
        raise ValueError("answers require provenance")
    _validate_answer_value(question, value)

    history = sorted(previous_answers or [], key=lambda answer: answer.revision)
    if any(answer.question != question.id for answer in history):
        raise ValueError("answer history contains a different question")
    revision = history[-1].revision + 1 if history else question.answer_version + 1
    answer_id = f"ans-{_slug(question.id.removeprefix('clq-'))}-v{revision}"
    answer = UserAnswer(
        id=answer_id,
        question=question.id,
        value=value,
        revision=revision,
        question_generation=generation,
        provenance=provenance,
        recorded_at=utc_now(),
        supersedes=history[-1].id if history else question.answer_id,
    )
    serialized = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    updated = question.model_copy(
        update={
            "answer": serialized,
            "answer_id": answer.id,
            "answer_version": revision,
            "status": "answered",
        }
    )
    return updated, answer


def _validate_answer_value(question: ClarificationQuestion, value: Any) -> None:
    if question.accepted_options:
        candidate = value.get("value") if isinstance(value, dict) else value
        if candidate not in question.accepted_options:
            raise ValueError(
                f"answer must be one of the accepted options: {question.accepted_options}"
            )
    if question.accepted_units:
        if not isinstance(value, dict) or value.get("unit") not in question.accepted_units:
            raise ValueError(
                f"answer must include one of the accepted units: {question.accepted_units}"
            )
        if "value" not in value:
            raise ValueError("unit-bearing answers require a value")


def blocking_questions(
    questions: list[ClarificationQuestion], *, generation: str
) -> list[ClarificationQuestion]:
    """Return unresolved blockers, treating legacy/stale answers as unresolved."""

    return [
        question
        for question in questions
        if question.blocking
        and (
            question.status != "answered"
            or question.question_generation != generation
            or question.answer_id is None
        )
    ]


def _fact(
    key: str,
    question: str,
    why: str,
    materiality: Materiality,
    *,
    units: list[str] | None = None,
    options: list[str] | None = None,
) -> FactDefinition:
    return FactDefinition(
        key=key,
        question=question,
        why_needed=why,
        materiality=materiality,
        accepted_units=units or [],
        accepted_options=options or [],
        affected_tools=["tool-selection", "engineering-validation"],
    )


BUILTIN_CLARIFICATION_SCHEMAS: dict[str, ClarificationSchema] = {
    "hinge": ClarificationSchema(
        schema_id="hinge",
        facts=[
            _fact("axis_location", "Where is the hinge axis?", "Sets motion geometry.", "geometry"),
            _fact("rotation_range_deg", "What rotation range is required?", "Defines stops and clearance.", "fit", units=["deg"]),
            _fact("hinge_load", "What load and cycle life must it carry?", "Changes safety and sizing.", "safety"),
        ],
    ),
    "shaft_hub": ClarificationSchema(
        schema_id="shaft-hub",
        facts=[
            _fact("shaft_diameter", "What is the measured shaft diameter?", "Determines mating geometry.", "fit", units=["mm", "in"]),
            _fact("fit", "What fit or retention behavior is required?", "Changes tolerance and hub geometry.", "fit"),
            _fact("torque", "What torque must the interface transmit?", "Changes safety and retention.", "safety", units=["N*m", "lbf*in"]),
        ],
    ),
    "bracket": ClarificationSchema(
        schema_id="bracket",
        facts=[
            _fact("mounting_interfaces", "What interfaces does the bracket connect?", "Defines the part topology.", "interface"),
            _fact("load_case", "What loads and constraints apply?", "Required for safe sizing.", "safety"),
            _fact("manufacturing_process", "Which manufacturing process is intended?", "Changes feasible geometry.", "process"),
        ],
    ),
    "enclosure": ClarificationSchema(
        schema_id="enclosure",
        facts=[
            _fact("internal_envelope", "What measured internal envelope is required?", "Sets geometry and fit.", "geometry", units=["mm", "in"]),
            _fact("external_interfaces", "Which ports and mounting interfaces must remain accessible?", "Defines cutouts and keepouts.", "interface"),
            _fact("environment", "What environmental protection is required?", "Changes material, sealing, and safety.", "material"),
        ],
    ),
    "adapter": ClarificationSchema(
        schema_id="adapter",
        facts=[
            _fact("source_interface", "What is the source interface?", "Defines one side of the adapter.", "interface"),
            _fact("target_interface", "What is the target interface?", "Defines the other side of the adapter.", "interface"),
            _fact("relative_pose", "What pose relates the two interfaces?", "Sets adapter geometry.", "geometry"),
        ],
    ),
    "ergonomic_shell": ClarificationSchema(
        schema_id="ergonomic-shell",
        facts=[
            _fact("user_population", "Which user population must be accommodated?", "Changes ergonomic limits.", "safety"),
            _fact("contact_geometry", "What measured contact geometry is available?", "Sets shell shape and fit.", "fit", units=["mm", "in"]),
            _fact("skin_contact_material", "What skin-contact material constraints apply?", "Changes material safety.", "material"),
        ],
    ),
    "fastener": ClarificationSchema(
        schema_id="fastener",
        facts=[
            _fact("joined_stack", "What materials and thicknesses are joined?", "Determines grip and thread engagement.", "fit"),
            _fact("fastener_load", "What loads act on the joint?", "Required for joint safety.", "safety"),
            _fact("service_access", "What installation and service access exists?", "Changes drive and assembly choice.", "manufacturability"),
        ],
    ),
    "load_case": ClarificationSchema(
        schema_id="load-case",
        facts=[
            _fact("loads", "What load magnitudes, directions, and durations apply?", "Defines the analysis inputs.", "safety"),
            _fact("boundary_conditions", "What constraints and contacts apply?", "Defines the analysis model.", "interface"),
            _fact("safety_factor", "What safety factor or standard governs?", "Defines acceptance criteria.", "safety"),
        ],
    ),
    "cam_setup": ClarificationSchema(
        schema_id="cam-setup",
        facts=[
            _fact("stock", "What are the stock material and measured dimensions?", "Defines the machining envelope.", "material"),
            _fact("work_coordinate", "Where is the work coordinate origin?", "Defines every toolpath pose.", "interface"),
            _fact("machine_tools", "Which machine, cutters, and holders are available?", "Constrains executable operations.", "process"),
        ],
    ),
}
