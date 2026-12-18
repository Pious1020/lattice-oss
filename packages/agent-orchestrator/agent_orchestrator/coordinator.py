"""Universal, capability-driven assistant turn coordinator.

This is the transport-neutral orchestration surface.  It persists intake before
spend, blocks on material clarification, exposes only registered tool schemas to
the governed Router, executes calls through a bounded ToolRuntime-compatible
object, and derives capability claims from evidence rather than intent.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event, RLock, get_ident
from typing import Any, Literal, Protocol

from cad_ir import BuildPlan, UnmetRequirement
from design_state import (
    ApprovalDecision,
    Artifact,
    Assumption,
    AttachmentRef,
    BUILTIN_CLARIFICATION_SCHEMAS,
    CapabilityTierName,
    ClarificationQuestion,
    ClarificationSchema,
    Conversation,
    ConversationTurn,
    EngineeringStatus,
    EngineeringValidation,
    EvidenceReference,
    GenerationRecord,
    MeasuredEvidence,
    Requirement,
    StateStore,
    ToolCallRecord,
    ToolPlan,
    ToolPlanNode,
    UserAnswer,
    apply_safe_defaults,
    blocking_questions,
    plan_schema_clarifications,
)
from design_state.engineering import utc_now
from model_router.router import AUTHORING_MODEL_ID, ProviderToolCall

from . import cad_verification as _cad_verification
from .capability_evidence import build_capability_state
from .clarification_service import ClarificationService
from .contextfish_shadow import (
    CancellationSignal,
    ContextFishShadowError,
    ContextFishShadowObserver,
    build_shadow_snapshot,
    failure_result as contextfish_failure_result,
    normalize_observer_result,
    shadow_audit_payload,
)
from .event_journal import EventJournal
from .generated_cad import (
    GENERATED_CAD_ARTIFACT_CONTRACT_VERSION,
    GeneratedCadExecutionError,
    GeneratedCadRequest,
    GeneratedCadRequestError,
    is_generated_cad_opt_in,
)
from .full_plan import (
    QuantitativeClaim,
    extract_requested_features,
    full_plan_structural_verification_checks,
    uncovered_native_quantitative_claims,
    uncovered_quantitative_claims,
)
from .tool_discovery import CapabilityRegistry, ProviderDescriptor, ToolDiscoveryError
from .verification_adapters import (
    declared_output_structure_for_build_plan,
    scope_artifact_integrity_check,
)


TurnMode = Literal["guided", "autopilot", "advanced"]
OutcomeStatus = Literal[
    "blocked",
    "canceled",
    "completed",
    "failed",
    "provider_rate_limited",
    "in_progress",
    "rejected",
    "unsupported",
]

_GEOMETRY_KINDS = {"dxf", "glb", "step", "stl"}
_ARTIFACT_KINDS = {
    "bom_csv",
    "dxf",
    "facts",
    "glb",
    "other",
    "package_zip",
    "part_ir",
    "postconditions",
    "report_md",
    "scene_json",
    "script",
    "step",
    "stl",
}
_TERMINAL = {"canceled", "completed", "failed", "provider_rate_limited", "rejected", "unsupported"}


def _is_provider_rate_limited_failure(reason: object) -> bool:
    if not isinstance(reason, str):
        return False
    return bool(
        re.search(
            r"(?:Cerebras|ZAI|Z\.AI)(?:RateLimit|HTTPError).*HTTP 429|"
            r"provider[_ -]rate[_ -]limited",
            reason,
            re.IGNORECASE,
        )
    )

_MAX_OUTCOME_UNMET_REQUIREMENTS = 128
_MAX_OUTCOME_UNMET_NODE_IDS = 256
_AUTHORING_USAGE_LOCK = RLock()
_ACTIVE_AUTHORING_USAGE_SOURCES: list[tuple[Any, Any, Any]] = []
_DIMENSION = re.compile(
    r"\b(length|width|height|depth|thickness|diameter|radius|clearance)\b"
    r"(?:\s*[:=]\s*|\s+(?:is|of)\s+)(-?\d+(?:\.\d+)?)\s*"
    r"(mm|cm|m|in|inch|inches)\b",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|[\r\n]+")
_POSITIVE_FACT = re.compile(
    r"(?:clearance|depth|diameter|height|length|mass|radius|thickness|width)(?:_|$)",
    re.IGNORECASE,
)
_EXPLICIT_SKETCH_INTENT = re.compile(
    r"\b(?:sketch|outline|wireframe)\b|\b2\s*[- ]?\s*d(?:\s+(?:drawing|outline|profile))?\b",
    re.IGNORECASE,
)
_PHYSICAL_DESIGN_ACTION = re.compile(
    r"(?:^\s*|[,.;!?]\s*|\b(?:also|and|then)\s+)"
    r"(?:(?:kindly|please)\s+|(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
    r"(?:add|build|construct|create|design|fabricate|generate|make|model|produce|redesign)\b",
    re.IGNORECASE,
)
_MEASUREMENT_INSPECTION_REQUEST = re.compile(
    r"^\s*(?:(?:kindly|please)\s+|(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
    r"(?:"
    r"analy[sz]e|assess|calculate|check|compare|determine|evaluate|inspect|measure|"
    r"report|simulate|test|validate|verify|"
    r"(?:give(?:\s+me)?|perform|provide|return|run)\s+(?:an?\s+|the\s+)?"
    r"(?:analysis|assessment|calculation|check|comparison|evaluation|inspection|"
    r"measurement|report|simulation|test|validation|verification)|"
    r"(?:analysis|assessment|calculation|comparison|evaluation|inspection|measurement|"
    r"simulation|validation|verification)\b|"
    r"(?:how|what|which)\b"
    r")\b",
    re.IGNORECASE,
)
_NON_DESIGN_KNOWLEDGE_REQUEST = re.compile(
    r"^\s*(?:(?:kindly|please)\s+)?"
    r"(?:describe|explain|find|look\s+up|research|summarize|teach|tell\s+me)\b",
    re.IGNORECASE,
)
_NON_DESIGN_QUESTION = re.compile(
    r"^\s*(?:why|how|what|which|when|where|who|does|do|is|are)\b",
    re.IGNORECASE,
)
_DECLARATIVE_DOCUMENT_CONTEXT = re.compile(
    r"^\s*(?:(?:the|this|that|my|our|an?)\s+)?"
    r"(?:assembly|design|document|model|part|component)\s+"
    r"(?:has|have|is|are|contains?|includes?|uses?|weighs?)\b",
    re.IGNORECASE,
)
_COMPOSITIONAL_DESIGN_SIGNAL = re.compile(
    r"(?:"
    r"\b\d+(?:\.\d+)?\s*(?:mm|cm|m|in|inch|inches|deg|degree|degrees)\b|"
    r"\b(?:assembly|body|bore|boss|cavity|chamfer|clearance|component|datum|"
    r"diameter|envelope|extrusion|fillet|fit|frame|hex|hole|interface|joint|"
    r"material|mesh|part|pattern|profile|rib|shell|slot|solid|surface|sweep|"
    r"teeth|threaded?|thickness|tolerance|vent|wall)\b"
    r")",
    re.IGNORECASE,
)
_EXISTING_DOCUMENT_EDIT_ACTION = re.compile(
    r"(?:^\s*|[,.;!?]\s*|\b(?:also|and|then)\s+)"
    r"(?:(?:kindly|please)\s+|(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
    r"(?:add|adjust|alter|change|delete|edit|enlarge|extend|fillet|increase|decrease|"
    r"make|modify|move|remove|replace|resize|revise|rotate|scale|suppress|thicken|"
    r"thin|update)\b",
    re.IGNORECASE,
)
_EXISTING_DOCUMENT_REFERENCE = re.compile(
    r"\b(?:attached|current|existing|open|that|this)\s+"
    r"(?:assembly|design|document|model|part)\b",
    re.IGNORECASE,
)
_SOLID_ARTIFACT_TYPES = frozenset({"brep", "solid", "step", "stl"})
_ADVANCED_SOLID_TOOLS = frozenset(
    {
        "advanced_cad.form_sculpt",
        "advanced_cad.stitch",
        "advanced_cad.thicken",
    }
)
_PLANNING_SYSTEM_PROMPT = (
    "Plan this engineering turn using only registered tool calls. Do not claim "
    "unmeasured evidence, invent host paths, or approve release. A physical part "
    "must include at least one solid-producing call; independent sketch lines are "
    "not a 3D result. When no prior document exists, solid.extrude accepts an inline "
    'profile such as {"type":"rectangle","width_mm":40,"height_mm":6}, '
    '{"type":"circle","radius_mm":5}, or '
    '{"type":"polygon","points_mm":[[0,0],[40,0],[40,6],[0,6]],"closed":true}, '
    "plus a positive distance in millimeters. For a new inline extrusion, omit "
    "document and plan; material and display names are requirement metadata, not "
    "embedded CAD documents. Use a sketch-only plan only when the "
    "user explicitly requests a sketch or 2D outline. Assembly and inspection turns "
    "may use their registered non-solid tools."
)
_SOLID_PLAN_FAILURE = (
    "The requested physical 3D design has no solid-producing tool call. Add solid.extrude "
    "with an inline rectangle, circle, or closed polygon profile and a positive distance, "
    "or another registered solid-producing tool; sketch entities alone are not a 3D part."
)
_RENDERABLE_ARTIFACT_MEDIA = {
    "step": "model/step",
    "stl": "model/stl",
}
_FULL_PLAN_TOOL_ID = "cad.build_plan"
_GENERATED_CAD_TOOL_ID = "cad.generated_part"
_GENERATED_WORKBENCH_PLANNER = "lattice:generated-engineering-workbench@1"
_LEGACY_GENERATED_CAD_PLANNER = "experimental:generated-cad@1"
_GEAR_SHAFT_DIAMETER_FACT = "shaft_diameter"
_GEAR_SHAFT_DIAMETER_SCHEMA = ClarificationSchema.model_validate(
    {
        "schema_id": "gear-shaft-bore",
        "facts": [
            {
                "key": _GEAR_SHAFT_DIAMETER_FACT,
                "question": "What is the measured shaft diameter?",
                "why_needed": "The shaft diameter fixes the irreversible mating bore geometry.",
                "materiality": "fit",
                "affected_tools": [_FULL_PLAN_TOOL_ID, "engineering-validation"],
                "affected_entities": ["gear-bore"],
                "accepted_units": ["mm", "in"],
                "accepted_options": [],
                "blocking": True,
                "safe_default": None,
                "safe_reversible": False,
                "provenance": {"kind": "native_full_plan_preflight"},
            }
        ],
    }
)
_PREFLIGHT_PROCEED = "PROCEED"
_PREFLIGHT_ASK = "ASK"
_PREFLIGHT_TAXONOMY_GAP = "TAXONOMY_GAP"


class _PlanningCanceled(RuntimeError):
    """Internal control flow for a turn canceled during governed planning."""


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("orchestration state must be strict JSON") from exc


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _stable_id(prefix: str, *parts: Any) -> str:
    return f"{prefix}-{_digest(parts)[:20]}"


def _normalize_model_tool_arguments(
    tool_id: str, arguments: Mapping[str, Any]
) -> dict[str, Any]:
    """Drop non-IR document hints from a new inline extrusion.

    Model providers sometimes place a display name or material hint in the
    ``document`` field even though the parametric provider reserves that field
    for a complete, stable-ID CAD document.  Those facts remain in the turn's
    requirements; treating them as executable IR makes an otherwise valid new
    solid fail before geometry generation.  Real embedded documents/plans keep
    their feature collection and are never rewritten here.
    """

    normalized = dict(arguments)
    if tool_id != "solid.extrude" or not isinstance(normalized.get("profile"), Mapping):
        return normalized
    for field in ("document", "plan"):
        if field not in normalized:
            continue
        value = normalized.get(field)
        stable_document = (
            isinstance(value, Mapping)
            and isinstance(value.get("features"), (list, tuple))
            and isinstance(value.get("document_id", value.get("id")), str)
        )
        if not stable_document:
            normalized.pop(field)
    return normalized


def _full_hash(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a full SHA-256 digest")
    normalized = value.removeprefix("sha256:").casefold()
    if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
        raise ValueError(f"{label} must be a full SHA-256 digest")
    return normalized


def _explicitly_requests_sketch(text: str) -> bool:
    return _EXPLICIT_SKETCH_INTENT.search(text) is not None


def _requests_existing_document_edit(text: str, *, has_existing_document: bool) -> bool:
    explicit_reference = _EXISTING_DOCUMENT_REFERENCE.search(text) is not None
    edit_action = _EXISTING_DOCUMENT_EDIT_ACTION.search(text) is not None or (
        explicit_reference and _PHYSICAL_DESIGN_ACTION.search(text) is not None
    )
    return edit_action and (has_existing_document or explicit_reference)


def _requests_physical_part(text: str) -> bool:
    """Route whole-part briefs by default instead of guessing their noun vocabulary."""

    if (
        not text.strip()
        or _explicitly_requests_sketch(text)
        or _NON_DESIGN_KNOWLEDGE_REQUEST.search(text) is not None
        or (
            _PHYSICAL_DESIGN_ACTION.search(text) is None
            and (
                _NON_DESIGN_QUESTION.search(text) is not None
                or _DECLARATIVE_DOCUMENT_CONTEXT.search(text) is not None
            )
        )
    ):
        return False
    measurement_or_inspection_only = (
        _MEASUREMENT_INSPECTION_REQUEST.search(text) is not None
        and _PHYSICAL_DESIGN_ACTION.search(text) is None
    )
    physical_intent = (
        _PHYSICAL_DESIGN_ACTION.search(text) is not None
        or _COMPOSITIONAL_DESIGN_SIGNAL.search(text) is not None
    )
    return (
        physical_intent
        and not measurement_or_inspection_only
        and not _requests_existing_document_edit(
            text,
            has_existing_document=False,
        )
    )


def _routes_to_full_plan(text: str, *, has_existing_document: bool) -> bool:
    return _requests_physical_part(text) and not (
        _requests_existing_document_edit(
            text,
            has_existing_document=has_existing_document,
        )
    )


def _clarification_preflight_decision(
    text: str,
    facts: Mapping[str, Any],
    *,
    full_plan_route: bool,
    generated_cad_route: bool,
) -> Literal["PROCEED", "ASK", "TAXONOMY_GAP"]:
    if generated_cad_route or not full_plan_route:
        return _PREFLIGHT_PROCEED
    object_type, _requested = extract_requested_features(text)
    if object_type == "generic_part" and re.search(
        r"\b(?:impeller|pulley|engine|turbine)s?\b",
        text,
        re.IGNORECASE,
    ):
        return _PREFLIGHT_TAXONOMY_GAP
    if object_type != "gear":
        return _PREFLIGHT_PROCEED
    if re.search(
        r"\b(?:spline|sprocket|ratchet|pawl|clutch|bearing|set\s+screw|chain|belt)s?\b",
        text,
        re.IGNORECASE,
    ):
        return _PREFLIGHT_TAXONOMY_GAP
    if not _gear_shaft_mount_intent(text):
        return _PREFLIGHT_PROCEED
    if _bound_gear_shaft_diameter_mm(facts) is not None:
        return _PREFLIGHT_PROCEED
    if _brief_gear_shaft_diameter_mm(text) is not None:
        return _PREFLIGHT_PROCEED
    return _PREFLIGHT_ASK


def _gear_shaft_mount_intent(text: str) -> bool:
    patterns = (
        r"\bshaft[- ]mount(?:ed|ing)?\b",
        r"\b(?:mount|mounts|mounted|mounting|fit|fits|fitted|mate|mates|mated|install|installs|installed)\b"
        r"[^.;\n]{0,48}\b(?:on|onto|over|to|with)\s+(?:an?\s+|the\s+|my\s+)?shaft\b",
        r"\bgear\b[^.;\n]{0,32}\bfor\s+(?:an?\s+|the\s+|my\s+)?shaft\b",
    )
    return any(re.search(pattern, text, re.IGNORECASE) is not None for pattern in patterns)


def _brief_gear_shaft_diameter_mm(text: str) -> float | None:
    number = r"(?P<value>\d+(?:\.\d+)?|\.\d+)"
    unit = r"(?P<unit>mm|millimet(?:er|re)s?|in|inch(?:es)?)"
    subject = r"(?:shaft(?:\s+hole)?|bore)"
    patterns = (
        rf"\b{subject}\s+(?:outside\s+)?diameter\s*(?:is|of|[:=])?\s*{number}\s*{unit}\b",
        rf"\bbore\s*(?:is|of|[:=])?\s*{number}\s*{unit}\b",
        rf"(?<![\w.]){number}\s*{unit}\s+(?:diameter\s+)?{subject}\b",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match is None:
            continue
        return _shaft_diameter_mm(
            {"value": float(match.group("value")), "unit": match.group("unit")}
        )
    return None


def _shaft_diameter_mm(value: Any) -> float:
    unit = "mm"
    numeric = value
    if isinstance(value, Mapping):
        numeric = value.get("value")
        unit_value = value.get("unit")
        if not isinstance(unit_value, str):
            raise ValueError("shaft diameter must include unit mm or in")
        unit = unit_value.casefold()
    if isinstance(numeric, bool) or not isinstance(numeric, (int, float)):
        raise ValueError("shaft diameter value must be numeric")
    diameter = float(numeric)
    if not math.isfinite(diameter) or diameter <= 0.0:
        raise ValueError("shaft diameter must be finite and positive")
    if unit in {"in", "inch", "inches"}:
        diameter *= 25.4
    elif unit not in {"mm", "millimeter", "millimeters", "millimetre", "millimetres"}:
        raise ValueError("shaft diameter unit must be mm or in")
    if diameter > 1_000_000.0:
        raise ValueError("shaft diameter exceeds the bounded geometry range")
    return diameter


def _bound_gear_shaft_diameter_mm(facts: Mapping[str, Any] | object) -> float | None:
    if not isinstance(facts, Mapping):
        return None
    aliases = (
        (_GEAR_SHAFT_DIAMETER_FACT, False),
        ("bore_diameter", False),
        ("shaft_diameter_mm", True),
        ("bore_diameter_mm", True),
    )
    for key, millimeters in aliases:
        if key not in facts or facts[key] is None:
            continue
        value = facts[key]
        if millimeters and not isinstance(value, Mapping):
            value = {"value": value, "unit": "mm"}
        return _shaft_diameter_mm(value)
    return None


def _request_with_bound_clarifications(request: str, facts: Mapping[str, Any] | object) -> str:
    object_type, _requested = extract_requested_features(request)
    if object_type != "gear" or not _gear_shaft_mount_intent(request):
        return request
    diameter_mm = _bound_gear_shaft_diameter_mm(facts)
    if diameter_mm is None:
        return request
    return (
        f"{request.rstrip()} Clarified requirement: gear shaft bore hole "
        f"{diameter_mm:.12g} mm diameter."
    )


def _require_bound_gear_shaft_bore(
    build_plan: BuildPlan,
    facts: Mapping[str, Any] | object,
    *,
    request: str,
) -> None:
    object_type, _requested = extract_requested_features(request)
    diameter_mm = _bound_gear_shaft_diameter_mm(facts)
    if (
        object_type != "gear"
        or not _gear_shaft_mount_intent(request)
        or diameter_mm is None
        or build_plan.object_type != "gear"
    ):
        return
    bore_requirement_ids = {
        item.id
        for item in build_plan.requested_features
        if item.id == "gear-bore"
        or "hole" in item.acceptable_kinds
        or "solid.hole" in item.acceptable_kinds
    }
    if not bore_requirement_ids:
        raise RuntimeError(
            "clarified shaft diameter did not produce a requested gear-bore feature"
        )
    matching = [
        node
        for node in build_plan.nodes
        if not node.suppressed
        and node.kind in {"hole", "solid.hole"}
        and bore_requirement_ids.intersection(node.provenance.requirement_ids)
    ]
    if not matching:
        raise RuntimeError(
            "clarified shaft diameter did not produce a provenance-bound bore node"
        )
    if not any(
        isinstance(node.parameters.get("diameter_mm"), (int, float))
        and not isinstance(node.parameters.get("diameter_mm"), bool)
        and math.isclose(
            float(node.parameters["diameter_mm"]),
            diameter_mm,
            rel_tol=0.0,
            abs_tol=1.0e-6,
        )
        for node in matching
    ):
        raise RuntimeError(
            "authored gear bore diameter does not match the answered shaft diameter"
        )


def _require_bound_gear_bore_verification(
    run_requirements: Mapping[str, Any],
    facts: Mapping[str, Any] | object,
    *,
    request: str,
) -> None:
    object_type, _requested = extract_requested_features(request)
    diameter_mm = _bound_gear_shaft_diameter_mm(facts)
    if (
        object_type != "gear"
        or not _gear_shaft_mount_intent(request)
        or diameter_mm is None
    ):
        return
    checks = run_requirements.get("required_checks")
    if not isinstance(checks, Sequence) or isinstance(checks, (str, bytes)):
        raise RuntimeError("clarified gear-bore verification requirements are invalid")
    if not any(
        isinstance(item, _cad_verification.CheckRequirement)
        and item.kind == "hole_diameter"
        and item.expected.get("feature_id") == "gear-bore"
        and isinstance(item.expected.get("diameter_mm"), (int, float))
        and not isinstance(item.expected.get("diameter_mm"), bool)
        and math.isclose(
            float(item.expected["diameter_mm"]),
            diameter_mm,
            rel_tol=0.0,
            abs_tol=1.0e-6,
        )
        for item in checks
    ):
        raise RuntimeError(
            "clarified shaft diameter did not produce a required bore-diameter assertion"
        )


def _produces_solid(descriptor: ProviderDescriptor) -> bool:
    tool_id = descriptor.tool_id.casefold()
    artifact_types = {
        str(item).casefold() for item in descriptor.produced_artifact_types
    }
    return (
        tool_id.startswith("solid.")
        or tool_id in _ADVANCED_SOLID_TOOLS
        or descriptor.category.casefold() == "solid_feature"
        or bool(artifact_types & _SOLID_ARTIFACT_TYPES)
    )


def _contextfish_value_kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, (list, tuple)):
        return "array"
    raise ValueError("ContextFish fact metadata requires strict JSON values")


@dataclass(frozen=True, slots=True)
class TurnSettings:
    mode: TurnMode = "guided"
    allow_research: bool = False
    capabilities: tuple[str, ...] = ()
    relevant_tool_ids: tuple[str, ...] | None = None
    approved_tool_ids: tuple[str, ...] = ()
    max_repair_attempts: int = 2
    max_visible_tools: int = 16
    # The authoring model reasons before emitting content and both are billed
    # against this budget.  At 2,048 the reasoning consumed the whole allowance
    # and the provider returned a message carrying no content at all, failing
    # the turn.  Clients that do not set this explicitly — including the native
    # app — inherit this default, so it must be a workable budget, not a floor.
    max_tokens: int = 16_384
    validation_policy_version: str = "orchestrator-validation@1"

    def __post_init__(self) -> None:
        if self.mode not in {"guided", "autopilot", "advanced"}:
            raise ValueError("turn mode must be guided, autopilot, or advanced")
        if not isinstance(self.allow_research, bool):
            raise ValueError("allow_research must be boolean")
        object.__setattr__(self, "capabilities", _sorted_text(self.capabilities, "capabilities"))
        object.__setattr__(
            self,
            "approved_tool_ids",
            _sorted_text(self.approved_tool_ids, "approved_tool_ids"),
        )
        if self.relevant_tool_ids is not None:
            object.__setattr__(
                self,
                "relevant_tool_ids",
                _sorted_text(self.relevant_tool_ids, "relevant_tool_ids"),
            )
        if (
            isinstance(self.max_repair_attempts, bool)
            or not isinstance(self.max_repair_attempts, int)
            or not 0 <= self.max_repair_attempts <= 5
        ):
            raise ValueError("max_repair_attempts must be between 0 and 5")
        if (
            isinstance(self.max_visible_tools, bool)
            or not isinstance(self.max_visible_tools, int)
            or not 1 <= self.max_visible_tools <= 64
        ):
            raise ValueError("max_visible_tools must be between 1 and 64")
        if (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or not 1 <= self.max_tokens <= 32_768
        ):
            raise ValueError("max_tokens must be between 1 and 32768")
        if not isinstance(self.validation_policy_version, str) or not self.validation_policy_version:
            raise ValueError("validation_policy_version must be non-empty text")

    @classmethod
    def from_value(
        cls,
        value: "TurnSettings | Mapping[str, Any] | None",
        *,
        default_repairs: int,
    ) -> "TurnSettings":
        if value is None:
            return cls(max_repair_attempts=default_repairs)
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise TypeError("settings must be TurnSettings or a mapping")
        allowed = {
            "mode",
            "allow_research",
            "capabilities",
            "relevant_tool_ids",
            "approved_tool_ids",
            "max_repair_attempts",
            "max_visible_tools",
            "max_tokens",
            "validation_policy_version",
        }
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"unsupported turn settings: {sorted(unknown)!r}")
        payload = dict(value)
        payload.setdefault("max_repair_attempts", default_repairs)
        return cls(**payload)

    def as_mapping(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "allow_research": self.allow_research,
            "capabilities": list(self.capabilities),
            "relevant_tool_ids": (
                list(self.relevant_tool_ids) if self.relevant_tool_ids is not None else None
            ),
            "approved_tool_ids": list(self.approved_tool_ids),
            "max_repair_attempts": self.max_repair_attempts,
            "max_visible_tools": self.max_visible_tools,
            "max_tokens": self.max_tokens,
            "validation_policy_version": self.validation_policy_version,
        }


def _sorted_text(values: Iterable[str], label: str) -> tuple[str, ...]:
    if isinstance(values, str):
        raise ValueError(f"{label} must be an iterable of identifiers")
    records = tuple(values)
    if any(not isinstance(item, str) or not item.strip() for item in records):
        raise ValueError(f"{label} must contain non-empty text")
    return tuple(sorted(set(records)))


@dataclass(frozen=True, slots=True)
class ValidationFinding:
    check_id: str
    status: EngineeringStatus | str
    target_ids: tuple[str, ...]
    evidence: tuple[EvidenceReference, ...] = ()
    message: str = ""
    policy_version: str = "validator-adapter@1"

    def __post_init__(self) -> None:
        if not isinstance(self.check_id, str) or not self.check_id:
            raise ValueError("validation check_id must be non-empty")
        object.__setattr__(self, "status", EngineeringStatus(self.status))
        object.__setattr__(self, "target_ids", tuple(self.target_ids))
        object.__setattr__(self, "evidence", tuple(self.evidence))


class ValidatorAdapter(Protocol):
    def validate(
        self,
        *,
        node: ToolPlanNode,
        result: Mapping[str, Any],
        artifacts: Sequence[Artifact],
        generation: str,
    ) -> Iterable[ValidationFinding | EngineeringValidation | Mapping[str, Any]]:
        """Return typed, evidence-aware validation findings."""


@dataclass(frozen=True, slots=True)
class TurnOutcome:
    turn_id: str
    assistant_turn_id: str
    conversation_id: str
    generation: str
    status: OutcomeStatus
    question_ids: tuple[str, ...] = ()
    plan_ids: tuple[str, ...] = ()
    artifact_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    validation_ids: tuple[str, ...] = ()
    capability_state_id: str | None = None
    generation_record_id: str | None = None
    event_cursor: str | None = None
    message: str = ""
    verification_report: Mapping[str, Any] | None = None
    unmet_requirements: tuple[UnmetRequirement, ...] = ()
    model_usage: tuple[_cad_verification.ModelUsage, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "assistant_turn_id": self.assistant_turn_id,
            "conversation_id": self.conversation_id,
            "generation": self.generation,
            "status": self.status,
            "question_ids": list(self.question_ids),
            "plan_ids": list(self.plan_ids),
            "artifact_ids": list(self.artifact_ids),
            "evidence_ids": list(self.evidence_ids),
            "validation_ids": list(self.validation_ids),
            "capability_state_id": self.capability_state_id,
            "generation_record_id": self.generation_record_id,
            "event_cursor": self.event_cursor,
            "message": self.message,
            "verification_report": (
                dict(self.verification_report)
                if self.verification_report is not None
                else None
            ),
            "unmet_requirements": [
                {
                    "requirement_id": item.requirement_id,
                    "code": item.code,
                    "message": item.message,
                    "node_ids": list(item.node_ids),
                }
                for item in self.unmet_requirements
            ],
            "model_usage": [item.to_dict() for item in self.model_usage],
        }


@dataclass(slots=True)
class _ExecutionResult:
    status: Literal["success", "failure", "canceled"]
    reason: str = ""
    repairable: bool = True


class _ReadOnlyCancellation:
    """Event-compatible view that cannot cancel its owning turn."""

    __slots__ = ("__source",)

    def __init__(self, source: Event) -> None:
        self.__source = source

    def is_set(self) -> bool:
        return self.__source.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self.__source.wait(timeout)


class _AuthoringUsageRouterProxy:
    """Capture exact usage returned by one governed authoring-router call scope."""

    __slots__ = (
        "__captured",
        "__owner_thread_id",
        "__purpose",
        "__source_router",
        "__tainted",
    )

    def __init__(self, router: Any, *, purpose: str) -> None:
        self.__source_router = router
        self.__purpose = purpose
        self.__owner_thread_id = get_ident()
        self.__captured: list[_cad_verification.ModelUsage] = []
        self.__tainted = False

    @property
    def source_router(self) -> Any:
        self._require_owner()
        return self.__source_router

    def __getattr__(self, name: str) -> Any:
        self._require_owner()
        return getattr(self.__source_router, name)

    def call(
        self,
        task: str,
        prompt: str,
        attempt: int = 0,
        max_tokens: int = 2_048,
    ) -> str:
        text, _input_tokens, _output_tokens = self.call_with_usage(
            task,
            prompt,
            attempt=attempt,
            max_tokens=max_tokens,
        )
        return text

    def call_with_usage(
        self,
        task: str,
        prompt: str,
        attempt: int = 0,
        max_tokens: int = 2_048,
    ) -> tuple[str, int, int]:
        return self._capture(
            "call_with_usage",
            task,
            prompt,
            attempt=attempt,
            max_tokens=max_tokens,
        )

    def call_with_usage_bounded(
        self,
        task: str,
        prompt: str,
        attempt: int = 0,
        max_tokens: int = 2_048,
        **kwargs: Any,
    ) -> tuple[str, int, int]:
        return self._capture(
            "call_with_usage_bounded",
            task,
            prompt,
            attempt=attempt,
            max_tokens=max_tokens,
            **kwargs,
        )

    def invalidate(self) -> None:
        self._require_owner()
        self.__tainted = True

    def result(self) -> tuple[_cad_verification.ModelUsage, ...] | None:
        self._require_owner()
        if self.__tainted or not self.__captured:
            return None
        return tuple(self.__captured)

    def _capture(
        self,
        method_name: str,
        task: str,
        prompt: str,
        *,
        attempt: int,
        max_tokens: int,
        **kwargs: Any,
    ) -> tuple[str, int, int]:
        self._require_owner()
        if task != "cad_authoring":
            self.__tainted = True
            raise RuntimeError("full-plan authorer used an unexpected model route")
        if len(self.__captured) >= _cad_verification.MAX_REPORT_SEQUENCE_ENTRIES:
            self.__tainted = True
            raise RuntimeError("authoring model usage exceeds the report bound")
        method = getattr(self.__source_router, method_name, None)
        if not callable(method):
            self.__tainted = True
            raise RuntimeError("authoring router cannot return exact model usage")
        try:
            result = method(
                task,
                prompt,
                attempt=attempt,
                max_tokens=max_tokens,
                **kwargs,
            )
            text, input_tokens, output_tokens = result
            if (
                not isinstance(text, str)
                or isinstance(input_tokens, bool)
                or not isinstance(input_tokens, int)
                or input_tokens < 0
                or isinstance(output_tokens, bool)
                or not isinstance(output_tokens, int)
                or output_tokens < 0
            ):
                raise RuntimeError("authoring router returned invalid model usage")
            models = getattr(self.__source_router, "models", {})
            model = models.get("authoring") if isinstance(models, Mapping) else None
            model_id = str(getattr(model, "model_id", AUTHORING_MODEL_ID))
            if model_id != AUTHORING_MODEL_ID:
                raise RuntimeError("authoring router selected an unexpected model")
            usage = _cad_verification.ModelUsage(
                provider="cerebras",
                model_id=model_id,
                purpose=self.__purpose,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                input_usd_per_mtok=(
                    _cad_verification.CEREBRAS_GPT_OSS_INPUT_USD_PER_MTOK
                ),
                output_usd_per_mtok=(
                    _cad_verification.CEREBRAS_GPT_OSS_OUTPUT_USD_PER_MTOK
                ),
            )
        except Exception:
            self.__tainted = True
            raise
        self.__captured.append(usage)
        return text, input_tokens, output_tokens

    def _require_owner(self) -> None:
        if get_ident() != self.__owner_thread_id:
            self.__tainted = True
            raise RuntimeError("full-plan authoring usage crossed its owner thread")


class AssistantCoordinator:
    """Persistent coordinator used by transports, CLIs, and deterministic tests."""

    def __init__(
        self,
        state_root: str | Path,
        *,
        registry: CapabilityRegistry,
        runtime: Any,
        router: Any,
        validator: ValidatorAdapter | None = None,
        dfma_evaluator: Any | None = None,
        artifact_reader: Any | None = None,
        shadow_observer: ContextFishShadowObserver | None = None,
        build_plan_authorer: Any | None = None,
        build_plan_executor: Any | None = None,
        generated_cad_executor: Any | None = None,
        generated_cad_capture: _cad_verification.ViewportCapture | None = None,
        generated_cad_measurements: _cad_verification.MeasurementRunner | None = None,
        generated_cad_configured: bool = False,
        generated_cad_containment_available: bool = False,
        verification_capture: _cad_verification.ViewportCapture | None = None,
        verification_inspector: _cad_verification.VisionInspector | None = None,
        verification_measurements: _cad_verification.MeasurementRunner | None = None,
        verification_max_iterations: int = (_cad_verification.DEFAULT_MAX_VERIFICATION_ITERATIONS),
        host_capabilities: Iterable[str] = (),
        max_repair_attempts: int = 2,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        if not isinstance(registry, CapabilityRegistry):
            raise TypeError("registry must be a CapabilityRegistry")
        if not callable(getattr(runtime, "execute", None)):
            raise TypeError("runtime must expose execute(...)")
        if not callable(getattr(router, "call_tool_turn", None)):
            raise TypeError("router must expose governed call_tool_turn(...)")
        if artifact_reader is not None and (
            not callable(getattr(artifact_reader, "resolve", None))
            or not callable(getattr(artifact_reader, "read_bytes", None))
        ):
            raise TypeError("artifact_reader must expose resolve(...) and read_bytes(...)")
        if shadow_observer is not None and not callable(
            getattr(shadow_observer, "observe", None)
        ):
            raise TypeError("shadow_observer must expose observe(...)")
        if (build_plan_authorer is None) != (build_plan_executor is None):
            raise ValueError("full-plan authorer and executor must be configured together")
        if build_plan_authorer is not None and not callable(
            getattr(build_plan_authorer, "author", None)
        ):
            raise TypeError("build_plan_authorer must expose author(...)")
        if build_plan_executor is not None and not callable(
            getattr(build_plan_executor, "execute", None)
        ):
            raise TypeError("build_plan_executor must expose execute(...)")
        if not isinstance(generated_cad_configured, bool):
            raise TypeError("generated_cad_configured must be boolean")
        if not isinstance(generated_cad_containment_available, bool) and not callable(
            generated_cad_containment_available
        ):
            raise TypeError(
                "generated_cad_containment_available must be boolean or a probe callable"
            )
        if generated_cad_executor is not None and not callable(
            getattr(generated_cad_executor, "execute", None)
        ):
            raise TypeError("generated_cad_executor must expose execute(...)")
        if (generated_cad_capture is None) != (generated_cad_measurements is None):
            raise ValueError("generated-CAD verification adapters must be configured together")
        if generated_cad_executor is not None and (
            generated_cad_capture is None or generated_cad_measurements is None
        ):
            raise ValueError(
                "generated-CAD execution requires artifact capture and measurement adapters"
            )
        if (
            generated_cad_executor is not None
            and isinstance(generated_cad_containment_available, bool)
            and not (generated_cad_configured and generated_cad_containment_available)
        ):
            # A probe callable is resolved lazily instead, so a containment
            # check that failed while the host was busy does not permanently
            # disable the executor. The capability surface and the turn entry
            # both consult it before any generated-CAD work runs.
            raise ValueError(
                "generated-CAD execution requires explicit configuration and strong containment"
            )
        for adapter, method, label in (
            (generated_cad_capture, "capture", "generated_cad_capture"),
            (generated_cad_measurements, "run", "generated_cad_measurements"),
        ):
            if adapter is not None and not callable(getattr(adapter, method, None)):
                raise TypeError(f"{label} must expose {method}(...)")
        verification_adapters = (
            verification_capture,
            verification_inspector,
            verification_measurements,
        )
        if any(item is not None for item in verification_adapters) and not all(
            item is not None for item in verification_adapters
        ):
            raise ValueError("verification adapters must be configured together")
        if generated_cad_executor is not None and verification_inspector is None:
            raise ValueError("generated-CAD execution requires the vision inspector")
        for adapter, method, label in (
            (verification_capture, "capture", "verification_capture"),
            (verification_inspector, "inspect", "verification_inspector"),
            (verification_measurements, "run", "verification_measurements"),
        ):
            if adapter is not None and not callable(getattr(adapter, method, None)):
                raise TypeError(f"{label} must expose {method}(...)")
        if (
            isinstance(verification_max_iterations, bool)
            or not isinstance(verification_max_iterations, int)
            or not 1 <= verification_max_iterations <= _cad_verification.MAX_VERIFICATION_ITERATIONS
        ):
            raise ValueError("verification_max_iterations must be between 1 and 5")
        if (
            isinstance(max_repair_attempts, bool)
            or not isinstance(max_repair_attempts, int)
            or not 0 <= max_repair_attempts <= 5
        ):
            raise ValueError("max_repair_attempts must be between 0 and 5")
        self.root = Path(state_root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_root = self.root / "state"
        self.store = StateStore(self.state_root)
        self.events = EventJournal(self.root / "events")
        self.registry = registry
        self.runtime = runtime
        self.router = router
        self.validator = validator
        self.dfma_evaluator = dfma_evaluator
        self.artifact_reader = artifact_reader
        self.shadow_observer = shadow_observer
        self.build_plan_authorer = build_plan_authorer
        self.build_plan_executor = build_plan_executor
        self.generated_cad_executor = generated_cad_executor
        self.generated_cad_capture = generated_cad_capture
        self.generated_cad_measurements = generated_cad_measurements
        self.generated_cad_configured = generated_cad_configured
        if isinstance(generated_cad_containment_available, bool):
            self._generated_cad_containment_probe = None
            self._generated_cad_containment_proven = generated_cad_containment_available
        else:
            self._generated_cad_containment_probe = generated_cad_containment_available
            self._generated_cad_containment_proven = False
        self.verification_capture = verification_capture
        self.verification_inspector = verification_inspector
        self.verification_measurements = verification_measurements
        self.verification_max_iterations = verification_max_iterations
        self.host_capabilities = _sorted_text(host_capabilities, "host_capabilities")
        self.max_repair_attempts = max_repair_attempts
        self.id_factory = id_factory or (lambda: uuid.uuid4().hex)
        self._cancellations: dict[str, Event] = {}
        self._state_lock = RLock()

    # --------------------------------------------------------------- public API

    @property
    def generated_cad_containment_available(self) -> bool:
        """Resolve strong generated-CAD containment, re-probing until it proves out.

        The probe launches real sandboxed children, so it can fail transiently
        when the host is saturated -- notably when the desktop app starts its
        backend while it is still compiling itself. Deciding once at startup
        would disable the feature for the whole session, so a probe callable is
        consulted lazily here. Only a successful proof is memoized; a failure is
        retried on the next query.
        """

        if self._generated_cad_containment_proven:
            return True
        if self._generated_cad_containment_probe is None:
            return False
        if bool(self._generated_cad_containment_probe()):
            self._generated_cad_containment_proven = True
        return self._generated_cad_containment_proven

    def generated_cad_capability(self) -> dict[str, Any]:
        """Return the bounded, truthful universal code-workbench surface."""

        available = (
            self.generated_cad_configured
            and self.generated_cad_containment_available
            and self.generated_cad_executor is not None
            and self.generated_cad_capture is not None
            and self.generated_cad_measurements is not None
            and self.verification_inspector is not None
        )
        reason_code = None
        if not self.generated_cad_configured:
            reason_code = "generated_engineering_workbench_disabled"
        elif not self.generated_cad_containment_available:
            reason_code = "generated_cad_containment_unavailable"
        elif not available:
            reason_code = "generated_cad_adapters_unavailable"
        return {
            "available": available,
            "configured": self.generated_cad_configured,
            "containment_available": self.generated_cad_containment_available,
            "experimental": False,
            "opt_in_prefix": None,
            "reason_code": reason_code,
            "scope": "project_local_generated_engineering_code",
            "standard_fallback": True,
        }

    def start_turn(
        self,
        text: str,
        *,
        conversation_id: str | None = None,
        attachments: Sequence[AttachmentRef | Mapping[str, Any]] = (),
        facts: Mapping[str, Any] | None = None,
        contradictions: Mapping[str, Sequence[str]] | None = None,
        unsafe_reasons: Sequence[str] = (),
        clarification_schema: ClarificationSchema | Mapping[str, Any] | None = None,
        settings: TurnSettings | Mapping[str, Any] | None = None,
        dfma_input: Mapping[str, Any] | None = None,
        parent_turn_id: str | None = None,
        _on_turn_started: Callable[[str], None] | None = None,
    ) -> TurnOutcome:
        if not isinstance(text, str) or not text.strip() or len(text) > 65_536:
            raise ValueError("turn text must be bounded non-empty text")
        resolved_settings = TurnSettings.from_value(
            settings, default_repairs=self.max_repair_attempts
        )
        if self.host_capabilities:
            resolved_settings = TurnSettings.from_value(
                {
                    **resolved_settings.as_mapping(),
                    "capabilities": sorted(
                        set(resolved_settings.capabilities) | set(self.host_capabilities)
                    ),
                },
                default_repairs=self.max_repair_attempts,
            )
        normalized_facts = dict(facts or {})
        _canonical(normalized_facts)
        normalized_dfma = dict(dfma_input) if dfma_input is not None else None
        if normalized_dfma is not None:
            _canonical(normalized_dfma)
        normalized_attachments = [
            item if isinstance(item, AttachmentRef) else AttachmentRef.model_validate(item)
            for item in attachments
        ]
        explicit_conflicts = {
            str(key): [str(item) for item in values]
            for key, values in dict(contradictions or {}).items()
        }
        detected_conflicts = _detect_text_contradictions(text)
        for key, values in explicit_conflicts.items():
            detected_conflicts.setdefault(key, []).extend(values)
            detected_conflicts[key] = sorted(set(detected_conflicts[key]))

        turn_id = self._new_id("turn")
        assistant_turn_id = self._new_id("turn")
        generation = self._new_id("gen")
        conversation_id = conversation_id or self._new_id("conv")
        requirements = _extract_requirements(text, turn_id=turn_id, generation=generation)
        schema = _resolve_schema(text, clarification_schema)
        generated_cad_route = is_generated_cad_opt_in(text)
        full_plan_route = (
            self.build_plan_authorer is not None
            and self.build_plan_executor is not None
            and _routes_to_full_plan(
                text,
                has_existing_document=parent_turn_id is not None,
            )
        )
        object_type, _requested = extract_requested_features(text)
        diameter_fact_keys = {
            _GEAR_SHAFT_DIAMETER_FACT,
            "bore_diameter",
            "shaft_diameter_mm",
            "bore_diameter_mm",
        }
        if (
            full_plan_route
            and not generated_cad_route
            and object_type == "gear"
            and _gear_shaft_mount_intent(text)
            and not diameter_fact_keys.intersection(normalized_facts)
            and (explicit_diameter_mm := _brief_gear_shaft_diameter_mm(text)) is not None
        ):
            normalized_facts[_GEAR_SHAFT_DIAMETER_FACT] = {
                "value": explicit_diameter_mm,
                "unit": "mm",
            }
        preflight_decision = _clarification_preflight_decision(
            text,
            normalized_facts,
            full_plan_route=full_plan_route,
            generated_cad_route=generated_cad_route,
        )
        if preflight_decision == _PREFLIGHT_ASK:
            schema = _GEAR_SHAFT_DIAMETER_SCHEMA
        elif generated_cad_route:
            # Generated CAD currently parses only turn.content; clarification
            # answers are not yet bound into its authoring or verification contract.
            schema = None
        elif full_plan_route:
            # Native full-plan authoring asks only for a bounded fact with an
            # enforced geometry and measurement path. Other omissions remain
            # authored assumptions or explicit unmet requirements.
            schema = None
        questions = _plan_questions(
            schema,
            normalized_facts,
            generation=generation,
            contradictions=detected_conflicts,
        )
        if preflight_decision == _PREFLIGHT_ASK:
            questions = questions[:1]
        assumptions: list[Assumption] = []
        if resolved_settings.mode == "autopilot" and questions:
            normalized_facts, assumptions = apply_safe_defaults(
                questions, normalized_facts, generation=generation
            )
        blockers = blocking_questions(questions, generation=generation)
        rejected = _unsafe_inputs(normalized_facts, unsafe_reasons)
        status: OutcomeStatus = "rejected" if rejected else "blocked" if blockers else "in_progress"
        user_status = "completed" if rejected else "blocked" if blockers else "in_progress"
        assistant_status = "completed" if rejected or blockers else "in_progress"
        assistant_content = (
            "The supplied inputs are unsafe or invalid and were rejected before planning."
            if rejected
            else "Clarification is required before model or tool execution."
            if blockers
            else "Engineering requirements recorded; capability planning is in progress."
        )
        context = {
            "schema_version": 1,
            "outcome_status": status,
            "assistant_turn_id": assistant_turn_id,
            "settings": resolved_settings.as_mapping(),
            "facts": normalized_facts,
            "contradictions": detected_conflicts,
            "unsafe_reasons": rejected,
            "clarification_schema": schema.model_dump(mode="json") if schema else None,
            "preflight_decision": preflight_decision,
            "requirement_ids": [item.id for item in requirements],
            "question_ids": [item.id for item in questions],
            "assumption_ids": [item.id for item in assumptions],
            "plan_ids": [],
            "artifact_ids": [],
            "artifact_types": {},
            "artifact_downloads": [],
            "evidence_ids": [],
            "validation_ids": [],
            "tool_call_ids": [],
            "capability_state_id": None,
            "generation_record_id": None,
            "dfma_input": normalized_dfma,
            "message": assistant_content,
        }
        user_turn = ConversationTurn(
            id=turn_id,
            conversation=conversation_id,
            role="user",
            content=text,
            attachments=normalized_attachments,
            parent_turn=parent_turn_id,
            generation=generation,
            created_at=utc_now(),
            status=user_status,
            orchestration=context,
        )
        assistant_turn = ConversationTurn(
            id=assistant_turn_id,
            conversation=conversation_id,
            role="assistant",
            content=assistant_content,
            parent_turn=turn_id,
            generation=generation,
            created_at=utc_now(),
            status=assistant_status,
            orchestration={"source_turn_id": turn_id, "outcome_status": status},
        )
        conversation = self._conversation(
            conversation_id, turn_ids=[turn_id, assistant_turn_id]
        )
        with self._state_lock:
            self._commit(
                [
                    conversation,
                    *requirements,
                    *questions,
                    *assumptions,
                    user_turn,
                    assistant_turn,
                ],
                f"Record assistant turn {turn_id}",
            )
            self.events.append(
                turn_id,
                generation,
                "turn_started",
                {
                    "attachment_count": len(normalized_attachments),
                    "mode": resolved_settings.mode,
                    "requirement_ids": context["requirement_ids"],
                },
            )
        if _on_turn_started is not None:
            _on_turn_started(turn_id)
        with self._state_lock:
            current = self._user_turn(turn_id)
            if current.orchestration.get("outcome_status") in _TERMINAL:
                return self._outcome(current)
            if rejected:
                self.events.append(
                    turn_id,
                    generation,
                    "input_rejected",
                    {"reasons": rejected},
                )
                return self._outcome(current)
            if blockers:
                self.events.append(
                    turn_id,
                    generation,
                    "clarification_required",
                    {"question_ids": [item.id for item in blockers]},
                )
                return self._outcome(current)
        if preflight_decision == _PREFLIGHT_TAXONOMY_GAP:
            # A taxonomy gap means the *native* path cannot express this object.
            # That is precisely the condition the generated workbench exists to
            # handle, so terminating here would discard the one mechanism that
            # can attempt it. Continue the turn when a capable generated path is
            # available and let the existing coverage-driven promotion route it;
            # finalize as unsupported only when there is genuinely nothing left
            # to try.
            #
            # Fallback ORDER is deliberate, and decomposition belongs ahead of
            # the generated workbench when it lands — insert it directly above
            # this capability check, not in place of it. Ordering rule: prefer
            # the path with the stronger truth-maker. Decomposition keeps every
            # sub-part inside the native taxonomy, where measurement stays
            # geometry-decidable; the generated workbench emits model-authored
            # source that is only trustworthy after replay plus two-sided
            # incidence. Reaching for the weaker truth-maker first would buy
            # coverage with evidence quality, which is the trade this product
            # exists to refuse.
            capability = self.generated_cad_capability()
            if capability.get("available") is not True:
                return self._finalize(
                    turn_id,
                    "unsupported",
                    "The requested physical object or feature is outside the bound "
                    "native taxonomy, and no generated CAD capability is available.",
                )
        return self._continue_turn(turn_id)

    def start_turn_observed(
        self,
        text: str,
        *,
        on_turn_started: Callable[[str], None],
        **kwargs: Any,
    ) -> TurnOutcome:
        """Start a turn and reveal its durable ID before model or tool work.

        Transports use this hook to bind cancellation to the persisted Goal 2
        turn while the synchronous planning/execution phase is still active.
        The callback runs only after the initial state generation commits.
        """

        if not callable(on_turn_started):
            raise TypeError("on_turn_started must be callable")
        return self.start_turn(
            text,
            _on_turn_started=on_turn_started,
            **kwargs,
        )

    def cancel_turn(self, turn_id: str) -> TurnOutcome:
        with self._state_lock:
            turn = self._user_turn(turn_id)
            context = dict(turn.orchestration)
            if context.get("outcome_status") in _TERMINAL:
                return self._outcome(turn)
            self._cancellations.setdefault(turn_id, Event()).set()
            context["outcome_status"] = "canceled"
            context["message"] = "Turn canceled; in-flight results cannot publish."
            assistant = self._assistant_turn(turn)
            changed: list[Any] = [
                turn.model_copy(update={"status": "canceled", "orchestration": context}),
                assistant.model_copy(
                    update={
                        "status": "canceled",
                        "content": context["message"],
                        "orchestration": {
                            **assistant.orchestration,
                            "outcome_status": "canceled",
                        },
                    }
                ),
            ]
            for plan_id in context.get("plan_ids", []):
                if self.store.exists(plan_id):
                    plan = self.store.load(plan_id)
                    if isinstance(plan, ToolPlan) and plan.status not in {
                        "completed",
                        "canceled",
                    }:
                        changed.append(plan.model_copy(update={"status": "canceled"}))
            self._commit(changed, f"Cancel assistant turn {turn_id}")
            self.events.append(turn_id, str(turn.generation), "turn_canceled", {})
            return self._outcome(changed[0])

    def replay_events(
        self, turn_id: str, *, after_event_id: str | int | None = None
    ) -> tuple[dict[str, Any], ...]:
        self._user_turn(turn_id)
        return self.events.replay(turn_id, after_event_id=after_event_id)

    def clarification_questions(self, turn_id: str) -> tuple[dict[str, Any], ...]:
        """Project the currently open questions through a bounded public shape."""

        turn = self._user_turn(turn_id)
        generation = str(turn.generation)
        public: list[dict[str, Any]] = []
        for question_id in turn.orchestration.get("question_ids", []):
            if not isinstance(question_id, str) or not self.store.exists(question_id):
                continue
            question = self.store.load(question_id)
            if (
                not isinstance(question, ClarificationQuestion)
                or question.status != "open"
                or question.question_generation != generation
                or not question.blocking
            ):
                continue
            public.append(
                {
                    "clarification_id": question.id,
                    "prompt": question.question,
                    "why_needed": question.why_needed,
                    "options": list(question.accepted_options or question.options),
                    "accepted_units": list(question.accepted_units),
                }
            )
        return tuple(public)

    def artifact_references(self, turn_id: str) -> tuple[dict[str, Any], ...]:
        """Return renderable metadata owned by one durable assistant turn.

        Store-private identifiers are deliberately omitted.  Every public
        record is revalidated against the canonical design-state artifact so a
        corrupted orchestration payload cannot manufacture a download.
        """

        turn = self._user_turn(turn_id)
        if turn.orchestration.get("outcome_status") != "completed":
            return ()
        records = turn.orchestration.get("artifact_downloads", ())
        if not isinstance(records, list) or len(records) > 64:
            raise ValueError("assistant artifact download index is invalid")
        public: list[dict[str, Any]] = []
        seen: set[str] = set()
        for record in records:
            normalized = self._validated_download_record(turn, record)
            artifact_id = normalized["artifact_id"]
            if artifact_id in seen:
                raise ValueError("assistant artifact download index contains duplicates")
            seen.add(artifact_id)
            public.append(
                {
                    key: normalized[key]
                    for key in (
                        "artifact_id",
                        "kind",
                        "media_type",
                        "sha256",
                        "size_bytes",
                        "generation",
                    )
                }
            )
        return tuple(public)

    def read_artifact(
        self,
        turn_id: str,
        artifact_id: str,
        expected_sha256: str,
        generation: str,
    ) -> bytes:
        """Read one exact-hash artifact after turn and generation ownership checks."""

        reader = self.artifact_reader
        if reader is None:
            raise RuntimeError("assistant artifact bytes are unavailable")
        turn = self._user_turn(turn_id)
        if turn.orchestration.get("outcome_status") != "completed":
            raise ValueError("assistant artifact turn is not successfully completed")
        records = turn.orchestration.get("artifact_downloads", ())
        if not isinstance(records, list) or len(records) > 64:
            raise ValueError("assistant artifact download index is invalid")
        matches = [
            self._validated_download_record(turn, record)
            for record in records
            if isinstance(record, Mapping) and record.get("artifact_id") == artifact_id
        ]
        if len(matches) != 1:
            raise ValueError("assistant artifact is not owned by this turn")
        record = matches[0]
        if record["sha256"] != expected_sha256 or record["generation"] != generation:
            raise ValueError("assistant artifact binding does not match the request")
        resolved = reader.resolve(
            record["store_artifact_id"],
            expected_sha256=expected_sha256,
            generation=generation,
        )
        ref = getattr(resolved, "ref", None)
        if (
            ref is None
            or getattr(ref, "id", None) != record["store_artifact_id"]
            or getattr(ref, "kind", None) != record["kind"]
            or getattr(ref, "media_type", None) != record["media_type"]
            or getattr(ref, "sha256", None) != expected_sha256
            or getattr(ref, "size_bytes", None) != record["size_bytes"]
            or getattr(ref, "generation", None) != generation
        ):
            raise RuntimeError("assistant artifact store returned a mismatched binding")
        content = reader.read_bytes(ref)
        if (
            not isinstance(content, bytes)
            or len(content) != record["size_bytes"]
            or hashlib.sha256(content).hexdigest() != expected_sha256
        ):
            raise RuntimeError("assistant artifact content failed verification")
        return content

    def _validated_download_record(
        self,
        turn: ConversationTurn,
        value: object,
    ) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise ValueError("assistant artifact download record is invalid")
        required = {
            "artifact_id",
            "store_artifact_id",
            "kind",
            "media_type",
            "sha256",
            "size_bytes",
            "generation",
        }
        if set(value) != required:
            raise ValueError("assistant artifact download record is invalid")
        record = dict(value)
        kind = record["kind"]
        if (
            kind not in _RENDERABLE_ARTIFACT_MEDIA
            or record["media_type"] != _RENDERABLE_ARTIFACT_MEDIA[kind]
            or record["generation"] != turn.generation
        ):
            raise ValueError("assistant artifact download type or generation is invalid")
        artifact_id = record["artifact_id"]
        if not isinstance(artifact_id, str) or not self.store.exists(artifact_id):
            raise ValueError("assistant artifact download record is not persisted")
        artifact = self.store.load(artifact_id)
        if (
            not isinstance(artifact, Artifact)
            or artifact.run != turn.id
            or artifact.source_generation != turn.generation
            or artifact.sha256 != record["sha256"]
            or artifact.size_bytes != record["size_bytes"]
            or artifact.kind != kind
            or record["sha256"] != _full_hash(record["sha256"], "artifact sha256")
            or isinstance(record["size_bytes"], bool)
            or not isinstance(record["size_bytes"], int)
            or not 1 <= record["size_bytes"] <= 64 * 1024 * 1024
            or not isinstance(record["store_artifact_id"], str)
            or not record["store_artifact_id"]
        ):
            raise ValueError("assistant artifact download binding is invalid")
        return record

    def resume_turn(self, turn_id: str) -> TurnOutcome:
        turn = self._user_turn(turn_id)
        context = dict(turn.orchestration)
        outcome_status = str(context.get("outcome_status", "in_progress"))
        if outcome_status in _TERMINAL:
            self._ensure_terminal_event(turn)
            return self._outcome(turn)
        generation = str(turn.generation)
        if outcome_status == "blocked":
            service = ClarificationService(self.state_root)
            readiness = service.resume_status(generation=generation)
            if not readiness["ready"]:
                return self._outcome(turn)
            context["facts"] = self._answered_facts(turn, dict(context.get("facts", {})))
            context["outcome_status"] = "in_progress"
            context["message"] = "Clarifications recorded; capability planning resumed."
            assistant = self._assistant_turn(turn)
            turn = turn.model_copy(update={"status": "in_progress", "orchestration": context})
            assistant = assistant.model_copy(
                update={
                    "status": "in_progress",
                    "content": context["message"],
                    "orchestration": {
                        **assistant.orchestration,
                        "outcome_status": "in_progress",
                    },
                }
            )
            self._commit([turn, assistant], f"Resume clarified turn {turn_id}")
            self.events.append(
                turn_id,
                generation,
                "clarification_resolved",
                {"answered_question_ids": readiness["answered_question_ids"]},
            )
        else:
            self.events.append(turn_id, generation, "turn_resumed", {})
        return self._continue_turn(turn_id)

    def answer_clarification(
        self,
        turn_id: str,
        question_id: str,
        value: Any,
        *,
        provenance: Mapping[str, Any],
        resume: bool = True,
    ) -> TurnOutcome:
        turn = self._user_turn(turn_id)
        if turn.orchestration.get("outcome_status") != "blocked":
            raise ValueError("turn is not blocked on clarification")
        if question_id not in turn.orchestration.get("question_ids", []):
            raise ValueError("question does not belong to this turn")
        question = self.store.load(question_id)
        if (
            isinstance(question, ClarificationQuestion)
            and question.context.get("fact_key") == _GEAR_SHAFT_DIAMETER_FACT
        ):
            _shaft_diameter_mm(value)
        service = ClarificationService(self.state_root)
        updated, answer, _version = service.answer(
            question_id,
            value,
            generation=str(turn.generation),
            provenance=dict(provenance),
        )
        self.store = StateStore(self.state_root)
        self.events.append(
            turn_id,
            str(turn.generation),
            "clarification_answered",
            {
                "answer_id": answer.id,
                "answer_version": answer.revision,
                "question_id": updated.id,
            },
        )
        readiness = service.resume_status(generation=str(turn.generation))
        if resume and readiness["ready"]:
            return self.resume_turn(turn_id)
        return self._outcome(self._user_turn(turn_id))

    # ------------------------------------------------------------ turn control

    def _continue_turn(self, turn_id: str) -> TurnOutcome:
        turn = self._user_turn(turn_id)
        settings = TurnSettings.from_value(
            turn.orchestration.get("settings"),
            default_repairs=self.max_repair_attempts,
        )
        cancellation = self._cancellations.setdefault(turn_id, Event())
        if (
            is_generated_cad_opt_in(turn.content)
            or turn.orchestration.get("generated_workbench_promoted") is True
        ):
            return self._continue_generated_cad_turn(turn_id, settings, cancellation)
        if (
            self.build_plan_authorer is not None
            and self.build_plan_executor is not None
            and _routes_to_full_plan(
                turn.content,
                has_existing_document=turn.parent_turn is not None,
            )
        ):
            return self._continue_full_plan_turn(turn_id, settings, cancellation)
        context = dict(turn.orchestration)
        failure = ""
        existing_plan = self._resumable_plan(context)
        total_attempts = settings.max_repair_attempts + 1
        starting_attempt = max(0, len(context.get("plan_ids", [])) - (1 if existing_plan else 0))
        for attempt in range(starting_attempt, total_attempts):
            if cancellation.is_set():
                return self.cancel_turn(turn_id)
            turn = self._user_turn(turn_id)
            plan = existing_plan
            existing_plan = None
            if plan is None:
                try:
                    plan = self._request_plan(
                        turn,
                        settings,
                        cancellation,
                        attempt=attempt,
                        failure=failure,
                    )
                except _PlanningCanceled:
                    return self.cancel_turn(turn_id)
                except ToolDiscoveryError as exc:
                    return self._finalize(turn_id, "unsupported", str(exc))
                except Exception as exc:  # governed planning failures are bounded and repairable
                    if cancellation.is_set() or self._user_turn(
                        turn_id
                    ).orchestration.get("outcome_status") in _TERMINAL:
                        return self.cancel_turn(turn_id)
                    failure = f"{type(exc).__name__}: {str(exc)[:300]}"
                    with self._state_lock:
                        current = self._user_turn(turn_id)
                        if current.orchestration.get("outcome_status") in _TERMINAL:
                            return self._outcome(current)
                        self.events.append(
                            turn_id,
                            str(turn.generation),
                            "planning_failed",
                            {
                                "attempt": attempt + 1,
                                "error_type": type(exc).__name__,
                            },
                        )
                    if attempt + 1 < total_attempts:
                        continue
                    return self._finalize(
                        turn_id,
                        "provider_rate_limited"
                        if _is_provider_rate_limited_failure(failure)
                        else "failed",
                        failure,
                    )
            if self.shadow_observer is not None:
                self._compare_contextfish_shadow(
                    turn_id,
                    plan,
                    settings,
                    cancellation,
                )
            execution = self._execute_plan(turn_id, plan, settings, cancellation)
            if execution.status == "success":
                return self._finalize(turn_id, "completed", "")
            if execution.status == "canceled":
                return self.cancel_turn(turn_id)
            failure = execution.reason
            if attempt + 1 < total_attempts:
                with self._state_lock:
                    current = self._user_turn(turn_id)
                    if cancellation.is_set() or current.orchestration.get(
                        "outcome_status"
                    ) in _TERMINAL:
                        return self._outcome(current)
                    self.events.append(
                        turn_id,
                        str(turn.generation),
                        "repair_requested",
                        {
                        "attempt": attempt + 2,
                        "max_attempts": total_attempts,
                        "reason": failure[:500],
                    },
                    )
        return self._finalize(
            turn_id,
            "provider_rate_limited"
            if _is_provider_rate_limited_failure(failure)
            else "failed",
            failure,
        )

    def _continue_generated_cad_turn(
        self,
        turn_id: str,
        settings: TurnSettings,
        cancellation: Event,
    ) -> TurnOutcome:
        """Run the standard contained model-authored engineering fallback."""

        capability = self.generated_cad_capability()
        if capability["available"] is not True:
            return self._finalize(
                turn_id,
                "unsupported",
                (
                    "Generated engineering code is unavailable: "
                    f"{capability['reason_code']}. The deterministic CAD path remains available."
                )[:2_000],
            )
        turn = self._user_turn(turn_id)
        try:
            request = GeneratedCadRequest.from_text(turn.content)
        except GeneratedCadRequestError as exc:
            return self._finalize(turn_id, "unsupported", str(exc)[:2_000])

        raw_report = turn.orchestration.get("verification_report")
        if isinstance(raw_report, Mapping):
            try:
                recovered_report = _cad_verification.truthful_completion_report(
                    raw_report
                )
            except _cad_verification.VerificationContractError as exc:
                return self._finalize(
                    turn_id,
                    "failed",
                    f"Persisted generated-CAD verification was invalid: {str(exc)[:1_500]}",
                )
            return self._finalize(
                turn_id,
                "completed" if recovered_report.success else "failed",
                ""
                if recovered_report.success
                else (
                    "CAD verification failed: "
                    + "; ".join(recovered_report.missing_or_failed)
                )[:2_000],
            )
        if turn.orchestration.get("generated_cad_verification_started") is True:
            return self._finalize(
                turn_id,
                "failed",
                "Generated-CAD verification was interrupted before its exact vision "
                "usage and terminal report could be persisted.",
            )

        failure = ""
        successful_plan: ToolPlan | None = None
        total_attempts = settings.max_repair_attempts + 1
        maximum_plan_count = settings.max_repair_attempts + self.verification_max_iterations
        try:
            existing_plans = self._generated_cad_plans(
                turn,
                request,
                maximum_plan_count=maximum_plan_count,
            )
        except ValueError as exc:
            return self._finalize(turn_id, "failed", str(exc)[:2_000])
        if self._user_turn(turn_id).orchestration.get(
            "generated_cad_usage_tainted"
        ) is True:
            return self._finalize(
                turn_id,
                "failed",
                "Generated-CAD model usage provenance was invalid; "
                "verification cost accounting cannot be completed truthfully.",
            )

        active_plan = next(
            (
                plan
                for plan in reversed(existing_plans)
                if plan.status in {"planned", "executing"}
            ),
            None,
        )
        if active_plan is not None:
            if self._generated_cad_resume_has_uncertain_call(active_plan):
                return self._finalize(
                    turn_id,
                    "failed",
                    "Generated-CAD recovery found an interrupted provider call; "
                    "its model usage cannot be reconstructed truthfully.",
                )
            execution = self._execute_plan(
                turn_id,
                active_plan,
                settings,
                cancellation,
            )
            if execution.status == "success":
                successful_plan = active_plan
            elif execution.status == "canceled":
                return self.cancel_turn(turn_id)
            else:
                failure = execution.reason
                if not execution.repairable:
                    return self._finalize(turn_id, "failed", failure[:2_000])
                if _is_provider_rate_limited_failure(failure):
                    return self._finalize(
                        turn_id, "provider_rate_limited", failure[:2_000]
                    )
                if self._user_turn(turn_id).orchestration.get(
                    "generated_cad_usage_tainted"
                ) is True:
                    return self._finalize(
                        turn_id,
                        "failed",
                        "Generated-CAD model usage provenance was invalid; "
                        "repair cannot continue without hiding an uncertain provider call.",
                    )
        if successful_plan is None:
            successful_plan = next(
                (
                    plan
                    for plan in reversed(existing_plans)
                    if plan.status == "completed"
                    and self._completed_call(plan, plan.nodes[0]) is not None
                ),
                None,
            )

        starting_attempt = len(existing_plans)
        for attempt in range(starting_attempt, total_attempts):
            if successful_plan is not None:
                break
            if cancellation.is_set():
                return self.cancel_turn(turn_id)
            try:
                plan = self._request_generated_cad_plan(
                    self._user_turn(turn_id),
                    request,
                    attempt=attempt,
                    prior_failure=failure,
                    cancellation=cancellation,
                    maximum_plan_count=maximum_plan_count,
                )
            except _PlanningCanceled:
                return self.cancel_turn(turn_id)
            except Exception as exc:
                reason = (
                    f"Generated-CAD planning failed with {type(exc).__name__}: "
                    f"{str(exc)[:1_500]}"
                )
                return self._finalize(
                    turn_id,
                    "provider_rate_limited"
                    if _is_provider_rate_limited_failure(reason)
                    else "failed",
                    reason,
                )
            execution = self._execute_plan(turn_id, plan, settings, cancellation)
            if execution.status == "success":
                successful_plan = plan
                break
            if execution.status == "canceled":
                return self.cancel_turn(turn_id)
            failure = execution.reason
            if not execution.repairable:
                return self._finalize(turn_id, "failed", failure[:2_000])
            if _is_provider_rate_limited_failure(failure):
                return self._finalize(
                    turn_id, "provider_rate_limited", failure[:2_000]
                )
            if self._user_turn(turn_id).orchestration.get(
                "generated_cad_usage_tainted"
            ) is True:
                return self._finalize(
                    turn_id,
                    "failed",
                    "Generated-CAD model usage provenance was invalid; "
                    "repair cannot continue without hiding an uncertain provider call.",
                )
            if attempt + 1 < total_attempts:
                self.events.append(
                    turn_id,
                    str(turn.generation),
                    "repair_requested",
                    {
                        "attempt": attempt + 2,
                        "max_attempts": total_attempts,
                        "reason": failure[:500],
                    },
                )
        if successful_plan is None:
            reason = failure or (
                "Generated-CAD authoring exhausted its persisted repair budget "
                "without retaining a conforming artifact."
            )
            return self._finalize(turn_id, "failed", reason[:2_000])
        if self._user_turn(turn_id).orchestration.get(
            "generated_cad_usage_tainted"
        ) is True:
            return self._finalize(
                turn_id,
                "failed",
                "Generated-CAD model usage provenance was invalid; "
                "verification cost accounting cannot be completed truthfully.",
            )
        try:
            persisted_plans = self._generated_cad_plans(
                self._user_turn(turn_id),
                request,
                maximum_plan_count=maximum_plan_count,
            )
            promoted_usage = self._validated_promoted_authoring_usage(
                self._user_turn(turn_id).orchestration.get(
                    "generated_workbench_promotion_usage"
                )
            )
            initial_usage = list(promoted_usage) + [
                usage
                for plan in persisted_plans
                for usage in self._generated_cad_usage_for_plan(turn_id, plan.id)
            ]
        except ValueError as exc:
            return self._finalize(turn_id, "failed", str(exc)[:2_000])
        if not initial_usage:
            return self._finalize(
                turn_id,
                "failed",
                "Generated CAD completed without attributable model usage; "
                "verification cost accounting cannot be completed truthfully.",
            )

        try:
            current = self._user_turn(turn_id)
            raw_index = current.orchestration.get(
                "generated_cad_verification_by_plan",
                {},
            )
            if not isinstance(raw_index, Mapping) or len(raw_index) > 128:
                raise ValueError("generated-CAD verification index is invalid")
            raw_internal_report = raw_index.get(successful_plan.id)
            internal_report = _cad_verification.truthful_completion_report(
                raw_internal_report
            )
            if not internal_report.success:
                raise ValueError(
                    "generated-CAD completed with a failing internal verification"
                )
            residual_claims = self._uncovered_publication_claims(
                request.brief,
                internal_report,
            )
            if residual_claims:
                self._record_quantitative_residual_gate(turn_id, residual_claims)
                subjects = ", ".join(
                    sorted({item.subject for item in residual_claims})
                )
                return self._finalize(
                    turn_id,
                    "failed",
                    (
                        "Quantitative residual gate blocked publication: no "
                        f"requirement-targeted assertion covered {subjects}."
                    )[:2_000],
                )
            report_payload = internal_report.to_dict()
            if len(initial_usage) > _cad_verification.MAX_REPORT_SEQUENCE_ENTRIES:
                raise ValueError(
                    "generated-CAD historical model usage exceeded its evidence bound"
                )
            report_payload["model_usage"] = [
                item.to_dict() for item in initial_usage
            ]
            report = _cad_verification.truthful_completion_report(report_payload)
        except (ValueError, _cad_verification.VerificationContractError) as exc:
            return self._finalize(
                turn_id,
                "failed",
                (
                    "Persisted generated-CAD verification failed with "
                    f"{type(exc).__name__}: {str(exc)[:1_500]}"
                )[:2_000],
            )

        if cancellation.is_set():
            return self.cancel_turn(turn_id)
        try:
            self._record_verification_report(turn_id, report)
        except ValueError as exc:
            return self._finalize(
                turn_id,
                "failed",
                f"Generated-CAD evidence persistence failed: {str(exc)[:1_500]}",
            )
        return self._finalize(turn_id, "completed", "")

    def _request_generated_cad_plan(
        self,
        turn: ConversationTurn,
        request: GeneratedCadRequest,
        *,
        attempt: int,
        prior_failure: str,
        cancellation: Event,
        maximum_plan_count: int,
    ) -> ToolPlan:
        if cancellation.is_set():
            raise _PlanningCanceled("generated-CAD planning was canceled")
        if self.generated_cad_executor is None:
            raise RuntimeError("generated-CAD executor is unavailable")
        if (
            not isinstance(prior_failure, str)
            or "\x00" in prior_failure
            or len(prior_failure) > 2_000
        ):
            raise ValueError("generated-CAD repair feedback is invalid")
        with self._state_lock:
            current = self._user_turn(turn.id)
            if cancellation.is_set() or current.orchestration.get(
                "outcome_status"
            ) in _TERMINAL:
                raise _PlanningCanceled("generated-CAD planning was canceled")
            context = dict(current.orchestration)
            ordinal = len(context.get("plan_ids", ()))
            if (
                isinstance(maximum_plan_count, bool)
                or not isinstance(maximum_plan_count, int)
                or not 1 <= maximum_plan_count <= 16
                or ordinal >= maximum_plan_count
            ):
                raise RuntimeError(
                    "generated-CAD persisted authoring plan budget was exhausted"
                )
            node = ToolPlanNode(
                node_id=_stable_id(
                    "node",
                    turn.id,
                    ordinal,
                    request.request_sha256,
                    attempt,
                ),
                provider_id="lattice.generated-cad",
                tool_id=_GENERATED_CAD_TOOL_ID,
                tool_version="1.0.0",
                category="solid_feature",
                risk_class="high",
                input_payload={
                    "request": request.to_payload(),
                    "prior_failure": prior_failure,
                },
                required_evidence=[],
                expected_artifact_types=["part_ir", "script", "step", "stl"],
                timeout_seconds=300.0,
            )
            plan = ToolPlan(
                id=_stable_id(
                    "tpl",
                    turn.id,
                    ordinal,
                    request.request_sha256,
                    attempt,
                ),
                turn_id=turn.id,
                generation=str(turn.generation),
                nodes=[node],
                planner=_GENERATED_WORKBENCH_PLANNER,
                registry_fingerprint=self.registry.fingerprint,
            )
            context.setdefault("plan_ids", []).append(plan.id)
            context["generated_cad_request"] = request.to_payload()
            context["outcome_status"] = "in_progress"
            updated = current.model_copy(
                update={"status": "in_progress", "orchestration": context}
            )
            self._commit([plan, updated], f"Plan generated engineering code {plan.id}")
            self.events.append(
                turn.id,
                str(turn.generation),
                "generated_cad_authored",
                {
                    "attempt": attempt + 1,
                    "plan_id": plan.id,
                    "request_sha256": request.request_sha256,
                },
            )
        return plan

    def _generated_cad_plans(
        self,
        turn: ConversationTurn,
        request: GeneratedCadRequest,
        *,
        maximum_plan_count: int,
    ) -> tuple[ToolPlan, ...]:
        raw_ids = turn.orchestration.get("plan_ids", ())
        if (
            isinstance(raw_ids, (str, bytes))
            or not isinstance(raw_ids, Sequence)
            or len(raw_ids) > maximum_plan_count
        ):
            raise ValueError("generated-CAD persisted plan index is invalid")
        plans: list[ToolPlan] = []
        for raw_id in raw_ids:
            if not isinstance(raw_id, str) or not self.store.exists(raw_id):
                raise ValueError("generated-CAD persisted plan is unavailable")
            plan = self.store.load(raw_id)
            if (
                not isinstance(plan, ToolPlan)
                or plan.turn_id != turn.id
                or plan.generation != str(turn.generation)
                or plan.planner
                not in {
                    _GENERATED_WORKBENCH_PLANNER,
                    _LEGACY_GENERATED_CAD_PLANNER,
                }
                or len(plan.nodes) != 1
                or plan.nodes[0].tool_id != _GENERATED_CAD_TOOL_ID
                or set(plan.nodes[0].input_payload) != {"request", "prior_failure"}
                or GeneratedCadRequest.from_payload(
                    plan.nodes[0].input_payload["request"]
                )
                != request
            ):
                raise ValueError("generated-CAD persisted plan binding is invalid")
            plans.append(plan)
        return tuple(plans)

    def _generated_cad_resume_has_uncertain_call(self, plan: ToolPlan) -> bool:
        if plan.status != "executing":
            return False
        node = plan.nodes[0]
        if self._completed_call(plan, node) is not None:
            return False
        return any(
            isinstance(item, ToolCallRecord)
            and item.plan_id == plan.id
            and item.node_id == node.node_id
            for item in self.store.by_type("tool_call_record")
        )

    @staticmethod
    def _artifact_verification_run_requirements(request: str) -> dict[str, Any]:
        requirements = _cad_verification.derive_artifact_verification_requirements(
            request,
            allow_structural_only=True,
        )
        return {
            "required_feature_ids": requirements.required_feature_ids,
            "required_checks": requirements.required_checks,
        }

    @staticmethod
    def _artifact_verification_check_descriptors(
        run_requirements: Mapping[str, Any],
    ) -> tuple[dict[str, Any], ...]:
        required_checks = run_requirements.get("required_checks")
        if not isinstance(required_checks, Sequence) or isinstance(
            required_checks, (str, bytes)
        ):
            raise ValueError("artifact verification requirements are invalid")
        descriptors: list[dict[str, Any]] = []
        for requirement in required_checks:
            if not isinstance(requirement, _cad_verification.CheckRequirement):
                raise ValueError("artifact verification requirement is invalid")
            descriptors.append(
                {
                    "check_id": requirement.check_id,
                    "kind": requirement.kind,
                    "expected": dict(requirement.expected),
                    "parameters": {},
                }
            )
        return tuple(descriptors)

    def _generated_cad_verification_model(
        self,
        turn_id: str,
        request: GeneratedCadRequest,
        tool_plan: ToolPlan,
        *,
        verification_checks: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        reader = self.artifact_reader
        if reader is None or not callable(getattr(reader, "resolve", None)):
            raise RuntimeError("generated-CAD artifact resolver is unavailable")
        turn = self._user_turn(turn_id)
        if len(tool_plan.nodes) != 1 or tool_plan.nodes[0].tool_id != _GENERATED_CAD_TOOL_ID:
            raise RuntimeError("generated-CAD verification requires one execution node")
        completed_call = self._completed_call(tool_plan, tool_plan.nodes[0])
        if completed_call is None:
            raise RuntimeError("generated-CAD execution record is unavailable")
        exact_artifact_ids = set(completed_call.artifact_ids)
        downloads = turn.orchestration.get("artifact_downloads", ())
        if not isinstance(downloads, list) or len(downloads) > 64:
            raise RuntimeError("generated-CAD artifact download index is invalid")
        selected: dict[str, list[dict[str, Any]]] = {"step": [], "stl": []}
        for raw in downloads:
            record = self._validated_download_record(turn, raw)
            kind = str(record["kind"])
            if record["artifact_id"] in exact_artifact_ids and kind in selected:
                selected[kind].append(record)
        if any(len(selected[kind]) != 1 for kind in ("step", "stl")):
            raise RuntimeError(
                "generated-CAD execution must publish exactly one STEP and one STL artifact"
            )
        model: dict[str, Any] = {
            "contract_version": GENERATED_CAD_ARTIFACT_CONTRACT_VERSION,
            "original_brief": request.brief,
            "verification_checks": [dict(item) for item in verification_checks],
        }
        for kind in ("step", "stl"):
            record = selected[kind][0]
            resolved = reader.resolve(
                record["store_artifact_id"],
                expected_sha256=record["sha256"],
                generation=record["generation"],
            )
            raw_path = getattr(resolved, "path", None)
            if not isinstance(raw_path, (str, Path)):
                raise RuntimeError(f"resolved {kind.upper()} artifact omitted its path")
            path = Path(raw_path).resolve(strict=True)
            if not path.is_file() or path.is_symlink():
                raise RuntimeError(f"resolved {kind.upper()} artifact is not a regular file")
            model[f"{kind}_path"] = str(path)
            model[f"{kind}_sha256"] = record["sha256"]
            model[f"{kind}_size_bytes"] = record["size_bytes"]
        return model

    @staticmethod
    def _uncovered_publication_claims(
        request: str,
        report: _cad_verification.VerificationReport,
        *,
        build_plan: BuildPlan | None = None,
    ) -> tuple[QuantitativeClaim, ...]:
        """Fail closed when published geometry has no claim-targeted assertion."""

        return uncovered_quantitative_claims(
            request,
            build_plan=build_plan,
            assertions=report.measured_checks,
        )

    def _record_quantitative_residual_gate(
        self,
        turn_id: str,
        claims: Sequence[QuantitativeClaim],
    ) -> None:
        if not claims:
            return
        with self._state_lock:
            current = self._user_turn(turn_id)
            if current.orchestration.get("outcome_status") in _TERMINAL:
                return
            context = dict(current.orchestration)
            context["uncovered_quantitative_claims"] = [
                item.to_dict() for item in claims
            ]
            updated = current.model_copy(update={"orchestration": context})
            self._commit(
                [updated],
                f"Record quantitative residual gate for {turn_id}",
            )
            self.events.append(
                turn_id,
                str(current.generation),
                "quantitative_residual_blocked",
                {"claim_count": len(claims)},
            )

    def _record_verification_report(
        self,
        turn_id: str,
        report: _cad_verification.VerificationReport,
    ) -> None:
        """Persist generated-CAD report entities bound to its exact STEP artifact."""

        report_payload = report.to_dict()
        with self._state_lock:
            current = self._user_turn(turn_id)
            if current.orchestration.get("outcome_status") in _TERMINAL:
                return
            context = dict(current.orchestration)
            plans = self._entities(context.get("plan_ids", []), ToolPlan)
            selected: tuple[ToolPlan, ToolCallRecord] | None = None
            for plan in reversed(plans):
                if len(plan.nodes) != 1 or plan.nodes[0].tool_id != _GENERATED_CAD_TOOL_ID:
                    continue
                completed_call = self._completed_call(plan, plan.nodes[0])
                if completed_call is not None:
                    selected = (plan, completed_call)
                    break
            if selected is None:
                raise ValueError("generated CAD verification has no completed tool call")
            plan, completed_call = selected
            artifacts = self._entities(completed_call.artifact_ids, Artifact)
            artifact_types = context.get("artifact_types", {})
            if not isinstance(artifact_types, Mapping):
                raise ValueError("generated CAD artifact type index is invalid")
            step_artifacts = [
                item
                for item in artifacts
                if artifact_types.get(item.id, item.kind) == "step"
            ]
            if len(step_artifacts) != 1:
                raise ValueError("generated CAD verification requires one STEP target")
            target = step_artifacts[0]

            required_ids = set(report.required_check_ids)
            evidence_records: list[MeasuredEvidence] = []
            validation_records: list[EngineeringValidation] = []
            for check in report.measured_checks:
                if check.check_id not in required_ids:
                    continue
                evidence: MeasuredEvidence | None = None
                if (
                    check.status not in {"not_run", "not_attempted"}
                    and check.actual
                    and check.method.strip()
                ):
                    evidence_id = _stable_id(
                        "evd",
                        plan.id,
                        "generated-cad-verification-v2",
                        check.check_id,
                    )
                    reference = EvidenceReference(
                        evidence_id=evidence_id,
                        kind="artifact_measurement",
                        artifact_id=target.id,
                        sha256=target.sha256,
                        method=check.method,
                        producer=check.tool_id,
                        generation=plan.generation,
                    )
                    evidence = MeasuredEvidence(
                        id=evidence_id,
                        target=target.id,
                        quantity=check.check_id,
                        value={
                            "actual": dict(check.actual),
                            "expected": dict(check.expected),
                            "status": check.status,
                        },
                        reference=reference,
                    )
                    evidence_records.append(evidence)
                status = (
                    EngineeringStatus.PASS
                    if check.passed
                    else EngineeringStatus.FAIL
                    if check.status in {"fail", "verified_wrong"}
                    else EngineeringStatus.UNSUPPORTED
                    if check.status == "not_verifiable"
                    else EngineeringStatus.NOT_EVALUATED
                )
                validation_records.append(
                    EngineeringValidation(
                        id=_stable_id(
                            "eval",
                            plan.id,
                            "generated-cad-verification-v2",
                            check.check_id,
                        ),
                        check_id=check.check_id,
                        target_ids=[target.id],
                        status=status,
                        evidence=([evidence.reference] if evidence is not None else []),
                        message=(
                            check.message
                            or f"CAD verification check completed as {check.status}."
                        ),
                        policy_version="lattice.cad-verification/2",
                        generation=plan.generation,
                    )
                )
            if report.success and (not evidence_records or not validation_records):
                raise ValueError(
                    "generated CAD pass omitted requirement-bound evidence or validation"
                )

            for entity in (*evidence_records, *validation_records):
                if self.store.exists(entity.id) and self.store.load(entity.id) != entity:
                    raise ValueError("generated CAD verification evidence binding changed")
            new_entities = [
                entity
                for entity in (*evidence_records, *validation_records)
                if not self.store.exists(entity.id)
            ]
            _extend_unique(
                context,
                "evidence_ids",
                [item.id for item in evidence_records],
            )
            _extend_unique(
                context,
                "validation_ids",
                [item.id for item in validation_records],
            )
            context["verification_report"] = report_payload
            updated = current.model_copy(update={"orchestration": context})
            self._commit(
                [*new_entities, updated],
                f"Record generated CAD verification evidence for {turn_id}",
            )
            self.events.append(
                turn_id,
                str(current.generation),
                "verification_completed",
                {
                    "status": report_payload["status"],
                    "iteration": report.iteration,
                    "missing_or_failed_count": len(report.missing_or_failed),
                },
            )

    def _record_full_plan_verification_report(
        self,
        turn_id: str,
        report: _cad_verification.VerificationReport,
    ) -> None:
        """Persist a v2 report plus the native checks that actually produced it."""

        report_payload = report.to_dict()
        if report_payload.get("contract_version") != "lattice.cad-verification/2":
            raise ValueError("native CAD verification report must use contract v2")
        with self._state_lock:
            current = self._user_turn(turn_id)
            if current.orchestration.get("outcome_status") in _TERMINAL:
                return
            context = dict(current.orchestration)
            plans = self._entities(context.get("plan_ids", []), ToolPlan)
            selected: tuple[ToolPlan, ToolPlanNode, ToolCallRecord] | None = None
            for plan in reversed(plans):
                if len(plan.nodes) != 1 or plan.nodes[0].tool_id != _FULL_PLAN_TOOL_ID:
                    continue
                completed_call = self._completed_call(plan, plan.nodes[0])
                if completed_call is not None:
                    selected = (plan, plan.nodes[0], completed_call)
                    break
            if selected is None:
                raise ValueError("native CAD verification has no completed full-plan call")
            plan, _node, completed_call = selected
            artifacts = self._entities(completed_call.artifact_ids, Artifact)
            artifact_types = context.get("artifact_types", {})
            if not isinstance(artifact_types, Mapping):
                raise ValueError("native CAD artifact type index is invalid")
            step_artifacts = [
                item
                for item in artifacts
                if artifact_types.get(item.id, item.kind) == "step"
            ]
            if len(step_artifacts) != 1:
                raise ValueError("native CAD verification requires one STEP target")
            target = step_artifacts[0]

            required_ids = set(report.required_check_ids)
            evidence_records: list[MeasuredEvidence] = []
            validation_records: list[EngineeringValidation] = []
            for check in report.measured_checks:
                if check.check_id not in required_ids:
                    continue
                evidence: MeasuredEvidence | None = None
                if (
                    check.status not in {"not_run", "not_attempted"}
                    and check.actual
                    and check.method.strip()
                ):
                    evidence_id = _stable_id(
                        "evd",
                        plan.id,
                        "cad-verification-v2",
                        check.check_id,
                    )
                    reference = EvidenceReference(
                        evidence_id=evidence_id,
                        kind="artifact_measurement",
                        artifact_id=target.id,
                        sha256=target.sha256,
                        method=check.method,
                        producer=check.tool_id,
                        generation=plan.generation,
                    )
                    evidence = MeasuredEvidence(
                        id=evidence_id,
                        target=target.id,
                        quantity=check.check_id,
                        value={
                            "actual": dict(check.actual),
                            "expected": dict(check.expected),
                            "status": check.status,
                        },
                        reference=reference,
                    )
                    evidence_records.append(evidence)
                if check.passed:
                    status = EngineeringStatus.PASS
                elif check.status in {"fail", "verified_wrong"}:
                    status = EngineeringStatus.FAIL
                elif check.status == "not_verifiable":
                    status = EngineeringStatus.UNSUPPORTED
                else:
                    status = EngineeringStatus.NOT_EVALUATED
                validation_records.append(
                    EngineeringValidation(
                        id=_stable_id(
                            "eval",
                            plan.id,
                            "cad-verification-v2",
                            check.check_id,
                        ),
                        check_id=check.check_id,
                        target_ids=[target.id],
                        status=status,
                        evidence=([evidence.reference] if evidence is not None else []),
                        message=(
                            check.message
                            or f"CAD verification check completed as {check.status}."
                        ),
                        policy_version="lattice.cad-verification/2",
                        generation=plan.generation,
                    )
                )

            for entity in (*evidence_records, *validation_records):
                if self.store.exists(entity.id) and self.store.load(entity.id) != entity:
                    raise ValueError("native CAD verification evidence binding changed")
            new_entities = [
                entity
                for entity in (*evidence_records, *validation_records)
                if not self.store.exists(entity.id)
            ]
            _extend_unique(
                context,
                "evidence_ids",
                [item.id for item in evidence_records],
            )
            _extend_unique(
                context,
                "validation_ids",
                [item.id for item in validation_records],
            )
            context["verification_report"] = report_payload
            updated = current.model_copy(update={"orchestration": context})
            self._commit(
                [*new_entities, updated],
                f"Record native CAD verification evidence for {turn_id}",
            )
            self.events.append(
                turn_id,
                str(current.generation),
                "verification_completed",
                {
                    "status": report_payload["status"],
                    "iteration": report.iteration,
                    "missing_or_failed_count": len(report.missing_or_failed),
                },
            )

    @staticmethod
    def _promotable_native_execution_failure(reason: str) -> bool:
        """Return whether a native implementation failure is a capability gap.

        Invalid requirements remain terminal.  Host/runtime unavailability and
        unimplemented native operations may instead be attempted through the
        same contained generated-code path used for declared native gaps.
        """

        if not isinstance(reason, str) or not reason or "\x00" in reason:
            return False
        if re.search(
            r"\b(?:EngineeringCapabilityUnavailable|NotImplementedError|"
            r"UnsupportedOperationError|ToolUnavailableError)\b",
            reason,
        ) is not None:
            return True
        return (
            re.search(r"\bRuntimeError\b", reason) is not None
            and re.search(
                r"\b(?:capability|not implemented|unavailable|unsupported|"
                r"missing (?:backend|dependency|kernel|tool))\b",
                reason,
                re.IGNORECASE,
            )
            is not None
        )

    def _promote_full_plan_to_generated_workbench(
        self,
        turn_id: str,
        *,
        build_plan: BuildPlan,
        native_plan: ToolPlan,
        authoring_usage: Sequence[_cad_verification.ModelUsage],
        native_execution_failure: str | None = None,
        uncovered_claims: Sequence[QuantitativeClaim] = (),
    ) -> None:
        """Persist the native capability gap before starting generated code."""

        promotable_codes = {
            "helper_unimplemented",
            "missing_feature_node",
            "unsupported_feature",
        }
        declared_gap = bool(build_plan.unmet_requirements) and not any(
            item.code not in promotable_codes
            for item in build_plan.unmet_requirements
        )
        runtime_gap = (
            isinstance(native_execution_failure, str)
            and bool(native_execution_failure)
            and len(native_execution_failure) <= 2_000
            and "\x00" not in native_execution_failure
        )
        coverage_gap = bool(uncovered_claims) and not build_plan.unmet_requirements
        if (
            len(uncovered_claims) > 128
            or any(not isinstance(item, QuantitativeClaim) for item in uncovered_claims)
            or not (declared_gap or runtime_gap or coverage_gap)
            or (build_plan.unmet_requirements and not declared_gap)
        ):
            raise ValueError("native plan has no promotable capability gap")
        usage_payload = [item.to_dict() for item in authoring_usage]
        with self._state_lock:
            current = self._user_turn(turn_id)
            if current.orchestration.get("outcome_status") in _TERMINAL:
                return
            context = dict(current.orchestration)
            raw_plan_ids = context.get("plan_ids", ())
            if (
                not isinstance(raw_plan_ids, Sequence)
                or isinstance(raw_plan_ids, (str, bytes))
                or native_plan.id not in raw_plan_ids
            ):
                raise ValueError("native fallback plan binding is unavailable")
            native_ids = list(context.get("native_fast_path_plan_ids", ()))
            if native_plan.id not in native_ids:
                native_ids.append(native_plan.id)
            if len(native_ids) > 16:
                raise ValueError("native fallback history exceeded its bound")
            context["native_fast_path_plan_ids"] = native_ids
            context["plan_ids"] = []
            context["generated_workbench_promoted"] = True
            context["generated_workbench_promotion_usage"] = usage_payload
            context["generated_workbench_native_gaps"] = [
                {
                    "code": item.code,
                    "requirement_id": item.requirement_id,
                }
                for item in build_plan.unmet_requirements
            ]
            if runtime_gap:
                context["generated_workbench_native_gaps"].append(
                    {
                        "code": "native_execution_capability_failure",
                        "requirement_id": "requirement-runtime-implementation",
                        "diagnostic": native_execution_failure,
                    }
                )
            context["generated_workbench_native_gaps"].extend(
                {
                    "code": "uncovered_quantitative_claim",
                    "requirement_id": item.id,
                    "claim": item.to_dict(),
                }
                for item in uncovered_claims
            )
            # These native gaps are historical provenance, not unresolved
            # requirements once the complete brief is promoted to code-first
            # implementation.
            context["unmet_requirements"] = []
            updated = current.model_copy(
                update={"status": "in_progress", "orchestration": context}
            )
            self._commit(
                [updated],
                f"Promote native capability gap to generated workbench for {turn_id}",
            )
            self.events.append(
                turn_id,
                str(current.generation),
                "generated_workbench_promoted",
                {
                    "native_plan_id": native_plan.id,
                    "unmet_count": len(build_plan.unmet_requirements)
                    + (1 if runtime_gap else 0)
                    + len(uncovered_claims),
                },
            )

    def _continue_full_plan_turn(
        self,
        turn_id: str,
        settings: TurnSettings,
        cancellation: Event,
    ) -> TurnOutcome:
        """Author one whole BuildPlan and execute it without capability planning."""

        failure = ""
        initial_authoring_usage: list[_cad_verification.ModelUsage] = []
        missing_authoring_usage: list[bool] = []
        provider_rate_limited_authoring_failure: str | None = None
        persisted_turn = self._user_turn(turn_id)
        try:
            persisted_plans = self._full_plan_history(persisted_turn)
        except ValueError as exc:
            return self._finalize(turn_id, "failed", str(exc)[:2_000])
        resume_context = persisted_turn.orchestration
        usage_index = resume_context.get("full_plan_authoring_usage_by_plan", {})
        taint_index = resume_context.get("full_plan_authoring_taint_by_plan", {})
        if not isinstance(usage_index, Mapping) or not isinstance(
            taint_index,
            Mapping,
        ):
            return self._finalize(
                turn_id,
                "failed",
                "Persisted full-plan authoring provenance is invalid.",
            )
        for persisted_plan in persisted_plans:
            tainted = taint_index.get(persisted_plan.id)
            if tainted is not False:
                missing_authoring_usage.append(True)
                continue
            try:
                initial_authoring_usage.extend(
                    self._validated_full_plan_authoring_usage(
                        usage_index.get(persisted_plan.id, ())
                    )
                )
            except ValueError as exc:
                return self._finalize(turn_id, "failed", str(exc)[:2_000])
        if missing_authoring_usage:
            return self._finalize(
                turn_id,
                "failed",
                "CAD authoring completed without attributable model usage; "
                "repair cannot continue without hiding an uncertain provider call.",
            )

        resumable_plan = (
            persisted_plans[-1]
            if persisted_plans
            and persisted_plans[-1].status in {"planned", "executing", "completed"}
            else None
        )
        resumable_build_plan: BuildPlan | None = None
        if resumable_plan is not None:
            resumable_build_plan = BuildPlan.model_validate(
                resumable_plan.nodes[0].input_payload.get("build_plan")
            )
        total_attempts = settings.max_repair_attempts + 1
        starting_attempt = (
            len(persisted_plans) - 1
            if resumable_plan is not None
            else len(persisted_plans)
        )
        if starting_attempt >= total_attempts:
            failure = (
                "Full-plan repair budget was exhausted by persisted authoring "
                "and execution attempts."
            )
        for attempt in range(starting_attempt, total_attempts):
            if cancellation.is_set():
                return self.cancel_turn(turn_id)
            turn = self._user_turn(turn_id)
            try:
                if resumable_plan is not None and resumable_build_plan is not None:
                    build_plan, tool_plan = resumable_build_plan, resumable_plan
                    resumable_plan = None
                    resumable_build_plan = None
                else:
                    build_plan, tool_plan, _authoring_usage = self._request_full_plan(
                        turn,
                        settings,
                        attempt=attempt,
                        prior_failure=failure,
                        usage_purpose="cad_authoring",
                        cancellation=cancellation,
                        usage_sink=initial_authoring_usage,
                        usage_missing_sink=missing_authoring_usage,
                    )
            except Exception as exc:
                if cancellation.is_set():
                    return self.cancel_turn(turn_id)
                failure = f"{type(exc).__name__}: {str(exc)[:500]}"
                if _is_provider_rate_limited_failure(failure):
                    provider_rate_limited_authoring_failure = failure
                self.events.append(
                    turn_id,
                    str(turn.generation),
                    "build_plan_authoring_failed",
                    {"attempt": attempt + 1, "error_type": type(exc).__name__},
                )
                if attempt + 1 < total_attempts:
                    continue
                return self._finalize(
                    turn_id,
                    "provider_rate_limited"
                    if _is_provider_rate_limited_failure(failure)
                    else "failed",
                    failure,
                )

            if build_plan.unmet_requirements:
                if missing_authoring_usage:
                    if provider_rate_limited_authoring_failure is not None:
                        return self._finalize(
                            turn_id,
                            "provider_rate_limited",
                            "Native CAD authoring encountered a provider rate limit; "
                            "the failed attempt's usage is indeterminate, so generated "
                            "fallback cannot proceed truthfully. Original failure: "
                            + provider_rate_limited_authoring_failure,
                        )
                    return self._finalize(
                        turn_id,
                        "failed",
                        "CAD authoring completed without attributable model usage; "
                        "generated fallback cost accounting cannot be completed truthfully.",
                    )
                promotable_codes = {
                    "helper_unimplemented",
                    "missing_feature_node",
                    "unsupported_feature",
                }
                if all(
                    item.code in promotable_codes
                    for item in build_plan.unmet_requirements
                ):
                    capability = self.generated_cad_capability()
                    if capability["available"] is True:
                        self._promote_full_plan_to_generated_workbench(
                            turn_id,
                            build_plan=build_plan,
                            native_plan=tool_plan,
                            authoring_usage=initial_authoring_usage,
                        )
                        return self._continue_generated_cad_turn(
                            turn_id,
                            settings,
                            cancellation,
                        )

            uncovered_claims: tuple[QuantitativeClaim, ...] = ()
            if not build_plan.unmet_requirements:
                try:
                    coverage_requirements = self._verification_run_requirements(
                        build_plan,
                        request=_request_with_bound_clarifications(
                            turn.content,
                            turn.orchestration.get("facts", {}),
                        ),
                    )
                    _require_bound_gear_bore_verification(
                        coverage_requirements,
                        turn.orchestration.get("facts", {}),
                        request=turn.content,
                    )
                    uncovered_claims = uncovered_native_quantitative_claims(
                        turn.content,
                        build_plan=build_plan,
                        requirements=coverage_requirements["required_checks"],
                    )
                except Exception as exc:
                    return self._finalize(
                        turn_id,
                        "failed",
                        (
                            "Native quantitative claim coverage derivation failed with "
                            f"{type(exc).__name__}: {str(exc)[:1_500]}"
                        )[:2_000],
                    )
            if uncovered_claims:
                if missing_authoring_usage:
                    if provider_rate_limited_authoring_failure is not None:
                        return self._finalize(
                            turn_id,
                            "provider_rate_limited",
                            "Native CAD authoring encountered a provider rate limit; "
                            "the failed attempt's usage is indeterminate, so coverage-based "
                            "fallback cannot proceed truthfully. Original failure: "
                            + provider_rate_limited_authoring_failure,
                        )
                    return self._finalize(
                        turn_id,
                        "failed",
                        "CAD authoring completed without attributable model usage; "
                        "coverage-based fallback cost accounting cannot be completed truthfully.",
                    )
                capability = self.generated_cad_capability()
                if capability["available"] is True:
                    self._promote_full_plan_to_generated_workbench(
                        turn_id,
                        build_plan=build_plan,
                        native_plan=tool_plan,
                        authoring_usage=initial_authoring_usage,
                        uncovered_claims=uncovered_claims,
                    )
                    return self._continue_generated_cad_turn(
                        turn_id,
                        settings,
                        cancellation,
                    )
                subjects = ", ".join(
                    sorted({item.subject for item in uncovered_claims})
                )
                return self._finalize(
                    turn_id,
                    "unsupported",
                    (
                        "Native requirement coverage omitted checkable quantitative "
                        f"claim(s) for {subjects}; generated engineering is unavailable "
                        f"({capability['reason_code']})."
                    )[:2_000],
                )

            execution = self._execute_plan(turn_id, tool_plan, settings, cancellation)
            if execution.status == "canceled":
                return self.cancel_turn(turn_id)
            if execution.status != "success":
                failure = execution.reason
                if (
                    not missing_authoring_usage
                    and self._promotable_native_execution_failure(failure)
                    and self.generated_cad_capability()["available"] is True
                ):
                    self._promote_full_plan_to_generated_workbench(
                        turn_id,
                        build_plan=build_plan,
                        native_plan=tool_plan,
                        authoring_usage=initial_authoring_usage,
                        native_execution_failure=failure[:2_000],
                    )
                    return self._continue_generated_cad_turn(
                        turn_id,
                        settings,
                        cancellation,
                    )
                if attempt + 1 < total_attempts:
                    self.events.append(
                        turn_id,
                        str(turn.generation),
                        "repair_requested",
                        {
                        "attempt": attempt + 2,
                        "max_attempts": total_attempts,
                        "reason": failure[:500],
                    },
                    )
                    continue
                return self._finalize(
                    turn_id,
                    "provider_rate_limited"
                    if _is_provider_rate_limited_failure(failure)
                    else "failed",
                    failure,
                )

            if build_plan.unmet_requirements:
                summaries = [
                    f"{item.requirement_id}: {item.message}"
                    for item in build_plan.unmet_requirements
                ]
                message = "BuildPlan executed with explicit unmet requirements: " + "; ".join(
                    summaries
                )
                status: OutcomeStatus = (
                    "failed"
                    if any(
                        item.code in {"contradictory_spec", "invalid_feature"}
                        for item in build_plan.unmet_requirements
                    )
                    else "unsupported"
                )
                return self._finalize(turn_id, status, message[:2_000])

            if missing_authoring_usage:
                if provider_rate_limited_authoring_failure is not None:
                    return self._finalize(
                        turn_id,
                        "provider_rate_limited",
                        "Native CAD authoring encountered a provider rate limit; "
                        "the failed attempt's usage is indeterminate, so verification "
                        "cannot proceed truthfully. Original failure: "
                        + provider_rate_limited_authoring_failure,
                    )
                return self._finalize(
                    turn_id,
                    "failed",
                    "CAD authoring completed without attributable model usage; "
                    "verification cost accounting cannot be completed truthfully.",
                )

            capture = self.verification_capture
            inspector = self.verification_inspector
            measurements = self.verification_measurements
            if capture is None or inspector is None or measurements is None:
                return self._finalize(
                    turn_id,
                    "failed",
                    "CAD verification adapters are unavailable; the physical part "
                    "cannot be completed without render, vision, and measurement evidence.",
                )

            try:
                run_requirements = self._verification_run_requirements(
                    build_plan,
                    request=_request_with_bound_clarifications(
                        turn.content,
                        turn.orchestration.get("facts", {}),
                    ),
                )
                _require_bound_gear_bore_verification(
                    run_requirements,
                    turn.orchestration.get("facts", {}),
                    request=turn.content,
                )
                model = self._full_plan_verification_model(
                    turn_id,
                    build_plan,
                    tool_plan,
                    verification_checks=self._verification_check_descriptors(
                        run_requirements,
                        build_plan,
                    ),
                )
                coordinator = self

                class _CoordinatorReauthor:
                    def rewrite(
                        self,
                        _model: object,
                        _brief: str,
                        report: _cad_verification.VerificationReport,
                    ) -> _cad_verification.ReauthorResult:
                        if cancellation.is_set():
                            raise _PlanningCanceled("verification reauthoring was canceled")
                        gap_summary = "; ".join(report.missing_or_failed)
                        current = coordinator._user_turn(turn_id)
                        rewritten_plan, rewritten_tool_plan, rewritten_usage = (
                            coordinator._request_full_plan(
                                current,
                                settings,
                                attempt=report.iteration,
                                prior_failure=(
                                    f"CAD verification gaps requiring correction: {gap_summary}"
                                )[:2_000],
                                usage_purpose="cad_reauthor",
                                cancellation=cancellation,
                            )
                        )
                        if cancellation.is_set():
                            raise _PlanningCanceled("verification reauthoring was canceled")
                        if rewritten_plan.unmet_requirements:
                            unmet = "; ".join(
                                f"{item.requirement_id}: {item.message}"
                                for item in rewritten_plan.unmet_requirements
                            )
                            raise RuntimeError(
                                f"reauthored BuildPlan has unmet requirements: {unmet[:1_500]}"
                            )
                        if rewritten_usage is None:
                            raise RuntimeError(
                                "CAD reauthoring completed without attributable model usage"
                            )
                        rewritten_execution = coordinator._execute_plan(
                            turn_id,
                            rewritten_tool_plan,
                            settings,
                            cancellation,
                        )
                        if rewritten_execution.status == "canceled":
                            raise _PlanningCanceled("verification reexecution was canceled")
                        if rewritten_execution.status != "success":
                            raise RuntimeError(
                                "reauthored BuildPlan execution failed: "
                                f"{rewritten_execution.reason[:1_500]}"
                            )
                        rewritten_model = coordinator._full_plan_verification_model(
                            turn_id,
                            rewritten_plan,
                            rewritten_tool_plan,
                            verification_checks=(
                                coordinator._verification_check_descriptors(
                                    run_requirements,
                                    rewritten_plan,
                                )
                            ),
                        )
                        if cancellation.is_set():
                            raise _PlanningCanceled("verification reexecution was canceled")
                        return _cad_verification.ReauthorResult(
                            model=rewritten_model,
                            usage=rewritten_usage,
                        )

                loop = _cad_verification.CADVerificationLoop(
                    capture=capture,
                    inspector=inspector,
                    measurements=measurements,
                    reauthor=_CoordinatorReauthor(),
                    max_iterations=self.verification_max_iterations,
                )
                report = loop.run(
                    brief=turn.content,
                    model=model,
                    initial_model_usage=tuple(initial_authoring_usage),
                    cancelled=cancellation.is_set,
                    **run_requirements,
                )
                report = self._complete_full_plan_structural_report(report)
                report = _cad_verification.truthful_completion_report(report.to_dict())
                residual_claims = self._uncovered_publication_claims(
                    turn.content,
                    report,
                    build_plan=build_plan,
                )
                if residual_claims:
                    self._record_quantitative_residual_gate(turn_id, residual_claims)
                    subjects = ", ".join(
                        sorted({item.subject for item in residual_claims})
                    )
                    return self._finalize(
                        turn_id,
                        "failed",
                        (
                            "Quantitative residual gate blocked completion: no "
                            f"requirement-targeted assertion covered {subjects}."
                        )[:2_000],
                    )
            except (_PlanningCanceled, _cad_verification.VerificationCancelled):
                return self.cancel_turn(turn_id)
            except Exception as exc:
                if cancellation.is_set():
                    return self.cancel_turn(turn_id)
                reason = (
                    f"CAD verification failed with {type(exc).__name__}: "
                    f"{str(exc)[:1_500]}"
                )[:2_000]
                return self._finalize(
                    turn_id,
                    "provider_rate_limited"
                    if _is_provider_rate_limited_failure(reason)
                    else "failed",
                    reason,
                )

            if cancellation.is_set():
                return self.cancel_turn(turn_id)
            self._record_full_plan_verification_report(turn_id, report)
            if report.success:
                return self._finalize(turn_id, "completed", "")
            return self._finalize(
                turn_id,
                "failed",
                ("CAD verification failed: " + "; ".join(report.missing_or_failed))[:2_000],
            )
        return self._finalize(
            turn_id,
            "provider_rate_limited"
            if _is_provider_rate_limited_failure(failure)
            else "failed",
            failure,
        )

    def _request_full_plan(
        self,
        turn: ConversationTurn,
        settings: TurnSettings,
        *,
        attempt: int,
        prior_failure: str,
        usage_purpose: str = "cad_authoring",
        cancellation: Event | None = None,
        usage_sink: list[_cad_verification.ModelUsage] | None = None,
        usage_missing_sink: list[bool] | None = None,
    ) -> tuple[
        BuildPlan,
        ToolPlan,
        tuple[_cad_verification.ModelUsage, ...] | None,
    ]:
        authorer = self.build_plan_authorer
        if authorer is None:
            raise RuntimeError("full-plan authorer is unavailable")
        context = turn.orchestration
        with _AUTHORING_USAGE_LOCK:
            source = self._authoring_usage_source(authorer)
            if any(
                source[0] is active[0]
                or (source[1] is not None and source[1] is active[1])
                or (source[2] is not None and source[2] is active[2])
                for active in _ACTIVE_AUTHORING_USAGE_SOURCES
            ):
                raise RuntimeError("nested full-plan authoring attribution is unsupported")
            _ACTIVE_AUTHORING_USAGE_SOURCES.append(source)
            try:
                original_router = source[1]
                exact_capture = (
                    _AuthoringUsageRouterProxy(original_router, purpose=usage_purpose)
                    if callable(getattr(original_router, "call_with_usage", None))
                    else None
                )
                usage_marker = (
                    None
                    if exact_capture is not None
                    else self._authoring_usage_marker(authorer)
                )

                def captured_usage() -> tuple[_cad_verification.ModelUsage, ...] | None:
                    if exact_capture is not None:
                        return exact_capture.result()
                    return self._authoring_model_usage(
                        authorer,
                        usage_marker,
                        purpose=usage_purpose,
                    )

                try:
                    proxy_installed = False
                    try:
                        if exact_capture is not None:
                            authorer.router = exact_capture
                            proxy_installed = True
                        build_plan = authorer.author(
                            _request_with_bound_clarifications(
                                turn.content,
                                context.get("facts", {}),
                            ),
                            facts=context.get("facts", {}),
                            contradictions=context.get("contradictions", {}),
                            attempt=attempt,
                            prior_failure=prior_failure,
                            max_tokens=settings.max_tokens,
                        )
                    finally:
                        if proxy_installed:
                            if getattr(authorer, "router", None) is not exact_capture:
                                exact_capture.invalidate()
                            try:
                                authorer.router = original_router
                            except Exception:
                                exact_capture.invalidate()
                                raise
                except Exception:
                    try:
                        failed_usage = captured_usage()
                    except Exception:
                        self._record_authoring_usage(
                            None,
                            usage_sink=usage_sink,
                            usage_missing_sink=usage_missing_sink,
                        )
                        raise
                    self._record_authoring_usage(
                        failed_usage,
                        usage_sink=usage_sink,
                        usage_missing_sink=usage_missing_sink,
                    )
                    raise
                try:
                    authoring_usage = captured_usage()
                except Exception:
                    self._record_authoring_usage(
                        None,
                        usage_sink=usage_sink,
                        usage_missing_sink=usage_missing_sink,
                    )
                    raise
                self._record_authoring_usage(
                    authoring_usage,
                    usage_sink=usage_sink,
                    usage_missing_sink=usage_missing_sink,
                )
                if cancellation is not None and cancellation.is_set():
                    raise _PlanningCanceled("full-plan authoring was canceled")
            finally:
                for source_index, active in enumerate(_ACTIVE_AUTHORING_USAGE_SOURCES):
                    if active is source:
                        del _ACTIVE_AUTHORING_USAGE_SOURCES[source_index]
                        break
                else:
                    raise RuntimeError("authoring usage source guard was lost")
        if not isinstance(build_plan, BuildPlan):
            build_plan = BuildPlan.model_validate(build_plan)
        _require_bound_gear_shaft_bore(
            build_plan,
            context.get("facts", {}),
            request=turn.content,
        )
        with self._state_lock:
            current = self._user_turn(turn.id)
            if (cancellation is not None and cancellation.is_set()) or current.orchestration.get(
                "outcome_status"
            ) in _TERMINAL:
                raise _PlanningCanceled("full-plan authoring was canceled")
            current_context = dict(current.orchestration)
            plan_ordinal = len(current_context.get("plan_ids", ()))
            node_id = _stable_id(
                "node",
                turn.id,
                plan_ordinal,
                build_plan.content_sha256(),
            )
            node = ToolPlanNode(
                node_id=node_id,
                provider_id="lattice.full-plan",
                tool_id=_FULL_PLAN_TOOL_ID,
                tool_version="1.0.0",
                category="solid_feature",
                risk_class="low",
                input_payload={"build_plan": build_plan.to_dict()},
                required_evidence=[],
                expected_artifact_types=["part_ir", "step", "stl"],
                timeout_seconds=300.0,
            )
            plan_id = _stable_id(
                "tpl",
                turn.id,
                plan_ordinal,
                build_plan.content_sha256(),
            )
            tool_plan = ToolPlan(
                id=plan_id,
                turn_id=turn.id,
                generation=str(turn.generation),
                nodes=[node],
                planner="model-router:cad_authoring/full-plan@1",
                registry_fingerprint=self.registry.fingerprint,
            )
            current_context.setdefault("plan_ids", []).append(tool_plan.id)
            current_context["build_plan"] = build_plan.to_dict()
            current_context["build_plan_id"] = build_plan.id
            current_context["unmet_requirements"] = [
                item.model_dump(mode="json") for item in build_plan.unmet_requirements
            ]
            usage_index = dict(
                current_context.get("full_plan_authoring_usage_by_plan", {})
            )
            taint_index = dict(
                current_context.get("full_plan_authoring_taint_by_plan", {})
            )
            usage_index[tool_plan.id] = (
                []
                if authoring_usage is None
                else [item.to_dict() for item in authoring_usage]
            )
            taint_index[tool_plan.id] = authoring_usage is None
            current_context["full_plan_authoring_usage_by_plan"] = usage_index
            current_context["full_plan_authoring_taint_by_plan"] = taint_index
            current_context["outcome_status"] = "in_progress"
            updated = current.model_copy(
                update={"status": "in_progress", "orchestration": current_context}
            )
            self._commit([tool_plan, updated], f"Author complete BuildPlan {build_plan.id}")
            self.events.append(
                turn.id,
                str(turn.generation),
                "build_plan_authored",
                {
                    "build_plan_id": build_plan.id,
                    "feature_node_count": len(build_plan.nodes),
                    "tool_plan_id": tool_plan.id,
                    "unmet_requirement_count": len(build_plan.unmet_requirements),
                },
            )
        return build_plan, tool_plan, authoring_usage

    @staticmethod
    def _authoring_usage_source(authorer: Any) -> tuple[Any, Any, Any]:
        router = getattr(authorer, "router", None)
        if isinstance(router, _AuthoringUsageRouterProxy):
            router = router.source_router
        return authorer, router, getattr(router, "ledger", None)

    @staticmethod
    def _record_authoring_usage(
        usage: tuple[_cad_verification.ModelUsage, ...] | None,
        *,
        usage_sink: list[_cad_verification.ModelUsage] | None,
        usage_missing_sink: list[bool] | None,
    ) -> None:
        if usage is None:
            if usage_missing_sink is not None:
                usage_missing_sink.append(True)
            return
        if usage_sink is not None:
            usage_sink.extend(usage)

    @staticmethod
    def _authoring_usage_marker(
        authorer: Any,
    ) -> tuple[list[Any], tuple[int, ...]] | None:
        router = getattr(authorer, "router", None)
        ledger = getattr(router, "ledger", None)
        calls = getattr(ledger, "calls", None)
        if not isinstance(calls, list):
            return None
        return calls, tuple(id(item) for item in calls)

    @staticmethod
    def _authoring_model_usage(
        authorer: Any,
        marker: tuple[list[Any], tuple[int, ...]] | None,
        *,
        purpose: str,
    ) -> tuple[_cad_verification.ModelUsage, ...] | None:
        router = getattr(authorer, "router", None)
        ledger = getattr(router, "ledger", None)
        calls = getattr(ledger, "calls", None)
        if marker is None or not isinstance(calls, list):
            return None
        marked_calls, prefix_ids = marker
        start = len(prefix_ids)
        if (
            calls is not marked_calls
            or start > len(calls)
            or tuple(id(item) for item in calls[:start]) != prefix_ids
        ):
            return None
        authored_calls = [
            item
            for item in calls[start:]
            if isinstance(item, Mapping)
            and item.get("task") == "cad_authoring"
            and "usage_unit" not in item
        ]
        if not authored_calls or len(authored_calls) > 128:
            return None
        models = getattr(router, "models", {})
        model = models.get("authoring") if isinstance(models, Mapping) else None
        return tuple(
            _cad_verification.ModelUsage(
                provider="cerebras",
                model_id=str(getattr(model, "model_id", AUTHORING_MODEL_ID)),
                purpose=purpose,
                input_tokens=call.get("in"),
                output_tokens=call.get("out"),
                input_usd_per_mtok=(
                    _cad_verification.CEREBRAS_GPT_OSS_INPUT_USD_PER_MTOK
                ),
                output_usd_per_mtok=(
                    _cad_verification.CEREBRAS_GPT_OSS_OUTPUT_USD_PER_MTOK
                ),
            )
            for call in authored_calls
        )

    def _full_plan_verification_model(
        self,
        turn_id: str,
        build_plan: BuildPlan,
        tool_plan: ToolPlan,
        *,
        verification_checks: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        reader = self.artifact_reader
        if reader is None or not callable(getattr(reader, "resolve", None)):
            raise RuntimeError("full-plan artifact resolver is unavailable")
        turn = self._user_turn(turn_id)
        if len(tool_plan.nodes) != 1:
            raise RuntimeError("full-plan verification requires one execution node")
        completed_call = self._completed_call(tool_plan, tool_plan.nodes[0])
        if completed_call is None:
            raise RuntimeError("full-plan execution record is unavailable")
        exact_artifact_ids = set(completed_call.artifact_ids)
        downloads = turn.orchestration.get("artifact_downloads", ())
        if not isinstance(downloads, list) or len(downloads) > 64:
            raise RuntimeError("full-plan artifact download index is invalid")
        selected: dict[str, list[dict[str, Any]]] = {"step": [], "stl": []}
        for raw in downloads:
            record = self._validated_download_record(turn, raw)
            kind = str(record["kind"])
            if record["artifact_id"] in exact_artifact_ids and kind in {"step", "stl"}:
                selected[kind].append(record)
        if any(len(selected[kind]) != 1 for kind in ("step", "stl")):
            raise RuntimeError(
                "full-plan execution must publish exactly one STEP and one STL artifact"
            )
        paths: dict[str, str] = {}
        for kind in ("step", "stl"):
            record = selected[kind][0]
            resolved = reader.resolve(
                record["store_artifact_id"],
                expected_sha256=record["sha256"],
                generation=record["generation"],
            )
            raw_path = getattr(resolved, "path", None)
            if not isinstance(raw_path, (str, Path)):
                raise RuntimeError(f"resolved {kind.upper()} artifact omitted its path")
            path = Path(raw_path).resolve(strict=True)
            if not path.is_file():
                raise RuntimeError(f"resolved {kind.upper()} artifact is not a file")
            paths[f"{kind}_path"] = str(path)
        check_payload = [dict(item) for item in verification_checks]
        plan_payload = build_plan.to_dict()
        metadata = dict(plan_payload.get("metadata", {}))
        metadata["verification_checks"] = check_payload
        plan_payload["metadata"] = metadata
        return {
            **paths,
            "build_plan": plan_payload,
            "declared_output_structure": declared_output_structure_for_build_plan(
                build_plan
            ),
        }

    @staticmethod
    def _verification_run_requirements(
        build_plan: BuildPlan,
        *,
        request: str,
    ) -> dict[str, Any]:
        requirements = _cad_verification.derive_verification_requirements(
            build_plan=build_plan,
            request=request,
            # The plan has already been authored, validated, and executed into
            # real geometry, so a request outside the recognized numeric/feature
            # vocabulary verifies structurally rather than failing closed.
            allow_structural_only=True,
        )
        declared_output_structure = declared_output_structure_for_build_plan(
            build_plan
        )
        structural_descriptors = tuple(
            scope_artifact_integrity_check(item, declared_output_structure)
            for item in full_plan_structural_verification_checks()
        )
        structural_checks = tuple(
            _cad_verification.CheckRequirement(
                check_id=str(item["check_id"]),
                expected=dict(item["expected"]),
                kind=str(item["kind"]),
            )
            for item in structural_descriptors
        )
        return {
            "required_feature_ids": requirements.required_feature_ids,
            "required_checks": requirements.required_checks,
            "structural_checks": structural_checks,
        }

    @staticmethod
    def _complete_full_plan_structural_report(
        report: _cad_verification.VerificationReport,
    ) -> _cad_verification.VerificationReport:
        measured_ids = {item.check_id for item in report.measured_checks}
        missing = []
        for descriptor in full_plan_structural_verification_checks():
            check_id = str(descriptor["check_id"])
            if check_id in measured_ids:
                continue
            missing.append(
                _cad_verification.MeasuredCheck(
                    check_id=check_id,
                    tool_id=check_id,
                    status="not_run",
                    expected=dict(descriptor["expected"]),
                    actual={},
                    method="",
                    message="Structural verification check was not attempted.",
                )
            )
        if not missing:
            return report
        return replace(
            report,
            measured_checks=(*report.measured_checks, *missing),
        )

    @staticmethod
    def _verification_check_descriptors(
        run_requirements: Mapping[str, Any],
        build_plan: BuildPlan,
    ) -> tuple[dict[str, Any], ...]:
        checklist_nodes = {item.id: tuple(item.node_ids) for item in build_plan.checklist}
        authored_node_ids = {item.id for item in build_plan.nodes}
        nodes_by_id = {item.id: item for item in build_plan.nodes}

        def selected_nodes(expected: Mapping[str, Any]) -> tuple[str, ...]:
            selectors: list[str] = []
            for key in ("feature_id", "requested_feature_id"):
                value = expected.get(key)
                if isinstance(value, str):
                    selectors.append(value)
            for key in ("feature_ids", "requested_feature_ids"):
                value = expected.get(key)
                if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                    selectors.extend(item for item in value if isinstance(item, str))
            resolved: list[str] = []
            for selector in selectors:
                candidates = checklist_nodes.get(selector, ())
                if not candidates and selector in authored_node_ids:
                    candidates = (selector,)
                for candidate in candidates:
                    if candidate not in resolved:
                        resolved.append(candidate)
            return tuple(resolved)

        def requested_shell_nodes() -> tuple[str, ...]:
            shell_requirements = {
                item.id
                for item in build_plan.requested_features
                if "solid.shell" in item.acceptable_kinds
            }
            bound_shell_ids = {
                node_id
                for requirement_id in shell_requirements
                for node_id in checklist_nodes.get(requirement_id, ())
                if (
                    node_id in nodes_by_id
                    and nodes_by_id[node_id].kind == "solid.shell"
                    and isinstance(nodes_by_id[node_id].parameters.get("thickness_mm"), (int, float))
                    and not isinstance(
                        nodes_by_id[node_id].parameters.get("thickness_mm"), bool
                    )
                )
            }
            return tuple(
                node.id for node in build_plan.nodes if node.id in bound_shell_ids
            )

        required_checks = run_requirements.get("required_checks")
        structural_checks = run_requirements.get("structural_checks", ())
        if (
            not isinstance(required_checks, Sequence)
            or isinstance(required_checks, (str, bytes))
            or not isinstance(structural_checks, Sequence)
            or isinstance(structural_checks, (str, bytes))
        ):
            raise ValueError("verification check requirements are invalid")
        descriptors = []
        for requirement in (*required_checks, *structural_checks):
            if not isinstance(requirement, _cad_verification.CheckRequirement):
                raise ValueError("verification check requirement is invalid")
            check_id = requirement.check_id
            expected = requirement.expected
            check_kind = requirement.kind
            parameters = dict(expected)
            for selector_key in (
                "feature_id",
                "feature_ids",
                "requested_feature_id",
                "requested_feature_ids",
            ):
                parameters.pop(selector_key, None)
            feature_ids = selected_nodes(expected)
            if check_kind == "wall_thickness":
                feature_ids = requested_shell_nodes()
                parameters["feature_ids"] = list(feature_ids)
            elif feature_ids:
                parameters["feature_ids"] = list(feature_ids)
            descriptors.append(
                {
                    "check_id": check_id,
                    "kind": check_kind,
                    "check_kind": check_kind,
                    "expected": dict(expected),
                    "parameters": parameters,
                }
            )
        return tuple(descriptors)

    def _request_plan(
        self,
        turn: ConversationTurn,
        settings: TurnSettings,
        cancellation: Event,
        *,
        attempt: int,
        failure: str,
    ) -> ToolPlan:
        if cancellation.is_set():
            raise _PlanningCanceled
        descriptors = self.registry.discover(
            settings.capabilities,
            relevant_tool_ids=settings.relevant_tool_ids,
            allow_research=settings.allow_research,
        )
        if not descriptors:
            raise ToolDiscoveryError("no registered tool satisfies the requested capability context")
        model_descriptors = self.registry.model_descriptors(
            settings.capabilities,
            relevant_tool_ids=settings.relevant_tool_ids,
            allow_research=settings.allow_research,
            max_descriptors=settings.max_visible_tools,
        )
        context = turn.orchestration
        requirements = [
            self.store.load(item).model_dump(mode="json")
            for item in context.get("requirement_ids", [])
            if self.store.exists(item)
        ]
        user_payload = {
            "request": turn.content,
            "facts": context.get("facts", {}),
            "requirements": requirements,
            "mode": settings.mode,
            "research_allowed": settings.allow_research,
            "prior_failure": failure or None,
        }
        messages = [
            {
                "role": "system",
                "content": _PLANNING_SYSTEM_PROMPT,
            },
            {"role": "user", "content": _canonical(user_payload)},
        ]
        allowed_tool_ids = {item.tool_id for item in descriptors}
        tool_call_limit = min(8, len(descriptors))
        routed = self.router.call_tool_turn(
            "cad_repair" if failure else "layout_proposal",
            messages,
            model_descriptors,
            allowed_tool_ids=allowed_tool_ids,
            attempt=attempt,
            max_tokens=settings.max_tokens,
            max_tool_calls=tool_call_limit,
        )
        if cancellation.is_set():
            raise _PlanningCanceled
        calls = tuple(getattr(routed, "tool_calls", ()))
        if not calls:
            raise ValueError("governed planner returned no registered tool calls")
        if len(calls) > tool_call_limit:
            raise ValueError("governed planner exceeded the tool-call bound")
        if any(call.tool_id not in allowed_tool_ids for call in calls):
            raise ValueError("governed planner returned a hidden or disallowed tool")
        planned = tuple((call, self.registry.get(call.tool_id)) for call in calls)
        sketch_only = all(call.tool_id.casefold().startswith("sketch.") for call in calls)
        if sketch_only and not _explicitly_requests_sketch(turn.content):
            raise ValueError(_SOLID_PLAN_FAILURE)
        if _requests_physical_part(turn.content) and not any(
            _produces_solid(descriptor) for _, descriptor in planned
        ):
            raise ValueError(_SOLID_PLAN_FAILURE)
        nodes: list[ToolPlanNode] = []
        prior_node: str | None = None
        for index, (call, descriptor) in enumerate(planned):
            node_id = _stable_id("node", turn.id, attempt, index, call.call_id, call.tool_id)
            nodes.append(
                ToolPlanNode(
                    node_id=node_id,
                    provider_id=descriptor.provider_id,
                    tool_id=descriptor.tool_id,
                    tool_version=descriptor.version,
                    category=descriptor.category,
                    risk_class=descriptor.risk_class,
                    depends_on_nodes=([prior_node] if prior_node else []),
                    input_payload=_normalize_model_tool_arguments(
                        call.tool_id, call.arguments
                    ),
                    required_evidence=list(descriptor.required_evidence),
                    expected_artifact_types=list(descriptor.produced_artifact_types),
                    timeout_seconds=descriptor.timeout_seconds,
                )
            )
            prior_node = node_id
        plan_id = _stable_id(
            "tpl",
            turn.id,
            attempt,
            [node.model_dump(mode="json") for node in nodes],
        )
        plan = ToolPlan(
            id=plan_id,
            turn_id=turn.id,
            generation=str(turn.generation),
            nodes=nodes,
            planner="model-router:cad_repair" if failure else "model-router:layout_proposal",
            registry_fingerprint=self.registry.fingerprint,
        )
        with self._state_lock:
            current = self._user_turn(turn.id)
            if cancellation.is_set() or current.orchestration.get(
                "outcome_status"
            ) in _TERMINAL:
                raise _PlanningCanceled
            context = dict(current.orchestration)
            context.setdefault("plan_ids", []).append(plan.id)
            context["outcome_status"] = "in_progress"
            updated = current.model_copy(
                update={"status": "in_progress", "orchestration": context}
            )
            self._commit([plan, updated], f"Plan assistant turn {turn.id}")
            self.events.append(
                turn.id,
                str(turn.generation),
                "plan_created",
                {
                    "plan_id": plan.id,
                    "node_ids": [node.node_id for node in plan.nodes],
                    "research_allowed": settings.allow_research,
                },
            )
        return plan

    def _compare_contextfish_shadow(
        self,
        turn_id: str,
        plan: ToolPlan,
        settings: TurnSettings,
        cancellation: Event,
    ) -> None:
        """Append one advisory comparison after the durable baseline plan.

        Observation deliberately runs outside ``_state_lock``.  Its result is
        rechecked under the lock before publication so cancellation and any
        terminal transition win the race.  No observer exception can alter the
        baseline plan or execution path.
        """

        observer = self.shadow_observer
        if observer is None or self._has_contextfish_shadow_event(turn_id):
            return
        turn = self._user_turn(turn_id)
        baseline_action_ids = tuple(node.tool_id for node in plan.nodes)
        request_sha256 = _digest(
            {
                "attachment_hashes": [
                    {
                        "media_type": item.media_type,
                        "sha256": item.sha256,
                        "size_bytes": item.size_bytes,
                    }
                    for item in turn.attachments
                ],
                "facts": turn.orchestration.get("facts", {}),
                "text": turn.content,
            }
        )
        try:
            snapshot = self._contextfish_snapshot(
                turn,
                settings,
                request_sha256=request_sha256,
            )
        except Exception:
            # Even an oversized or invalid advisory snapshot produces only a
            # body-free diagnostic event.  The minimal snapshot is bounded by
            # construction and retains the request/policy/registry binding.
            try:
                snapshot = build_shadow_snapshot(
                    request_sha256=request_sha256,
                    facts=(),
                    requirements=(),
                    attachment_hashes=(),
                    descriptors=(),
                    registry_fingerprint=self.registry.fingerprint,
                    policy_version=settings.validation_policy_version,
                )
            except Exception:
                try:
                    snapshot = build_shadow_snapshot(
                        request_sha256=request_sha256,
                        facts=(),
                        requirements=(),
                        attachment_hashes=(),
                        descriptors=(),
                        registry_fingerprint=self.registry.fingerprint,
                        policy_version=(
                            "invalid-policy@sha256:"
                            f"{_digest(settings.validation_policy_version)}"
                        ),
                    )
                except Exception:
                    return
            result = contextfish_failure_result(
                snapshot,
                "invalid",
                "snapshot_invalid",
            )
        else:
            try:
                cancellation_view: CancellationSignal = _ReadOnlyCancellation(
                    cancellation
                )
                raw_result = observer.observe(
                    snapshot,
                    baseline_action_ids=baseline_action_ids,
                    cancelled=cancellation_view,
                )
                result = normalize_observer_result(raw_result, snapshot=snapshot)
            except ContextFishShadowError as exc:
                state = exc.state if exc.state != "completed" else "invalid"
                result = contextfish_failure_result(
                    snapshot,
                    state,
                    exc.diagnostic_code,
                )
            except Exception:
                result = contextfish_failure_result(
                    snapshot,
                    "unavailable",
                    "observer_failure",
                )

        try:
            payload = shadow_audit_payload(
                snapshot=snapshot,
                baseline_action_ids=baseline_action_ids,
                result=result,
            )
        except Exception:
            payload = shadow_audit_payload(
                snapshot=snapshot,
                baseline_action_ids=baseline_action_ids,
                result=contextfish_failure_result(
                    snapshot,
                    "invalid",
                    "audit_invalid",
                ),
            )
        with self._state_lock:
            current = self._user_turn(turn_id)
            if (
                cancellation.is_set()
                or current.orchestration.get("outcome_status") in _TERMINAL
                or self._has_contextfish_shadow_event(turn_id)
            ):
                return
            try:
                self.events.append(
                    turn_id,
                    plan.generation,
                    "contextfish_shadow_compared",
                    payload,
                )
            except Exception:
                return

    def _contextfish_snapshot(
        self,
        turn: ConversationTurn,
        settings: TurnSettings,
        *,
        request_sha256: str,
    ):
        requirements = []
        for requirement_id in turn.orchestration.get("requirement_ids", []):
            if not self.store.exists(requirement_id):
                continue
            requirement = self.store.load(requirement_id)
            if not isinstance(requirement, Requirement):
                continue
            requirements.append(
                {
                    "kind": requirement.kind,
                    "requirement_id": requirement.id,
                    "source_sha256": _digest(requirement.source),
                    "status": requirement.status,
                    "text_sha256": _digest(requirement.text),
                }
            )
        descriptors = self.registry.discover(
            settings.capabilities,
            relevant_tool_ids=settings.relevant_tool_ids,
            allow_research=settings.allow_research,
        )
        descriptor_metadata = [
            {
                "action_id": item.tool_id,
                "approval_required": item.approval_required,
                "category": item.category,
                "produced_artifact_types": list(item.produced_artifact_types),
                "provider_id": item.provider_id,
                "required_capabilities": list(item.required_capabilities),
                "required_containment": item.required_containment,
                "required_evidence": list(item.required_evidence),
                "risk_class": item.risk_class,
                "timeout_milliseconds": int(round(item.timeout_seconds * 1_000)),
                "tool_id": item.tool_id,
                "tool_version": item.version,
            }
            for item in descriptors
        ]
        return build_shadow_snapshot(
            request_sha256=request_sha256,
            facts=[
                {
                    "fact_sha256": _digest({"key": str(key), "value": value}),
                    "item_count": (
                        len(value)
                        if isinstance(value, (Mapping, list, tuple))
                        else 1
                    ),
                    "value_kind": _contextfish_value_kind(value),
                }
                for key, value in sorted(
                    dict(turn.orchestration.get("facts", {})).items(),
                    key=lambda item: str(item[0]),
                )
            ],
            requirements=requirements,
            attachment_hashes=[
                {
                    "media_type": item.media_type,
                    "sha256": item.sha256,
                    "size_bytes": item.size_bytes,
                }
                for item in turn.attachments
            ],
            descriptors=descriptor_metadata,
            registry_fingerprint=self.registry.fingerprint,
            policy_version=settings.validation_policy_version,
        )

    def _has_contextfish_shadow_event(self, turn_id: str) -> bool:
        try:
            return any(
                event["kind"] == "contextfish_shadow_compared"
                for event in self.events.replay(turn_id)
            )
        except Exception:
            return False

    def _execute_plan(
        self,
        turn_id: str,
        plan: ToolPlan,
        settings: TurnSettings,
        cancellation: Event,
    ) -> _ExecutionResult:
        if plan.registry_fingerprint != self.registry.fingerprint:
            return _ExecutionResult("failure", "tool registry changed after planning")
        executing = plan.model_copy(update={"status": "executing"})
        with self._state_lock:
            if cancellation.is_set() or self._user_turn(turn_id).orchestration.get(
                "outcome_status"
            ) in _TERMINAL:
                return _ExecutionResult("canceled", "turn canceled")
            self._commit([executing], f"Execute tool plan {plan.id}")
            self.events.append(
                turn_id,
                plan.generation,
                "plan_execution_started",
                {"plan_id": plan.id},
            )
        for node in plan.nodes:
            if cancellation.is_set():
                return _ExecutionResult("canceled", "turn canceled")
            existing = self._completed_call(plan, node)
            if existing is not None:
                self.events.append(
                    turn_id,
                    plan.generation,
                    "tool_call_resumed",
                    {"call_record_id": existing.id, "node_id": node.node_id},
                )
                continue
            call_id = _stable_id("call", plan.id, node.node_id)
            input_hash = _digest(node.input_payload)
            started = ToolCallRecord(
                id=call_id,
                plan_id=plan.id,
                node_id=node.node_id,
                provider_id=node.provider_id,
                tool_id=node.tool_id,
                tool_version=node.tool_version,
                attempt=1,
                input_hash=input_hash,
                status=EngineeringStatus.NOT_EVALUATED,
                started_at=utc_now(),
            )
            with self._state_lock:
                if cancellation.is_set() or self._user_turn(turn_id).orchestration.get(
                    "outcome_status"
                ) in _TERMINAL:
                    return _ExecutionResult("canceled", "turn canceled")
                self._commit([started], f"Start tool call {call_id}")
                self.events.append(
                    turn_id,
                    plan.generation,
                    "tool_call_started",
                    {
                        "call_record_id": call_id,
                        "node_id": node.node_id,
                        "tool_id": node.tool_id,
                    },
                )
            provider_call = ProviderToolCall(
                call_id=node.node_id,
                tool_id=node.tool_id,
                arguments=dict(node.input_payload),
                idempotency_key=f"{plan.id}:{node.node_id}",
            )
            try:
                if node.tool_id == _FULL_PLAN_TOOL_ID:
                    executor = self.build_plan_executor
                    if executor is None:
                        raise RuntimeError("full-plan executor is unavailable")
                    raw_result = executor.execute(
                        BuildPlan.model_validate(node.input_payload["build_plan"]),
                        generation=plan.generation,
                        execution_id=plan.id,
                        cancelled=cancellation,
                    )
                elif node.tool_id == _GENERATED_CAD_TOOL_ID:
                    executor = self.generated_cad_executor
                    if executor is None:
                        raise RuntimeError("generated-CAD executor is unavailable")
                    if set(node.input_payload) != {"request", "prior_failure"}:
                        raise RuntimeError("generated-CAD tool input is invalid")
                    raw_result = executor.execute(
                        node.input_payload["request"],
                        generation=plan.generation,
                        execution_id=plan.id,
                        prior_failure=node.input_payload["prior_failure"],
                        cancelled=cancellation,
                        deadline=time.monotonic() + node.timeout_seconds,
                        max_tokens=settings.max_tokens,
                        max_repair_attempts=settings.max_repair_attempts,
                    )
                else:
                    raw_result = self.runtime.execute(
                        provider_call,
                        generation=plan.generation,
                        approved_tool_ids=frozenset(settings.approved_tool_ids),
                        cancelled=cancellation,
                    )
            except Exception as exc:
                if cancellation.is_set() or type(exc).__name__ == "ToolCancelledError":
                    return _ExecutionResult("canceled", "tool execution canceled")
                generated_usage: tuple[_cad_verification.ModelUsage, ...] = ()
                generated_usage_tainted = node.tool_id == _GENERATED_CAD_TOOL_ID
                if node.tool_id == _GENERATED_CAD_TOOL_ID:
                    try:
                        generated_usage = self._validated_generated_cad_usage(
                            getattr(exc, "model_usage", ()),
                            allow_empty=True,
                        )
                        generated_usage_tainted = not (
                            (
                                isinstance(exc, GeneratedCadExecutionError)
                                and exc.model_usage_tainted is False
                            )
                            or isinstance(
                                exc,
                                _cad_verification.VerificationContractError,
                            )
                        )
                    except ValueError:
                        generated_usage_tainted = True
                error_payload: dict[str, Any] = {
                    "type": type(exc).__name__,
                    "message": str(exc)[:500],
                }
                if (
                    isinstance(exc, GeneratedCadExecutionError)
                    and exc.capability_limit is not None
                ):
                    error_payload["capability_limit"] = dict(exc.capability_limit)
                failed = started.model_copy(
                    update={
                        "status": EngineeringStatus.EXECUTION_ERROR,
                        "finished_at": utc_now(),
                        "error": error_payload,
                    }
                )
                blocked_plan = executing.model_copy(update={"status": "blocked"})
                with self._state_lock:
                    if cancellation.is_set() or self._user_turn(
                        turn_id
                    ).orchestration.get("outcome_status") in _TERMINAL:
                        return _ExecutionResult("canceled", "tool execution canceled")
                    publication: list[Any] = [failed, blocked_plan]
                    if node.tool_id == _GENERATED_CAD_TOOL_ID:
                        current = self._user_turn(turn_id)
                        publication.append(
                            self._turn_with_generated_cad_usage(
                                current,
                                plan.id,
                                generated_usage,
                                tainted=generated_usage_tainted,
                            )
                        )
                    self._commit(publication, f"Fail tool call {call_id}")
                    self.events.append(
                        turn_id,
                        plan.generation,
                        "tool_call_failed",
                        {
                            "error_type": type(exc).__name__,
                            "node_id": node.node_id,
                        },
                    )
                return _ExecutionResult(
                    "failure",
                    f"tool {node.tool_id} failed with {type(exc).__name__}: {str(exc)[:300]}",
                    repairable=(
                        not isinstance(exc, GeneratedCadExecutionError)
                        or exc.repairable
                    ),
                )

            try:
                result = _result_mapping(raw_result)
                execution_provenance = self._full_plan_execution_provenance(
                    result,
                    plan=plan,
                    node=node,
                )
                (
                    generated_provenance,
                    generated_usage,
                    generated_verification_report,
                ) = self._generated_cad_execution_provenance(
                    result,
                    plan=plan,
                    node=node,
                )
                (
                    artifacts,
                    raw_to_canonical,
                    artifact_types,
                    artifact_downloads,
                ) = self._artifact_records(
                    result.get("artifacts", ()),
                    turn_id=turn_id,
                    plan=plan,
                    node=node,
                    input_hash=input_hash,
                    policy_version=settings.validation_policy_version,
                )
                measurements = self._measurement_records(
                    result,
                    generation=plan.generation,
                    node=node,
                    artifacts=artifacts,
                    raw_to_canonical=raw_to_canonical,
                )
                validations = self._validation_records(
                    node=node,
                    plan=plan,
                    result=result,
                    artifacts=artifacts,
                    measurements=measurements,
                )
                artifacts = _apply_artifact_validation_status(artifacts, validations)
            except Exception as exc:
                generated_usage = ()
                generated_usage_tainted = False
                if node.tool_id == _GENERATED_CAD_TOOL_ID:
                    try:
                        generated_usage = self._generated_cad_usage_from_result(
                            raw_result
                        )
                    except ValueError:
                        generated_usage_tainted = True
                failed = started.model_copy(
                    update={
                        "status": EngineeringStatus.EXECUTION_ERROR,
                        "finished_at": utc_now(),
                        "error": {"type": type(exc).__name__, "message": str(exc)[:500]},
                    }
                )
                with self._state_lock:
                    if cancellation.is_set() or self._user_turn(
                        turn_id
                    ).orchestration.get("outcome_status") in _TERMINAL:
                        return _ExecutionResult("canceled", "tool execution canceled")
                    publication = [failed]
                    if node.tool_id == _GENERATED_CAD_TOOL_ID:
                        publication.append(
                            self._turn_with_generated_cad_usage(
                                self._user_turn(turn_id),
                                plan.id,
                                generated_usage,
                                tainted=generated_usage_tainted,
                            )
                        )
                    self._commit(publication, f"Reject invalid tool result {call_id}")
                return _ExecutionResult(
                    "failure", f"tool {node.tool_id} returned an invalid result"
                )

            validation_failure = any(
                item.status in {EngineeringStatus.FAIL, EngineeringStatus.EXECUTION_ERROR}
                for item in validations
            )
            required_missing = bool(node.required_evidence) and any(
                item.check_id.startswith("required-evidence:")
                and item.status != EngineeringStatus.PASS
                for item in validations
            )
            evidence_ids = [item.id for item in measurements] + [
                item.id for item in validations if item.status == EngineeringStatus.PASS
            ]
            status = (
                EngineeringStatus.FAIL
                if validation_failure
                else EngineeringStatus.NOT_EVALUATED
                if required_missing or not (artifacts or evidence_ids)
                else EngineeringStatus.PASS
            )
            completed = started.model_copy(
                update={
                    "output_hash": _digest(result),
                    "status": status,
                    "artifact_ids": [item.id for item in artifacts],
                    "evidence_ids": evidence_ids,
                    "finished_at": utc_now(),
                }
            )
            with self._state_lock:
                turn = self._user_turn(turn_id)
                if cancellation.is_set() or turn.orchestration.get(
                    "outcome_status"
                ) in _TERMINAL:
                    return _ExecutionResult("canceled", "tool execution canceled")
                context = dict(turn.orchestration)
                _extend_unique(context, "artifact_ids", [item.id for item in artifacts])
                _extend_unique(context, "evidence_ids", [item.id for item in measurements])
                _extend_unique(context, "validation_ids", [item.id for item in validations])
                _extend_unique(context, "tool_call_ids", [completed.id])
                context.setdefault("artifact_types", {}).update(artifact_types)
                if execution_provenance is not None:
                    bindings = context.setdefault("full_plan_execution_provenance", {})
                    if (
                        not isinstance(bindings, dict)
                        or len(bindings) > 128
                        or (completed.id not in bindings and len(bindings) >= 128)
                    ):
                        raise ValueError(
                            "full-plan execution provenance index is invalid"
                        )
                    bindings[completed.id] = execution_provenance
                if generated_provenance is not None:
                    bindings = context.setdefault(
                        "generated_cad_execution_provenance", {}
                    )
                    if (
                        not isinstance(bindings, dict)
                        or len(bindings) > 128
                        or (completed.id not in bindings and len(bindings) >= 128)
                    ):
                        raise ValueError(
                            "generated-CAD execution provenance index is invalid"
                        )
                    bindings[completed.id] = generated_provenance
                    context = self._context_with_generated_cad_usage(
                        context,
                        plan.id,
                        generated_usage,
                    )
                    if generated_verification_report is None:
                        raise ValueError(
                            "generated-CAD execution omitted its verification report"
                        )
                    verification_bindings = context.setdefault(
                        "generated_cad_verification_by_plan",
                        {},
                    )
                    if (
                        not isinstance(verification_bindings, dict)
                        or len(verification_bindings) > 128
                        or (
                            plan.id not in verification_bindings
                            and len(verification_bindings) >= 128
                        )
                    ):
                        raise ValueError(
                            "generated-CAD verification index is invalid"
                        )
                    existing_report = verification_bindings.get(plan.id)
                    if (
                        existing_report is not None
                        and existing_report != generated_verification_report
                    ):
                        raise ValueError(
                            "generated-CAD verification binding changed"
                        )
                    verification_bindings[plan.id] = generated_verification_report
                downloads = context.setdefault("artifact_downloads", [])
                if not isinstance(downloads, list):
                    raise ValueError("assistant artifact download index is invalid")
                known_download_ids = {
                    item.get("artifact_id")
                    for item in downloads
                    if isinstance(item, Mapping)
                }
                downloads.extend(
                    item
                    for item in artifact_downloads
                    if item["artifact_id"] not in known_download_ids
                )
                turn = turn.model_copy(update={"orchestration": context})
                publication: list[Any] = [
                    *artifacts,
                    *measurements,
                    *validations,
                    completed,
                    turn,
                ]
                if validation_failure or required_missing:
                    publication.append(executing.model_copy(update={"status": "blocked"}))
                self._commit(publication, f"Publish tool call {call_id}")
                self.events.append(
                    turn_id,
                    plan.generation,
                    "tool_call_completed",
                    {
                        "artifact_ids": [item.id for item in artifacts],
                        "evidence_ids": evidence_ids,
                        "node_id": node.node_id,
                        "status": status.value,
                    },
                )
            if validation_failure or required_missing:
                reason = (
                    "required evidence was not produced"
                    if required_missing
                    else "artifact validation failed"
                )
                return _ExecutionResult("failure", f"{node.tool_id}: {reason}")
        completed_plan = executing.model_copy(update={"status": "completed"})
        with self._state_lock:
            if cancellation.is_set() or self._user_turn(turn_id).orchestration.get(
                "outcome_status"
            ) in _TERMINAL:
                return _ExecutionResult("canceled", "turn canceled")
            self._commit([completed_plan], f"Complete tool plan {plan.id}")
            self.events.append(
                turn_id,
                plan.generation,
                "plan_execution_completed",
                {"plan_id": plan.id},
            )
        return _ExecutionResult("success")

    # ----------------------------------------------------------- result records

    @staticmethod
    def _full_plan_execution_provenance(
        result: Mapping[str, Any],
        *,
        plan: ToolPlan,
        node: ToolPlanNode,
    ) -> dict[str, Any] | None:
        if node.tool_id != _FULL_PLAN_TOOL_ID:
            return None
        output = result.get("output")
        if not isinstance(output, Mapping):
            raise ValueError("full-plan execution output is invalid")
        raw = output.get("execution_provenance")
        required = {
            "schema_version",
            "logical_generation",
            "workspace_generation",
            "execution_id",
            "build_plan_sha256",
        }
        if not isinstance(raw, Mapping) or set(raw) != required:
            raise ValueError("full-plan execution provenance is invalid")
        build_plan = BuildPlan.model_validate(node.input_payload.get("build_plan"))
        workspace_generation = raw["workspace_generation"]
        if workspace_generation is not None and (
            not isinstance(workspace_generation, str)
            or re.fullmatch(
                r"gen-full-plan-[0-9a-f]{40}",
                workspace_generation,
            )
            is None
        ):
            raise ValueError("full-plan workspace generation is invalid")
        build_plan_sha256 = _full_hash(
            raw["build_plan_sha256"],
            "build plan sha256",
        )
        if (
            raw["schema_version"] != 1
            or raw["logical_generation"] != plan.generation
            or raw["execution_id"] != plan.id
            or build_plan_sha256 != build_plan.content_sha256()
        ):
            raise ValueError("full-plan execution provenance is stale")
        return {
            "schema_version": 1,
            "logical_generation": plan.generation,
            "workspace_generation": workspace_generation,
            "execution_id": plan.id,
            "build_plan_sha256": build_plan_sha256,
        }

    @classmethod
    def _generated_cad_execution_provenance(
        cls,
        result: Mapping[str, Any],
        *,
        plan: ToolPlan,
        node: ToolPlanNode,
    ) -> tuple[
        dict[str, Any] | None,
        tuple[_cad_verification.ModelUsage, ...],
        dict[str, Any] | None,
    ]:
        if node.tool_id != _GENERATED_CAD_TOOL_ID:
            return None, (), None
        output = result.get("output")
        if not isinstance(output, Mapping):
            raise ValueError("generated-CAD execution output is invalid")
        raw = output.get("execution_provenance")
        required = {
            "brief_hash",
            "canonical_graph_sha256",
            "canonical_state_sha256",
            "canonical_state_revision_id",
            "containment_backend",
            "execution_id",
            "logical_generation",
            "model_usage",
            "request_sha256",
            "schema_version",
            "source_sha256",
            "workspace_id",
            "workspace_revision_id",
            "workspace_root_sha256",
        }
        if not isinstance(raw, Mapping) or set(raw) != required:
            raise ValueError("generated-CAD execution provenance is invalid")
        payload = node.input_payload.get("request")
        request = GeneratedCadRequest.from_payload(payload)
        request_sha256 = _full_hash(raw["request_sha256"], "generated request sha256")
        source_sha256 = _full_hash(raw["source_sha256"], "generated source sha256")
        workspace_root_sha256 = _full_hash(
            raw["workspace_root_sha256"],
            "generated workspace root sha256",
        )
        brief_hash = _full_hash(raw["brief_hash"], "generated brief hash")
        canonical_graph_sha256 = _full_hash(
            raw["canonical_graph_sha256"],
            "canonical design graph sha256",
        )
        canonical_state_sha256 = _full_hash(
            raw["canonical_state_sha256"],
            "canonical project state sha256",
        )
        canonical_state_revision_id = raw["canonical_state_revision_id"]
        expected_brief_hash = request.to_part_brief(output_root=Path(".")).brief_hash
        backend = raw["containment_backend"]
        workspace_id = raw["workspace_id"]
        workspace_revision_id = raw["workspace_revision_id"]
        if (
            not isinstance(backend, str)
            or not backend
            or len(backend) > 128
            or "\x00" in backend
        ):
            raise ValueError("generated-CAD containment provenance is invalid")
        if (
            not isinstance(workspace_id, str)
            or not workspace_id.startswith("workspace-")
            or len(workspace_id) > 128
            or "\x00" in workspace_id
            or not isinstance(workspace_revision_id, str)
            or not workspace_revision_id.startswith("revision-")
            or len(workspace_revision_id) > 128
            or "\x00" in workspace_revision_id
            or not isinstance(canonical_state_revision_id, str)
            or not canonical_state_revision_id.startswith("revision-")
            or len(canonical_state_revision_id) > 128
            or "\x00" in canonical_state_revision_id
        ):
            raise ValueError("generated-CAD workspace provenance is invalid")
        if (
            raw["schema_version"] != 1
            or raw["logical_generation"] != plan.generation
            or raw["execution_id"] != plan.id
            or request_sha256 != request.request_sha256
            or brief_hash != expected_brief_hash
        ):
            raise ValueError("generated-CAD execution provenance is stale")
        usage = cls._validated_generated_cad_usage(raw["model_usage"])
        report = _cad_verification.truthful_completion_report(
            output.get("verification_report")
        )
        if not report.success:
            raise ValueError(
                "generated-CAD execution cannot publish a failing verification report"
            )
        if report.model_usage != usage:
            raise ValueError(
                "generated-CAD verification usage differs from execution provenance"
            )
        return (
            {
                "brief_hash": brief_hash,
                "canonical_graph_sha256": canonical_graph_sha256,
                "canonical_state_sha256": canonical_state_sha256,
                "canonical_state_revision_id": canonical_state_revision_id,
                "containment_backend": backend,
                "execution_id": plan.id,
                "logical_generation": plan.generation,
                "request_sha256": request_sha256,
                "schema_version": 1,
                "source_sha256": source_sha256,
                "workspace_id": workspace_id,
                "workspace_revision_id": workspace_revision_id,
                "workspace_root_sha256": workspace_root_sha256,
            },
            usage,
            report.to_dict(),
        )

    @staticmethod
    def _validated_generated_cad_usage(
        value: Any,
        *,
        allow_empty: bool = False,
    ) -> tuple[_cad_verification.ModelUsage, ...]:
        if not isinstance(value, (list, tuple)) or len(value) > 128:
            raise ValueError("generated-CAD model usage is invalid")
        records: list[_cad_verification.ModelUsage] = []
        for raw in value:
            required = {
                "provider",
                "model_id",
                "purpose",
                "input_tokens",
                "output_tokens",
                "input_usd_per_mtok",
                "output_usd_per_mtok",
                "usd",
            }
            if isinstance(raw, _cad_verification.ModelUsage):
                provider = raw.provider
                model_id = raw.model_id
                purpose = raw.purpose
                input_tokens = raw.input_tokens
                output_tokens = raw.output_tokens
                input_rate = raw.input_usd_per_mtok
                output_rate = raw.output_usd_per_mtok
                public_usd: Any = None
            elif isinstance(raw, Mapping) and set(raw) == required:
                provider = raw["provider"]
                model_id = raw["model_id"]
                purpose = raw["purpose"]
                input_tokens = raw["input_tokens"]
                output_tokens = raw["output_tokens"]
                input_rate = raw["input_usd_per_mtok"]
                output_rate = raw["output_usd_per_mtok"]
                public_usd = raw["usd"]
            else:
                raise ValueError("generated-CAD model usage record is invalid")
            if (
                isinstance(input_tokens, bool)
                or not isinstance(input_tokens, int)
                or not 0 <= input_tokens <= 1_000_000_000
                or isinstance(output_tokens, bool)
                or not isinstance(output_tokens, int)
                or not 0 <= output_tokens <= 1_000_000_000
                or isinstance(input_rate, bool)
                or not isinstance(input_rate, (int, float))
                or not math.isfinite(float(input_rate))
                or isinstance(output_rate, bool)
                or not isinstance(output_rate, (int, float))
                or not math.isfinite(float(output_rate))
            ):
                raise ValueError("generated-CAD model usage record is untrustworthy")
            authoring_usage = (
                provider == "cerebras"
                and model_id == AUTHORING_MODEL_ID
                and purpose == "generated_cad_authoring"
                and math.isclose(
                    float(input_rate),
                    _cad_verification.CEREBRAS_GPT_OSS_INPUT_USD_PER_MTOK,
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
                and math.isclose(
                    float(output_rate),
                    _cad_verification.CEREBRAS_GPT_OSS_OUTPUT_USD_PER_MTOK,
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
            )
            vision_usage = (
                provider == "z.ai"
                and isinstance(model_id, str)
                and bool(model_id)
                and len(model_id) <= 128
                and "\x00" not in model_id
                and purpose == "vision_inspection"
                and math.isclose(
                    float(input_rate),
                    _cad_verification.GLM_INPUT_USD_PER_MTOK,
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
                and math.isclose(
                    float(output_rate),
                    _cad_verification.GLM_OUTPUT_USD_PER_MTOK,
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
            )
            if not (authoring_usage or vision_usage):
                raise ValueError("generated-CAD model usage record is untrustworthy")
            usage = _cad_verification.ModelUsage(
                provider=provider,
                model_id=model_id,
                purpose=purpose,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                input_usd_per_mtok=float(input_rate),
                output_usd_per_mtok=float(output_rate),
            )
            if public_usd is None:
                public_usd = round(usage.usd, 9)
            if (
                isinstance(public_usd, bool)
                or not isinstance(public_usd, (int, float))
                or not math.isfinite(float(public_usd))
                or not math.isclose(
                    float(public_usd),
                    round(usage.usd, 9),
                    rel_tol=0.0,
                    abs_tol=1e-9,
                )
            ):
                raise ValueError("generated-CAD model usage record is untrustworthy")
            records.append(usage)
        if not records and not allow_empty:
            raise ValueError("generated-CAD model usage is empty")
        return tuple(records)

    @staticmethod
    def _validated_full_plan_authoring_usage(
        value: Any,
    ) -> tuple[_cad_verification.ModelUsage, ...]:
        if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 128:
            raise ValueError("persisted full-plan authoring usage is invalid")
        required = {
            "provider",
            "model_id",
            "purpose",
            "input_tokens",
            "output_tokens",
            "input_usd_per_mtok",
            "output_usd_per_mtok",
            "usd",
        }
        records: list[_cad_verification.ModelUsage] = []
        for raw in value:
            if not isinstance(raw, Mapping) or set(raw) != required:
                raise ValueError("persisted full-plan usage record is invalid")
            usage = _cad_verification.ModelUsage(
                provider=raw["provider"],
                model_id=raw["model_id"],
                purpose=raw["purpose"],
                input_tokens=raw["input_tokens"],
                output_tokens=raw["output_tokens"],
                input_usd_per_mtok=raw["input_usd_per_mtok"],
                output_usd_per_mtok=raw["output_usd_per_mtok"],
            )
            if (
                usage.provider != "cerebras"
                or usage.model_id != AUTHORING_MODEL_ID
                or usage.purpose != "cad_authoring"
                or isinstance(usage.input_tokens, bool)
                or not isinstance(usage.input_tokens, int)
                or not 0 <= usage.input_tokens <= 1_000_000_000
                or isinstance(usage.output_tokens, bool)
                or not isinstance(usage.output_tokens, int)
                or not 0 <= usage.output_tokens <= 1_000_000_000
                or isinstance(usage.input_usd_per_mtok, bool)
                or not isinstance(usage.input_usd_per_mtok, (int, float))
                or isinstance(usage.output_usd_per_mtok, bool)
                or not isinstance(usage.output_usd_per_mtok, (int, float))
                or not math.isclose(
                    float(usage.input_usd_per_mtok),
                    _cad_verification.CEREBRAS_GPT_OSS_INPUT_USD_PER_MTOK,
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
                or not math.isclose(
                    float(usage.output_usd_per_mtok),
                    _cad_verification.CEREBRAS_GPT_OSS_OUTPUT_USD_PER_MTOK,
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
                or isinstance(raw["usd"], bool)
                or not isinstance(raw["usd"], (int, float))
                or not math.isclose(
                    float(raw["usd"]),
                    round(usage.usd, 9),
                    rel_tol=0.0,
                    abs_tol=1e-9,
                )
            ):
                raise ValueError("persisted full-plan usage record is untrustworthy")
            records.append(usage)
        return tuple(records)

    @staticmethod
    def _validated_promoted_authoring_usage(
        value: Any,
    ) -> tuple[_cad_verification.ModelUsage, ...]:
        if value is None:
            return ()
        if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 128:
            raise ValueError("native fast-path model usage is invalid")
        required = {
            "provider",
            "model_id",
            "purpose",
            "input_tokens",
            "output_tokens",
            "input_usd_per_mtok",
            "output_usd_per_mtok",
            "usd",
        }
        records: list[_cad_verification.ModelUsage] = []
        for raw in value:
            if not isinstance(raw, Mapping) or set(raw) != required:
                raise ValueError("native fast-path model usage record is invalid")
            input_tokens = raw["input_tokens"]
            output_tokens = raw["output_tokens"]
            input_rate = raw["input_usd_per_mtok"]
            output_rate = raw["output_usd_per_mtok"]
            public_usd = raw["usd"]
            if (
                raw["provider"] != "cerebras"
                or raw["model_id"] != AUTHORING_MODEL_ID
                or raw["purpose"] != "cad_authoring"
                or isinstance(input_tokens, bool)
                or not isinstance(input_tokens, int)
                or not 0 <= input_tokens <= 1_000_000_000
                or isinstance(output_tokens, bool)
                or not isinstance(output_tokens, int)
                or not 0 <= output_tokens <= 1_000_000_000
                or isinstance(input_rate, bool)
                or not isinstance(input_rate, (int, float))
                or not math.isfinite(float(input_rate))
                or isinstance(output_rate, bool)
                or not isinstance(output_rate, (int, float))
                or not math.isfinite(float(output_rate))
                or isinstance(public_usd, bool)
                or not isinstance(public_usd, (int, float))
                or not math.isfinite(float(public_usd))
            ):
                raise ValueError("native fast-path model usage record is untrustworthy")
            usage = _cad_verification.ModelUsage(
                provider=raw["provider"],
                model_id=raw["model_id"],
                purpose=raw["purpose"],
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                input_usd_per_mtok=float(input_rate),
                output_usd_per_mtok=float(output_rate),
            )
            if (
                not math.isclose(
                    usage.input_usd_per_mtok,
                    _cad_verification.CEREBRAS_GPT_OSS_INPUT_USD_PER_MTOK,
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
                or not math.isclose(
                    usage.output_usd_per_mtok,
                    _cad_verification.CEREBRAS_GPT_OSS_OUTPUT_USD_PER_MTOK,
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
                or not math.isclose(
                    float(public_usd),
                    round(usage.usd, 9),
                    rel_tol=0.0,
                    abs_tol=1e-9,
                )
            ):
                raise ValueError("native fast-path model usage record is untrustworthy")
            records.append(usage)
        return tuple(records)

    @classmethod
    def _generated_cad_usage_from_result(
        cls,
        value: Any,
    ) -> tuple[_cad_verification.ModelUsage, ...]:
        if not isinstance(value, Mapping):
            raise ValueError("generated-CAD result is invalid")
        output = value.get("output")
        provenance = (
            output.get("execution_provenance")
            if isinstance(output, Mapping)
            else None
        )
        if not isinstance(provenance, Mapping):
            raise ValueError("generated-CAD result omitted usage provenance")
        return cls._validated_generated_cad_usage(provenance.get("model_usage"))

    @classmethod
    def _context_with_generated_cad_usage(
        cls,
        context: Mapping[str, Any],
        plan_id: str,
        usage: Sequence[_cad_verification.ModelUsage],
        *,
        tainted: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(tainted, bool):
            raise TypeError("generated-CAD usage taint must be boolean")
        normalized = cls._validated_generated_cad_usage(usage, allow_empty=True)
        updated = dict(context)
        existing_index = updated.get("generated_cad_usage_by_plan", {})
        if not isinstance(existing_index, Mapping) or len(existing_index) > 128:
            raise ValueError("generated-CAD usage index is invalid")
        raw_index = dict(existing_index)
        updated["generated_cad_usage_by_plan"] = raw_index
        payload = [item.to_dict() for item in normalized]
        existing = raw_index.get(plan_id)
        if existing is not None and existing != payload:
            raise ValueError("generated-CAD usage binding changed")
        if existing is None and len(raw_index) >= 128:
            raise ValueError("generated-CAD usage index exceeded its bound")
        raw_index[plan_id] = payload
        if tainted:
            updated["generated_cad_usage_tainted"] = True
        return updated

    @classmethod
    def _turn_with_generated_cad_usage(
        cls,
        turn: ConversationTurn,
        plan_id: str,
        usage: Sequence[_cad_verification.ModelUsage],
        *,
        tainted: bool = False,
    ) -> ConversationTurn:
        return turn.model_copy(
            update={
                "orchestration": cls._context_with_generated_cad_usage(
                    turn.orchestration,
                    plan_id,
                    usage,
                    tainted=tainted,
                )
            }
        )

    def _generated_cad_usage_for_plan(
        self,
        turn_id: str,
        plan_id: str,
    ) -> tuple[_cad_verification.ModelUsage, ...]:
        turn = self._user_turn(turn_id)
        index = turn.orchestration.get("generated_cad_usage_by_plan", {})
        if not isinstance(index, Mapping) or len(index) > 128:
            raise ValueError("generated-CAD usage index is invalid")
        if plan_id not in index:
            return ()
        return self._validated_generated_cad_usage(index[plan_id], allow_empty=True)

    def _artifact_records(
        self,
        raw_artifacts: Any,
        *,
        turn_id: str,
        plan: ToolPlan,
        node: ToolPlanNode,
        input_hash: str,
        policy_version: str,
    ) -> tuple[
        list[Artifact],
        dict[str, str],
        dict[str, str],
        list[dict[str, Any]],
    ]:
        if not isinstance(raw_artifacts, (list, tuple)):
            raise ValueError("tool artifacts must be a list")
        records: list[Artifact] = []
        raw_to_canonical: dict[str, str] = {}
        source_types: dict[str, str] = {}
        downloads: list[dict[str, Any]] = []
        for raw in raw_artifacts:
            if not isinstance(raw, Mapping) or "path" in raw:
                raise ValueError("tool artifacts must be opaque metadata without paths")
            required = {"id", "kind", "media_type", "sha256", "size_bytes", "generation"}
            if set(raw) != required:
                raise ValueError("tool artifact reference has an invalid schema")
            raw_id = str(raw["id"])
            if not raw_id or raw_id in raw_to_canonical:
                raise ValueError("tool artifact IDs must be unique non-empty text")
            if raw["generation"] != plan.generation:
                raise ValueError("tool artifact generation is stale")
            digest = _full_hash(raw["sha256"], "artifact sha256")
            size = raw["size_bytes"]
            if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= 64 * 1024 * 1024:
                raise ValueError("tool artifact size is invalid")
            source_kind = str(raw["kind"])
            kind = source_kind if source_kind in _ARTIFACT_KINDS else "other"
            artifact_id = _stable_id("art", plan.generation, raw_id, digest)
            raw_to_canonical[raw_id] = artifact_id
            source_types[artifact_id] = source_kind
            records.append(
                Artifact(
                    id=artifact_id,
                    run=turn_id,
                    kind=kind,
                    path=f"opaque/{artifact_id}",
                    sha256=digest,
                    producer=node.node_id,
                    size_bytes=size,
                    source_generation=plan.generation,
                    producing_node=node.node_id,
                    input_fingerprint=input_hash,
                    tool_id=node.tool_id,
                    tool_version=node.tool_version,
                    validation_policy_version=policy_version,
                    validation_status=EngineeringStatus.NOT_EVALUATED,
                    reusable=False,
                )
            )
            media_type = str(raw["media_type"])
            if _RENDERABLE_ARTIFACT_MEDIA.get(source_kind) == media_type:
                downloads.append(
                    {
                        "artifact_id": artifact_id,
                        "store_artifact_id": raw_id,
                        "kind": source_kind,
                        "media_type": media_type,
                        "sha256": digest,
                        "size_bytes": size,
                        "generation": plan.generation,
                    }
                )
        return records, raw_to_canonical, source_types, downloads

    def _measurement_records(
        self,
        result: Mapping[str, Any],
        *,
        generation: str,
        node: ToolPlanNode,
        artifacts: Sequence[Artifact],
        raw_to_canonical: Mapping[str, str],
    ) -> list[MeasuredEvidence]:
        output = result.get("output", {})
        if not isinstance(output, Mapping):
            return []
        raw_measurements = output.get("measurements", [])
        if raw_measurements in ({}, None):
            return []
        if not isinstance(raw_measurements, list):
            return []  # declared numeric output is not automatically measured evidence
        by_id = {item.id: item for item in artifacts}
        records: list[MeasuredEvidence] = []
        for index, raw in enumerate(raw_measurements):
            if not isinstance(raw, Mapping):
                continue
            required = {"artifact_id", "artifact_sha256", "method", "quantity", "value"}
            if not required.issubset(raw):
                continue
            canonical_id = raw_to_canonical.get(str(raw["artifact_id"]))
            artifact = by_id.get(canonical_id or "")
            if artifact is None or artifact.sha256 != _full_hash(
                raw["artifact_sha256"], "measurement artifact sha256"
            ):
                continue
            method = raw["method"]
            quantity = raw["quantity"]
            if not isinstance(method, str) or not method.strip():
                continue
            if not isinstance(quantity, str) or not quantity.strip():
                continue
            _canonical(raw["value"])
            evidence_id = _stable_id("evd", generation, node.node_id, index, quantity)
            records.append(
                MeasuredEvidence(
                    id=evidence_id,
                    target=artifact.id,
                    quantity=quantity,
                    value=raw["value"],
                    unit=(str(raw["unit"]) if raw.get("unit") is not None else None),
                    reference=EvidenceReference(
                        evidence_id=evidence_id,
                        kind="artifact_measurement",
                        artifact_id=artifact.id,
                        sha256=artifact.sha256,
                        method=method,
                        producer=node.tool_id,
                        generation=generation,
                    ),
                )
            )
        return records

    def _validation_records(
        self,
        *,
        node: ToolPlanNode,
        plan: ToolPlan,
        result: Mapping[str, Any],
        artifacts: Sequence[Artifact],
        measurements: Sequence[MeasuredEvidence],
    ) -> list[EngineeringValidation]:
        records = self._required_evidence_validations(node, plan, result, artifacts)
        if self.validator is None:
            return records
        raw_findings = self.validator.validate(
            node=node,
            result=result,
            artifacts=artifacts,
            generation=plan.generation,
        )
        for index, raw in enumerate(raw_findings):
            if isinstance(raw, EngineeringValidation):
                if raw.generation != plan.generation:
                    raise ValueError("validator returned evidence for a stale generation")
                records.append(raw)
                continue
            if isinstance(raw, Mapping):
                evidence = tuple(
                    item
                    if isinstance(item, EvidenceReference)
                    else EvidenceReference.model_validate(item)
                    for item in raw.get("evidence", ())
                )
                finding = ValidationFinding(
                    check_id=raw["check_id"],
                    status=raw["status"],
                    target_ids=tuple(raw.get("target_ids", [item.id for item in artifacts])),
                    evidence=evidence,
                    message=str(raw.get("message", "")),
                    policy_version=str(raw.get("policy_version", "validator-adapter@1")),
                )
            elif isinstance(raw, ValidationFinding):
                finding = raw
            else:
                raise ValueError("validator returned an unsupported finding")
            records.append(
                EngineeringValidation(
                    id=_stable_id("eval", plan.id, node.node_id, index, finding.check_id),
                    check_id=finding.check_id,
                    target_ids=list(finding.target_ids),
                    status=finding.status,
                    evidence=list(finding.evidence),
                    message=finding.message,
                    policy_version=finding.policy_version,
                    generation=plan.generation,
                )
            )
        allowed_evidence_ids = {
            *(item.id for item in artifacts),
            *(item.id for item in measurements),
        }
        allowed_target_ids = {*allowed_evidence_ids, plan.turn_id}
        for record in records:
            if record.generation != plan.generation or any(
                target not in allowed_target_ids and not self.store.exists(target)
                for target in record.target_ids
            ):
                raise ValueError(
                    "validator findings must target persisted or current-generation entities"
                )
            for reference in record.evidence:
                if (
                    reference.generation != plan.generation
                    or (
                    reference.evidence_id not in allowed_evidence_ids
                    and not self.store.exists(reference.evidence_id)
                    )
                ):
                    raise ValueError(
                        "validator pass evidence must reference a persisted or current entity"
                    )
                if (
                    reference.evidence_id not in allowed_evidence_ids
                    and self.store.exists(reference.evidence_id)
                ):
                    persisted = self.store.load(reference.evidence_id)
                    persisted_generation = getattr(
                        persisted,
                        "source_generation",
                        getattr(persisted, "generation", None),
                    )
                    if persisted_generation not in {None, plan.generation}:
                        raise ValueError(
                            "validator evidence references a stale-generation entity"
                        )
                if reference.artifact_id is not None:
                    artifact = next(
                        (
                            item
                            for item in artifacts
                            if item.id == reference.artifact_id
                        ),
                        None,
                    )
                    if artifact is None or reference.sha256 != artifact.sha256:
                        raise ValueError(
                            "validator artifact evidence must match a current artifact hash"
                        )
        return records

    def _required_evidence_validations(
        self,
        node: ToolPlanNode,
        plan: ToolPlan,
        result: Mapping[str, Any],
        artifacts: Sequence[Artifact],
    ) -> list[EngineeringValidation]:
        events = result.get("events", ())
        if not isinstance(events, (list, tuple)):
            raise ValueError("tool evidence events must be a list")
        by_kind: dict[str, list[Mapping[str, Any]]] = {}
        for event in events:
            if not isinstance(event, Mapping) or set(event) != {"kind", "sha256"}:
                raise ValueError("tool evidence event has an invalid schema")
            kind = str(event["kind"])
            _full_hash(event["sha256"], "tool evidence event sha256")
            by_kind.setdefault(kind, []).append(event)
        records: list[EngineeringValidation] = []
        targets = [item.id for item in artifacts] or [plan.turn_id]
        artifacts_by_hash = {
            item.sha256: item for item in artifacts if item.sha256 is not None
        }
        for requirement in node.required_evidence:
            matches = [
                (
                    item,
                    artifacts_by_hash.get(
                        _full_hash(item["sha256"], "tool evidence event sha256")
                    ),
                )
                for item in by_kind.get(requirement, [])
            ]
            matches = [(item, artifact) for item, artifact in matches if artifact is not None]
            evidence = [
                EvidenceReference(
                    evidence_id=artifact.id,
                    kind="deterministic_check",
                    artifact_id=artifact.id,
                    sha256=_full_hash(item["sha256"], "tool evidence event sha256"),
                    method=f"registered tool evidence event: {requirement}",
                    producer=node.tool_id,
                    generation=plan.generation,
                )
                for item, artifact in matches
            ]
            evidence_targets = sorted({artifact.id for _item, artifact in matches})
            records.append(
                EngineeringValidation(
                    id=_stable_id("eval", plan.id, node.node_id, requirement),
                    check_id=f"required-evidence:{requirement}",
                    target_ids=evidence_targets or targets,
                    status=(
                        EngineeringStatus.PASS
                        if evidence
                        else EngineeringStatus.NOT_EVALUATED
                    ),
                    evidence=evidence,
                    message=(
                        "Required registered-tool evidence was produced."
                        if evidence
                        else "Required registered-tool evidence is missing."
                    ),
                    policy_version="tool-descriptor-evidence@1",
                    generation=plan.generation,
                )
            )
        return records

    # --------------------------------------------------------------- final state

    def _finalize(
        self,
        turn_id: str,
        status: Literal["completed", "failed", "provider_rate_limited", "unsupported"],
        reason: str,
    ) -> TurnOutcome:
        turn = self._user_turn(turn_id)
        context = dict(turn.orchestration)
        if context.get("outcome_status") in _TERMINAL:
            return self._outcome(turn)
        dfma_records = self._dfma_records(turn)
        if any(
            item.status == EngineeringStatus.EXECUTION_ERROR for item in dfma_records
        ):
            status = "failed"
            reason = "DFM/DFA evaluation failed without manufacturing evidence."
        if dfma_records:
            _extend_unique(context, "validation_ids", [item.id for item in dfma_records])

        artifacts = self._entities(context.get("artifact_ids", []), Artifact)
        measurements = self._entities(context.get("evidence_ids", []), MeasuredEvidence)
        validations = [
            *self._entities(context.get("validation_ids", []), EngineeringValidation),
            *dfma_records,
        ]
        calls = self._entities(context.get("tool_call_ids", []), ToolCallRecord)
        residual_gate_triggered = False
        if (
            status == "completed"
            # Existing-document edits may rely on assertions inherited from the
            # parent design. This turn-local residual gate cannot safely call
            # those claims uncovered without first resolving that evidence graph.
            and turn.parent_turn is None
            and any(item.kind in {"step", "stl"} for item in artifacts)
        ):
            build_plan: BuildPlan | None = None
            for plan in reversed(self._entities(context.get("plan_ids", []), ToolPlan)):
                if len(plan.nodes) != 1 or plan.nodes[0].tool_id != _FULL_PLAN_TOOL_ID:
                    continue
                try:
                    build_plan = BuildPlan.model_validate(
                        plan.nodes[0].input_payload.get("build_plan")
                    )
                except Exception:
                    build_plan = None
                break
            report: _cad_verification.VerificationReport | None = None
            raw_report = context.get("verification_report")
            if isinstance(raw_report, Mapping):
                try:
                    report = _cad_verification.truthful_completion_report(raw_report)
                except _cad_verification.VerificationContractError:
                    report = None
            residual_claims = uncovered_quantitative_claims(
                turn.content,
                build_plan=build_plan,
                assertions=() if report is None else report.measured_checks,
            )
            if residual_claims:
                residual_gate_triggered = True
                status = "failed"
                subjects = ", ".join(
                    sorted({item.subject for item in residual_claims})
                )
                reason = (
                    "Quantitative residual gate blocked completion: no "
                    f"requirement-targeted assertion covered {subjects}."
                )[:2_000]
                context["uncovered_quantitative_claims"] = [
                    item.to_dict() for item in residual_claims
                ]
        approvals = [
            item
            for item in self.store.by_type("approval_decision")
            if isinstance(item, ApprovalDecision)
        ]
        prepublication_hash = self.store.state_hash().removeprefix("sha256:")
        fallback = {}
        if status == "failed":
            fallback[CapabilityTierName.EXECUTABLE_GEOMETRY] = EngineeringStatus.EXECUTION_ERROR
        elif status == "unsupported":
            fallback[CapabilityTierName.EXECUTABLE_GEOMETRY] = EngineeringStatus.UNSUPPORTED
        capability_id = _stable_id("cap", turn.generation)
        capability = build_capability_state(
            state_id=capability_id,
            generation=str(turn.generation),
            artifacts=artifacts,
            measured_evidence=measurements,
            validations=validations,
            tool_calls=calls,
            approvals=approvals,
            state_hash=prepublication_hash,
            artifact_types=context.get("artifact_types", {}),
            evidence_entity_ids=(turn.id,),
            fallback_statuses=fallback,
        )
        plans = self._entities(context.get("plan_ids", []), ToolPlan)
        tool_versions = {
            node.tool_id: node.tool_version for plan in plans for node in plan.nodes
        }
        reran_nodes = sorted(
            {
                call.node_id
                for call in calls
                if call.finished_at is not None and call.output_hash is not None
            }
        )
        source_hashes = {
            attachment.id: attachment.sha256 for attachment in turn.attachments
        }
        generation_record = GenerationRecord(
            id=str(turn.generation),
            generation=str(turn.generation),
            state_hash=prepublication_hash,
            input_hash=_digest(
                {
                    "attachments": [item.model_dump(mode="json") for item in turn.attachments],
                    "facts": context.get("facts", {}),
                    "text": turn.content,
                }
            ),
            source_hashes=source_hashes,
            tool_versions=tool_versions,
            validation_policy_version=TurnSettings.from_value(
                context.get("settings"), default_repairs=self.max_repair_attempts
            ).validation_policy_version,
            reran_nodes=reran_nodes,
            status="completed" if status == "completed" else "failed",
            created_at=utc_now(),
        )
        message = (
            "Capability-driven tool plan completed. Review evidence and approval gates before release."
            if status == "completed"
            else reason or "No registered tool supports the requested capability context."
        )
        context.update(
            {
                "outcome_status": status,
                "capability_state_id": capability.id,
                "generation_record_id": generation_record.id,
                "message": message,
            }
        )
        assistant = self._assistant_turn(turn)
        updated_turn = turn.model_copy(update={"status": "completed", "orchestration": context})
        updated_assistant = assistant.model_copy(
            update={
                "status": "completed",
                "content": message,
                "orchestration": {
                    **assistant.orchestration,
                    "outcome_status": status,
                    "capability_state_id": capability.id,
                    "generation_record_id": generation_record.id,
                },
            }
        )
        with self._state_lock:
            current = self._user_turn(turn_id)
            if current.orchestration.get("outcome_status") in _TERMINAL:
                return self._outcome(current)
            self._commit(
                [
                    *dfma_records,
                    capability,
                    generation_record,
                    updated_turn,
                    updated_assistant,
                ],
                f"Finalize assistant turn {turn_id} as {status}",
            )
            if dfma_records:
                self.events.append(
                    turn_id,
                    str(turn.generation),
                    "dfma_evaluated",
                    {"validation_ids": [item.id for item in dfma_records]},
                )
            if residual_gate_triggered:
                self.events.append(
                    turn_id,
                    str(turn.generation),
                    "quantitative_residual_blocked",
                    {
                        "claim_count": len(
                            context.get("uncovered_quantitative_claims", ())
                        )
                    },
                )
            self.events.append(
                turn_id,
                str(turn.generation),
                "turn_completed" if status == "completed" else "turn_failed",
                {
                    "capability_state_id": capability.id,
                    "generation_record_id": generation_record.id,
                    "status": status,
                },
            )
            return self._outcome(updated_turn)

    def _dfma_records(self, turn: ConversationTurn) -> list[EngineeringValidation]:
        design = turn.orchestration.get("dfma_input")
        if design is None:
            return []
        evaluator = self.dfma_evaluator
        if evaluator is None:
            try:
                from dfma import DFMAEvaluator

                evaluator = DFMAEvaluator()
            except ImportError:
                return [
                    EngineeringValidation(
                        id=_stable_id("eval", turn.id, "dfma-unavailable"),
                        check_id="dfma-service",
                        target_ids=[turn.id],
                        status=EngineeringStatus.UNAVAILABLE,
                        message="The structured DFM/DFA service is unavailable.",
                        policy_version="dfma@unavailable",
                        generation=str(turn.generation),
                    )
                ]
        try:
            result = evaluator.evaluate(design)
        except Exception as exc:
            return [
                EngineeringValidation(
                    id=_stable_id("eval", turn.id, "dfma-execution-error"),
                    check_id="dfma-service",
                    target_ids=[turn.id],
                    status=EngineeringStatus.EXECUTION_ERROR,
                    message=f"DFM/DFA evaluation failed with {type(exc).__name__}.",
                    policy_version="dfma@execution-error",
                    generation=str(turn.generation),
                )
            ]
        payload = result.to_dict() if callable(getattr(result, "to_dict", None)) else result
        if not isinstance(payload, Mapping) or not isinstance(payload.get("findings"), list):
            raise ValueError("DFM/DFA evaluator returned an invalid result")
        targets = list(turn.orchestration.get("artifact_ids", [])) or [turn.id]
        records: list[EngineeringValidation] = []
        for index, finding in enumerate(payload["findings"]):
            if not isinstance(finding, Mapping):
                raise ValueError("DFM/DFA finding must be a mapping")
            status = EngineeringStatus(finding["status"])
            evidence_values = [
                value
                for value in _explicit_evidence_values(finding.get("evidence", {}))
                if self.store.exists(value) or value in targets
            ]
            evidence = [
                EvidenceReference(
                    evidence_id=value,
                    kind=(
                        "human_process"
                        if finding.get("classification") == "human_process_evidence_required"
                        else "deterministic_check"
                    ),
                    method=f"DFM/DFA rule evidence reference: {value[:120]}",
                    producer="dfma",
                    generation=str(turn.generation),
                )
                for value in evidence_values
            ]
            if status == EngineeringStatus.PASS and not evidence:
                status = EngineeringStatus.NOT_EVALUATED
            rule_id = str(finding.get("rule_id", f"finding-{index}"))
            records.append(
                EngineeringValidation(
                    id=_stable_id("eval", turn.id, "dfma", index, rule_id),
                    check_id=f"dfma:{rule_id}",
                    target_ids=targets,
                    status=status,
                    evidence=evidence,
                    message=str(finding.get("message", "")),
                    policy_version="dfma@1",
                    generation=str(turn.generation),
                )
            )
        return records

    # --------------------------------------------------------------- persistence

    def _commit(self, entities: Sequence[Any], message: str) -> str:
        unique = {item.id: item for item in entities}
        with self._state_lock, self.store.lock():
            self.store.save_many(list(unique.values()))
            version = self.store.commit(
                message,
                changed=sorted(unique),
                author={"kind": "agent", "name": "AssistantCoordinator"},
            )
        return version.id

    def _conversation(self, conversation_id: str, *, turn_ids: Sequence[str]) -> Conversation:
        if self.store.exists(conversation_id):
            existing = self.store.load(conversation_id)
            if not isinstance(existing, Conversation):
                raise ValueError("conversation ID belongs to another entity type")
            combined = list(existing.turn_ids)
            for turn_id in turn_ids:
                if turn_id not in combined:
                    combined.append(turn_id)
            return existing.model_copy(update={"turn_ids": combined})
        return Conversation(
            id=conversation_id,
            turn_ids=list(turn_ids),
            created_at=utc_now(),
        )

    def _user_turn(self, turn_id: str) -> ConversationTurn:
        item = self.store.load(turn_id)
        if not isinstance(item, ConversationTurn) or item.role != "user":
            raise ValueError(f"{turn_id!r} is not a user assistant turn")
        return item

    def _assistant_turn(self, turn: ConversationTurn) -> ConversationTurn:
        assistant_id = turn.orchestration.get("assistant_turn_id")
        item = self.store.load(str(assistant_id))
        if not isinstance(item, ConversationTurn) or item.role != "assistant":
            raise ValueError("assistant response turn is missing")
        return item

    def _answered_facts(
        self, turn: ConversationTurn, facts: dict[str, Any]
    ) -> dict[str, Any]:
        resolved = dict(facts)
        for question_id in turn.orchestration.get("question_ids", []):
            if not self.store.exists(question_id):
                continue
            question = self.store.load(question_id)
            if not isinstance(question, ClarificationQuestion) or question.status != "answered":
                continue
            if question.answer_id and self.store.exists(question.answer_id):
                answer = self.store.load(question.answer_id)
                if isinstance(answer, UserAnswer):
                    resolved[str(question.context["fact_key"])] = answer.value
        return resolved

    def _resumable_plan(self, context: Mapping[str, Any]) -> ToolPlan | None:
        for plan_id in reversed(context.get("plan_ids", [])):
            if not self.store.exists(plan_id):
                continue
            plan = self.store.load(plan_id)
            if isinstance(plan, ToolPlan) and plan.status in {"planned", "executing"}:
                return plan
        return None

    def _full_plan_history(
        self,
        turn: ConversationTurn,
    ) -> tuple[ToolPlan, ...]:
        raw_ids = turn.orchestration.get("plan_ids", ())
        if (
            isinstance(raw_ids, (str, bytes))
            or not isinstance(raw_ids, Sequence)
            or len(raw_ids) > 16
        ):
            raise ValueError("persisted full-plan index is invalid")
        plans: list[ToolPlan] = []
        for raw_id in raw_ids:
            if not isinstance(raw_id, str) or not self.store.exists(raw_id):
                raise ValueError("persisted full-plan record is unavailable")
            plan = self.store.load(raw_id)
            if not isinstance(plan, ToolPlan):
                raise ValueError("persisted full-plan record is invalid")
            if plan.planner != "model-router:cad_authoring/full-plan@1":
                continue
            if (
                plan.turn_id != turn.id
                or plan.generation != str(turn.generation)
                or len(plan.nodes) != 1
                or plan.nodes[0].tool_id != _FULL_PLAN_TOOL_ID
                or set(plan.nodes[0].input_payload) != {"build_plan"}
            ):
                raise ValueError("persisted full-plan binding is invalid")
            BuildPlan.model_validate(plan.nodes[0].input_payload["build_plan"])
            plans.append(plan)
        return tuple(plans)

    def _completed_call(
        self, plan: ToolPlan, node: ToolPlanNode
    ) -> ToolCallRecord | None:
        matches = [
            item
            for item in self.store.by_type("tool_call_record")
            if isinstance(item, ToolCallRecord)
            and item.plan_id == plan.id
            and item.node_id == node.node_id
            and item.provider_id == node.provider_id
            and item.tool_id == node.tool_id
            and item.tool_version == node.tool_version
            and item.status == EngineeringStatus.PASS
            and item.finished_at is not None
            and item.output_hash is not None
            and item.error is None
            and all(
                self.store.exists(entity_id)
                for entity_id in [*item.artifact_ids, *item.evidence_ids]
            )
        ]
        return matches[-1] if matches else None

    def _entities(self, ids: Iterable[str], expected: type) -> list[Any]:
        records = []
        for item_id in ids:
            if not self.store.exists(item_id):
                continue
            item = self.store.load(item_id)
            if isinstance(item, expected):
                records.append(item)
        return records

    def _outcome(self, turn: ConversationTurn) -> TurnOutcome:
        context = turn.orchestration
        events = self.events.replay(turn.id)
        cursor = events[-1]["event_id"] if events else None
        raw_unmet = context.get("unmet_requirements", ())
        if isinstance(raw_unmet, (str, bytes)) or not isinstance(raw_unmet, Sequence):
            raise ValueError("turn unmet requirements must be a bounded sequence")
        if len(raw_unmet) > _MAX_OUTCOME_UNMET_REQUIREMENTS:
            raise ValueError("turn has too many unmet requirements")
        unmet_requirements = tuple(
            UnmetRequirement.model_validate(item) for item in raw_unmet
        )
        if any(
            len(item.node_ids) > _MAX_OUTCOME_UNMET_NODE_IDS
            for item in unmet_requirements
        ):
            raise ValueError("turn unmet requirement has too many node IDs")
        generated_model_usage: tuple[_cad_verification.ModelUsage, ...] = ()
        if (
            not isinstance(context.get("verification_report"), Mapping)
            and context.get("generated_cad_verification_started") is not True
            and context.get("generated_cad_usage_tainted") is not True
        ):
            raw_usage_index = context.get("generated_cad_usage_by_plan", {})
            raw_plan_ids = context.get("plan_ids", ())
            if isinstance(raw_usage_index, Mapping) and isinstance(
                raw_plan_ids, Sequence
            ) and not isinstance(raw_plan_ids, (str, bytes)):
                usage = tuple(
                    item
                    for plan_id in raw_plan_ids
                    if plan_id in raw_usage_index
                    for item in self._validated_generated_cad_usage(
                        raw_usage_index[plan_id],
                        allow_empty=True,
                    )
                )
                if usage:
                    generated_model_usage = (
                        _cad_verification.ModelUsage(
                            provider="cerebras",
                            model_id=AUTHORING_MODEL_ID,
                            purpose="generated_cad_authoring",
                            input_tokens=sum(item.input_tokens for item in usage),
                            output_tokens=sum(item.output_tokens for item in usage),
                            input_usd_per_mtok=(
                                _cad_verification.CEREBRAS_GPT_OSS_INPUT_USD_PER_MTOK
                            ),
                            output_usd_per_mtok=(
                                _cad_verification.CEREBRAS_GPT_OSS_OUTPUT_USD_PER_MTOK
                            ),
                        ),
                    )
        return TurnOutcome(
            turn_id=turn.id,
            assistant_turn_id=str(context.get("assistant_turn_id", "")),
            conversation_id=turn.conversation,
            generation=str(turn.generation),
            status=str(context.get("outcome_status", "in_progress")),  # type: ignore[arg-type]
            question_ids=tuple(context.get("question_ids", ())),
            plan_ids=tuple(context.get("plan_ids", ())),
            artifact_ids=tuple(context.get("artifact_ids", ())),
            evidence_ids=tuple(context.get("evidence_ids", ())),
            validation_ids=tuple(context.get("validation_ids", ())),
            capability_state_id=context.get("capability_state_id"),
            generation_record_id=context.get("generation_record_id"),
            event_cursor=cursor,
            message=str(context.get("message", "")),
            verification_report=(
                dict(context["verification_report"])
                if isinstance(context.get("verification_report"), Mapping)
                else None
            ),
            unmet_requirements=unmet_requirements,
            model_usage=generated_model_usage,
        )

    def _ensure_terminal_event(self, turn: ConversationTurn) -> None:
        events = self.events.replay(turn.id)
        status = str(turn.orchestration.get("outcome_status", ""))
        terminal_events = {
            "input_rejected",
            "turn_canceled",
            "turn_completed",
            "turn_failed",
            "terminal_state_recovered",
        }
        if any(event["kind"] in terminal_events for event in events):
            return
        self.events.append(
            turn.id,
            str(turn.generation),
            "terminal_state_recovered",
            {"status": status},
        )

    def _new_id(self, prefix: str) -> str:
        raw = str(self.id_factory()).casefold()
        slug = re.sub(r"[^a-z0-9]+", "", raw)
        if not slug:
            raise ValueError("id_factory returned no usable identifier")
        return f"{prefix}-{slug}"


def _result_mapping(value: Any) -> dict[str, Any]:
    if callable(getattr(value, "as_mapping", None)):
        value = value.as_mapping()
    if not isinstance(value, Mapping):
        raise ValueError("tool runtime result must be a mapping")
    unknown = set(value) - {"output", "artifacts", "events"}
    if unknown or not isinstance(value.get("output"), Mapping):
        raise ValueError("tool runtime result envelope is invalid")
    result = {
        "output": dict(value["output"]),
        "artifacts": list(value.get("artifacts", ())),
        "events": list(value.get("events", ())),
    }
    _canonical(result)
    return result


def _apply_artifact_validation_status(
    artifacts: Sequence[Artifact],
    validations: Sequence[EngineeringValidation],
) -> list[Artifact]:
    precedence = {
        EngineeringStatus.EXECUTION_ERROR: 5,
        EngineeringStatus.FAIL: 4,
        EngineeringStatus.WARNING: 3,
        EngineeringStatus.PASS: 2,
        EngineeringStatus.NOT_EVALUATED: 1,
        EngineeringStatus.NOT_APPLICABLE: 0,
        EngineeringStatus.UNAVAILABLE: 0,
        EngineeringStatus.UNSUPPORTED: 0,
    }
    updated: list[Artifact] = []
    for artifact in artifacts:
        statuses = [
            item.status for item in validations if artifact.id in item.target_ids
        ]
        status = (
            max(statuses, key=precedence.__getitem__)
            if statuses
            else EngineeringStatus.NOT_EVALUATED
        )
        updated.append(artifact.model_copy(update={"validation_status": status}))
    return updated


def _extract_requirements(
    text: str, *, turn_id: str, generation: str
) -> list[Requirement]:
    segments = [item.strip() for item in _SENTENCE.split(text) if item.strip()]
    if not segments:
        segments = [text.strip()]
    requirements = []
    for index, segment in enumerate(segments):
        lowered = segment.casefold()
        kind = "geometric"
        if any(word in lowered for word in ("interface", "mate", "mount", "connector")):
            kind = "interface"
        elif any(word in lowered for word in ("material", "steel", "plastic", "aluminum")):
            kind = "material"
        elif any(word in lowered for word in ("manufactur", "machine", "print", "process", "cam")):
            kind = "manufacturing"
        elif any(word in lowered for word in ("load", "force", "torque", "stress")):
            kind = "load"
        elif any(word in lowered for word in ("cost", "budget", "price")):
            kind = "cost"
        elif any(word in lowered for word in ("aesthetic", "appearance", "color", "finish")):
            kind = "aesthetic"
        requirements.append(
            Requirement(
                id=_stable_id("req", turn_id, index, segment),
                text=segment,
                kind=kind,
                source="user",
                provenance={"turn_id": turn_id, "segment_index": index},
                generation=generation,
            )
        )
    return requirements


def _resolve_schema(
    text: str, value: ClarificationSchema | Mapping[str, Any] | None
) -> ClarificationSchema | None:
    if isinstance(value, ClarificationSchema):
        return value
    if isinstance(value, Mapping):
        return ClarificationSchema.model_validate(value)
    lowered = text.casefold()
    candidates = (
        ("shaft_hub", ("shaft", "hub")),
        ("ergonomic_shell", ("ergonomic", "hand shell", "grip shell")),
        ("cam_setup", ("cam setup", "toolpath", "machining setup")),
        ("load_case", ("load case", "stress analysis")),
        ("hinge", ("hinge",)),
        ("bracket", ("bracket",)),
        ("enclosure", ("enclosure", "housing")),
        ("adapter", ("adapter",)),
        ("fastener", ("fastener", "screw", "bolt")),
    )
    for key, markers in candidates:
        if any(marker in lowered for marker in markers):
            return BUILTIN_CLARIFICATION_SCHEMAS[key]
    return None


def _plan_questions(
    schema: ClarificationSchema | None,
    facts: Mapping[str, Any],
    *,
    generation: str,
    contradictions: Mapping[str, Sequence[str]],
) -> list[ClarificationQuestion]:
    questions = (
        plan_schema_clarifications(
            schema, dict(facts), generation=generation, contradictions=dict(contradictions)
        )
        if schema is not None
        else []
    )
    known = {
        str(question.context.get("fact_key"))
        for question in questions
    }
    for key, conflicts in sorted(contradictions.items()):
        if key in known or not conflicts:
            continue
        questions.append(
            ClarificationQuestion(
                id=_stable_id("clq", generation, "contradiction", key),
                question=f"Which value should govern {key.replace('_', ' ')}?",
                context={"schema_id": "detected-contradiction", "fact_key": key},
                contradictory_facts=sorted(set(conflicts)),
                why_needed="Contradictory engineering inputs cannot safely drive a tool plan.",
                affected_tools=["tool-selection", "engineering-validation"],
                blocking=True,
                provenance={"kind": "deterministic_contradiction_detection"},
                question_generation=generation,
            )
        )
    return [
        question.model_copy(update={"id": _stable_id("clq", generation, question.id)})
        for question in questions
    ]


def _detect_text_contradictions(text: str) -> dict[str, list[str]]:
    values: dict[str, set[str]] = {}
    for match in _DIMENSION.finditer(text):
        key = match.group(1).casefold()
        values.setdefault(key, set()).add(f"{match.group(2)} {match.group(3).casefold()}")
    return {key: sorted(items) for key, items in values.items() if len(items) > 1}


def _unsafe_inputs(facts: Mapping[str, Any], reasons: Sequence[str]) -> list[str]:
    rejected = [str(reason) for reason in reasons if str(reason).strip()]

    def visit(value: Any, path: str) -> None:
        if isinstance(value, float) and not math.isfinite(value):
            rejected.append(f"{path} is non-finite")
        elif isinstance(value, Mapping):
            for key, child in value.items():
                visit(child, f"{path}.{key}")
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                visit(child, f"{path}[{index}]")

    visit(facts, "facts")
    for key, value in facts.items():
        numeric = value.get("value") if isinstance(value, Mapping) else value
        if (
            _POSITIVE_FACT.search(str(key))
            and isinstance(numeric, (int, float))
            and not isinstance(numeric, bool)
            and numeric <= 0
        ):
            rejected.append(f"{key} must be positive")
    return sorted(set(rejected))


def _extend_unique(context: dict[str, Any], key: str, values: Iterable[str]) -> None:
    target = context.setdefault(key, [])
    for value in values:
        if value not in target:
            target.append(value)


def _explicit_evidence_values(value: Any, *, key: str = "") -> list[str]:
    records: list[str] = []
    if isinstance(value, Mapping):
        for child_key, child in value.items():
            records.extend(_explicit_evidence_values(child, key=str(child_key)))
    elif isinstance(value, (list, tuple)):
        for child in value:
            records.extend(_explicit_evidence_values(child, key=key))
    elif "evidence" in key.casefold() and isinstance(value, str) and value.strip():
        records.append(value.strip())
    return sorted(set(records))


__all__ = [
    "AssistantCoordinator",
    "OutcomeStatus",
    "TurnOutcome",
    "TurnSettings",
    "ValidationFinding",
    "ValidatorAdapter",
]
