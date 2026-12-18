"""Legacy hand-authored records retained after ``fixtures`` became a package."""

from __future__ import annotations

from ..schema import (
    CompatibilitySignature,
    ExpectedOutput,
    LicenseDecision,
    ParameterSpec,
    Provenance,
    RecipeRecord,
    make_source,
)


BOX_SOURCE = """import cadquery as cq

def build(params):
    return cq.Workplane("XY").box(
        params["length_mm"], params["width_mm"], params["height_mm"]
    )
"""

PLATE_SOURCE = """import cadquery as cq

def build(params):
    return cq.Workplane("XY").box(
        params["length_mm"], params["width_mm"], params["thickness_mm"]
    )
"""


def _pending_local_license() -> LicenseDecision:
    return LicenseDecision(
        license_id="LicenseRef-Lattice-Local-Fixture",
        approval_status="pending",
        redistribution="unknown",
        decision_record="docs/decisions/2026-07-12-recipe-library-external-ingestion-blocked.md",
    )


def hand_authored_fixtures() -> tuple[RecipeRecord, ...]:
    shared_dimensions = (
        ParameterSpec(
            key="height_mm", kind="number", unit="mm", minimum=1.0, maximum=500.0
        ),
        ParameterSpec(
            key="length_mm", kind="number", unit="mm", minimum=1.0, maximum=500.0
        ),
        ParameterSpec(
            key="width_mm", kind="number", unit="mm", minimum=1.0, maximum=500.0
        ),
    )
    box = RecipeRecord(
        recipe_id="rcp-local-box",
        display_name="Local box fixture",
        compatibility=CompatibilitySignature(
            part_family="enclosure",
            features=("rectangular_prism",),
            processes=("additive",),
        ),
        parameters=shared_dimensions,
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
        ),
        source=make_source(BOX_SOURCE),
        license=_pending_local_license(),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="recipe_library.fixtures.BOX_SOURCE",
            author="Lattice maintainers",
            created_at_utc="2026-07-12T00:00:00Z",
        ),
    )
    plate = RecipeRecord(
        recipe_id="rcp-local-plate",
        display_name="Local plate fixture",
        compatibility=CompatibilitySignature(
            part_family="plate",
            interface_kinds=("planar_mount",),
            features=("rectangular_prism",),
            processes=("additive", "subtractive"),
        ),
        parameters=(
            ParameterSpec(
                key="length_mm", kind="number", unit="mm", minimum=1.0, maximum=500.0
            ),
            ParameterSpec(
                key="thickness_mm",
                kind="number",
                unit="mm",
                minimum=0.5,
                maximum=100.0,
            ),
            ParameterSpec(
                key="width_mm", kind="number", unit="mm", minimum=1.0, maximum=500.0
            ),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
        ),
        source=make_source(PLATE_SOURCE),
        license=_pending_local_license(),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="recipe_library.fixtures.PLATE_SOURCE",
            author="Lattice maintainers",
            created_at_utc="2026-07-12T00:00:00Z",
        ),
    )
    return (box, plate)


__all__ = ["BOX_SOURCE", "PLATE_SOURCE", "hand_authored_fixtures"]
