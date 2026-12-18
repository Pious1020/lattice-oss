"""Host-owned mating dimensions for an assembly's running interfaces.

The plan itself is domain-free. It enforces the invariants that make a set of fits
coherent -- unique ids, exactly one owner per recipe parameter, every fit consistent
with its host-owned size fact, and one produced target per physical shaft however
many bores it serves. None of that is about engines.

What used to be here was a check that the plan covered EXACTLY the four
piston/liner/wrist-pin/crank interfaces, which meant this class could not represent a
gearbox, a robot joint, or anything else with running fits. Completeness is still
enforced -- but against the interfaces a plan DECLARES it must cover, not against a
list of engine part names compiled in.

A named engine preset remains at the bottom of this module. A preset is a starting
point; the gate was the problem.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from assembly_graph import AssemblyPart, ClosureDeclarationSet
from assembly_graph.fits import (
    CylinderSelection,
    CylindricalFeatureSelector,
    CylindricalFitRequirement,
    HostOwnedSizeFact,
    MeasuredCylindricalFeature,
    iso_286_h7_g6,
)
from assembly_graph.mating_manifest import (
    FunctionalMobilityContract,
    PlacementRelationEvidence,
    VerifiedMatingSet,
    build_verified_mating_set,
    declared_crank_ground_relation,
    declared_cylinder_deck_relation,
    measure_crankcase_placement,
)

WRIST_PIN = "wrist_pin"
PISTON = "piston"
CONNECTING_ROD = "connecting_rod"
CRANKSHAFT_THROW = "crankshaft_throw"
CYLINDER_LINER = "cylinder_liner"


@dataclass(frozen=True, slots=True)
class InterfaceParameterBinding:
    """Bind one mating requirement to the recipe parameter on its bore part."""

    requirement: CylindricalFitRequirement
    hole_parameter_key: str

    def __post_init__(self) -> None:
        if not self.hole_parameter_key:
            raise ValueError("interface hole parameter key must not be empty")


@dataclass(frozen=True, slots=True)
class MatingPlan:
    """Complete host-owned dimensional plan for an assembly's running pairs.

    `required_pairs` is the plan's own declaration of which component pairs it must
    cover. Supplying it keeps the completeness guarantee that a partial plan cannot
    masquerade as a whole one; omitting it means the plan covers whatever it contains.
    Either way the part NAMES come from the caller, never from this module.
    """

    size_facts: tuple[HostOwnedSizeFact, ...]
    interfaces: tuple[InterfaceParameterBinding, ...]
    required_pairs: frozenset[frozenset[str]] | None = None

    def __post_init__(self) -> None:
        fact_ids = [fact.id for fact in self.size_facts]
        interface_ids = [binding.requirement.id for binding in self.interfaces]
        if len(fact_ids) != len(set(fact_ids)):
            raise ValueError("host-owned size fact ids must be unique")
        if len(interface_ids) != len(set(interface_ids)):
            raise ValueError("mating interface ids must be unique")
        parameter_owners = [
            (fact.shaft_component_id, fact.shaft_parameter_key) for fact in self.size_facts
        ] + [
            (binding.requirement.hole_component_id, binding.hole_parameter_key)
            for binding in self.interfaces
        ]
        if len(parameter_owners) != len(set(parameter_owners)):
            raise ValueError("each recipe interface parameter must have exactly one host owner")
        by_fact = {fact.id: fact for fact in self.size_facts}
        for binding in self.interfaces:
            requirement = binding.requirement
            fact = by_fact.get(requirement.host_fact_id)
            if fact is None:
                raise ValueError(f"{requirement.id}: unknown host-owned size fact")
            if requirement.shaft_component_id != fact.shaft_component_id:
                raise ValueError(f"{requirement.id}: shaft component differs from its host fact")
            if not math.isclose(
                requirement.fit.basic_size_mm,
                fact.basic_size_mm,
                abs_tol=1e-12,
            ):
                raise ValueError(f"{requirement.id}: fit basic size differs from its host fact")

        pairs = {frozenset(binding.requirement.pair) for binding in self.interfaces}
        if self.required_pairs is not None and pairs != self.required_pairs:
            missing = sorted(tuple(sorted(pair)) for pair in self.required_pairs - pairs)
            extra = sorted(tuple(sorted(pair)) for pair in pairs - self.required_pairs)
            raise ValueError(
                "mating plan does not cover the interfaces it declares: "
                f"missing={missing} unexpected={extra}"
            )

        # One physical shaft can serve several bores, but all uses must derive the
        # exact same produced shaft target from the same host-owned fact.
        shaft_targets: dict[str, float] = {}
        for binding in self.interfaces:
            requirement = binding.requirement
            target = requirement.fit.shaft_limits.midpoint_mm
            prior = shaft_targets.setdefault(requirement.host_fact_id, target)
            if not math.isclose(prior, target, abs_tol=1e-12):
                raise ValueError(
                    f"{requirement.host_fact_id}: interfaces derive different shaft targets"
                )

    @property
    def requirements(self) -> tuple[CylindricalFitRequirement, ...]:
        return tuple(binding.requirement for binding in self.interfaces)

    def requirement(self, interface_id: str) -> CylindricalFitRequirement:
        for binding in self.interfaces:
            if binding.requirement.id == interface_id:
                return binding.requirement
        raise KeyError(interface_id)

    def parameter_overrides(self) -> Mapping[str, Mapping[str, float]]:
        """Derive every mating diameter; no part contributes an independent value."""

        by_fact = {fact.id: fact for fact in self.size_facts}
        overrides: dict[str, dict[str, float]] = {}
        for fact in self.size_facts:
            matching = [
                binding.requirement
                for binding in self.interfaces
                if binding.requirement.host_fact_id == fact.id
            ]
            if not matching:
                raise ValueError(f"{fact.id}: host-owned size fact has no mating interface")
            shaft_target = matching[0].fit.shaft_limits.midpoint_mm
            overrides.setdefault(fact.shaft_component_id, {})[fact.shaft_parameter_key] = (
                shaft_target
            )
        for binding in self.interfaces:
            requirement = binding.requirement
            fact = by_fact[requirement.host_fact_id]
            if not math.isclose(
                fact.basic_size_mm,
                requirement.fit.basic_size_mm,
                abs_tol=1e-12,
            ):
                raise ValueError(f"{requirement.id}: stale interface basic size")
            overrides.setdefault(requirement.hole_component_id, {})[binding.hole_parameter_key] = (
                requirement.fit.hole_limits.midpoint_mm
            )
        return MappingProxyType(
            {
                component_id: MappingProxyType(dict(sorted(values.items())))
                for component_id, values in sorted(overrides.items())
            }
        )

    def derive_recipe_parameters(
        self,
        base_parameters: Mapping[str, Mapping[str, Any]],
    ) -> Mapping[str, Mapping[str, Any]]:
        """Merge non-interface inputs with host-derived interface values.

        Supplying an interface key in ``base_parameters`` is rejected rather than
        overwritten.  This prevents a caller from independently inventing a
        mating dimension that only happens to equal the host fact.
        """

        overrides = self.parameter_overrides()
        unknown = sorted(set(base_parameters) - set(overrides))
        if unknown:
            raise ValueError(f"components have no host-owned interface binding: {unknown}")
        result: dict[str, Mapping[str, Any]] = {}
        for component_id, base in base_parameters.items():
            copied = dict(base)
            conflicts = sorted(set(copied) & set(overrides[component_id]))
            if conflicts:
                raise ValueError(
                    f"{component_id} independently supplied host-owned interface keys: {conflicts}"
                )
            copied.update(overrides[component_id])
            result[component_id] = MappingProxyType(dict(sorted(copied.items())))
        return MappingProxyType(dict(sorted(result.items())))


def default_reciprocating_engine_mating_plan(
    *,
    wrist_pin_basic_diameter_mm: float = 22.0,
    crank_journal_basic_diameter_mm: float = 48.0,
    cylinder_bore_basic_diameter_mm: float = 86.0,
) -> MatingPlan:
    """Create the four-interface H7/g6 engine plan.

    H7/g6 is a standard hole-basis clearance fit.  It is used here because all
    four interfaces rotate or slide and therefore require positive worst-case
    clearance.  The host basic sizes remain nominal design facts; recipe values
    are the midpoints of their respective ISO tolerance zones.
    """

    pin_fact = HostOwnedSizeFact(
        id="wrist-pin-basic-diameter",
        basic_size_mm=wrist_pin_basic_diameter_mm,
        shaft_component_id=WRIST_PIN,
        shaft_parameter_key="outer_diameter_mm",
    )
    crank_fact = HostOwnedSizeFact(
        id="crank-rod-journal-basic-diameter",
        basic_size_mm=crank_journal_basic_diameter_mm,
        shaft_component_id=CRANKSHAFT_THROW,
        shaft_parameter_key="rod_journal_diameter_mm",
    )
    piston_fact = HostOwnedSizeFact(
        id="piston-cylinder-basic-diameter",
        basic_size_mm=cylinder_bore_basic_diameter_mm,
        shaft_component_id=PISTON,
        shaft_parameter_key="outer_diameter_mm",
    )
    pin_fit = iso_286_h7_g6(pin_fact.basic_size_mm)
    return MatingPlan(
        required_pairs=frozenset(
            {
                frozenset((PISTON, CYLINDER_LINER)),
                frozenset((PISTON, WRIST_PIN)),
                frozenset((CONNECTING_ROD, WRIST_PIN)),
                frozenset((CONNECTING_ROD, CRANKSHAFT_THROW)),
            }
        ),
        size_facts=(pin_fact, crank_fact, piston_fact),
        interfaces=(
            InterfaceParameterBinding(
                requirement=CylindricalFitRequirement(
                    id="pin-to-piston-boss",
                    host_fact_id=pin_fact.id,
                    hole_component_id=PISTON,
                    hole_feature_id="wrist_pin_bore",
                    shaft_component_id=WRIST_PIN,
                    shaft_feature_id="outer_diameter",
                    fit=pin_fit,
                ),
                hole_parameter_key="wrist_pin_bore_diameter_mm",
            ),
            InterfaceParameterBinding(
                requirement=CylindricalFitRequirement(
                    id="pin-to-rod-small-end",
                    host_fact_id=pin_fact.id,
                    hole_component_id=CONNECTING_ROD,
                    hole_feature_id="small_end_bore",
                    shaft_component_id=WRIST_PIN,
                    shaft_feature_id="outer_diameter",
                    fit=pin_fit,
                ),
                hole_parameter_key="small_end_bore_diameter_mm",
            ),
            InterfaceParameterBinding(
                requirement=CylindricalFitRequirement(
                    id="rod-big-end-to-crank-journal",
                    host_fact_id=crank_fact.id,
                    hole_component_id=CONNECTING_ROD,
                    hole_feature_id="big_end_bore",
                    shaft_component_id=CRANKSHAFT_THROW,
                    shaft_feature_id="rod_journal",
                    fit=iso_286_h7_g6(crank_fact.basic_size_mm),
                ),
                hole_parameter_key="big_end_bore_diameter_mm",
            ),
            InterfaceParameterBinding(
                requirement=CylindricalFitRequirement(
                    id="piston-to-cylinder-bore",
                    host_fact_id=piston_fact.id,
                    hole_component_id=CYLINDER_LINER,
                    hole_feature_id="cylinder_bore",
                    shaft_component_id=PISTON,
                    shaft_feature_id="outer_diameter",
                    fit=iso_286_h7_g6(piston_fact.basic_size_mm),
                ),
                hole_parameter_key="bore_diameter_mm",
            ),
        ),
    )


def compose_verified_mating_set(
    plan: MatingPlan,
    parts: Mapping[str, AssemblyPart],
    measured_features: tuple[MeasuredCylindricalFeature, ...],
    *,
    mating_set_id: str = "reciprocating-engine-mating",
    ground_relation: PlacementRelationEvidence | None = None,
    deck_relation: PlacementRelationEvidence | None = None,
    mobility_contract: FunctionalMobilityContract | None = None,
    closure_declarations: ClosureDeclarationSet | None = None,
) -> VerifiedMatingSet:
    """Seal the engine plan and measured solids into the Phase D socket."""

    required_components = {
        PISTON,
        CONNECTING_ROD,
        WRIST_PIN,
        CRANKSHAFT_THROW,
        CYLINDER_LINER,
    }
    if not required_components.issubset(parts):
        missing = sorted(required_components - set(parts))
        raise ValueError(f"verified mating set is missing generated engine parts: {missing}")
    if any(key != part.id for key, part in parts.items()):
        raise ValueError("verified mating part map keys must match physical component ids")
    artifact_sha256 = {component_id: part.artifact_sha256 for component_id, part in parts.items()}
    ground = ground_relation
    deck = deck_relation
    if ground is None and deck is None and "crankcase" in parts:
        crank_mains = tuple(
            feature
            for feature in measured_features
            if (feature.component_id, feature.feature_id) == (CRANKSHAFT_THROW, "main_journal")
        )
        if len(crank_mains) > 1:
            raise ValueError("measured engine features contain multiple crank main journals")
        if crank_mains:
            measured_placement = measure_crankcase_placement(parts["crankcase"], crank_mains[0])
            ground = measured_placement.ground_relation
            deck = measured_placement.deck_relation
    if ground is None:
        ground = declared_crank_ground_relation(artifact_sha256[CRANKSHAFT_THROW])
    if deck is None:
        deck = declared_cylinder_deck_relation(
            artifact_sha256[CRANKSHAFT_THROW],
            artifact_sha256[CYLINDER_LINER],
        )
    return build_verified_mating_set(
        mating_set_id=mating_set_id,
        size_facts=plan.size_facts,
        requirements=plan.requirements,
        artifact_sha256=artifact_sha256,
        measured_features=measured_features,
        ground_relation=ground,
        deck_relation=deck,
        mobility_contract=mobility_contract,
        closure_declarations=closure_declarations,
    )


def engine_feature_selectors() -> Mapping[str, CylindricalFeatureSelector]:
    """Topology selectors for every generated engine mating feature."""

    return MappingProxyType(
        {
            "wrist_pin.outer_diameter": CylindricalFeatureSelector(
                "outer_diameter",
                "shaft",
                (0.0, 0.0, 1.0),
            ),
            "piston.wrist_pin_bore": CylindricalFeatureSelector(
                "wrist_pin_bore",
                "bore",
                (1.0, 0.0, 0.0),
            ),
            "connecting_rod.small_end_bore": CylindricalFeatureSelector(
                "small_end_bore",
                "bore",
                (0.0, 0.0, 1.0),
                CylinderSelection.FARTHEST_ALONG_DIRECTION,
                (1.0, 0.0, 0.0),
            ),
            "connecting_rod.big_end_bore": CylindricalFeatureSelector(
                "big_end_bore",
                "bore",
                (0.0, 0.0, 1.0),
                CylinderSelection.FARTHEST_ALONG_DIRECTION,
                (-1.0, 0.0, 0.0),
            ),
            "crankshaft_throw.main_journal": CylindricalFeatureSelector(
                "main_journal",
                "shaft",
                (0.0, 0.0, 1.0),
                CylinderSelection.NEAREST_TO_ORIGIN_THEN_SMALLEST_RADIUS,
            ),
            "crankshaft_throw.rod_journal": CylindricalFeatureSelector(
                "rod_journal",
                "shaft",
                (0.0, 0.0, 1.0),
                CylinderSelection.FARTHEST_THEN_SMALLEST_RADIUS,
                (1.0, 0.0, 0.0),
            ),
            "piston.outer_diameter": CylindricalFeatureSelector(
                "outer_diameter",
                "shaft",
                (0.0, 0.0, 1.0),
            ),
            "cylinder_liner.cylinder_bore": CylindricalFeatureSelector(
                "cylinder_bore",
                "bore",
                (0.0, 0.0, 1.0),
            ),
        }
    )


__all__ = [
    "CONNECTING_ROD",
    "CRANKSHAFT_THROW",
    "CYLINDER_LINER",
    "InterfaceParameterBinding",
    "PISTON",
    "MatingPlan",
    "WRIST_PIN",
    "compose_verified_mating_set",
    "default_reciprocating_engine_mating_plan",
    "engine_feature_selectors",
]
