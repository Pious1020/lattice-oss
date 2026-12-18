"""Host-validated parametric generator for a single-cylinder engine head."""

from __future__ import annotations

import math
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


CYLINDER_HEAD_HIGH_LEVEL_PARAMETERS = (
    "combustion_chamber_diameter_mm",
    "combustion_chamber_volume_mm3",
    "head_bolt_circle_diameter_mm",
    "head_bolt_count",
    "head_bolt_hole_diameter_mm",
    "head_height_mm",
    "head_length_mm",
    "head_width_mm",
    "spark_bore_diameter_mm",
    "valve_seat_bore_diameter_mm",
    "valve_spacing_mm",
)
# Both members of each mating pair remain required: their brief-stated
# diameters are the explicit clearance contract and are never recipe-guessed.
CYLINDER_HEAD_INTERFACE_PARAMETERS = (
    "liner_outer_diameter_mm",
    "liner_register_bore_diameter_mm",
    "valve_guide_bore_diameter_mm",
    "valve_stem_diameter_mm",
)


@dataclass(frozen=True, slots=True)
class _DeclaredDefault:
    key: str
    value: float
    minimum: float
    maximum: float
    rationale: str


CYLINDER_HEAD_RECIPE_DEFAULTS = (
    _DeclaredDefault(
        "liner_register_depth_mm",
        3.0,
        1.0,
        8.0,
        "Provides positive liner location without consuming excessive combustion-deck thickness.",
    ),
    _DeclaredDefault(
        "minimum_wall_mm",
        6.0,
        4.0,
        15.0,
        "Sets a conservative machined-head wall and bridge validation floor for this recipe scale.",
    ),
    _DeclaredDefault(
        "valve_seat_depth_mm",
        5.0,
        2.0,
        10.0,
        "Provides replaceable-seat engagement while preserving roof material in the reference envelope.",
    ),
)


CYLINDER_HEAD_RECIPE_SOURCE = '''import cadquery as cq
import math


def build(params):
    chamber_radius = params["combustion_chamber_diameter_mm"] / 2.0
    chamber_volume = params["combustion_chamber_volume_mm3"]
    guide_radius = params["valve_guide_bore_diameter_mm"] / 2.0
    head_bolt_circle_radius = params["head_bolt_circle_diameter_mm"] / 2.0
    head_bolt_count = params["head_bolt_count"]
    head_bolt_hole_radius = params["head_bolt_hole_diameter_mm"] / 2.0
    head_height = params["head_height_mm"]
    head_length = params["head_length_mm"]
    head_width = params["head_width_mm"]
    liner_register_depth = params["liner_register_depth_mm"]
    liner_register_radius = params["liner_register_bore_diameter_mm"] / 2.0
    seat_depth = params["valve_seat_depth_mm"]
    seat_radius = params["valve_seat_bore_diameter_mm"] / 2.0
    spark_radius = params["spark_bore_diameter_mm"] / 2.0
    valve_half_spacing = params["valve_spacing_mm"] / 2.0

    head = cq.Workplane("XY").box(
        head_length,
        head_width,
        head_height,
        centered=(True, True, False),
    )

    liner_register = (
        cq.Workplane("XY", origin=(0.0, 0.0, -0.5))
        .circle(liner_register_radius)
        .extrude(liner_register_depth + 1.0)
    )
    head = head.cut(liner_register)

    chamber_depth = chamber_volume / (math.pi * chamber_radius * chamber_radius)
    chamber_roof = liner_register_depth + chamber_depth
    chamber = (
        cq.Workplane("XY", origin=(0.0, 0.0, liner_register_depth))
        .circle(chamber_radius)
        .extrude(chamber_depth)
    )
    head = head.cut(chamber)

    seat_roof = chamber_roof + seat_depth
    for valve_x in (-valve_half_spacing, valve_half_spacing):
        seat = (
            cq.Workplane("XY", origin=(valve_x, 0.0, chamber_roof - 0.5))
            .circle(seat_radius)
            .extrude(seat_depth + 0.5)
        )
        guide = (
            cq.Workplane("XY", origin=(valve_x, 0.0, seat_roof - 0.5))
            .circle(guide_radius)
            .extrude(head_height - seat_roof + 1.0)
        )
        head = head.cut(seat).cut(guide)

    spark_bore = (
        cq.Workplane("XY", origin=(0.0, 0.0, chamber_roof - 0.5))
        .circle(spark_radius)
        .extrude(head_height - chamber_roof + 1.0)
    )
    head = head.cut(spark_bore)

    for index in range(head_bolt_count):
        angle = math.radians(45.0 + 360.0 * index / head_bolt_count)
        bolt_x = head_bolt_circle_radius * math.cos(angle)
        bolt_y = head_bolt_circle_radius * math.sin(angle)
        bolt_hole = (
            cq.Workplane("XY", origin=(bolt_x, bolt_y, -0.5))
            .circle(head_bolt_hole_radius)
            .extrude(head_height + 1.0)
        )
        head = head.cut(bolt_hole)
    return head
'''


class CylinderHeadParameters(FrozenModel):
    """Complete head dimensions with host-side liner, valve, and bolt contracts."""

    combustion_chamber_diameter_mm: float = Field(ge=40.0, le=150.0)
    combustion_chamber_volume_mm3: float = Field(ge=5_000.0, le=150_000.0)
    head_bolt_circle_diameter_mm: float = Field(ge=70.0, le=190.0)
    head_bolt_count: int = Field(ge=4, le=8)
    head_bolt_hole_diameter_mm: float = Field(ge=6.0, le=16.0)
    head_height_mm: float = Field(ge=40.0, le=140.0)
    head_length_mm: float = Field(ge=90.0, le=260.0)
    head_width_mm: float = Field(ge=80.0, le=220.0)
    liner_outer_diameter_mm: float = Field(ge=50.0, le=160.0)
    liner_register_bore_diameter_mm: float = Field(ge=50.0, le=160.2)
    liner_register_depth_mm: float = Field(default=3.0, ge=1.0, le=8.0)
    minimum_wall_mm: float = Field(default=6.0, ge=4.0, le=15.0)
    spark_bore_diameter_mm: float = Field(ge=8.0, le=20.0)
    valve_guide_bore_diameter_mm: float = Field(ge=5.0, le=18.0)
    valve_seat_bore_diameter_mm: float = Field(ge=14.0, le=50.0)
    valve_seat_depth_mm: float = Field(default=5.0, ge=2.0, le=10.0)
    valve_spacing_mm: float = Field(ge=24.0, le=90.0)
    valve_stem_diameter_mm: float = Field(ge=4.0, le=17.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> CylinderHeadParameters:
        minimum_wall = self.minimum_wall_mm
        chamber_radius = self.combustion_chamber_diameter_mm / 2.0
        register_radius = self.liner_register_bore_diameter_mm / 2.0
        seat_radius = self.valve_seat_bore_diameter_mm / 2.0
        guide_radius = self.valve_guide_bore_diameter_mm / 2.0
        spark_radius = self.spark_bore_diameter_mm / 2.0
        valve_half_spacing = self.valve_spacing_mm / 2.0
        bolt_radius = self.head_bolt_circle_diameter_mm / 2.0
        bolt_hole_radius = self.head_bolt_hole_diameter_mm / 2.0
        chamber_depth = self.combustion_chamber_volume_mm3 / (
            math.pi * chamber_radius * chamber_radius
        )
        chamber_roof = self.liner_register_depth_mm + chamber_depth
        guide_clearance = (
            self.valve_guide_bore_diameter_mm - self.valve_stem_diameter_mm
        )
        liner_clearance = (
            self.liner_register_bore_diameter_mm - self.liner_outer_diameter_mm
        )

        if not 0.01 <= liner_clearance <= 0.20:
            raise ValueError("head register and liner require 0.01 to 0.20 mm clearance")
        if not 0.01 <= guide_clearance <= 0.15:
            raise ValueError("valve guide and stem require 0.01 to 0.15 mm clearance")
        if self.combustion_chamber_diameter_mm > self.liner_outer_diameter_mm:
            raise ValueError("combustion chamber exceeds the liner-supported deck opening")
        if self.liner_register_depth_mm >= chamber_roof:
            raise ValueError("combustion chamber has no positive depth")
        if chamber_roof + self.valve_seat_depth_mm + minimum_wall > self.head_height_mm:
            raise ValueError("chamber and valve seats leave insufficient head roof material")
        if register_radius + minimum_wall > min(self.head_length_mm, self.head_width_mm) / 2.0:
            raise ValueError("liner register leaves insufficient deck-edge material")
        if self.valve_seat_bore_diameter_mm - self.valve_guide_bore_diameter_mm < 4.0:
            raise ValueError("valve seat leaves less than 2 mm radial material around the guide")
        if self.valve_spacing_mm < self.valve_seat_bore_diameter_mm + minimum_wall:
            raise ValueError("valve seats overlap or lack the minimum bridge material")
        if valve_half_spacing + seat_radius > chamber_radius - 1.0:
            raise ValueError("valve seats do not fit inside the combustion chamber roof")
        if valve_half_spacing < seat_radius + spark_radius + minimum_wall:
            raise ValueError("spark bore intersects a valve-seat or wall clearance")
        if bolt_radius - bolt_hole_radius < register_radius + minimum_wall:
            raise ValueError("head-bolt circle intersects the liner register clearance")
        if (
            bolt_radius + bolt_hole_radius + minimum_wall
            > min(self.head_length_mm, self.head_width_mm) / 2.0
        ):
            raise ValueError("head-bolt circle leaves insufficient head-edge material")
        if guide_radius >= seat_radius:
            raise ValueError("valve guide must fit strictly inside its seat bore")
        return self

    @property
    def combustion_chamber_depth_mm(self) -> float:
        radius = self.combustion_chamber_diameter_mm / 2.0
        return self.combustion_chamber_volume_mm3 / (math.pi * radius * radius)

    def runner_parameters(self) -> dict[str, float | int]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedCylinderHeadRecipe:
    """Immutable cylinder-head record paired with host-validated dimensions."""

    record: RecipeRecord
    parameters: CylinderHeadParameters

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
    declaration = next(item for item in CYLINDER_HEAD_RECIPE_DEFAULTS if item.key == key)
    return ParameterSpec(
        key=declaration.key,
        kind="number",
        required=False,
        unit="mm",
        minimum=declaration.minimum,
        maximum=declaration.maximum,
        default=declaration.value,
    )


def cylinder_head_recipe_record() -> RecipeRecord:
    """Return the deterministic quarantined single-cylinder head record."""

    return RecipeRecord(
        recipe_id="rcp-lattice-cylinder-head-single-cylinder-v1",
        display_name="Parametric single-cylinder combustion head",
        compatibility=CompatibilitySignature(
            part_family="cylinder_head",
            interface_kinds=("cylinder_liner", "head_bolt_pattern", "valve_stem"),
            features=(
                "combustion_chamber",
                "deck_face",
                "spark_bore",
                "valve_guide_bores",
                "valve_seat_bores",
            ),
            processes=("subtractive",),
        ),
        parameters=(
            _number_parameter("combustion_chamber_diameter_mm", 40.0, 150.0),
            _number_parameter("combustion_chamber_volume_mm3", 5_000.0, 150_000.0),
            _number_parameter("head_bolt_circle_diameter_mm", 70.0, 190.0),
            ParameterSpec(
                key="head_bolt_count",
                kind="integer",
                required=True,
                minimum=4,
                maximum=8,
            ),
            _number_parameter("head_bolt_hole_diameter_mm", 6.0, 16.0),
            _number_parameter("head_height_mm", 40.0, 140.0),
            _number_parameter("head_length_mm", 90.0, 260.0),
            _number_parameter("head_width_mm", 80.0, 220.0),
            _number_parameter("liner_outer_diameter_mm", 50.0, 160.0),
            _number_parameter("liner_register_bore_diameter_mm", 50.0, 160.2),
            _default_number_parameter("liner_register_depth_mm"),
            _default_number_parameter("minimum_wall_mm"),
            _number_parameter("spark_bore_diameter_mm", 8.0, 20.0),
            _number_parameter("valve_guide_bore_diameter_mm", 5.0, 18.0),
            _number_parameter("valve_seat_bore_diameter_mm", 14.0, 50.0),
            _default_number_parameter("valve_seat_depth_mm"),
            _number_parameter("valve_spacing_mm", 24.0, 90.0),
            _number_parameter("valve_stem_diameter_mm", 4.0, 17.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(CYLINDER_HEAD_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-e-single-cylinder-engine-cylinder-head",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
    )


def parameterize_cylinder_head(
    values: Mapping[str, Any],
) -> ParameterizedCylinderHeadRecipe:
    """Validate a complete cylinder-head selection before any CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("cylinder-head parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("cylinder-head parameters could not be copied") from exc
    record = cylinder_head_recipe_record()
    independently_validated = record.validate_parameters(copied)
    parameters = CylinderHeadParameters.model_validate(independently_validated)
    return ParameterizedCylinderHeadRecipe(record=record, parameters=parameters)


__all__ = [
    "CYLINDER_HEAD_HIGH_LEVEL_PARAMETERS",
    "CYLINDER_HEAD_INTERFACE_PARAMETERS",
    "CYLINDER_HEAD_RECIPE_DEFAULTS",
    "CYLINDER_HEAD_RECIPE_SOURCE",
    "CylinderHeadParameters",
    "ParameterizedCylinderHeadRecipe",
    "cylinder_head_recipe_record",
    "parameterize_cylinder_head",
]
