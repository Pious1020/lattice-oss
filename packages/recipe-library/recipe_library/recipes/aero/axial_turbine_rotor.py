"""Host-validated axial-turbine rotor with lofted NACA airfoil blades."""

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


AXIAL_TURBINE_ROTOR_RECIPE_SOURCE = '''import cadquery as cq
import math


def build(params):
    bore_radius = params["shaft_bore_diameter_mm"] / 2.0
    hub_radius = params["hub_outer_diameter_mm"] / 2.0
    boss_radius = bore_radius + params["minimum_bore_wall_mm"]
    disk_thickness = params["disk_thickness_mm"]
    hub_axial_length = params["hub_axial_length_mm"]
    root_radius = hub_radius - params["blade_root_overlap_mm"]
    tip_radius = hub_radius + params["blade_span_mm"]

    disk = cq.Workplane("XY").circle(hub_radius).extrude(disk_thickness / 2.0, both=True)
    boss = cq.Workplane("XY").circle(boss_radius).extrude(hub_axial_length / 2.0, both=True)
    rotor = disk.union(boss)

    section_points = []
    plane_radii = []
    section_count = 3
    chordwise_samples = 4
    camber_sign = -1.0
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
                camber = camber * camber_sign
                slope = slope * camber_sign
                theta = math.atan(slope)
                side = 1.0 if upper else -1.0
                axial = (x - 0.5) * chord - side * thickness * chord * math.sin(theta)
                tangential = camber * chord + side * thickness * chord * math.cos(theta)
                rotated_axial = axial * cosine - tangential * sine
                rotated_tangential = axial * sine + tangential * cosine
                points.append((rotated_tangential, rotated_axial))
                maximum_tangential = max(maximum_tangential, abs(rotated_tangential))
        plane_radius = math.sqrt(
            target_radius * target_radius - maximum_tangential * maximum_tangential
        )
        section_points.append(points)
        plane_radii.append(plane_radius)

    blade = (
        cq.Workplane("YZ", origin=(plane_radii[0], 0.0, 0.0))
        .polyline(section_points[0])
        .close()
    )
    for station in range(1, section_count):
        blade = (
            blade.workplane(offset=plane_radii[station] - plane_radii[station - 1])
            .polyline(section_points[station])
            .close()
        )
    blade = blade.loft(combine=False)
    for index in range(params["blade_count"]):
        angle = 360.0 * index / params["blade_count"]
        placed = blade.rotate((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), angle)
        rotor = rotor.union(placed)

    bore = (
        cq.Workplane("XY", origin=(0.0, 0.0, -hub_axial_length / 2.0 - 1.0))
        .circle(bore_radius)
        .extrude(hub_axial_length + 2.0)
    )
    return rotor.cut(bore)
'''


class AxialTurbineRotorParameters(FrozenModel):
    """Hot-section blade-row, shaft, clearance, and envelope facts."""

    shaft_bore_diameter_mm: float = Field(ge=10.0, le=80.0)
    minimum_bore_wall_mm: float = Field(ge=3.0, le=15.0)
    hub_outer_diameter_mm: float = Field(ge=40.0, le=200.0)
    disk_thickness_mm: float = Field(ge=8.0, le=45.0)
    hub_axial_length_mm: float = Field(ge=10.0, le=65.0)
    blade_count: int = Field(ge=6, le=20)
    blade_span_mm: float = Field(ge=10.0, le=80.0)
    blade_root_overlap_mm: float = Field(ge=0.5, le=5.0)
    root_chord_mm: float = Field(ge=10.0, le=55.0)
    tip_chord_mm: float = Field(ge=8.0, le=45.0)
    root_thickness_ratio: float = Field(ge=0.14, le=0.26)
    tip_thickness_ratio: float = Field(ge=0.12, le=0.24)
    airfoil_camber_ratio: float = Field(ge=0.05, le=0.12)
    airfoil_camber_position_ratio: float = Field(ge=0.3, le=0.6)
    root_stagger_deg: float = Field(ge=-75.0, le=-20.0)
    tip_twist_deg: float = Field(ge=-25.0, le=25.0)
    casing_bore_diameter_mm: float = Field(ge=80.0, le=400.0)
    tip_clearance_mm: float = Field(ge=0.2, le=5.0)
    stage_axial_envelope_mm: float = Field(ge=12.0, le=110.0)
    stage_outer_envelope_mm: float = Field(ge=80.0, le=400.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> AxialTurbineRotorParameters:
        bore_radius = self.shaft_bore_diameter_mm / 2.0
        hub_radius = self.hub_outer_diameter_mm / 2.0
        tip_radius = hub_radius + self.blade_span_mm
        casing_radius = self.casing_bore_diameter_mm / 2.0
        actual_tip_clearance = casing_radius - tip_radius
        root_pitch = 2.0 * math.pi * hub_radius / self.blade_count
        tip_pitch = 2.0 * math.pi * tip_radius / self.blade_count
        tip_stagger = self.root_stagger_deg + self.tip_twist_deg

        if hub_radius - bore_radius < self.minimum_bore_wall_mm + self.blade_root_overlap_mm:
            raise ValueError("shaft bore and blade root leave less than the minimum hub material")
        if self.hub_axial_length_mm < self.disk_thickness_mm:
            raise ValueError("axial hub boss must not be shorter than the disk thickness")
        if self.tip_chord_mm > self.root_chord_mm:
            raise ValueError("turbine blade chord must not increase toward the tip")
        if self.tip_thickness_ratio > self.root_thickness_ratio:
            raise ValueError("turbine blade thickness ratio must not increase toward the tip")
        if not -80.0 <= tip_stagger <= -10.0:
            raise ValueError("turbine tip stagger must retain the declared negative turning direction")
        if not math.isclose(actual_tip_clearance, self.tip_clearance_mm, abs_tol=0.05):
            raise ValueError("hub diameter, blade span, casing bore, and tip clearance disagree")
        if 2.0 * tip_radius > self.stage_outer_envelope_mm + 1e-9:
            raise ValueError("blade-tip diameter exceeds the stage outer envelope")
        if self.stage_outer_envelope_mm > self.casing_bore_diameter_mm:
            raise ValueError("stage outer envelope exceeds the casing bore")
        if max(self.root_chord_mm, self.hub_axial_length_mm) > self.stage_axial_envelope_mm:
            raise ValueError("rotor chord or hub length exceeds the stage axial envelope")
        if root_pitch <= 1.5 * self.root_chord_mm * self.root_thickness_ratio:
            raise ValueError("blade roots overlap circumferentially at the requested count")
        if tip_pitch <= 1.5 * self.tip_chord_mm * self.tip_thickness_ratio:
            raise ValueError("blade tips overlap circumferentially at the requested count")
        return self

    def runner_parameters(self) -> dict[str, float | int]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedAxialTurbineRotorRecipe:
    record: RecipeRecord
    parameters: AxialTurbineRotorParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float | int]:
        return self.parameters.runner_parameters()


def _number(key: str, minimum: float, maximum: float, unit: str | None = "mm") -> ParameterSpec:
    return ParameterSpec(
        key=key,
        kind="number",
        required=True,
        unit=unit,
        minimum=minimum,
        maximum=maximum,
    )


def axial_turbine_rotor_recipe_record() -> RecipeRecord:
    """Return the quarantined axial-turbine rotor generator record."""

    return RecipeRecord(
        recipe_id="rcp-lattice-axial-turbine-rotor-v1",
        display_name="High-turning lofted-airfoil axial turbine rotor",
        compatibility=CompatibilitySignature(
            part_family="axial_turbine_rotor",
            interface_kinds=("casing_tip_clearance", "shaft_bore", "turbine_stage_envelope"),
            features=("airfoil_blades", "axial_hub_profile", "shaft_bore", "twisted_blade_row"),
            processes=("five_axis_machining",),
        ),
        parameters=(
            _number("airfoil_camber_position_ratio", 0.3, 0.6, None),
            _number("airfoil_camber_ratio", 0.05, 0.12, None),
            ParameterSpec(key="blade_count", kind="integer", required=True, minimum=6, maximum=20),
            _number("blade_root_overlap_mm", 0.5, 5.0),
            _number("blade_span_mm", 10.0, 80.0),
            _number("casing_bore_diameter_mm", 80.0, 400.0),
            _number("disk_thickness_mm", 8.0, 45.0),
            _number("hub_axial_length_mm", 10.0, 65.0),
            _number("hub_outer_diameter_mm", 40.0, 200.0),
            _number("minimum_bore_wall_mm", 3.0, 15.0),
            _number("root_chord_mm", 10.0, 55.0),
            _number("root_stagger_deg", -75.0, -20.0, "deg"),
            _number("root_thickness_ratio", 0.14, 0.26, None),
            _number("shaft_bore_diameter_mm", 10.0, 80.0),
            _number("stage_axial_envelope_mm", 12.0, 110.0),
            _number("stage_outer_envelope_mm", 80.0, 400.0),
            _number("tip_chord_mm", 8.0, 45.0),
            _number("tip_clearance_mm", 0.2, 5.0),
            _number("tip_thickness_ratio", 0.12, 0.24, None),
            _number("tip_twist_deg", -25.0, 25.0, "deg"),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(AXIAL_TURBINE_ROTOR_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-e2-axial-turbine-rotor-hot-section-airfoil-loft",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_axial_turbine_rotor(
    values: Mapping[str, Any],
) -> ParameterizedAxialTurbineRotorRecipe:
    """Validate complete turbine-rotor aerodynamic/interface inputs before CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("axial-turbine rotor parameters must be a mapping")
    copied = dict(values)
    record = axial_turbine_rotor_recipe_record()
    independently_validated = record.validate_parameters(copied)
    parameters = AxialTurbineRotorParameters.model_validate(independently_validated)
    return ParameterizedAxialTurbineRotorRecipe(record=record, parameters=parameters)


__all__ = [
    "AXIAL_TURBINE_ROTOR_RECIPE_SOURCE",
    "AxialTurbineRotorParameters",
    "ParameterizedAxialTurbineRotorRecipe",
    "axial_turbine_rotor_recipe_record",
    "parameterize_axial_turbine_rotor",
]
