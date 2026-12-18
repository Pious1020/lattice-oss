"""Host-validated generator for a spur gear with analytical involute teeth."""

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


SPUR_GEAR_RECIPE_SOURCE = """import cadquery as cq
import math


def build(params):
    tooth_count = params["tooth_count"]
    module = params["module_mm"]
    pressure_angle = math.radians(params["pressure_angle_deg"])
    face_width = params["face_width_mm"]
    bore_radius = params["bore_diameter_mm"] / 2.0
    keyway_width = params["keyway_width_mm"]
    keyway_depth = params["keyway_depth_mm"]

    pitch_radius = module * tooth_count / 2.0
    addendum_radius = pitch_radius + module
    root_radius = pitch_radius - 1.25 * module
    base_radius = pitch_radius * math.cos(pressure_angle)
    tooth_half_angle = math.pi / (2.0 * tooth_count)
    pitch_t = math.sqrt((pitch_radius / base_radius) ** 2 - 1.0)
    pitch_involute = pitch_t - math.atan(pitch_t)
    outer_t = math.sqrt((addendum_radius / base_radius) ** 2 - 1.0)

    root_half_angle = tooth_half_angle * 1.35
    gear = cq.Workplane("XY").circle(root_radius).extrude(face_width)
    for tooth_index in range(tooth_count):
        centre_angle = 2.0 * math.pi * tooth_index / tooth_count
        left = []
        right = []
        for step in range(3):
            t = outer_t * step / 2.0
            radius = base_radius * math.sqrt(1.0 + t * t)
            involute = t - math.atan(t)
            flank_angle = tooth_half_angle - (involute - pitch_involute)
            left.append((radius * math.cos(centre_angle + flank_angle), radius * math.sin(centre_angle + flank_angle)))
            right.append((radius * math.cos(centre_angle - flank_angle), radius * math.sin(centre_angle - flank_angle)))
        tooth = [
            (root_radius * math.cos(centre_angle + root_half_angle), root_radius * math.sin(centre_angle + root_half_angle)),
            *left,
            *reversed(right),
            (root_radius * math.cos(centre_angle - root_half_angle), root_radius * math.sin(centre_angle - root_half_angle)),
        ]
        tooth_solid = cq.Workplane("XY").polyline(tooth).close().extrude(face_width)
        gear = gear.union(tooth_solid)

    bore = cq.Workplane("XY").circle(bore_radius).extrude(face_width + 2.0, both=True)
    keyway = (
        cq.Workplane("XY")
        .center(bore_radius, 0.0)
        .rect(keyway_depth * 2.0 + 1.0, keyway_width)
        .extrude(face_width + 2.0, both=True)
    )
    return gear.cut(bore).cut(keyway)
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
    standards_status: Literal["not_standard_based"] = "not_standard_based"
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


class SpurGearRecipeRecord(RecipeRecord):
    """Recipe record extended with executable, serialized default provenance."""

    declared_defaults: tuple[DeclaredRelationalDefault, ...]

    @model_validator(mode="after")
    def validate_declared_defaults(self) -> SpurGearRecipeRecord:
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
                    f"spur-gear declared defaults require source parameters: {missing!r}"
                )
            pending = deferred
        return resolved


SPUR_GEAR_DECLARED_DEFAULTS = (
    DeclaredRelationalDefault(
        parameter="keyway_depth_mm",
        relation="clamp(1.0 * module_mm, 1.0 mm, 12.0 mm)",
        rationale=(
            "Uses one module as a convenient generic keyway-depth proportion. It is a "
            "rule of thumb unrelated to key size selection and does not implement "
            "DIN 6885-1:2021-11 dimensions or tolerances."
        ),
        basis="rule_of_thumb",
        source_parameter="module_mm",
        multiplier=1.0,
        minimum=1.0,
        maximum=12.0,
    ),
    DeclaredRelationalDefault(
        parameter="keyway_width_mm",
        relation="clamp(0.25 * bore_diameter_mm, 2.0 mm, 20.0 mm)",
        rationale=(
            "Uses one quarter of bore diameter as a generic keyway-width proportion. "
            "It is a rule of thumb, not the discrete shaft-diameter sizing and tolerance "
            "contract of DIN 6885-1:2021-11."
        ),
        basis="rule_of_thumb",
        source_parameter="bore_diameter_mm",
        multiplier=0.25,
        minimum=2.0,
        maximum=20.0,
    ),
)


class SpurGearParameters(FrozenModel):
    """DIN-style involute gear dimensions, validated before CAD execution."""

    tooth_count: int = Field(ge=12, le=80)
    module_mm: float = Field(ge=1.0, le=6.0)
    pressure_angle_deg: float = Field(ge=14.5, le=30.0)
    face_width_mm: float = Field(ge=5.0, le=60.0)
    bore_diameter_mm: float = Field(ge=4.0, le=100.0)
    keyway_width_mm: float = Field(ge=2.0, le=20.0)
    keyway_depth_mm: float = Field(ge=1.0, le=12.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> SpurGearParameters:
        pitch_radius = self.module_mm * self.tooth_count / 2.0
        root_radius = pitch_radius - 1.25 * self.module_mm
        base_radius = pitch_radius * math.cos(math.radians(self.pressure_angle_deg))
        if root_radius <= 0.0 or base_radius <= 0.0:
            raise ValueError("module and tooth count produce no positive gear root")
        if self.bore_diameter_mm / 2.0 + self.keyway_depth_mm >= root_radius - self.module_mm:
            raise ValueError("bore and keyway leave less than one module of root rim")
        if self.keyway_width_mm >= self.bore_diameter_mm * 0.8:
            raise ValueError("keyway width is ambiguous relative to the bore")
        if self.face_width_mm < self.module_mm * 3.0:
            raise ValueError("face width must be at least three modules")
        return self

    def runner_parameters(self) -> dict[str, float | int]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedSpurGearRecipe:
    record: RecipeRecord
    parameters: SpurGearParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float | int]:
        return self.parameters.runner_parameters()


def _number_parameter(
    key: str, minimum: float, maximum: float, *, unit: str = "mm"
) -> ParameterSpec:
    return ParameterSpec(
        key=key, kind="number", required=True, unit=unit, minimum=minimum, maximum=maximum
    )


def spur_gear_recipe_record() -> SpurGearRecipeRecord:
    """Return the deterministic quarantined analytical-involute gear record."""

    return SpurGearRecipeRecord(
        recipe_id="rcp-lattice-spur-gear-involute-v1",
        display_name="Parametric involute spur gear",
        compatibility=CompatibilitySignature(
            part_family="spur_gear",
            interface_kinds=("keyway", "shaft_bore"),
            features=("involute_teeth", "keyway", "root_circle"),
            processes=("subtractive",),
        ),
        declared_defaults=SPUR_GEAR_DECLARED_DEFAULTS,
        parameters=(
            _number_parameter("bore_diameter_mm", 4.0, 100.0),
            _number_parameter("face_width_mm", 5.0, 60.0),
            _number_parameter("keyway_depth_mm", 1.0, 12.0),
            _number_parameter("keyway_width_mm", 2.0, 20.0),
            _number_parameter("module_mm", 1.0, 6.0),
            _number_parameter("pressure_angle_deg", 14.5, 30.0, unit="deg"),
            ParameterSpec(key="tooth_count", kind="integer", required=True, minimum=12, maximum=80),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(SPUR_GEAR_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-b3-spur-gear-involute",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_spur_gear(values: Mapping[str, Any]) -> ParameterizedSpurGearRecipe:
    """Validate a complete gear selection without executing recipe source."""

    if not isinstance(values, Mapping):
        raise ValueError("spur-gear parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("spur-gear parameters could not be copied") from exc
    record = spur_gear_recipe_record()
    resolved = record.resolve_declared_defaults(copied)
    independently_validated = record.validate_parameters(resolved)
    parameters = SpurGearParameters.model_validate(independently_validated)
    return ParameterizedSpurGearRecipe(record=record, parameters=parameters)


__all__ = [
    "SPUR_GEAR_DECLARED_DEFAULTS",
    "SPUR_GEAR_RECIPE_SOURCE",
    "DeclaredRelationalDefault",
    "ParameterizedSpurGearRecipe",
    "SpurGearParameters",
    "SpurGearRecipeRecord",
    "spur_gear_recipe_record",
    "parameterize_spur_gear",
]
