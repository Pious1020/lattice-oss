"""Host-validated generator for a split main bearing cap."""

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


BEARING_CAP_RECIPE_SOURCE = """import cadquery as cq


def build(params):
    bore_radius = params["bearing_bore_diameter_mm"] / 2.0
    bolt_radius = params["bolt_hole_diameter_mm"] / 2.0
    bolt_pitch = params["bolt_center_distance_mm"]
    bolt_row = params["bolt_row_offset_mm"]
    cap_length = params["cap_length_mm"]
    cap_width = params["cap_width_mm"]
    corner_radius = params["outer_corner_radius_mm"]
    thickness = params["cap_thickness_mm"]

    cap = (
        cq.Workplane("XY")
        .box(cap_length, cap_width, thickness, centered=(True, False, False))
        .edges("|Z")
        .fillet(corner_radius)
    )
    bearing_bore = (
        cq.Workplane("XY")
        .circle(bore_radius)
        .extrude(thickness + 2.0, both=True)
    )
    cap = cap.cut(bearing_bore)
    for x_position in (-bolt_pitch / 2.0, bolt_pitch / 2.0):
        bolt_hole = (
            cq.Workplane("XY")
            .center(x_position, bolt_row)
            .circle(bolt_radius)
            .extrude(thickness + 2.0, both=True)
        )
        cap = cap.cut(bolt_hole)
    return cap
"""


class DeclaredRelationalDefault(FrozenModel):
    """Reviewable relation used only when a brief omits a recipe parameter."""

    parameter: str
    relation: str
    rationale: str
    basis: Literal["geometric_relation", "rule_of_thumb"]
    source_parameter: str
    multiplier: float
    minimum: float
    maximum: float
    unit: Literal["mm"] = "mm"

    @model_validator(mode="after")
    def validate_contract(self) -> DeclaredRelationalDefault:
        if self.minimum > self.maximum:
            raise ValueError("declared-default minimum exceeds maximum")
        return self

    def evaluate(self, values: Mapping[str, Any]) -> float:
        """Evaluate and clamp the declared relation against its documented bounds."""

        base = float(values[self.source_parameter]) * self.multiplier
        return min(max(base, self.minimum), self.maximum)


class BearingCapRecipeRecord(RecipeRecord):
    """Recipe record extended with executable, serialized default provenance."""

    declared_defaults: tuple[DeclaredRelationalDefault, ...]

    @model_validator(mode="after")
    def validate_declared_defaults(self) -> BearingCapRecipeRecord:
        specs = {spec.key: spec for spec in self.parameters}
        keys = tuple(rule.parameter for rule in self.declared_defaults)
        if keys != tuple(sorted(keys)) or len(keys) != len(set(keys)):
            raise ValueError("declared defaults must have unique keys in sorted order")
        for rule in self.declared_defaults:
            if rule.parameter not in specs:
                raise ValueError("declared default names an unknown recipe parameter")
            if rule.source_parameter not in specs:
                raise ValueError("declared default source is not a recipe parameter")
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
                if rule.source_parameter not in resolved:
                    deferred.append(rule)
                    continue
                resolved[rule.parameter] = rule.evaluate(resolved)
                made_progress = True
            if not made_progress:
                missing = sorted(
                    {
                        rule.source_parameter
                        for rule in deferred
                        if rule.source_parameter not in resolved
                    }
                )
                raise ValueError(
                    f"bearing-cap declared defaults require source parameters: {missing!r}"
                )
            pending = deferred
        return resolved


BEARING_CAP_DECLARED_DEFAULTS = (
    DeclaredRelationalDefault(
        parameter="bolt_row_offset_mm",
        relation="clamp(0.5 * cap_width_mm, 20.0 mm, 100.0 mm)",
        rationale=(
            "Centers the bolt row between the split face and rear wall; this is a "
            "geometric centering relation for this cap coordinate system."
        ),
        basis="geometric_relation",
        source_parameter="cap_width_mm",
        multiplier=0.5,
        minimum=20.0,
        maximum=100.0,
    ),
    DeclaredRelationalDefault(
        parameter="minimum_wall_mm",
        relation="clamp((1 / 3) * bolt_hole_diameter_mm, 2.0 mm, 12.0 mm)",
        rationale=(
            "Uses one third of bolt-hole diameter as a preliminary wall allowance; "
            "it is an explicit shop rule of thumb, not a strength derivation."
        ),
        basis="rule_of_thumb",
        source_parameter="bolt_hole_diameter_mm",
        multiplier=1.0 / 3.0,
        minimum=2.0,
        maximum=12.0,
    ),
    DeclaredRelationalDefault(
        parameter="outer_corner_radius_mm",
        relation="clamp(2.0 * minimum_wall_mm, 1.0 mm, 12.0 mm)",
        rationale=(
            "Uses twice the resolved minimum wall for a proportionate outer fillet; "
            "it is a recipe styling and machining rule of thumb."
        ),
        basis="rule_of_thumb",
        source_parameter="minimum_wall_mm",
        multiplier=2.0,
        minimum=1.0,
        maximum=12.0,
    ),
)


class BearingCapParameters(FrozenModel):
    """Split-cap dimensions with host-side wall and clearance contracts."""

    bearing_bore_diameter_mm: float = Field(ge=30.0, le=100.0)
    bolt_center_distance_mm: float = Field(ge=50.0, le=160.0)
    bolt_hole_diameter_mm: float = Field(ge=6.0, le=24.0)
    bolt_row_offset_mm: float = Field(ge=20.0, le=100.0)
    cap_length_mm: float = Field(ge=70.0, le=220.0)
    cap_thickness_mm: float = Field(ge=10.0, le=45.0)
    cap_width_mm: float = Field(ge=45.0, le=140.0)
    minimum_wall_mm: float = Field(ge=2.0, le=12.0)
    outer_corner_radius_mm: float = Field(ge=1.0, le=12.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> BearingCapParameters:
        bore_radius = self.bearing_bore_diameter_mm / 2.0
        bolt_radius = self.bolt_hole_diameter_mm / 2.0
        half_length = self.cap_length_mm / 2.0
        bolt_x = self.bolt_center_distance_mm / 2.0
        bolt_distance = math.hypot(bolt_x, self.bolt_row_offset_mm)
        if bore_radius + self.minimum_wall_mm >= self.cap_width_mm:
            raise ValueError("bearing bore leaves no rear cap wall")
        if bolt_x + bolt_radius + self.minimum_wall_mm >= half_length:
            raise ValueError("bolt holes leave no side wall")
        if bolt_distance - bolt_radius <= bore_radius + self.minimum_wall_mm:
            raise ValueError("bolt holes violate the bearing-bore clearance wall")
        if self.bolt_row_offset_mm + bolt_radius + self.minimum_wall_mm >= self.cap_width_mm:
            raise ValueError("bolt holes leave no rear cap wall")
        if (
            self.outer_corner_radius_mm
            >= min(half_length, self.cap_width_mm) - self.minimum_wall_mm
        ):
            raise ValueError("outer corner radius consumes the cap wall")
        if self.cap_thickness_mm < self.minimum_wall_mm * 2.0:
            raise ValueError("cap thickness is below the two-sided minimum wall")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedBearingCapRecipe:
    record: RecipeRecord
    parameters: BearingCapParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float]:
        return self.parameters.runner_parameters()


def _number_parameter(key: str, minimum: float, maximum: float) -> ParameterSpec:
    return ParameterSpec(
        key=key, kind="number", required=True, unit="mm", minimum=minimum, maximum=maximum
    )


def bearing_cap_recipe_record() -> BearingCapRecipeRecord:
    """Return the deterministic quarantined split-bearing-cap record."""

    return BearingCapRecipeRecord(
        recipe_id="rcp-lattice-bearing-cap-split-v1",
        display_name="Parametric split main bearing cap",
        compatibility=CompatibilitySignature(
            part_family="bearing_cap",
            interface_kinds=("bearing_bore", "fastener_holes", "split_mating_face"),
            features=("filleted_outer_corners", "semicircular_bearing_bore", "two_bolt_holes"),
            processes=("subtractive",),
        ),
        declared_defaults=BEARING_CAP_DECLARED_DEFAULTS,
        parameters=(
            _number_parameter("bearing_bore_diameter_mm", 30.0, 100.0),
            _number_parameter("bolt_center_distance_mm", 50.0, 160.0),
            _number_parameter("bolt_hole_diameter_mm", 6.0, 24.0),
            _number_parameter("bolt_row_offset_mm", 20.0, 100.0),
            _number_parameter("cap_length_mm", 70.0, 220.0),
            _number_parameter("cap_thickness_mm", 10.0, 45.0),
            _number_parameter("cap_width_mm", 45.0, 140.0),
            _number_parameter("minimum_wall_mm", 2.0, 12.0),
            _number_parameter("outer_corner_radius_mm", 1.0, 12.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(BEARING_CAP_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-b3-split-main-bearing-cap",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_bearing_cap(values: Mapping[str, Any]) -> ParameterizedBearingCapRecipe:
    """Validate a complete split-bearing-cap selection before CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("bearing-cap parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("bearing-cap parameters could not be copied") from exc
    record = bearing_cap_recipe_record()
    resolved = record.resolve_declared_defaults(copied)
    independently_validated = record.validate_parameters(resolved)
    parameters = BearingCapParameters.model_validate(independently_validated)
    return ParameterizedBearingCapRecipe(record=record, parameters=parameters)


__all__ = [
    "BEARING_CAP_DECLARED_DEFAULTS",
    "BEARING_CAP_RECIPE_SOURCE",
    "BearingCapParameters",
    "BearingCapRecipeRecord",
    "DeclaredRelationalDefault",
    "ParameterizedBearingCapRecipe",
    "bearing_cap_recipe_record",
    "parameterize_bearing_cap",
]
