"""Host-validated generator for an inertia-sized engine flywheel."""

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


FLYWHEEL_RECIPE_SOURCE = """import cadquery as cq
import math


def build(params):
    bore_radius = params["bore_diameter_mm"] / 2.0
    hub_radius = params["hub_outer_diameter_mm"] / 2.0
    outer_radius = params["outer_diameter_mm"] / 2.0
    width = params["width_mm"]
    web_thickness = params["web_thickness_mm"]
    density = params["material_density_kg_m3"]
    required_inertia = params["required_inertia_kg_m2"]
    keyway_width = params["keyway_width_mm"]
    keyway_depth = params["keyway_depth_mm"]

    target = 2.0 * required_inertia / (density * math.pi * 1.0e-15)
    rim_inner_radius = (
        (target - width * outer_radius**4 - (width - web_thickness) * hub_radius**4 + width * bore_radius**4)
        / (web_thickness - width)
    ) ** 0.25
    hub = cq.Workplane("XY").circle(hub_radius).circle(bore_radius).extrude(width)
    web = (
        cq.Workplane("XY", origin=(0.0, 0.0, (width - web_thickness) / 2.0))
        .circle(rim_inner_radius)
        .circle(hub_radius)
        .extrude(web_thickness)
    )
    rim = cq.Workplane("XY").circle(outer_radius).circle(rim_inner_radius).extrude(width)
    flywheel = hub.union(web).union(rim)
    keyway = (
        cq.Workplane("XY", origin=(bore_radius - keyway_depth, -keyway_width / 2.0, 0.0))
        .rect(keyway_depth * 2.0, keyway_width)
        .extrude(width + 1.0)
    )
    return flywheel.cut(keyway)
"""


def _rim_inner_radius_mm(
    bore_diameter_mm: float,
    hub_outer_diameter_mm: float,
    material_density_kg_m3: float,
    outer_diameter_mm: float,
    required_inertia_kg_m2: float,
    web_thickness_mm: float,
    width_mm: float,
) -> float:
    """Solve the annular-rim radius from the exact axial inertia expression."""

    bore_radius = bore_diameter_mm / 2.0
    hub_radius = hub_outer_diameter_mm / 2.0
    outer_radius = outer_diameter_mm / 2.0
    target = 2.0 * required_inertia_kg_m2 / (material_density_kg_m3 * math.pi * 1.0e-15)
    fourth_power = (
        target
        - width_mm * outer_radius**4
        - (width_mm - web_thickness_mm) * hub_radius**4
        + width_mm * bore_radius**4
    ) / (web_thickness_mm - width_mm)
    return fourth_power**0.25 if fourth_power > 0.0 else 0.0


class FlywheelParameters(FrozenModel):
    """Flywheel envelope, material, and required polar inertia about its bore axis."""

    bore_diameter_mm: float = Field(ge=10.0, le=100.0)
    hub_outer_diameter_mm: float = Field(ge=25.0, le=180.0)
    keyway_depth_mm: float = Field(ge=1.0, le=12.0)
    keyway_width_mm: float = Field(ge=2.0, le=20.0)
    material_density_kg_m3: float = Field(ge=2_500.0, le=9_000.0)
    outer_diameter_mm: float = Field(ge=100.0, le=800.0)
    required_inertia_kg_m2: float = Field(ge=0.001, le=5.0)
    web_thickness_mm: float = Field(ge=3.0, le=40.0)
    width_mm: float = Field(ge=8.0, le=100.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> FlywheelParameters:
        if self.bore_diameter_mm >= self.hub_outer_diameter_mm - 8.0:
            raise ValueError("hub leaves less than 4 mm radial wall around its bore")
        if self.hub_outer_diameter_mm >= self.outer_diameter_mm - 20.0:
            raise ValueError("hub leaves no meaningful web and rim span")
        if self.web_thickness_mm >= self.width_mm:
            raise ValueError("web thickness must be less than the full rim width")
        if self.keyway_width_mm >= self.bore_diameter_mm * 0.7:
            raise ValueError("keyway is too wide for the output bore")
        if self.keyway_depth_mm >= self.bore_diameter_mm / 2.0:
            raise ValueError("keyway reaches the flywheel axis")
        rim_inner_radius = _rim_inner_radius_mm(
            self.bore_diameter_mm,
            self.hub_outer_diameter_mm,
            self.material_density_kg_m3,
            self.outer_diameter_mm,
            self.required_inertia_kg_m2,
            self.web_thickness_mm,
            self.width_mm,
        )
        if rim_inner_radius <= self.hub_outer_diameter_mm / 2.0 + 3.0:
            raise ValueError("required inertia leaves no web between hub and rim")
        if rim_inner_radius >= self.outer_diameter_mm / 2.0 - 3.0:
            raise ValueError("required inertia leaves less than 3 mm radial rim thickness")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedFlywheelRecipe:
    record: RecipeRecord
    parameters: FlywheelParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float]:
        return self.parameters.runner_parameters()


def _number_parameter(
    key: str, minimum: float, maximum: float, *, unit: str = "mm"
) -> ParameterSpec:
    return ParameterSpec(
        key=key, kind="number", required=True, unit=unit, minimum=minimum, maximum=maximum
    )


def flywheel_recipe_record() -> RecipeRecord:
    """Return the quarantined inertia-derived flywheel record."""

    return RecipeRecord(
        recipe_id="rcp-lattice-engine-flywheel-v1",
        display_name="Parametric inertia-sized engine flywheel",
        compatibility=CompatibilitySignature(
            part_family="flywheel",
            interface_kinds=("crankshaft_output",),
            features=("annular_rim", "inertia_sized_web", "keyed_hub"),
            processes=("casting", "subtractive"),
        ),
        parameters=(
            _number_parameter("bore_diameter_mm", 10.0, 100.0),
            _number_parameter("hub_outer_diameter_mm", 25.0, 180.0),
            _number_parameter("keyway_depth_mm", 1.0, 12.0),
            _number_parameter("keyway_width_mm", 2.0, 20.0),
            _number_parameter("material_density_kg_m3", 2_500.0, 9_000.0, unit="kg_m3"),
            _number_parameter("outer_diameter_mm", 100.0, 800.0),
            _number_parameter("required_inertia_kg_m2", 0.001, 5.0, unit="kg_m2"),
            _number_parameter("web_thickness_mm", 3.0, 40.0),
            _number_parameter("width_mm", 8.0, 100.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(FLYWHEEL_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-engine-inertia-sized-flywheel",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_flywheel(values: Mapping[str, Any]) -> ParameterizedFlywheelRecipe:
    """Validate a complete flywheel selection before CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("flywheel parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("flywheel parameters could not be copied") from exc
    record = flywheel_recipe_record()
    parameters = FlywheelParameters.model_validate(record.validate_parameters(copied))
    return ParameterizedFlywheelRecipe(record=record, parameters=parameters)


__all__ = [
    "FLYWHEEL_RECIPE_SOURCE",
    "FlywheelParameters",
    "ParameterizedFlywheelRecipe",
    "flywheel_recipe_record",
    "parameterize_flywheel",
]
