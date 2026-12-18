"""Host-validated parametric generator for a flanged wet or dry cylinder liner."""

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


CYLINDER_LINER_RECIPE_SOURCE = '''import cadquery as cq


def build(params):
    bore_radius = params["bore_diameter_mm"] / 2.0
    flange_radius = params["flange_outer_diameter_mm"] / 2.0
    flange_thickness = params["flange_thickness_mm"]
    length = params["length_mm"]
    outer_radius = bore_radius + params["wall_thickness_mm"]

    barrel = (
        cq.Workplane("XY")
        .circle(outer_radius)
        .circle(bore_radius)
        .extrude(length)
    )
    flange = (
        cq.Workplane("XY", origin=(0.0, 0.0, length - flange_thickness))
        .circle(flange_radius)
        .circle(bore_radius)
        .extrude(flange_thickness)
    )
    return barrel.union(flange)
'''


class DeclaredRelationalDefault(FrozenModel):
    """Reviewable relation used only when a brief omits a recipe parameter."""

    parameter: str
    relation: str
    rationale: str
    basis: Literal["geometric_relation", "rule_of_thumb"]
    formula: Literal[
        "flange_outer_diameter",
        "flange_thickness",
        "minimum_deck_land",
        "minimum_wall_thickness",
        "wall_thickness",
    ]
    dependencies: tuple[str, ...]
    minimum: float
    maximum: float
    unit: Literal["mm"] = "mm"

    @model_validator(mode="after")
    def validate_contract(self) -> DeclaredRelationalDefault:
        if self.minimum > self.maximum:
            raise ValueError("declared-default minimum exceeds maximum")
        if not self.dependencies or len(self.dependencies) != len(set(self.dependencies)):
            raise ValueError("declared-default dependencies must be unique and non-empty")
        return self

    def evaluate(self, values: Mapping[str, Any]) -> float:
        """Evaluate and clamp the declared relation against its documented bounds."""

        bore = float(values["bore_diameter_mm"])
        if self.formula == "wall_thickness":
            base = bore * 0.05
        elif self.formula == "minimum_wall_thickness":
            base = float(values["wall_thickness_mm"]) * 0.75
        elif self.formula == "minimum_deck_land":
            base = max(float(values["wall_thickness_mm"]) * 1.25, bore * 0.04)
        elif self.formula == "flange_outer_diameter":
            base = max(
                bore + 2.0 * float(values["wall_thickness_mm"]),
                bore + 2.0 * float(values["minimum_deck_land_mm"]),
            )
        else:
            base = float(values["length_mm"]) * 0.08
        return min(max(base, self.minimum), self.maximum)


class CylinderLinerRecipeRecord(RecipeRecord):
    """Recipe record extended with executable, serialized default provenance."""

    declared_defaults: tuple[DeclaredRelationalDefault, ...]

    @model_validator(mode="after")
    def validate_declared_defaults(self) -> CylinderLinerRecipeRecord:
        specs = {spec.key: spec for spec in self.parameters}
        keys = tuple(rule.parameter for rule in self.declared_defaults)
        if keys != tuple(sorted(keys)) or len(keys) != len(set(keys)):
            raise ValueError("declared defaults must have unique keys in sorted order")
        for rule in self.declared_defaults:
            if rule.parameter not in specs:
                raise ValueError("declared default names an unknown recipe parameter")
            if any(dependency not in specs for dependency in rule.dependencies):
                raise ValueError("declared default dependency is not a recipe parameter")
            if rule.parameter in rule.dependencies:
                raise ValueError("declared default cannot depend on itself")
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
                if any(dependency not in resolved for dependency in rule.dependencies):
                    deferred.append(rule)
                    continue
                resolved[rule.parameter] = rule.evaluate(resolved)
                made_progress = True
            if not made_progress:
                missing = sorted(
                    {
                        dependency
                        for rule in deferred
                        for dependency in rule.dependencies
                        if dependency not in resolved
                    }
                )
                raise ValueError(
                    f"cylinder-liner declared defaults require source parameters: {missing!r}"
                )
            pending = deferred
        return resolved


CYLINDER_LINER_DECLARED_DEFAULTS = (
    DeclaredRelationalDefault(
        parameter="flange_outer_diameter_mm",
        relation=(
            "clamp(max(bore_diameter_mm + 2 * wall_thickness_mm, "
            "bore_diameter_mm + 2 * minimum_deck_land_mm), 40.0 mm, 260.0 mm)"
        ),
        rationale=(
            "Selects the smallest flange diameter that geometrically contains both the "
            "resolved barrel wall and annular deck land. The relation is geometric; the "
            "wall and deck-land defaults it may consume remain declared rules of thumb."
        ),
        basis="geometric_relation",
        formula="flange_outer_diameter",
        dependencies=(
            "bore_diameter_mm",
            "minimum_deck_land_mm",
            "wall_thickness_mm",
        ),
        minimum=40.0,
        maximum=260.0,
    ),
    DeclaredRelationalDefault(
        parameter="flange_thickness_mm",
        relation="clamp(0.08 * length_mm, 2.0 mm, 20.0 mm)",
        rationale=(
            "Uses eight percent of liner length as a generic flange starting thickness. "
            "It is a recipe rule of thumb, not a deck-load or gasket-sealing derivation."
        ),
        basis="rule_of_thumb",
        formula="flange_thickness",
        dependencies=("length_mm",),
        minimum=2.0,
        maximum=20.0,
    ),
    DeclaredRelationalDefault(
        parameter="minimum_deck_land_mm",
        relation=(
            "clamp(max(1.25 * wall_thickness_mm, 0.04 * bore_diameter_mm), "
            "2.0 mm, 20.0 mm)"
        ),
        rationale=(
            "Uses the larger of 125% of resolved wall or 4% of bore for a preliminary "
            "annular deck land. Both proportions are rules of thumb, not sealing or "
            "flange-stress derivations."
        ),
        basis="rule_of_thumb",
        formula="minimum_deck_land",
        dependencies=("bore_diameter_mm", "wall_thickness_mm"),
        minimum=2.0,
        maximum=20.0,
    ),
    DeclaredRelationalDefault(
        parameter="minimum_wall_thickness_mm",
        relation="clamp(0.75 * wall_thickness_mm, 1.5 mm, 12.0 mm)",
        rationale=(
            "Sets the validation floor to 75% of the resolved nominal wall as a generic "
            "margin. It is a recipe rule of thumb, not a pressure-vessel calculation."
        ),
        basis="rule_of_thumb",
        formula="minimum_wall_thickness",
        dependencies=("wall_thickness_mm",),
        minimum=1.5,
        maximum=12.0,
    ),
    DeclaredRelationalDefault(
        parameter="wall_thickness_mm",
        relation="clamp(0.05 * bore_diameter_mm, 1.5 mm, 20.0 mm)",
        rationale=(
            "Uses five percent of bore as a generic liner-wall starting point. It is a "
            "rule of thumb and must yield to material, pressure, cooling, and block-interface requirements."
        ),
        basis="rule_of_thumb",
        formula="wall_thickness",
        dependencies=("bore_diameter_mm",),
        minimum=1.5,
        maximum=20.0,
    ),
)


class CylinderLinerParameters(FrozenModel):
    """Liner dimensions with wall, flange, and deck-face relations host-checked."""

    bore_diameter_mm: float = Field(ge=30.0, le=200.0)
    flange_outer_diameter_mm: float = Field(ge=40.0, le=260.0)
    flange_thickness_mm: float = Field(ge=2.0, le=20.0)
    length_mm: float = Field(ge=40.0, le=400.0)
    minimum_deck_land_mm: float = Field(ge=2.0, le=20.0)
    minimum_wall_thickness_mm: float = Field(ge=1.5, le=12.0)
    wall_thickness_mm: float = Field(ge=1.5, le=20.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> CylinderLinerParameters:
        barrel_outer_diameter = self.bore_diameter_mm + 2.0 * self.wall_thickness_mm
        deck_land = (self.flange_outer_diameter_mm - self.bore_diameter_mm) / 2.0

        if self.wall_thickness_mm < self.minimum_wall_thickness_mm:
            raise ValueError("liner wall is below the required minimum thickness")
        if self.flange_outer_diameter_mm < barrel_outer_diameter:
            raise ValueError("flange outer diameter is smaller than the liner barrel")
        if deck_land < self.minimum_deck_land_mm:
            raise ValueError("flange leaves less than the minimum annular deck land")
        if self.flange_thickness_mm * 3.0 > self.length_mm:
            raise ValueError("flange consumes more than one third of the liner length")
        if deck_land < self.wall_thickness_mm:
            raise ValueError("deck land is narrower than the supported liner wall")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedCylinderLinerRecipe:
    """Immutable recipe record paired with validated cylinder-liner parameters."""

    record: RecipeRecord
    parameters: CylinderLinerParameters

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


def cylinder_liner_recipe_record() -> CylinderLinerRecipeRecord:
    """Return the deterministic quarantined flanged-liner generator record."""

    return CylinderLinerRecipeRecord(
        recipe_id="rcp-lattice-cylinder-liner-flanged-v1",
        display_name="Parametric flanged cylinder liner",
        compatibility=CompatibilitySignature(
            part_family="cylinder_liner",
            interface_kinds=("cylinder_bore", "deck_register"),
            features=("annular_deck_face", "flanged_liner", "through_bore"),
            processes=("subtractive",),
        ),
        declared_defaults=CYLINDER_LINER_DECLARED_DEFAULTS,
        parameters=(
            _number_parameter("bore_diameter_mm", 30.0, 200.0),
            _number_parameter("flange_outer_diameter_mm", 40.0, 260.0),
            _number_parameter("flange_thickness_mm", 2.0, 20.0),
            _number_parameter("length_mm", 40.0, 400.0),
            _number_parameter("minimum_deck_land_mm", 2.0, 20.0),
            _number_parameter("minimum_wall_thickness_mm", 1.5, 12.0),
            _number_parameter("wall_thickness_mm", 1.5, 20.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(CYLINDER_LINER_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-b3-reciprocating-engine-cylinder-liner",
            author="lattice-recipe-library",
            created_at_utc="2026-07-28T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_cylinder_liner(
    values: Mapping[str, Any],
) -> ParameterizedCylinderLinerRecipe:
    """Validate a complete cylinder-liner selection before any CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("cylinder-liner parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("cylinder-liner parameters could not be copied") from exc
    record = cylinder_liner_recipe_record()
    resolved = record.resolve_declared_defaults(copied)
    independently_validated = record.validate_parameters(resolved)
    parameters = CylinderLinerParameters.model_validate(independently_validated)
    return ParameterizedCylinderLinerRecipe(record=record, parameters=parameters)


__all__ = [
    "CYLINDER_LINER_DECLARED_DEFAULTS",
    "CYLINDER_LINER_RECIPE_SOURCE",
    "CylinderLinerParameters",
    "CylinderLinerRecipeRecord",
    "DeclaredRelationalDefault",
    "ParameterizedCylinderLinerRecipe",
    "cylinder_liner_recipe_record",
    "parameterize_cylinder_liner",
]
