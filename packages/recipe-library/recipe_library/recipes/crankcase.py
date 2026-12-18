"""Host-validated parametric generator for a single-cylinder engine crankcase."""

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


CRANKCASE_HIGH_LEVEL_PARAMETERS = (
    "case_height_mm",
    "case_length_mm",
    "case_width_mm",
    "head_bolt_circle_diameter_mm",
    "head_bolt_count",
    "head_bolt_hole_diameter_mm",
    "rod_swing_radius_mm",
    "throw_offset_mm",
)
# Both members of each mating pair remain required: their brief-stated
# diameters are the explicit clearance contract and are never recipe-guessed.
CRANKCASE_INTERFACE_PARAMETERS = (
    "liner_outer_diameter_mm",
    "liner_register_bore_diameter_mm",
    "main_bore_diameter_mm",
    "main_journal_diameter_mm",
)


@dataclass(frozen=True, slots=True)
class _DeclaredDefault:
    key: str
    value: float
    minimum: float
    maximum: float
    rationale: str


CRANKCASE_RECIPE_DEFAULTS = (
    _DeclaredDefault(
        "deck_thickness_mm",
        15.0,
        8.0,
        30.0,
        "Provides a robust machined deck for head sealing without consuming excessive case height.",
    ),
    _DeclaredDefault(
        "main_bearing_wall_thickness_mm",
        15.0,
        8.0,
        30.0,
        "Provides stock around the transverse main bore for a rigid bearing support.",
    ),
    _DeclaredDefault(
        "main_bore_axis_height_mm",
        80.0,
        25.0,
        160.0,
        "Places the shaft above a practical sump while retaining deck-side clearance in the reference envelope.",
    ),
    _DeclaredDefault(
        "minimum_case_wall_mm",
        6.0,
        4.0,
        15.0,
        "Sets a conservative cast-and-machined case wall validation floor for this recipe scale.",
    ),
    _DeclaredDefault(
        "mounting_foot_extension_mm",
        15.0,
        8.0,
        35.0,
        "Provides a stable mounting flange beyond each side wall while limiting envelope growth.",
    ),
    _DeclaredDefault(
        "mounting_foot_height_mm",
        10.0,
        6.0,
        25.0,
        "Provides machinable base stock without encroaching on the reference main-bore envelope.",
    ),
    _DeclaredDefault(
        "side_wall_thickness_mm",
        10.0,
        5.0,
        20.0,
        "Provides cavity enclosure stiffness and machining stock at the recipe's reference scale.",
    ),
    _DeclaredDefault(
        "sump_floor_thickness_mm",
        10.0,
        5.0,
        25.0,
        "Provides sealing and machining stock below the crankcase cavity.",
    ),
)


CRANKCASE_RECIPE_SOURCE = '''import cadquery as cq
import math


def build(params):
    case_height = params["case_height_mm"]
    case_length = params["case_length_mm"]
    case_width = params["case_width_mm"]
    deck_thickness = params["deck_thickness_mm"]
    foot_extension = params["mounting_foot_extension_mm"]
    foot_height = params["mounting_foot_height_mm"]
    head_bolt_circle_radius = params["head_bolt_circle_diameter_mm"] / 2.0
    head_bolt_count = params["head_bolt_count"]
    head_bolt_hole_radius = params["head_bolt_hole_diameter_mm"] / 2.0
    liner_register_radius = params["liner_register_bore_diameter_mm"] / 2.0
    main_axis_height = params["main_bore_axis_height_mm"]
    main_bearing_wall = params["main_bearing_wall_thickness_mm"]
    main_bore_radius = params["main_bore_diameter_mm"] / 2.0
    side_wall = params["side_wall_thickness_mm"]
    sump_floor = params["sump_floor_thickness_mm"]

    crankcase = cq.Workplane("XY").box(
        case_length,
        case_width,
        case_height,
        centered=(True, True, False),
    )

    cavity_length = case_length - 2.0 * main_bearing_wall
    cavity_width = case_width - 2.0 * side_wall
    cavity_height = case_height - deck_thickness - sump_floor
    cavity = (
        cq.Workplane("XY", origin=(0.0, 0.0, sump_floor))
        .box(
            cavity_length,
            cavity_width,
            cavity_height,
            centered=(True, True, False),
        )
    )
    crankcase = crankcase.cut(cavity)

    main_bore = (
        cq.Workplane(
            "YZ",
            origin=(-case_length / 2.0 - 0.5, 0.0, main_axis_height),
        )
        .circle(main_bore_radius)
        .extrude(case_length + 1.0)
    )
    crankcase = crankcase.cut(main_bore)

    liner_opening = (
        cq.Workplane(
            "XY",
            origin=(0.0, 0.0, case_height - deck_thickness - 0.5),
        )
        .circle(liner_register_radius)
        .extrude(deck_thickness + 1.0)
    )
    crankcase = crankcase.cut(liner_opening)

    bolt_hole_bottom = case_height - deck_thickness + 2.0
    for index in range(head_bolt_count):
        angle = math.radians(45.0 + 360.0 * index / head_bolt_count)
        bolt_x = head_bolt_circle_radius * math.cos(angle)
        bolt_y = head_bolt_circle_radius * math.sin(angle)
        bolt_hole = (
            cq.Workplane("XY", origin=(bolt_x, bolt_y, bolt_hole_bottom))
            .circle(head_bolt_hole_radius)
            .extrude(deck_thickness)
        )
        crankcase = crankcase.cut(bolt_hole)

    foot_width = foot_extension + 1.0
    foot_center_y = case_width / 2.0 + foot_extension / 2.0 - 0.5
    left_foot = (
        cq.Workplane("XY")
        .center(0.0, -foot_center_y)
        .box(
            case_length,
            foot_width,
            foot_height,
            centered=(True, True, False),
        )
    )
    right_foot = (
        cq.Workplane("XY")
        .center(0.0, foot_center_y)
        .box(
            case_length,
            foot_width,
            foot_height,
            centered=(True, True, False),
        )
    )
    return crankcase.union(left_foot).union(right_foot)
'''


class CrankcaseParameters(FrozenModel):
    """Complete crankcase dimensions with host-side mating and clearance contracts."""

    case_height_mm: float = Field(ge=80.0, le=240.0)
    case_length_mm: float = Field(ge=100.0, le=280.0)
    case_width_mm: float = Field(ge=80.0, le=220.0)
    deck_thickness_mm: float = Field(default=15.0, ge=8.0, le=30.0)
    head_bolt_circle_diameter_mm: float = Field(ge=70.0, le=190.0)
    head_bolt_count: int = Field(ge=4, le=8)
    head_bolt_hole_diameter_mm: float = Field(ge=6.0, le=16.0)
    liner_outer_diameter_mm: float = Field(ge=50.0, le=160.0)
    liner_register_bore_diameter_mm: float = Field(ge=50.0, le=160.2)
    main_bearing_wall_thickness_mm: float = Field(default=15.0, ge=8.0, le=30.0)
    main_bore_axis_height_mm: float = Field(default=80.0, ge=25.0, le=160.0)
    main_bore_diameter_mm: float = Field(ge=20.0, le=100.2)
    main_journal_diameter_mm: float = Field(ge=15.0, le=100.0)
    minimum_case_wall_mm: float = Field(default=6.0, ge=4.0, le=15.0)
    mounting_foot_extension_mm: float = Field(default=15.0, ge=8.0, le=35.0)
    mounting_foot_height_mm: float = Field(default=10.0, ge=6.0, le=25.0)
    rod_swing_radius_mm: float = Field(ge=10.0, le=60.0)
    side_wall_thickness_mm: float = Field(default=10.0, ge=5.0, le=20.0)
    sump_floor_thickness_mm: float = Field(default=10.0, ge=5.0, le=25.0)
    throw_offset_mm: float = Field(ge=5.0, le=75.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> CrankcaseParameters:
        minimum_wall = self.minimum_case_wall_mm
        main_bore_radius = self.main_bore_diameter_mm / 2.0
        register_radius = self.liner_register_bore_diameter_mm / 2.0
        bolt_radius = self.head_bolt_circle_diameter_mm / 2.0
        bolt_hole_radius = self.head_bolt_hole_diameter_mm / 2.0
        deck_underside = self.case_height_mm - self.deck_thickness_mm
        cavity_half_length = (
            self.case_length_mm - 2.0 * self.main_bearing_wall_thickness_mm
        ) / 2.0
        cavity_half_width = (
            self.case_width_mm - 2.0 * self.side_wall_thickness_mm
        ) / 2.0
        rotating_radius = self.throw_offset_mm + self.rod_swing_radius_mm
        main_fit_clearance = (
            self.main_bore_diameter_mm - self.main_journal_diameter_mm
        )
        liner_fit_clearance = (
            self.liner_register_bore_diameter_mm - self.liner_outer_diameter_mm
        )

        if not 0.01 <= main_fit_clearance <= 0.15:
            raise ValueError("main bore and journal require 0.01 to 0.15 mm diametral clearance")
        if not 0.01 <= liner_fit_clearance <= 0.20:
            raise ValueError("liner register and liner require 0.01 to 0.20 mm diametral clearance")
        if self.main_bearing_wall_thickness_mm < minimum_wall:
            raise ValueError("main-bearing end walls are below the minimum case wall")
        if self.side_wall_thickness_mm < minimum_wall:
            raise ValueError("case side walls are below the minimum case wall")
        if self.sump_floor_thickness_mm < minimum_wall:
            raise ValueError("sump floor is below the minimum case wall")
        if self.deck_thickness_mm < minimum_wall:
            raise ValueError("cylinder deck is below the minimum case wall")
        if cavity_half_length <= register_radius + minimum_wall:
            raise ValueError("liner register does not fit between the main-bearing walls")
        if cavity_half_width <= register_radius + minimum_wall:
            raise ValueError("liner register does not fit between the case side walls")
        if self.case_width_mm / 2.0 - main_bore_radius < minimum_wall:
            raise ValueError("main bore leaves insufficient material at the case sides")
        if (
            self.main_bore_axis_height_mm - main_bore_radius
            < self.sump_floor_thickness_mm + minimum_wall
        ):
            raise ValueError("main bore leaves insufficient material above the sump floor")
        if (
            deck_underside - self.main_bore_axis_height_mm - main_bore_radius
            < minimum_wall
        ):
            raise ValueError("main bore leaves insufficient material below the cylinder deck")
        if (
            self.main_bore_axis_height_mm - self.sump_floor_thickness_mm
            < rotating_radius + minimum_wall
        ):
            raise ValueError("sump does not clear the crank throw plus connecting-rod swing")
        if (
            deck_underside - self.main_bore_axis_height_mm
            < rotating_radius + minimum_wall
        ):
            raise ValueError("cylinder deck does not clear the crank throw plus rod swing")
        if bolt_radius - bolt_hole_radius < register_radius + minimum_wall:
            raise ValueError("head-bolt circle intersects the liner register clearance")
        if (
            bolt_radius + bolt_hole_radius + minimum_wall
            > min(self.case_length_mm, self.case_width_mm) / 2.0
        ):
            raise ValueError("head-bolt circle leaves insufficient case-edge material")
        if self.mounting_foot_height_mm > self.main_bore_axis_height_mm - main_bore_radius:
            raise ValueError("mounting feet rise into the main-bearing bore envelope")
        return self

    def runner_parameters(self) -> dict[str, float | int]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedCrankcaseRecipe:
    """Immutable crankcase record paired with host-validated dimensions."""

    record: RecipeRecord
    parameters: CrankcaseParameters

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


def _default_number_parameter(key: str) -> ParameterSpec:
    declaration = next(item for item in CRANKCASE_RECIPE_DEFAULTS if item.key == key)
    return ParameterSpec(
        key=declaration.key,
        kind="number",
        required=False,
        unit="mm",
        minimum=declaration.minimum,
        maximum=declaration.maximum,
        default=declaration.value,
    )


def crankcase_recipe_record() -> RecipeRecord:
    """Return the deterministic quarantined single-cylinder crankcase record."""

    return RecipeRecord(
        recipe_id="rcp-lattice-crankcase-single-cylinder-v1",
        display_name="Parametric single-cylinder engine crankcase",
        compatibility=CompatibilitySignature(
            part_family="crankcase",
            interface_kinds=("cylinder_liner", "head_bolt_pattern", "main_bearing"),
            features=(
                "coaxial_main_bores",
                "cylinder_deck",
                "mounting_feet",
                "sump_cavity",
            ),
            processes=("subtractive",),
        ),
        parameters=(
            _number_parameter("case_height_mm", 80.0, 240.0),
            _number_parameter("case_length_mm", 100.0, 280.0),
            _number_parameter("case_width_mm", 80.0, 220.0),
            _default_number_parameter("deck_thickness_mm"),
            _number_parameter("head_bolt_circle_diameter_mm", 70.0, 190.0),
            ParameterSpec(
                key="head_bolt_count",
                kind="integer",
                required=True,
                minimum=4,
                maximum=8,
            ),
            _number_parameter("head_bolt_hole_diameter_mm", 6.0, 16.0),
            _number_parameter("liner_outer_diameter_mm", 50.0, 160.0),
            _number_parameter("liner_register_bore_diameter_mm", 50.0, 160.2),
            _default_number_parameter("main_bearing_wall_thickness_mm"),
            _default_number_parameter("main_bore_axis_height_mm"),
            _number_parameter("main_bore_diameter_mm", 20.0, 100.2),
            _number_parameter("main_journal_diameter_mm", 15.0, 100.0),
            _default_number_parameter("minimum_case_wall_mm"),
            _default_number_parameter("mounting_foot_extension_mm"),
            _default_number_parameter("mounting_foot_height_mm"),
            _number_parameter("rod_swing_radius_mm", 10.0, 60.0),
            _default_number_parameter("side_wall_thickness_mm"),
            _default_number_parameter("sump_floor_thickness_mm"),
            _number_parameter("throw_offset_mm", 5.0, 75.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(CRANKCASE_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-e-single-cylinder-engine-crankcase",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
    )


def parameterize_crankcase(values: Mapping[str, Any]) -> ParameterizedCrankcaseRecipe:
    """Validate a complete crankcase selection before any CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("crankcase parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("crankcase parameters could not be copied") from exc
    record = crankcase_recipe_record()
    independently_validated = record.validate_parameters(copied)
    parameters = CrankcaseParameters.model_validate(independently_validated)
    return ParameterizedCrankcaseRecipe(record=record, parameters=parameters)


__all__ = [
    "CRANKCASE_HIGH_LEVEL_PARAMETERS",
    "CRANKCASE_INTERFACE_PARAMETERS",
    "CRANKCASE_RECIPE_DEFAULTS",
    "CRANKCASE_RECIPE_SOURCE",
    "CrankcaseParameters",
    "ParameterizedCrankcaseRecipe",
    "crankcase_recipe_record",
    "parameterize_crankcase",
]
