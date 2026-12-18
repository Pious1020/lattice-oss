"""Split-big-end I-beam rod for a crank journal trapped between two webs."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal, Mapping

from pydantic import Field, model_validator

from ..schema import (
    CompatibilitySignature,
    ExpectedOutput,
    FrozenModel,
    LicenseDecision,
    ParameterSpec,
    Provenance,
    RecipeRecord,
    make_source,
)


CONNECTING_ROD_RECIPE_SOURCE = '''import cadquery as cq


def build(params):
    big_bore_radius = params["big_end_bore_diameter_mm"] / 2.0
    big_outer_radius = params["big_end_outer_diameter_mm"] / 2.0
    centre_distance = params["centre_to_centre_mm"]
    edge_flange_width = params["edge_flange_width_mm"]
    end_thickness = params["end_thickness_mm"]
    minimum_boss_wall = params["minimum_boss_wall_mm"]
    shank_big_half_width = params["shank_big_end_width_mm"] / 2.0
    shank_small_half_width = params["shank_small_end_width_mm"] / 2.0
    small_bore_radius = params["small_end_bore_diameter_mm"] / 2.0
    small_outer_radius = params["small_end_outer_diameter_mm"] / 2.0
    web_thickness = params["web_thickness_mm"]

    shank_start = big_bore_radius + minimum_boss_wall / 2.0
    shank_end = centre_distance - small_bore_radius - minimum_boss_wall / 2.0
    shank = (
        cq.Workplane("XY")
        .polyline([
            (shank_start, -shank_big_half_width),
            (shank_end, -shank_small_half_width),
            (shank_end, shank_small_half_width),
            (shank_start, shank_big_half_width),
        ])
        .close()
        .extrude(end_thickness / 2.0, both=True)
    )
    big_end = (
        cq.Workplane("XY")
        .circle(big_outer_radius)
        .circle(big_bore_radius)
        .extrude(end_thickness / 2.0, both=True)
    )
    small_end = (
        cq.Workplane("XY")
        .center(centre_distance, 0.0)
        .circle(small_outer_radius)
        .circle(small_bore_radius)
        .extrude(end_thickness / 2.0, both=True)
    )
    rod = shank.union(big_end).union(small_end)

    # The cap bolts run normal to the x=0 parting plane.  Their axes sit at
    # the middle of the available radial wall, outboard of the big-end bore.
    radial_wall = big_outer_radius - big_bore_radius
    bolt_hole_radius = min(
        3.0,
        radial_wall / 2.0 - max(1.0, 0.15 * radial_wall),
    )
    bolt_offset = (big_bore_radius + big_outer_radius) / 2.0
    upper_bolt_hole = (
        cq.Workplane("YZ")
        .center(bolt_offset, 0.0)
        .circle(bolt_hole_radius)
        .extrude(big_outer_radius + 1.0, both=True)
    )
    lower_bolt_hole = (
        cq.Workplane("YZ")
        .center(-bolt_offset, 0.0)
        .circle(bolt_hole_radius)
        .extrude(big_outer_radius + 1.0, both=True)
    )
    rod = rod.cut(upper_bolt_hole).cut(lower_bolt_hole)

    pocket_start = shank_start + edge_flange_width
    pocket_end = shank_end - edge_flange_width
    pocket_big_half_width = shank_big_half_width - edge_flange_width
    pocket_small_half_width = shank_small_half_width - edge_flange_width
    pocket_points = [
        (pocket_start, -pocket_big_half_width),
        (pocket_end, -pocket_small_half_width),
        (pocket_end, pocket_small_half_width),
        (pocket_start, pocket_big_half_width),
    ]
    pocket_depth = (end_thickness - web_thickness) / 2.0 + 0.5
    front_pocket = (
        cq.Workplane("XY", origin=(0.0, 0.0, web_thickness / 2.0))
        .polyline(pocket_points)
        .close()
        .extrude(pocket_depth)
    )
    rear_pocket = (
        cq.Workplane("XY", origin=(0.0, 0.0, -web_thickness / 2.0))
        .polyline(pocket_points)
        .close()
        .extrude(-pocket_depth)
    )
    rod = rod.cut(front_pocket).cut(rear_pocket)

    # Split on the x=0 plane through the crankpin axis.  Reorienting only the
    # active workplane makes Workplane.split retain the positive-x rod body and
    # negative-x cap as two manufactured solids with coincident mating faces.
    return rod.transformed(rotate=(0.0, 90.0, 0.0)).split(
        keepTop=True,
        keepBottom=True,
    )
'''


class DeclaredConnectingRodDefault(FrozenModel):
    """Reviewable fallback relation for a brief-omitted rod parameter."""

    parameter: str
    relation: str
    rationale: str
    basis: Literal["geometric_relation", "rule_of_thumb"]
    rule_of_thumb: bool
    source_parameter: str
    multiplier: float
    add_parameter: str | None = None
    add_multiplier: float = 0.0
    floor_parameter: str | None = None
    floor_multiplier: float | None = None
    minimum: float
    maximum: float
    unit: Literal["mm"] = "mm"

    @model_validator(mode="after")
    def validate_contract(self) -> DeclaredConnectingRodDefault:
        if self.minimum > self.maximum:
            raise ValueError("declared-default minimum exceeds maximum")
        if (self.add_parameter is None) != (self.add_multiplier == 0.0):
            raise ValueError("declared-default additive term is incomplete")
        if (self.floor_parameter is None) != (self.floor_multiplier is None):
            raise ValueError("declared-default floor requires parameter and multiplier")
        if self.rule_of_thumb != (self.basis == "rule_of_thumb"):
            raise ValueError("rule_of_thumb flag must agree with the declared basis")
        return self

    def dependencies(self) -> tuple[str, ...]:
        return tuple(
            item
            for item in (
                self.source_parameter,
                self.add_parameter,
                self.floor_parameter,
            )
            if item is not None
        )

    def evaluate(self, values: Mapping[str, Any]) -> float:
        base = float(values[self.source_parameter]) * self.multiplier
        if self.add_parameter is not None:
            base += float(values[self.add_parameter]) * self.add_multiplier
        if self.floor_parameter is not None:
            assert self.floor_multiplier is not None
            base = max(base, float(values[self.floor_parameter]) * self.floor_multiplier)
        return min(max(base, self.minimum), self.maximum)


class ConnectingRodRecipeRecord(RecipeRecord):
    """Split-rod record with serialized fallback sizing provenance."""

    declared_defaults: tuple[DeclaredConnectingRodDefault, ...]

    @model_validator(mode="after")
    def validate_declared_defaults(self) -> ConnectingRodRecipeRecord:
        specs = {spec.key: spec for spec in self.parameters}
        keys = tuple(rule.parameter for rule in self.declared_defaults)
        if keys != tuple(sorted(keys)) or len(keys) != len(set(keys)):
            raise ValueError("declared defaults must have unique keys in sorted order")
        for rule in self.declared_defaults:
            if rule.parameter not in specs:
                raise ValueError("declared default names an unknown recipe parameter")
            if any(dependency not in specs for dependency in rule.dependencies()):
                raise ValueError("declared default dependency is not a recipe parameter")
            spec = specs[rule.parameter]
            if (float(spec.minimum), float(spec.maximum)) != (
                rule.minimum,
                rule.maximum,
            ):
                raise ValueError("declared-default bounds disagree with parameter bounds")
        return self

    def resolve_declared_defaults(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Fill omitted dimensions while preserving all explicit overrides."""

        resolved = dict(values)
        pending = list(self.declared_defaults)
        while pending:
            deferred: list[DeclaredConnectingRodDefault] = []
            made_progress = False
            for rule in pending:
                if rule.parameter in resolved:
                    made_progress = True
                    continue
                if any(item not in resolved for item in rule.dependencies()):
                    deferred.append(rule)
                    continue
                resolved[rule.parameter] = rule.evaluate(resolved)
                made_progress = True
            if not made_progress:
                missing = sorted(
                    {
                        dependency
                        for rule in deferred
                        for dependency in rule.dependencies()
                        if dependency not in resolved
                    }
                )
                raise ValueError(
                    f"connecting-rod declared defaults require parameters: {missing!r}"
                )
            pending = deferred
        return resolved


CONNECTING_ROD_DECLARED_DEFAULTS = (
    DeclaredConnectingRodDefault(
        parameter="big_end_outer_diameter_mm",
        relation="clamp(big_end_bore_diameter_mm + 2 * minimum_boss_wall_mm, 30, 180)",
        rationale="A boss outside diameter is its bore plus the radial wall on both sides.",
        basis="geometric_relation",
        rule_of_thumb=False,
        source_parameter="big_end_bore_diameter_mm",
        multiplier=1.0,
        add_parameter="minimum_boss_wall_mm",
        add_multiplier=2.0,
        minimum=30.0,
        maximum=180.0,
    ),
    DeclaredConnectingRodDefault(
        parameter="edge_flange_width_mm",
        relation="clamp(0.16 * shank_small_end_width_mm, 1.5, 12)",
        rationale="A 16% edge flange is a conservative I-beam starting proportion.",
        basis="rule_of_thumb",
        rule_of_thumb=True,
        source_parameter="shank_small_end_width_mm",
        multiplier=0.16,
        minimum=1.5,
        maximum=12.0,
    ),
    DeclaredConnectingRodDefault(
        parameter="minimum_boss_wall_mm",
        relation="clamp(0.18 * small_end_bore_diameter_mm, 2, 15)",
        rationale="An 18%-of-small-bore boss wall is a generic sizing rule requiring load review.",
        basis="rule_of_thumb",
        rule_of_thumb=True,
        source_parameter="small_end_bore_diameter_mm",
        multiplier=0.18,
        minimum=2.0,
        maximum=15.0,
    ),
    DeclaredConnectingRodDefault(
        parameter="minimum_web_thickness_mm",
        relation="clamp(0.10 * end_thickness_mm, 2, 12)",
        rationale="Ten percent of end thickness is a preliminary web minimum, not a stress result.",
        basis="rule_of_thumb",
        rule_of_thumb=True,
        source_parameter="end_thickness_mm",
        multiplier=0.10,
        minimum=2.0,
        maximum=12.0,
    ),
    DeclaredConnectingRodDefault(
        parameter="shank_big_end_width_mm",
        relation="clamp(max(4 * minimum_boss_wall_mm, shank_small_end_width_mm), 10, 80)",
        rationale="Four boss-wall widths gives a load-biased big-end shank starting proportion.",
        basis="rule_of_thumb",
        rule_of_thumb=True,
        source_parameter="minimum_boss_wall_mm",
        multiplier=4.0,
        floor_parameter="shank_small_end_width_mm",
        floor_multiplier=1.0,
        minimum=10.0,
        maximum=80.0,
    ),
    DeclaredConnectingRodDefault(
        parameter="shank_small_end_width_mm",
        relation="clamp(3 * minimum_boss_wall_mm, 8, 60)",
        rationale="Three boss-wall widths is a preliminary small-end shank proportion.",
        basis="rule_of_thumb",
        rule_of_thumb=True,
        source_parameter="minimum_boss_wall_mm",
        multiplier=3.0,
        minimum=8.0,
        maximum=60.0,
    ),
    DeclaredConnectingRodDefault(
        parameter="small_end_outer_diameter_mm",
        relation="clamp(small_end_bore_diameter_mm + 2 * minimum_boss_wall_mm, 14, 80)",
        rationale="A boss outside diameter is its bore plus the radial wall on both sides.",
        basis="geometric_relation",
        rule_of_thumb=False,
        source_parameter="small_end_bore_diameter_mm",
        multiplier=1.0,
        add_parameter="minimum_boss_wall_mm",
        add_multiplier=2.0,
        minimum=14.0,
        maximum=80.0,
    ),
    DeclaredConnectingRodDefault(
        parameter="web_thickness_mm",
        relation="clamp(max(0.30 * end_thickness_mm, minimum_web_thickness_mm), 2, 25)",
        rationale="Thirty percent of end thickness is a preliminary I-beam web proportion.",
        basis="rule_of_thumb",
        rule_of_thumb=True,
        source_parameter="end_thickness_mm",
        multiplier=0.30,
        floor_parameter="minimum_web_thickness_mm",
        floor_multiplier=1.0,
        minimum=2.0,
        maximum=25.0,
    ),
)


class ConnectingRodParameters(FrozenModel):
    """Complete rod dimensions with all manufacturability relations host-checked."""

    big_end_bore_diameter_mm: float = Field(ge=20.0, le=120.0)
    big_end_outer_diameter_mm: float = Field(ge=30.0, le=180.0)
    centre_to_centre_mm: float = Field(ge=70.0, le=400.0)
    edge_flange_width_mm: float = Field(ge=1.5, le=12.0)
    end_thickness_mm: float = Field(ge=8.0, le=50.0)
    minimum_boss_wall_mm: float = Field(ge=2.0, le=15.0)
    minimum_web_thickness_mm: float = Field(ge=2.0, le=12.0)
    shank_big_end_width_mm: float = Field(ge=10.0, le=80.0)
    shank_small_end_width_mm: float = Field(ge=8.0, le=60.0)
    small_end_bore_diameter_mm: float = Field(ge=8.0, le=50.0)
    small_end_outer_diameter_mm: float = Field(ge=14.0, le=80.0)
    web_thickness_mm: float = Field(ge=2.0, le=25.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> ConnectingRodParameters:
        big_bore_radius = self.big_end_bore_diameter_mm / 2.0
        big_outer_radius = self.big_end_outer_diameter_mm / 2.0
        small_bore_radius = self.small_end_bore_diameter_mm / 2.0
        small_outer_radius = self.small_end_outer_diameter_mm / 2.0
        boss_wall = self.minimum_boss_wall_mm
        shank_start = big_bore_radius + boss_wall / 2.0
        shank_end = self.centre_to_centre_mm - small_bore_radius - boss_wall / 2.0

        if big_outer_radius - big_bore_radius < boss_wall:
            raise ValueError("big-end boss leaves less than the minimum radial wall")
        if small_outer_radius - small_bore_radius < boss_wall:
            raise ValueError("small-end boss leaves less than the minimum radial wall")
        if self.centre_to_centre_mm <= big_outer_radius + small_outer_radius:
            raise ValueError("end bosses overlap; centre distance must exceed their radii sum")
        if self.centre_to_centre_mm <= big_bore_radius + small_bore_radius + 2.0 * boss_wall:
            raise ValueError("end bores intersect the shank transition clearance")
        if self.web_thickness_mm < self.minimum_web_thickness_mm:
            raise ValueError("web thickness is below the required minimum")
        if self.web_thickness_mm > self.end_thickness_mm - 2.0:
            raise ValueError("I-beam recesses require at least 1 mm depth on each side")
        if self.shank_small_end_width_mm > self.shank_big_end_width_mm:
            raise ValueError("shank must not widen toward the small end")
        if self.edge_flange_width_mm * 2.0 >= self.shank_small_end_width_mm:
            raise ValueError("edge flanges leave no central I-beam pocket")
        if shank_end - shank_start <= 2.0 * self.edge_flange_width_mm:
            raise ValueError("shank is too short for bounded end ribs and an I-beam pocket")

        big_join_half_width = math.sqrt(big_outer_radius**2 - shank_start**2)
        small_join_x = self.centre_to_centre_mm - shank_end
        small_join_half_width = math.sqrt(small_outer_radius**2 - small_join_x**2)
        if self.shank_big_end_width_mm / 2.0 > big_join_half_width:
            raise ValueError("big-end shank width does not intersect the boss within its wall")
        if self.shank_small_end_width_mm / 2.0 > small_join_half_width:
            raise ValueError("small-end shank width does not intersect the boss within its wall")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedConnectingRodRecipe:
    """Immutable recipe record paired with validated rod parameters."""

    record: RecipeRecord
    parameters: ConnectingRodParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float]:
        return self.parameters.runner_parameters()


def _number_parameter(key: str, minimum: float, maximum: float) -> ParameterSpec:
    return ParameterSpec(
        key=key,
        kind="number",
        required=True,
        unit="mm",
        minimum=minimum,
        maximum=maximum,
    )


def connecting_rod_recipe_record() -> ConnectingRodRecipeRecord:
    """Return the split rod for a crank journal trapped between two webs.

    A one-piece rod for a built-up or pressed crankshaft is a different recipe
    identity; this recipe always emits a removable cap so the rod can reach an
    otherwise axially inaccessible journal.
    """

    return ConnectingRodRecipeRecord(
        recipe_id="rcp-lattice-connecting-rod-ibeam-v1",
        display_name="Parametric split-big-end symmetric I-beam connecting rod",
        compatibility=CompatibilitySignature(
            part_family="connecting_rod",
            interface_kinds=("crankpin", "wrist_pin"),
            features=("big_end_bore", "i_beam_shank", "small_end_bore"),
            processes=("subtractive",),
        ),
        declared_defaults=CONNECTING_ROD_DECLARED_DEFAULTS,
        parameters=(
            _number_parameter("big_end_bore_diameter_mm", 20.0, 120.0),
            _number_parameter("big_end_outer_diameter_mm", 30.0, 180.0),
            _number_parameter("centre_to_centre_mm", 70.0, 400.0),
            _number_parameter("edge_flange_width_mm", 1.5, 12.0),
            _number_parameter("end_thickness_mm", 8.0, 50.0),
            _number_parameter("minimum_boss_wall_mm", 2.0, 15.0),
            _number_parameter("minimum_web_thickness_mm", 2.0, 12.0),
            _number_parameter("shank_big_end_width_mm", 10.0, 80.0),
            _number_parameter("shank_small_end_width_mm", 8.0, 60.0),
            _number_parameter("small_end_bore_diameter_mm", 8.0, 50.0),
            _number_parameter("small_end_outer_diameter_mm", 14.0, 80.0),
            _number_parameter("web_thickness_mm", 2.0, 25.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        declared_output_structure={"expected_solid_count": 2},
        source=make_source(CONNECTING_ROD_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-b3-reciprocating-engine-connecting-rod",
            author="lattice-recipe-library",
            created_at_utc="2026-07-28T00:00:00Z",
        ),
    )


def parameterize_connecting_rod(
    values: Mapping[str, Any],
) -> ParameterizedConnectingRodRecipe:
    """Validate a complete rod selection before any CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("connecting-rod parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("connecting-rod parameters could not be copied") from exc
    record = connecting_rod_recipe_record()
    resolved = record.resolve_declared_defaults(copied)
    independently_validated = record.validate_parameters(resolved)
    parameters = ConnectingRodParameters.model_validate(independently_validated)
    return ParameterizedConnectingRodRecipe(record=record, parameters=parameters)


__all__ = [
    "CONNECTING_ROD_RECIPE_SOURCE",
    "ConnectingRodParameters",
    "ParameterizedConnectingRodRecipe",
    "connecting_rod_recipe_record",
    "parameterize_connecting_rod",
]
