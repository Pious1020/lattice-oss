"""Pre-verified parametric generator for a one-piece trunk piston.

The immutable source is intentionally data-driven: callers validate a complete
parameter set on the host, then pass that data to the governed CAD runner.  No
recipe execution or verification happens in this module.
"""

from __future__ import annotations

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


PISTON_RECIPE_SOURCE = '''import cadquery as cq


def build(params):
    crown_thickness = params["crown_thickness_mm"]
    dome_height = params["dome_height_mm"]
    outer_diameter = params["outer_diameter_mm"]
    overall_height = params["overall_height_mm"]
    ring_groove_count = params["ring_groove_count"]
    ring_groove_depth = params["ring_groove_depth_mm"]
    ring_groove_spacing = params["ring_groove_spacing_mm"]
    ring_groove_width = params["ring_groove_width_mm"]
    skirt_wall_thickness = params["skirt_wall_thickness_mm"]
    wrist_pin_axis_height = params["wrist_pin_axis_height_mm"]
    wrist_pin_bore_diameter = params["wrist_pin_bore_diameter_mm"]

    outer_radius = outer_diameter / 2.0
    inner_radius = outer_radius - skirt_wall_thickness
    crown_base = overall_height - dome_height
    inner_crown = crown_base - crown_thickness
    crown_transition = skirt_wall_thickness - 1.0

    section_points = [
        (0.0, inner_crown),
        (outer_radius * 0.07, inner_crown),
        (outer_radius * 0.28, inner_crown - crown_transition * 0.125),
        (outer_radius * 0.51, inner_crown - crown_transition * 0.375),
        (outer_radius * 0.70, inner_crown - crown_transition * 0.75),
        (inner_radius, inner_crown - crown_transition),
        (inner_radius, 0.0),
        (outer_radius, 0.0),
        (outer_radius, crown_base),
        (outer_radius * 0.9877, crown_base + dome_height * 0.1564),
        (outer_radius * 0.9511, crown_base + dome_height * 0.3090),
        (outer_radius * 0.8910, crown_base + dome_height * 0.4540),
        (outer_radius * 0.8090, crown_base + dome_height * 0.5878),
        (outer_radius * 0.7071, crown_base + dome_height * 0.7071),
        (outer_radius * 0.5878, crown_base + dome_height * 0.8090),
        (outer_radius * 0.4540, crown_base + dome_height * 0.8910),
        (outer_radius * 0.3090, crown_base + dome_height * 0.9511),
        (outer_radius * 0.1564, crown_base + dome_height * 0.9877),
        (outer_radius * 0.0233, overall_height),
        (0.0, overall_height),
    ]
    piston = (
        cq.Workplane("XZ")
        .polyline(section_points)
        .close()
        .revolve(360.0, (0.0, 0.0), (0.0, 1.0))
    )

    groove_pitch = ring_groove_width + ring_groove_spacing
    top_groove_bottom = crown_base - 2.0 - ring_groove_width
    for index in range(ring_groove_count):
        groove_bottom = top_groove_bottom - index * groove_pitch
        groove = (
            cq.Workplane("XY")
            .workplane(offset=groove_bottom)
            .circle(outer_radius + 1.0)
            .circle(outer_radius - ring_groove_depth)
            .extrude(ring_groove_width)
        )
        piston = piston.cut(groove)

    wrist_pin_bore = (
        cq.Workplane("YZ")
        .center(0.0, wrist_pin_axis_height)
        .circle(wrist_pin_bore_diameter / 2.0)
        .extrude(outer_diameter + 4.0, both=True)
    )
    return piston.cut(wrist_pin_bore)
'''


class DeclaredRelationalDefault(FrozenModel):
    """Reviewable relation used only when a brief omits a recipe parameter."""

    parameter: str
    relation: str
    rationale: str
    basis: Literal["geometric_relation", "rule_of_thumb"]
    source_parameter: str
    multiplier: float
    floor_parameter: str | None = None
    floor_multiplier: float | None = None
    floor_offset: float = 0.0
    minimum: float
    maximum: float
    unit: Literal["mm"] = "mm"

    @model_validator(mode="after")
    def validate_contract(self) -> DeclaredRelationalDefault:
        if self.minimum > self.maximum:
            raise ValueError("declared-default minimum exceeds maximum")
        if (self.floor_parameter is None) != (self.floor_multiplier is None):
            raise ValueError("declared-default floor requires both parameter and multiplier")
        return self

    def evaluate(self, values: Mapping[str, Any]) -> float:
        """Evaluate and clamp the declared relation against its documented bounds."""

        base = float(values[self.source_parameter]) * self.multiplier
        if self.floor_parameter is not None:
            assert self.floor_multiplier is not None
            floor = (
                float(values[self.floor_parameter]) * self.floor_multiplier
                + self.floor_offset
            )
            base = max(base, floor)
        return min(max(base, self.minimum), self.maximum)


class PistonRecipeRecord(RecipeRecord):
    """Recipe record extended with executable, serialized default provenance."""

    declared_defaults: tuple[DeclaredRelationalDefault, ...]

    @model_validator(mode="after")
    def validate_declared_defaults(self) -> PistonRecipeRecord:
        specs = {spec.key: spec for spec in self.parameters}
        keys = tuple(rule.parameter for rule in self.declared_defaults)
        if keys != tuple(sorted(keys)) or len(keys) != len(set(keys)):
            raise ValueError("declared defaults must have unique keys in sorted order")
        for rule in self.declared_defaults:
            if rule.parameter not in specs:
                raise ValueError("declared default names an unknown recipe parameter")
            if rule.source_parameter not in specs:
                raise ValueError("declared default source is not a recipe parameter")
            if rule.floor_parameter is not None and rule.floor_parameter not in specs:
                raise ValueError("declared default floor is not a recipe parameter")
            spec = specs[rule.parameter]
            if (float(spec.minimum), float(spec.maximum)) != (
                rule.minimum,
                rule.maximum,
            ):
                raise ValueError("declared-default bounds disagree with parameter bounds")
        return self

    def resolve_declared_defaults(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Fill omitted internals while preserving every explicitly supplied value."""

        resolved = dict(values)
        pending = list(self.declared_defaults)
        while pending:
            deferred: list[DeclaredRelationalDefault] = []
            made_progress = False
            for rule in pending:
                if rule.parameter in resolved:
                    made_progress = True
                    continue
                dependencies = (rule.source_parameter, rule.floor_parameter)
                if any(item is not None and item not in resolved for item in dependencies):
                    deferred.append(rule)
                    continue
                resolved[rule.parameter] = rule.evaluate(resolved)
                made_progress = True
            if not made_progress:
                missing = sorted(
                    {
                        dependency
                        for rule in deferred
                        for dependency in (rule.source_parameter, rule.floor_parameter)
                        if dependency is not None and dependency not in resolved
                    }
                )
                raise ValueError(
                    f"piston declared defaults require source parameters: {missing!r}"
                )
            pending = deferred
        return resolved


PISTON_DECLARED_DEFAULTS = (
    DeclaredRelationalDefault(
        parameter="crown_thickness_mm",
        relation="clamp(0.03 * outer_diameter_mm, 2.0 mm, 12.0 mm)",
        rationale=(
            "Uses a 3%-of-bore recipe sizing rule for a conservative starting crown; "
            "it is a reviewable rule of thumb, not a canonical piston relation."
        ),
        basis="rule_of_thumb",
        source_parameter="outer_diameter_mm",
        multiplier=0.03,
        minimum=2.0,
        maximum=12.0,
    ),
    DeclaredRelationalDefault(
        parameter="dome_height_mm",
        relation="clamp(0.11 * overall_height_mm, 2.0 mm, 20.0 mm)",
        rationale=(
            "Uses 11% of overall height as the recipe's moderate dome starting point; "
            "it is a rule of thumb and must yield to stated combustion requirements."
        ),
        basis="rule_of_thumb",
        source_parameter="overall_height_mm",
        multiplier=0.11,
        minimum=2.0,
        maximum=20.0,
    ),
    DeclaredRelationalDefault(
        parameter="ring_groove_depth_mm",
        relation="clamp(0.45 * skirt_wall_thickness_mm, 1.0 mm, 8.0 mm)",
        rationale=(
            "Uses 45% of the resolved skirt wall as a recipe groove-depth allowance; "
            "it is a rule of thumb subject to ring and material review."
        ),
        basis="rule_of_thumb",
        source_parameter="skirt_wall_thickness_mm",
        multiplier=0.45,
        minimum=1.0,
        maximum=8.0,
    ),
    DeclaredRelationalDefault(
        parameter="ring_groove_spacing_mm",
        relation="clamp(0.03 * outer_diameter_mm, 1.0 mm, 6.0 mm)",
        rationale=(
            "Uses 3% of bore for an initial ring-land spacing; this is an explicit "
            "recipe rule of thumb rather than a universal ring-pack relation."
        ),
        basis="rule_of_thumb",
        source_parameter="outer_diameter_mm",
        multiplier=0.03,
        minimum=1.0,
        maximum=6.0,
    ),
    DeclaredRelationalDefault(
        parameter="ring_groove_width_mm",
        relation="clamp(0.022 * outer_diameter_mm, 1.0 mm, 4.0 mm)",
        rationale=(
            "Uses 2.2% of bore as a generic ring-groove starting width; it is a "
            "rule of thumb that an explicitly selected ring must override."
        ),
        basis="rule_of_thumb",
        source_parameter="outer_diameter_mm",
        multiplier=0.022,
        minimum=1.0,
        maximum=4.0,
    ),
    DeclaredRelationalDefault(
        parameter="skirt_wall_thickness_mm",
        relation="clamp(0.10 * outer_diameter_mm, 3.0 mm, 18.0 mm)",
        rationale=(
            "Uses 10% of bore as this recipe's robust generic skirt-wall starting "
            "point; it is a rule of thumb, not a material-specific design equation."
        ),
        basis="rule_of_thumb",
        source_parameter="outer_diameter_mm",
        multiplier=0.10,
        minimum=3.0,
        maximum=18.0,
    ),
    DeclaredRelationalDefault(
        parameter="wrist_pin_axis_height_mm",
        relation=(
            "clamp(max(0.34 * overall_height_mm, "
            "0.5 * wrist_pin_bore_diameter_mm + 2.5 mm), 8.0 mm, 80.0 mm)"
        ),
        rationale=(
            "Places the pin at 34% of height while retaining a 2.5 mm lower-bore "
            "allowance; both are declared recipe sizing rules, not canonical relations."
        ),
        basis="rule_of_thumb",
        source_parameter="overall_height_mm",
        multiplier=0.34,
        floor_parameter="wrist_pin_bore_diameter_mm",
        floor_multiplier=0.5,
        floor_offset=2.5,
        minimum=8.0,
        maximum=80.0,
    ),
)


class PistonParameters(FrozenModel):
    """Bounded piston inputs with relational checks completed before CAD runs."""

    crown_thickness_mm: float = Field(ge=2.0, le=12.0)
    dome_height_mm: float = Field(ge=2.0, le=20.0)
    outer_diameter_mm: float = Field(ge=50.0, le=160.0)
    overall_height_mm: float = Field(ge=40.0, le=160.0)
    ring_groove_count: int = Field(ge=1, le=5)
    ring_groove_depth_mm: float = Field(ge=1.0, le=8.0)
    ring_groove_spacing_mm: float = Field(ge=1.0, le=6.0)
    ring_groove_width_mm: float = Field(ge=1.0, le=4.0)
    skirt_wall_thickness_mm: float = Field(ge=3.0, le=18.0)
    wrist_pin_axis_height_mm: float = Field(ge=8.0, le=80.0)
    wrist_pin_bore_diameter_mm: float = Field(ge=10.0, le=45.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> PistonParameters:
        outer_radius = self.outer_diameter_mm / 2.0
        inner_radius = outer_radius - self.skirt_wall_thickness_mm
        pin_radius = self.wrist_pin_bore_diameter_mm / 2.0
        crown_base = self.overall_height_mm - self.dome_height_mm
        inner_crown = crown_base - self.crown_thickness_mm
        groove_pitch = self.ring_groove_width_mm + self.ring_groove_spacing_mm
        top_groove_bottom = crown_base - 2.0 - self.ring_groove_width_mm
        lowest_groove_bottom = top_groove_bottom - (
            self.ring_groove_count - 1
        ) * groove_pitch
        pin_bottom = self.wrist_pin_axis_height_mm - pin_radius
        pin_top = self.wrist_pin_axis_height_mm + pin_radius

        if inner_radius <= pin_radius + 1.0:
            raise ValueError("wrist-pin bore does not fit inside the skirt cavity")
        if self.ring_groove_depth_mm > self.skirt_wall_thickness_mm - 1.5:
            raise ValueError("ring grooves leave less than 1.5 mm radial wall")
        if inner_crown - (self.skirt_wall_thickness_mm - 1.0) <= 0.0:
            raise ValueError("crown transition reaches or crosses the open skirt end")
        if pin_bottom < 2.0:
            raise ValueError("wrist-pin bore leaves less than 2 mm below its axis cut")
        if pin_top + 2.0 >= lowest_groove_bottom:
            raise ValueError("wrist-pin bore leaves less than 2 mm below the ring pack")
        if lowest_groove_bottom <= 2.0:
            raise ValueError("ring pack reaches the open skirt end")
        if pin_top + 2.0 >= inner_crown:
            raise ValueError("wrist-pin bore leaves less than 2 mm below the crown")
        return self

    def runner_parameters(self) -> dict[str, float | int]:
        """Return the complete plain-data map accepted by ``build(params)``."""

        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedPistonRecipe:
    """Immutable recipe selection plus a host-validated parameter set."""

    record: RecipeRecord
    parameters: PistonParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float | int]:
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


def piston_recipe_record() -> PistonRecipeRecord:
    """Return the deterministic quarantined record for the immutable generator.

    Quarantine is deliberate.  A caller may admit this record only after the
    standard measured-proof and runtime admission gates succeed; construction of
    this record is not a trust assertion.
    """

    return PistonRecipeRecord(
        recipe_id="rcp-lattice-piston-trunk-v1",
        display_name="Parametric one-piece trunk piston",
        compatibility=CompatibilitySignature(
            part_family="piston",
            interface_kinds=("cylinder_bore", "wrist_pin"),
            features=("domed_crown", "ring_grooves", "wrist_pin_bore"),
            processes=("subtractive",),
        ),
        declared_defaults=PISTON_DECLARED_DEFAULTS,
        parameters=(
            _number_parameter("crown_thickness_mm", 2.0, 12.0),
            _number_parameter("dome_height_mm", 2.0, 20.0),
            _number_parameter("outer_diameter_mm", 50.0, 160.0),
            _number_parameter("overall_height_mm", 40.0, 160.0),
            ParameterSpec(
                key="ring_groove_count",
                kind="integer",
                required=True,
                minimum=1,
                maximum=5,
            ),
            _number_parameter("ring_groove_depth_mm", 1.0, 8.0),
            _number_parameter("ring_groove_spacing_mm", 1.0, 6.0),
            _number_parameter("ring_groove_width_mm", 1.0, 4.0),
            _number_parameter("skirt_wall_thickness_mm", 3.0, 18.0),
            _number_parameter("wrist_pin_axis_height_mm", 8.0, 80.0),
            _number_parameter("wrist_pin_bore_diameter_mm", 10.0, 45.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(PISTON_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-b3-correct-piston-reference",
            author="lattice-recipe-library",
            created_at_utc="2026-07-28T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_piston(values: Mapping[str, Any]) -> ParameterizedPistonRecipe:
    """Validate a complete piston selection without executing recipe source."""

    if not isinstance(values, Mapping):
        raise ValueError("piston parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("piston parameters could not be copied") from exc
    record = piston_recipe_record()
    resolved = record.resolve_declared_defaults(copied)
    independently_validated = record.validate_parameters(resolved)
    parameters = PistonParameters.model_validate(independently_validated)
    return ParameterizedPistonRecipe(record=record, parameters=parameters)


__all__ = [
    "PISTON_DECLARED_DEFAULTS",
    "PISTON_RECIPE_SOURCE",
    "DeclaredRelationalDefault",
    "ParameterizedPistonRecipe",
    "PistonParameters",
    "PistonRecipeRecord",
    "parameterize_piston",
    "piston_recipe_record",
]
