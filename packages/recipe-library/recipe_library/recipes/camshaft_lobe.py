"""Host-validated parametric generator for an asymmetric camshaft lobe."""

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


CAMSHAFT_LOBE_RECIPE_SOURCE = """import cadquery as cq
import math


def build(params):
    base_radius = params["base_circle_diameter_mm"] / 2.0
    lift = params["valve_lift_mm"]
    width = params["lobe_width_mm"]
    bore_radius = params["shaft_bore_diameter_mm"] / 2.0
    opening_angle = math.radians(params["opening_flank_angle_deg"])
    closing_angle = math.radians(params["closing_flank_angle_deg"])
    nose_angle = math.radians(params["nose_dwell_angle_deg"])
    base_angle = 2.0 * math.pi - opening_angle - closing_angle - nose_angle
    start_opening = base_angle / 2.0
    start_nose = start_opening + opening_angle
    end_nose = start_nose + nose_angle
    end_closing = end_nose + closing_angle

    profile = []
    for index in range(81):
        angle = 2.0 * math.pi * index / 80.0
        if angle < start_opening or angle > end_closing:
            radius = base_radius
        elif angle <= start_nose:
            fraction = (angle - start_opening) / opening_angle
            radius = base_radius + lift * (0.5 - 0.5 * math.cos(math.pi * fraction))
        elif angle <= end_nose:
            radius = base_radius + lift
        else:
            fraction = (angle - end_nose) / closing_angle
            radius = base_radius + lift * (0.5 + 0.5 * math.cos(math.pi * fraction))
        profile.append((radius * math.cos(angle), radius * math.sin(angle)))

    lobe = cq.Workplane("XY").polyline(profile).close().extrude(width)
    bore = cq.Workplane("XY").circle(bore_radius).extrude(width + 2.0, both=True)
    return lobe.cut(bore)
"""


class CamshaftLobeParameters(FrozenModel):
    """Complete lobe dimensions and timing, checked before the runner is invoked."""

    base_circle_diameter_mm: float = Field(ge=20.0, le=80.0)
    valve_lift_mm: float = Field(ge=2.0, le=20.0)
    lobe_width_mm: float = Field(ge=8.0, le=50.0)
    shaft_bore_diameter_mm: float = Field(ge=6.0, le=50.0)
    opening_flank_angle_deg: float = Field(ge=30.0, le=160.0)
    closing_flank_angle_deg: float = Field(ge=30.0, le=180.0)
    nose_dwell_angle_deg: float = Field(ge=5.0, le=90.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> CamshaftLobeParameters:
        if self.shaft_bore_diameter_mm >= self.base_circle_diameter_mm - 4.0:
            raise ValueError("shaft bore leaves less than 2 mm radial base-circle wall")
        if (
            self.opening_flank_angle_deg + self.closing_flank_angle_deg + self.nose_dwell_angle_deg
            >= 350.0
        ):
            raise ValueError("lobe timing leaves no positive base-circle dwell")
        if self.valve_lift_mm > self.base_circle_diameter_mm * 0.75:
            raise ValueError("valve lift exceeds the bounded base-circle proportion")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedCamshaftLobeRecipe:
    record: RecipeRecord
    parameters: CamshaftLobeParameters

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


def camshaft_lobe_recipe_record() -> RecipeRecord:
    """Return the deterministic quarantined asymmetric cam-lobe recipe."""

    return RecipeRecord(
        recipe_id="rcp-lattice-camshaft-lobe-v1",
        display_name="Parametric asymmetric camshaft lobe",
        compatibility=CompatibilitySignature(
            part_family="camshaft_lobe",
            interface_kinds=("shaft_bore",),
            features=("asymmetric_flanks", "base_circle", "nose_dwell"),
            processes=("subtractive",),
        ),
        parameters=(
            _number_parameter("base_circle_diameter_mm", 20.0, 80.0),
            _number_parameter("closing_flank_angle_deg", 30.0, 180.0, unit="deg"),
            _number_parameter("lobe_width_mm", 8.0, 50.0),
            _number_parameter("nose_dwell_angle_deg", 5.0, 90.0, unit="deg"),
            _number_parameter("opening_flank_angle_deg", 30.0, 160.0, unit="deg"),
            _number_parameter("shaft_bore_diameter_mm", 6.0, 50.0),
            _number_parameter("valve_lift_mm", 2.0, 20.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(CAMSHAFT_LOBE_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-b3-camshaft-lobe",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
    )


def parameterize_camshaft_lobe(values: Mapping[str, Any]) -> ParameterizedCamshaftLobeRecipe:
    """Validate a complete cam-lobe selection without executing CAD source."""

    if not isinstance(values, Mapping):
        raise ValueError("camshaft-lobe parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("camshaft-lobe parameters could not be copied") from exc
    record = camshaft_lobe_recipe_record()
    independently_validated = record.validate_parameters(copied)
    parameters = CamshaftLobeParameters.model_validate(independently_validated)
    return ParameterizedCamshaftLobeRecipe(record=record, parameters=parameters)


__all__ = [
    "CAMSHAFT_LOBE_RECIPE_SOURCE",
    "CamshaftLobeParameters",
    "ParameterizedCamshaftLobeRecipe",
    "camshaft_lobe_recipe_record",
    "parameterize_camshaft_lobe",
]
