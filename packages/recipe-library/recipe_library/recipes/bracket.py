"""Host-validated generator for a filleted L-shaped mounting bracket."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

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


BRACKET_HIGH_LEVEL_PARAMETERS = (
    "bracket_width_mm",
    "hole_spacing_mm",
    "horizontal_leg_length_mm",
    "inside_fillet_radius_mm",
    "mounting_hole_diameter_mm",
    "plate_thickness_mm",
    "vertical_leg_height_mm",
)
BRACKET_INTERFACE_PARAMETERS: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _DeclaredDefault:
    key: str
    value: float
    minimum: float
    maximum: float
    rationale: str


BRACKET_RECIPE_DEFAULTS = (
    _DeclaredDefault(
        "minimum_edge_wall_mm",
        4.0,
        2.0,
        15.0,
        "Sets a conservative mounting-hole edge margin for validation at this recipe scale.",
    ),
)


BRACKET_RECIPE_SOURCE = """import cadquery as cq


def build(params):
    width = params["bracket_width_mm"]
    horizontal_length = params["horizontal_leg_length_mm"]
    vertical_height = params["vertical_leg_height_mm"]
    thickness = params["plate_thickness_mm"]
    hole_radius = params["mounting_hole_diameter_mm"] / 2.0
    hole_spacing = params["hole_spacing_mm"]
    inside_radius = params["inside_fillet_radius_mm"]

    base = cq.Workplane("XY", origin=(0.0, 0.0, thickness / 2.0)).box(
        width, horizontal_length, thickness, centered=(True, False, True)
    )
    upright = cq.Workplane("XY", origin=(0.0, horizontal_length - thickness, 0.0)).box(
        width, thickness, vertical_height, centered=(True, False, False)
    )
    overlap = 0.5
    inner_fillet = (
        cq.Workplane("YZ")
        .center(horizontal_length - thickness - inside_radius + overlap, thickness + inside_radius - overlap)
        .circle(inside_radius)
        .extrude(width / 2.0, both=True)
    )
    bracket = base.union(upright).union(inner_fillet)

    for x_position in (-hole_spacing / 2.0, hole_spacing / 2.0):
        base_hole = (
            cq.Workplane("XY")
            .center(x_position, horizontal_length / 2.0)
            .circle(hole_radius)
            .extrude(thickness + 2.0, both=True)
        )
        upright_hole = (
            cq.Workplane("XZ")
            .center(x_position, vertical_height / 2.0)
            .circle(hole_radius)
            .extrude(thickness + 2.0, both=True)
        )
        bracket = bracket.cut(base_hole).cut(upright_hole)
    return bracket
"""


class BracketParameters(FrozenModel):
    """L-bracket dimensions with host-side overlap, wall and hole contracts."""

    bracket_width_mm: float = Field(ge=40.0, le=160.0)
    horizontal_leg_length_mm: float = Field(ge=35.0, le=140.0)
    inside_fillet_radius_mm: float = Field(ge=2.0, le=30.0)
    minimum_edge_wall_mm: float = Field(default=4.0, ge=2.0, le=15.0)
    mounting_hole_diameter_mm: float = Field(ge=4.0, le=24.0)
    hole_spacing_mm: float = Field(ge=15.0, le=120.0)
    plate_thickness_mm: float = Field(ge=4.0, le=20.0)
    vertical_leg_height_mm: float = Field(ge=40.0, le=180.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> BracketParameters:
        hole_radius = self.mounting_hole_diameter_mm / 2.0
        half_width = self.bracket_width_mm / 2.0
        if self.hole_spacing_mm / 2.0 + hole_radius + self.minimum_edge_wall_mm >= half_width:
            raise ValueError("mounting holes leave no side edge wall")
        if hole_radius + self.minimum_edge_wall_mm >= self.horizontal_leg_length_mm / 2.0:
            raise ValueError("horizontal-leg holes leave no end wall")
        if hole_radius + self.minimum_edge_wall_mm >= self.vertical_leg_height_mm / 2.0:
            raise ValueError("vertical-leg holes leave no end wall")
        if self.inside_fillet_radius_mm + self.plate_thickness_mm >= self.horizontal_leg_length_mm:
            raise ValueError("inside fillet does not fit within the horizontal leg")
        if self.inside_fillet_radius_mm + self.plate_thickness_mm >= self.vertical_leg_height_mm:
            raise ValueError("inside fillet does not fit within the vertical leg")
        if self.plate_thickness_mm < 2.0:
            raise ValueError("plate overlap must remain positive")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedBracketRecipe:
    record: RecipeRecord
    parameters: BracketParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float]:
        return self.parameters.runner_parameters()


def _number_parameter(key: str, minimum: float, maximum: float) -> ParameterSpec:
    return ParameterSpec(
        key=key, kind="number", required=True, unit="mm", minimum=minimum, maximum=maximum
    )


def _default_number_parameter(key: str) -> ParameterSpec:
    declaration = next(item for item in BRACKET_RECIPE_DEFAULTS if item.key == key)
    return ParameterSpec(
        key=declaration.key,
        kind="number",
        required=False,
        unit="mm",
        minimum=declaration.minimum,
        maximum=declaration.maximum,
        default=declaration.value,
    )


def bracket_recipe_record() -> RecipeRecord:
    return RecipeRecord(
        recipe_id="rcp-lattice-bracket-l-fillet-v1",
        display_name="Parametric filleted L-shaped mounting bracket",
        compatibility=CompatibilitySignature(
            part_family="bracket",
            interface_kinds=("mounting_holes",),
            features=("inside_fillet", "two_hole_patterns", "vertical_and_horizontal_legs"),
            processes=("bent_sheet", "subtractive"),
        ),
        parameters=(
            _number_parameter("bracket_width_mm", 40.0, 160.0),
            _number_parameter("hole_spacing_mm", 15.0, 120.0),
            _number_parameter("horizontal_leg_length_mm", 35.0, 140.0),
            _number_parameter("inside_fillet_radius_mm", 2.0, 30.0),
            _default_number_parameter("minimum_edge_wall_mm"),
            _number_parameter("mounting_hole_diameter_mm", 4.0, 24.0),
            _number_parameter("plate_thickness_mm", 4.0, 20.0),
            _number_parameter("vertical_leg_height_mm", 40.0, 180.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(BRACKET_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-b3-l-shaped-mounting-bracket",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
    )


def parameterize_bracket(values: Mapping[str, Any]) -> ParameterizedBracketRecipe:
    if not isinstance(values, Mapping):
        raise ValueError("bracket parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("bracket parameters could not be copied") from exc
    record = bracket_recipe_record()
    independently_validated = record.validate_parameters(copied)
    parameters = BracketParameters.model_validate(independently_validated)
    return ParameterizedBracketRecipe(record=record, parameters=parameters)


__all__ = [
    "BRACKET_HIGH_LEVEL_PARAMETERS",
    "BRACKET_INTERFACE_PARAMETERS",
    "BRACKET_RECIPE_DEFAULTS",
    "BRACKET_RECIPE_SOURCE",
    "BracketParameters",
    "ParameterizedBracketRecipe",
    "bracket_recipe_record",
    "parameterize_bracket",
]
