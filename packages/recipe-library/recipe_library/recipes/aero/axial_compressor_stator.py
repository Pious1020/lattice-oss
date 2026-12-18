"""Host-validated axial-compressor stator with NACA cambered guide vanes."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

from pydantic import Field, model_validator

from ...schema import (
    CompatibilitySignature,
    ExpectedOutput,
    FrozenModel,
    LicenseDecision,
    ParameterSpec,
    Provenance,
    RecipeRecord,
    make_source,
)


AXIAL_COMPRESSOR_STATOR_RECIPE_SOURCE = '''import cadquery as cq
import math


def build(params):
    shaft_radius = params["shaft_clearance_diameter_mm"] / 2.0
    inner_gas_radius = params["inner_gas_path_diameter_mm"] / 2.0
    outer_gas_radius = params["outer_gas_path_diameter_mm"] / 2.0
    casing_radius = params["casing_bore_diameter_mm"] / 2.0
    axial_length = params["stator_axial_length_mm"]
    root_radius = inner_gas_radius - params["vane_root_overlap_mm"]
    tip_radius = outer_gas_radius + params["vane_tip_overlap_mm"]

    inner_shroud = (
        cq.Workplane("XY").circle(inner_gas_radius).circle(shaft_radius).extrude(axial_length / 2.0, both=True)
    )
    outer_shroud = (
        cq.Workplane("XY").circle(casing_radius).circle(outer_gas_radius).extrude(axial_length / 2.0, both=True)
    )
    register = (
        cq.Workplane("XY", origin=(0.0, 0.0, -axial_length / 2.0))
        .circle(casing_radius + params["casing_register_height_mm"])
        .circle(casing_radius)
        .extrude(params["casing_register_axial_length_mm"])
    )
    stator = inner_shroud.union(outer_shroud).union(register)

    section_points = []
    plane_radii = []
    section_count = 3
    chordwise_samples = 4
    for station in range(section_count):
        fraction = station / (section_count - 1)
        target_radius = root_radius + fraction * (tip_radius - root_radius)
        chord = params["root_chord_mm"] + fraction * (
            params["tip_chord_mm"] - params["root_chord_mm"]
        )
        thickness_ratio = params["root_thickness_ratio"] + fraction * (
            params["tip_thickness_ratio"] - params["root_thickness_ratio"]
        )
        stagger = math.radians(
            params["root_stagger_deg"] + fraction * params["tip_twist_deg"]
        )
        cosine = math.cos(stagger)
        sine = math.sin(stagger)
        points = []
        maximum_tangential = 0.0
        for upper in (True, False):
            indices = (
                range(chordwise_samples, -1, -1)
                if upper
                else range(1, chordwise_samples + 1)
            )
            for index in indices:
                x = index / chordwise_samples
                thickness = 5.0 * thickness_ratio * (
                    0.2969 * math.sqrt(x)
                    - 0.1260 * x
                    - 0.3516 * x * x
                    + 0.2843 * x * x * x
                    - 0.1015 * x * x * x * x
                )
                camber_position = params["airfoil_camber_position_ratio"]
                camber_ratio = params["airfoil_camber_ratio"]
                if x < camber_position:
                    camber = camber_ratio / (camber_position * camber_position) * (
                        2.0 * camber_position * x - x * x
                    )
                    slope = 2.0 * camber_ratio / (camber_position * camber_position) * (
                        camber_position - x
                    )
                else:
                    aft = 1.0 - camber_position
                    camber = camber_ratio / (aft * aft) * (
                        (1.0 - 2.0 * camber_position)
                        + 2.0 * camber_position * x
                        - x * x
                    )
                    slope = 2.0 * camber_ratio / (aft * aft) * (camber_position - x)
                theta = math.atan(slope)
                side = 1.0 if upper else -1.0
                axial = (x - 0.5) * chord - side * thickness * chord * math.sin(theta)
                tangential = camber * chord + side * thickness * chord * math.cos(theta)
                rotated_axial = axial * cosine - tangential * sine
                rotated_tangential = axial * sine + tangential * cosine
                points.append((rotated_tangential, rotated_axial))
                maximum_tangential = max(maximum_tangential, abs(rotated_tangential))
        plane_radii.append(math.sqrt(target_radius * target_radius - maximum_tangential * maximum_tangential))
        section_points.append(points)

    vane = (
        cq.Workplane("YZ", origin=(plane_radii[0], 0.0, 0.0))
        .polyline(section_points[0])
        .close()
        .workplane(offset=plane_radii[1] - plane_radii[0])
        .polyline(section_points[1])
        .close()
        .workplane(offset=plane_radii[2] - plane_radii[1])
        .polyline(section_points[2])
        .close()
        .loft(combine=False)
    )
    for index in range(params["vane_count"]):
        placed = vane.rotate(
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 1.0),
            360.0 * index / params["vane_count"],
        )
        stator = stator.union(placed)
    return stator
'''


class AxialCompressorStatorParameters(FrozenModel):
    """Guide-vane row, shroud, register, and gas-path facts checked before CAD."""

    shaft_clearance_diameter_mm: float = Field(ge=10.0, le=100.0)
    inner_gas_path_diameter_mm: float = Field(ge=40.0, le=220.0)
    outer_gas_path_diameter_mm: float = Field(ge=80.0, le=400.0)
    casing_bore_diameter_mm: float = Field(ge=90.0, le=440.0)
    casing_register_height_mm: float = Field(ge=2.0, le=12.0)
    casing_register_axial_length_mm: float = Field(ge=3.0, le=20.0)
    stator_axial_length_mm: float = Field(ge=10.0, le=80.0)
    vane_count: int = Field(ge=6, le=24)
    vane_root_overlap_mm: float = Field(ge=1.0, le=6.0)
    vane_tip_overlap_mm: float = Field(ge=1.0, le=6.0)
    root_chord_mm: float = Field(ge=8.0, le=50.0)
    tip_chord_mm: float = Field(ge=5.0, le=40.0)
    root_thickness_ratio: float = Field(ge=0.08, le=0.20)
    tip_thickness_ratio: float = Field(ge=0.06, le=0.18)
    airfoil_camber_ratio: float = Field(ge=0.0, le=0.08)
    airfoil_camber_position_ratio: float = Field(ge=0.2, le=0.6)
    root_stagger_deg: float = Field(ge=-60.0, le=60.0)
    tip_twist_deg: float = Field(ge=-45.0, le=45.0)
    stage_outer_envelope_mm: float = Field(ge=100.0, le=480.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> AxialCompressorStatorParameters:
        shaft_radius = self.shaft_clearance_diameter_mm / 2.0
        inner_gas_radius = self.inner_gas_path_diameter_mm / 2.0
        outer_gas_radius = self.outer_gas_path_diameter_mm / 2.0
        casing_radius = self.casing_bore_diameter_mm / 2.0
        root_radius = inner_gas_radius - self.vane_root_overlap_mm
        tip_radius = outer_gas_radius + self.vane_tip_overlap_mm
        root_pitch = 2.0 * math.pi * root_radius / self.vane_count
        tip_pitch = 2.0 * math.pi * tip_radius / self.vane_count
        if shaft_radius + 3.0 >= inner_gas_radius:
            raise ValueError("shaft clearance leaves less than 3 mm of inner shroud")
        if not inner_gas_radius < outer_gas_radius < casing_radius:
            raise ValueError("gas path and casing diameters must be strictly nested")
        if self.tip_chord_mm > self.root_chord_mm:
            raise ValueError("compressor stator chord must not increase toward the tip")
        if self.tip_thickness_ratio > self.root_thickness_ratio:
            raise ValueError("stator thickness ratio must not increase toward the tip")
        if max(self.root_chord_mm, self.stator_axial_length_mm) > self.stator_axial_length_mm:
            raise ValueError("root chord exceeds the stator axial envelope")
        if 2.0 * (casing_radius + self.casing_register_height_mm) > self.stage_outer_envelope_mm:
            raise ValueError("casing register exceeds the stage outer envelope")
        if root_pitch <= 1.5 * self.root_chord_mm * self.root_thickness_ratio:
            raise ValueError("guide vanes overlap circumferentially at the root")
        if tip_pitch <= 1.5 * self.tip_chord_mm * self.tip_thickness_ratio:
            raise ValueError("guide vanes overlap circumferentially at the tip")
        return self

    def runner_parameters(self) -> dict[str, float | int]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedAxialCompressorStatorRecipe:
    record: RecipeRecord
    parameters: AxialCompressorStatorParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float | int]:
        return self.parameters.runner_parameters()


def _number(key: str, minimum: float, maximum: float, unit: str | None = "mm") -> ParameterSpec:
    return ParameterSpec(key=key, kind="number", required=True, unit=unit, minimum=minimum, maximum=maximum)


def axial_compressor_stator_recipe_record() -> RecipeRecord:
    """Return the quarantined NACA guide-vane stator recipe."""

    return RecipeRecord(
        recipe_id="rcp-lattice-axial-compressor-stator-v1",
        display_name="NACA-airfoil axial compressor stator",
        compatibility=CompatibilitySignature(
            part_family="axial_compressor_stator",
            interface_kinds=("casing_register", "compressor_gas_path", "rotor_stator_stage_pair"),
            features=("casing_register", "inner_shroud", "outer_shroud", "twisted_guide_vanes"),
            processes=("five_axis_machining",),
        ),
        parameters=(
            _number("airfoil_camber_position_ratio", 0.2, 0.6, None),
            _number("airfoil_camber_ratio", 0.0, 0.08, None),
            _number("casing_bore_diameter_mm", 90.0, 440.0),
            _number("casing_register_axial_length_mm", 3.0, 20.0),
            _number("casing_register_height_mm", 2.0, 12.0),
            _number("inner_gas_path_diameter_mm", 40.0, 220.0),
            _number("outer_gas_path_diameter_mm", 80.0, 400.0),
            _number("root_chord_mm", 8.0, 50.0),
            _number("root_stagger_deg", -60.0, 60.0, "deg"),
            _number("root_thickness_ratio", 0.08, 0.20, None),
            _number("shaft_clearance_diameter_mm", 10.0, 100.0),
            _number("stage_outer_envelope_mm", 100.0, 480.0),
            _number("stator_axial_length_mm", 10.0, 80.0),
            _number("tip_chord_mm", 5.0, 40.0),
            _number("tip_thickness_ratio", 0.06, 0.18, None),
            _number("tip_twist_deg", -45.0, 45.0, "deg"),
            ParameterSpec(key="vane_count", kind="integer", required=True, minimum=6, maximum=24),
            _number("vane_root_overlap_mm", 1.0, 6.0),
            _number("vane_tip_overlap_mm", 1.0, 6.0),
        ),
        expected_outputs=(ExpectedOutput(kind="geometry_facts"), ExpectedOutput(kind="step"), ExpectedOutput(kind="stl")),
        source=make_source(AXIAL_COMPRESSOR_STATOR_RECIPE_SOURCE),
        license=LicenseDecision(license_id="LicenseRef-Proprietary", approval_status="approved", redistribution="allowed", decision_record="lattice-local-purpose-built-recipe-v1", decided_by="recipe-library"),
        provenance=Provenance(origin="local_hand_authored", source_ref="phase-e2-axial-compressor-stator-naca-guide-vane", author="lattice-recipe-library", created_at_utc="2026-07-29T00:00:00Z"),
    )


def parameterize_axial_compressor_stator(values: Mapping[str, Any]) -> ParameterizedAxialCompressorStatorRecipe:
    """Validate a complete compressor-stator selection before CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("axial-compressor stator parameters must be a mapping")
    record = axial_compressor_stator_recipe_record()
    parameters = AxialCompressorStatorParameters.model_validate(record.validate_parameters(dict(values)))
    return ParameterizedAxialCompressorStatorRecipe(record=record, parameters=parameters)


__all__ = [
    "AXIAL_COMPRESSOR_STATOR_RECIPE_SOURCE",
    "AxialCompressorStatorParameters",
    "ParameterizedAxialCompressorStatorRecipe",
    "axial_compressor_stator_recipe_record",
    "parameterize_axial_compressor_stator",
]
