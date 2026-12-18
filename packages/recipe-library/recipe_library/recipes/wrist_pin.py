"""Host-validated parametric generator for a hollow floating wrist pin."""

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


WRIST_PIN_RECIPE_SOURCE = '''import cadquery as cq


def build(params):
    inner_radius = params["inner_diameter_mm"] / 2.0
    length = params["length_mm"]
    outer_radius = params["outer_diameter_mm"] / 2.0
    return (
        cq.Workplane("XY")
        .circle(outer_radius)
        .circle(inner_radius)
        .extrude(length)
    )
'''


class DeclaredRelationalDefault(FrozenModel):
    """Reviewable relation used only when a brief omits a recipe parameter."""

    parameter: str
    relation: str
    rationale: str
    basis: Literal["geometric_relation", "rule_of_thumb"]
    formula: Literal["inner_diameter", "minimum_wall_thickness"]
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

        outer = float(values["outer_diameter_mm"])
        if self.formula == "minimum_wall_thickness":
            base = outer * 0.08
        else:
            wall = max(float(values["minimum_wall_thickness_mm"]), outer * 0.15)
            base = outer - 2.0 * wall
        return min(max(base, self.minimum), self.maximum)


class WristPinRecipeRecord(RecipeRecord):
    """Recipe record extended with executable, serialized default provenance."""

    declared_defaults: tuple[DeclaredRelationalDefault, ...]

    @model_validator(mode="after")
    def validate_declared_defaults(self) -> WristPinRecipeRecord:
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
                    f"wrist-pin declared defaults require source parameters: {missing!r}"
                )
            pending = deferred
        return resolved


WRIST_PIN_DECLARED_DEFAULTS = (
    DeclaredRelationalDefault(
        parameter="inner_diameter_mm",
        relation=(
            "clamp(outer_diameter_mm - 2 * max(minimum_wall_thickness_mm, "
            "0.15 * outer_diameter_mm), 4.0 mm, 60.0 mm)"
        ),
        rationale=(
            "Hollows the pin with a 15%-of-OD nominal wall while respecting the resolved "
            "minimum wall. This is a mass-reduction rule of thumb, not a bending, contact, "
            "or fatigue derivation."
        ),
        basis="rule_of_thumb",
        formula="inner_diameter",
        dependencies=("minimum_wall_thickness_mm", "outer_diameter_mm"),
        minimum=4.0,
        maximum=60.0,
    ),
    DeclaredRelationalDefault(
        parameter="minimum_wall_thickness_mm",
        relation="clamp(0.08 * outer_diameter_mm, 1.0 mm, 8.0 mm)",
        rationale=(
            "Uses eight percent of pin OD as a preliminary wall floor. It is a recipe "
            "rule of thumb, not a load-, material-, or heat-treatment-specific result."
        ),
        basis="rule_of_thumb",
        formula="minimum_wall_thickness",
        dependencies=("outer_diameter_mm",),
        minimum=1.0,
        maximum=8.0,
    ),
)


class WristPinParameters(FrozenModel):
    """Wrist-pin dimensions with host-side wall and proportion contracts."""

    inner_diameter_mm: float = Field(ge=4.0, le=60.0)
    length_mm: float = Field(ge=15.0, le=160.0)
    minimum_wall_thickness_mm: float = Field(ge=1.0, le=8.0)
    outer_diameter_mm: float = Field(ge=8.0, le=80.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> WristPinParameters:
        wall_thickness = (self.outer_diameter_mm - self.inner_diameter_mm) / 2.0

        if self.inner_diameter_mm >= self.outer_diameter_mm:
            raise ValueError("wrist-pin ID must be smaller than its OD")
        if wall_thickness < self.minimum_wall_thickness_mm:
            raise ValueError("wrist-pin wall is below the required minimum thickness")
        if self.length_mm < self.outer_diameter_mm:
            raise ValueError("wrist-pin length must be at least its outer diameter")
        if self.length_mm > 6.0 * self.outer_diameter_mm:
            raise ValueError("wrist-pin slenderness exceeds the bounded generator domain")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedWristPinRecipe:
    """Immutable recipe record paired with validated wrist-pin parameters."""

    record: RecipeRecord
    parameters: WristPinParameters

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


def wrist_pin_recipe_record() -> WristPinRecipeRecord:
    """Return the deterministic quarantined hollow wrist-pin generator record."""

    return WristPinRecipeRecord(
        recipe_id="rcp-lattice-wrist-pin-hollow-v1",
        display_name="Parametric hollow floating wrist pin",
        compatibility=CompatibilitySignature(
            part_family="wrist_pin",
            interface_kinds=("connecting_rod_bushing", "piston_pin_bore"),
            features=("hollow_bore", "through_pin"),
            processes=("subtractive",),
        ),
        declared_defaults=WRIST_PIN_DECLARED_DEFAULTS,
        parameters=(
            _number_parameter("inner_diameter_mm", 4.0, 60.0),
            _number_parameter("length_mm", 15.0, 160.0),
            _number_parameter("minimum_wall_thickness_mm", 1.0, 8.0),
            _number_parameter("outer_diameter_mm", 8.0, 80.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(WRIST_PIN_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-b3-reciprocating-engine-wrist-pin",
            author="lattice-recipe-library",
            created_at_utc="2026-07-28T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_wrist_pin(values: Mapping[str, Any]) -> ParameterizedWristPinRecipe:
    """Validate a complete wrist-pin selection before any CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("wrist-pin parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("wrist-pin parameters could not be copied") from exc
    record = wrist_pin_recipe_record()
    resolved = record.resolve_declared_defaults(copied)
    independently_validated = record.validate_parameters(resolved)
    parameters = WristPinParameters.model_validate(independently_validated)
    return ParameterizedWristPinRecipe(record=record, parameters=parameters)


__all__ = [
    "WRIST_PIN_DECLARED_DEFAULTS",
    "WRIST_PIN_RECIPE_SOURCE",
    "DeclaredRelationalDefault",
    "ParameterizedWristPinRecipe",
    "WristPinParameters",
    "WristPinRecipeRecord",
    "parameterize_wrist_pin",
    "wrist_pin_recipe_record",
]
