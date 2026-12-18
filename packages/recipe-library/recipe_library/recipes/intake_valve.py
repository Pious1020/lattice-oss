"""Host-validated generator for an intake poppet valve with a true seat face."""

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


INTAKE_VALVE_RECIPE_SOURCE = """import cadquery as cq
import math


def build(params):
    head_radius = params["head_diameter_mm"] / 2.0
    head_thickness = params["head_thickness_mm"]
    seat_width = params["seat_face_width_mm"]
    seat_angle = math.radians(params["seat_angle_deg"])
    stem_radius = params["stem_diameter_mm"] / 2.0
    stem_length = params["stem_length_mm"]
    tip_radius = params["tip_diameter_mm"] / 2.0
    tip_length = params["tip_length_mm"]

    seat_rise = seat_width / math.tan(seat_angle)
    neck_z = head_thickness
    stem_top = neck_z + stem_length
    profile = [
        (0.0, 0.0),
        (head_radius, 0.0),
        (head_radius - seat_width, seat_rise),
        (head_radius * 0.64, neck_z * 0.72),
        (stem_radius, neck_z),
        (stem_radius, stem_top),
        (tip_radius, stem_top),
        (tip_radius, stem_top + tip_length),
        (0.0, stem_top + tip_length),
    ]
    return cq.Workplane("XZ").polyline(profile).close().revolve(360.0, (0.0, 0.0), (0.0, 1.0))
"""


class IntakeValveParameters(FrozenModel):
    """Ordinary intake-valve dimensions, including its machined seating angle."""

    head_diameter_mm: float = Field(ge=18.0, le=65.0)
    head_thickness_mm: float = Field(ge=3.0, le=12.0)
    seat_face_width_mm: float = Field(ge=0.8, le=3.5)
    seat_angle_deg: float = Field(ge=30.0, le=60.0)
    stem_diameter_mm: float = Field(ge=4.0, le=12.0)
    stem_length_mm: float = Field(ge=35.0, le=160.0)
    tip_diameter_mm: float = Field(ge=4.5, le=15.0)
    tip_length_mm: float = Field(ge=2.0, le=10.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> IntakeValveParameters:
        seat_rise = self.seat_face_width_mm / math.tan(math.radians(self.seat_angle_deg))
        if self.stem_diameter_mm >= self.head_diameter_mm * 0.7:
            raise ValueError("stem diameter is disproportionate to the valve head")
        if self.seat_face_width_mm >= self.head_diameter_mm / 4.0:
            raise ValueError("seat face consumes too much of the valve head")
        if seat_rise >= self.head_thickness_mm - 0.8:
            raise ValueError("seat face leaves no material for the tulip transition")
        if not self.stem_diameter_mm <= self.tip_diameter_mm <= self.stem_diameter_mm * 1.6:
            raise ValueError("tip diameter must be a modest enlargement of the stem")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedIntakeValveRecipe:
    record: RecipeRecord
    parameters: IntakeValveParameters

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


def intake_valve_recipe_record() -> RecipeRecord:
    """Return the quarantined intake poppet-valve record."""

    return RecipeRecord(
        recipe_id="rcp-lattice-intake-poppet-valve-v1",
        display_name="Parametric intake poppet valve with 45-degree seat option",
        compatibility=CompatibilitySignature(
            part_family="intake_valve",
            interface_kinds=("valve_guide", "valve_seat", "valve_spring_retainer"),
            features=("conical_seat_face", "hardened_tip", "poppet_head", "stem"),
            processes=("subtractive",),
        ),
        parameters=(
            _number_parameter("head_diameter_mm", 18.0, 65.0),
            _number_parameter("head_thickness_mm", 3.0, 12.0),
            _number_parameter("seat_angle_deg", 30.0, 60.0, unit="deg"),
            _number_parameter("seat_face_width_mm", 0.8, 3.5),
            _number_parameter("stem_diameter_mm", 4.0, 12.0),
            _number_parameter("stem_length_mm", 35.0, 160.0),
            _number_parameter("tip_diameter_mm", 4.5, 15.0),
            _number_parameter("tip_length_mm", 2.0, 10.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(INTAKE_VALVE_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-engine-intake-poppet-valve",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_intake_valve(values: Mapping[str, Any]) -> ParameterizedIntakeValveRecipe:
    """Validate a complete intake-valve selection before CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("intake-valve parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("intake-valve parameters could not be copied") from exc
    record = intake_valve_recipe_record()
    parameters = IntakeValveParameters.model_validate(record.validate_parameters(copied))
    return ParameterizedIntakeValveRecipe(record=record, parameters=parameters)


__all__ = [
    "INTAKE_VALVE_RECIPE_SOURCE",
    "IntakeValveParameters",
    "ParameterizedIntakeValveRecipe",
    "intake_valve_recipe_record",
    "parameterize_intake_valve",
]
