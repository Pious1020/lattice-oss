from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from .models import (
    DecompositionNode,
    DecompositionResult,
    NodeStatus,
    StepVerificationEvidence,
    VerificationClaim,
)


class UnverifiableBuild(RuntimeError):
    """A build adapter's precise, user-visible refusal."""

    def __init__(self, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("unverifiable build reason must be non-empty")
        super().__init__(reason.strip())


@dataclass(frozen=True, slots=True)
class BuildRequest:
    node_id: str
    name: str
    archetype: str
    brief: str
    facts: Mapping[str, Any]
    claims: tuple[VerificationClaim, ...]


class BuildAndVerify(Protocol):
    def __call__(self, request: BuildRequest) -> StepVerificationEvidence:
        """Build geometry and return metrology bound to the produced STEP artifact."""

        ...


@dataclass(frozen=True, slots=True)
class ArchetypeBasis:
    archetype: str
    aliases: tuple[str, ...]
    required_inputs: tuple[str, ...]


_ARCHETYPE_BASIS = (
    ArchetypeBasis(
        archetype="motor_mount_bracket_with_shaft_bore",
        aliases=("motor mount bracket", "mounting bracket", "bracket"),
        required_inputs=(
            "overall_length_mm",
            "overall_width_mm",
            "overall_height_mm",
            "thickness_mm",
            "shaft_bore_diameter_mm",
            "shaft_bore_center_x_mm",
            "shaft_bore_center_y_mm",
            "mount_hole_diameter_mm",
            "mount_hole_spacing_mm",
        ),
    ),
    ArchetypeBasis(
        archetype="flanged_tube",
        aliases=("flanged tube",),
        required_inputs=(
            "tube_length_mm",
            "tube_outer_diameter_mm",
            "tube_inner_diameter_mm",
            "flange_outer_diameter_mm",
            "flange_thickness_mm",
            "bolt_hole_count",
            "bolt_circle_diameter_mm",
            "bolt_hole_diameter_mm",
        ),
    ),
    ArchetypeBasis(
        archetype="radial_impeller",
        aliases=("radial impeller", "impeller"),
        required_inputs=(
            "outer_diameter_mm",
            "inner_blade_diameter_mm",
            "bore_diameter_mm",
            "overall_height_mm",
            "blade_count",
            "blade_thickness_mm",
        ),
    ),
    ArchetypeBasis(
        archetype="enclosure",
        aliases=("enclosure",),
        required_inputs=(
            "internal_length_mm",
            "internal_width_mm",
            "internal_height_mm",
            "wall_thickness_mm",
        ),
    ),
    ArchetypeBasis(
        archetype="shaft",
        aliases=("shaft",),
        required_inputs=("length_mm", "diameter_mm"),
    ),
    ArchetypeBasis(
        archetype="plate",
        aliases=("plate",),
        required_inputs=("length_mm", "width_mm", "thickness_mm"),
    ),
)

_ENGINE_REQUEST = re.compile(
    r"\b(?:(?:airplane|plane|aircraft)\s+engine|turbojet|turbofan|turboprop|single[- ]spool)\b",
    re.IGNORECASE,
)


class DecompositionEngine:
    """Deterministic decomposition that refuses beyond its registered bases."""

    def __init__(self, *, build_and_verify: BuildAndVerify | None = None) -> None:
        self._build_and_verify = build_and_verify

    def decompose(
        self,
        brief: str,
        *,
        facts: Mapping[str, Any] | None = None,
    ) -> DecompositionResult:
        if not isinstance(brief, str) or not brief.strip() or len(brief) > 65_536:
            raise ValueError("brief must be bounded non-empty text")
        normalized_facts = dict(facts or {})
        if _ENGINE_REQUEST.search(brief):
            root = self._aircraft_engine_boundary(brief, normalized_facts)
        else:
            basis = self._match_archetype(brief)
            root = (
                self._resolve_archetype(brief, normalized_facts, basis)
                if basis is not None
                else DecompositionNode(
                    node_id="request",
                    name=brief.strip(),
                    status=NodeStatus.REFUSED_UNVERIFIABLE,
                    refusal_reason=(
                        "no verified decomposition basis: the request matches neither a "
                        "registered CAD archetype nor a configured assembly basis"
                    ),
                )
            )
        return DecompositionResult(brief=brief, root=root)

    def _aircraft_engine_boundary(
        self,
        brief: str,
        facts: Mapping[str, Any],
    ) -> DecompositionNode:
        architecture = facts.get("engine_architecture")
        qualifier = (
            f"the stated {architecture.strip()!r} architecture"
            if isinstance(architecture, str) and architecture.strip()
            else "an aircraft-engine architecture"
        )
        children: list[DecompositionNode] = [
            DecompositionNode(
                node_id="aircraft-engine.architecture",
                name="engine architecture and performance definition",
                status=NodeStatus.REFUSED_UNVERIFIABLE,
                refusal_reason=(
                    f"no verified domain basis translates {qualifier} and an operating "
                    "envelope into a safe engine decomposition; supplying an architecture "
                    "would not unlock verified functional-core design"
                ),
            )
        ]
        children.extend(
            self._optional_aircraft_scope(
                brief=brief,
                facts=facts,
                include_key="include_mounting_bracket",
                nested_facts_key="mounting_bracket",
                basis=_ARCHETYPE_BASIS[0],
                node_id="aircraft-engine.optional-mount",
                name="candidate mounting-bracket deliverable (attempt only)",
            )
        )
        children.extend(
            self._optional_aircraft_scope(
                brief=brief,
                facts=facts,
                include_key="include_shaft",
                nested_facts_key="shaft",
                basis=next(item for item in _ARCHETYPE_BASIS if item.archetype == "shaft"),
                node_id="aircraft-engine.optional-shaft",
                name="candidate shaft deliverable (attempt only)",
            )
        )
        children.append(self._functional_core_refusals())
        return DecompositionNode(
            node_id="aircraft-engine",
            name="aircraft engine request",
            status=NodeStatus.DECOMPOSED,
            decomposition_basis=(
                "capability-boundary/aircraft-engine@1 (scope separation only; not an engine BOM)"
            ),
            children=tuple(children),
        )

    @staticmethod
    def _functional_core_refusals() -> DecompositionNode:
        return DecompositionNode(
            node_id="aircraft-engine.functional-core",
            name="functional engine core claim boundary (not a subsystem BOM)",
            status=NodeStatus.DECOMPOSED,
            decomposition_basis="verification-gap-taxonomy/engine-core@1",
            children=(
                DecompositionNode(
                    node_id="aircraft-engine.functional-core.aerofoil-metrology",
                    name="aerofoil and internal-flow geometry claims",
                    status=NodeStatus.REFUSED_UNVERIFIABLE,
                    refusal_reason=(
                        "no metrology for aerofoil section laws, blade twist, internal flow "
                        "passages, or aerodynamic performance; plausible external geometry "
                        "would not verify these claims"
                    ),
                ),
                DecompositionNode(
                    node_id="aircraft-engine.functional-core.kernel",
                    name="non-archetype core geometry",
                    status=NodeStatus.REFUSED_UNVERIFIABLE,
                    refusal_reason=(
                        "not expressible in the registered archetype kernel path: there is no "
                        "bounded primitive contract for engine-specific aerofoil lofts, staged "
                        "flow paths, or cooled internal passages"
                    ),
                ),
                DecompositionNode(
                    node_id="aircraft-engine.functional-core.thermodynamics",
                    name="thermal and energy-conversion claims",
                    status=NodeStatus.REFUSED_UNVERIFIABLE,
                    refusal_reason=(
                        "no thermodynamic or combustion domain basis for cycle sizing, heat "
                        "transfer, material temperature limits, stability, or emissions"
                    ),
                ),
                DecompositionNode(
                    node_id="aircraft-engine.functional-core.rotordynamics",
                    name="rotor, bearing, and life claims",
                    status=NodeStatus.REFUSED_UNVERIFIABLE,
                    refusal_reason=(
                        "no rotor-dynamic or bearing-life basis and no metrology for critical "
                        "speed, balance, fatigue life, lubrication, or containment"
                    ),
                ),
                DecompositionNode(
                    node_id="aircraft-engine.functional-core.assurance",
                    name="control, safety, and airworthiness claims",
                    status=NodeStatus.REFUSED_UNVERIFIABLE,
                    refusal_reason=(
                        "no control-system, hazard-analysis, or certification basis for safe "
                        "operation, fault response, qualification, or airworthiness"
                    ),
                ),
            ),
        )

    def _optional_aircraft_scope(
        self,
        *,
        brief: str,
        facts: Mapping[str, Any],
        include_key: str,
        nested_facts_key: str,
        basis: ArchetypeBasis,
        node_id: str,
        name: str,
    ) -> tuple[DecompositionNode, ...]:
        included = facts.get(include_key)
        if included is False:
            return ()
        if included is not True:
            return (
                DecompositionNode(
                    node_id=node_id,
                    name=name,
                    status=NodeStatus.NEEDS_INPUT,
                    question=(
                        f"Set {include_key} to true or false. If true, provide the bounded "
                        f"geometry under {nested_facts_key}; the configured builder and "
                        "metrology must still succeed before this scope can be verified."
                    ),
                ),
            )
        nested = facts.get(nested_facts_key)
        if not isinstance(nested, Mapping):
            return (
                DecompositionNode(
                    node_id=node_id,
                    name=name,
                    status=NodeStatus.NEEDS_INPUT,
                    question=(
                        f"Provide {nested_facts_key} with these bounded geometric inputs: "
                        f"{', '.join(basis.required_inputs)}."
                    ),
                ),
            )
        return (self._resolve_archetype(brief, nested, basis, node_id=node_id, name=name),)

    @staticmethod
    def _match_archetype(brief: str) -> ArchetypeBasis | None:
        normalized = " ".join(brief.casefold().split())
        prefix = (
            r"^(?:(?:design|create|make|build|develop|plan|provide)\s+)?"
            r"(?:me\s+)?(?:a|an|the)?\s*"
            r"(?:(?!(?:with|including|using|containing|and)\b)[a-z0-9-]+\s+){0,4}"
        )
        for basis in _ARCHETYPE_BASIS:
            if any(
                re.search(rf"{prefix}{re.escape(alias)}\b", normalized) for alias in basis.aliases
            ):
                return basis
        return None

    def _resolve_archetype(
        self,
        brief: str,
        facts: Mapping[str, Any],
        basis: ArchetypeBasis,
        *,
        node_id: str | None = None,
        name: str | None = None,
    ) -> DecompositionNode:
        resolved_node_id = node_id or f"archetype.{basis.archetype}"
        resolved_name = name or basis.archetype.replace("_", " ")
        tolerance_key = "dimensional_tolerance_mm"
        missing = tuple(name for name in basis.required_inputs if name not in facts)
        if tolerance_key not in facts:
            missing = (*missing, tolerance_key)
        if missing:
            return DecompositionNode(
                node_id=resolved_node_id,
                name=resolved_name,
                status=NodeStatus.NEEDS_INPUT,
                question=(
                    f"Provide these bounded geometric inputs for {basis.archetype}: "
                    f"{', '.join(missing)}."
                ),
            )
        invalid = tuple(
            name
            for name in basis.required_inputs
            if isinstance(facts[name], bool)
            or not isinstance(facts[name], (int, float))
            or not math.isfinite(facts[name])
            or facts[name] <= 0
            or (name.endswith("_count") and not isinstance(facts[name], int))
        )
        tolerance = facts[tolerance_key]
        if (
            isinstance(tolerance, bool)
            or not isinstance(tolerance, (int, float))
            or not math.isfinite(tolerance)
            or tolerance < 0
        ):
            invalid = (*invalid, tolerance_key)
        if invalid:
            return DecompositionNode(
                node_id=resolved_node_id,
                name=resolved_name,
                status=NodeStatus.NEEDS_INPUT,
                question=(
                    "Provide positive finite dimensions/counts and a non-negative tolerance for: "
                    f"{', '.join(invalid)}."
                ),
            )
        claims = tuple(
            VerificationClaim(
                claim_id=name,
                expected_value=facts[name],
                unit="count" if name.endswith("_count") else "mm",
                tolerance=0.0 if name.endswith("_count") else float(tolerance),
            )
            for name in basis.required_inputs
        )
        request = BuildRequest(
            node_id=resolved_node_id,
            name=resolved_name,
            archetype=basis.archetype,
            brief=brief,
            facts=dict(facts),
            claims=claims,
        )
        if self._build_and_verify is None:
            return DecompositionNode(
                node_id=request.node_id,
                name=request.name,
                status=NodeStatus.REFUSED_UNVERIFIABLE,
                claims=claims,
                refusal_reason=(
                    f"no build-and-verification adapter is configured for the registered "
                    f"{basis.archetype!r} archetype; geometry and metrology were not run"
                ),
            )
        try:
            evidence = self._build_and_verify(request)
        except UnverifiableBuild as exc:
            return self._refused_build(request, claims, str(exc))
        except Exception as exc:
            reason = str(exc).strip() or "no diagnostic was returned"
            return self._refused_build(
                request,
                claims,
                f"build-and-verification adapter failed with {type(exc).__name__}: {reason}",
            )
        if not isinstance(evidence, StepVerificationEvidence):
            return self._refused_build(
                request,
                claims,
                "build-and-verification adapter returned no STEP-bound verification evidence",
            )
        try:
            return DecompositionNode(
                node_id=request.node_id,
                name=request.name,
                status=NodeStatus.BUILT_AND_VERIFIED,
                claims=claims,
                evidence=evidence,
            )
        except ValueError as exc:
            return self._refused_build(
                request,
                claims,
                f"STEP-bound verification evidence was rejected: {exc}",
            )

    @staticmethod
    def _refused_build(
        request: BuildRequest,
        claims: tuple[VerificationClaim, ...],
        reason: str,
    ) -> DecompositionNode:
        return DecompositionNode(
            node_id=request.node_id,
            name=request.name,
            status=NodeStatus.REFUSED_UNVERIFIABLE,
            claims=claims,
            refusal_reason=reason[:2_000],
        )
