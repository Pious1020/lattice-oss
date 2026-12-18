"""Exercise the real topology census and its bound comparison.

WHY THIS EXISTS
A part whose defining geometry is a repeated feature could be described but never
proved. Each description word routes to an independent whole-artifact vision gate,
and the repeat-count line of work had been stopped on the grounds that there is no
axis-of-revolution implementation, no n-fold symmetry API, and no calibration
corpus to work from.

None of that is required. Separating a smooth revolved solid from a profiled one
needs a COUNT, and the host already takes one: `face_count` is in the measurement
catalogue, `measure_scalars` emits it from the real STEP import, and an allocated
feature may already nominate it with an `at_least` bound. Nothing new is measured
here; something already measured is finally asked for.

Measured 2026-08-01 through `measure_step_file` itself rather than a
reimplementation of it: a bored disc reports face_count 4.0, and a profiled solid in
the same envelope reports 71.0. A second, independently built profile reported 51.0,
which is why the bound below is a floor and not an expected value -- the count
depends on construction and only the separation is stable.
"""

from __future__ import annotations

import math
from pathlib import Path

import cadquery as cq

from cad_runner.step_measurements import measure_step_file
from design_planner.dimensional_allocation import AllocatedFeature
from design_planner.typed_requirements import TypedRequirement, bind_requirement


_FACE_FLOOR = 40


def _requirement() -> TypedRequirement:
    # Forty is deliberately between this run's measured smooth-disc value (4) and
    # its measured profiled-solid value (71), so the floor is evidence-based rather
    # than an arbitrary expected face total. Other valid profile constructions may
    # produce a different count while still clearing the discriminator.
    feature = AllocatedFeature(
        name="topology floor",
        measurement="face_count",
        value=_FACE_FLOOR,
        comparison="at_least",
        basis="assumed",
        derivation="a topology floor separates a smooth disc from a profiled solid",
    )
    return TypedRequirement(
        requirement_id="topology-floor",
        source_text="at least forty boundary faces",
        kind="feature_count",
        measurement=feature.measurement,
        value=feature.value,
        comparison=feature.comparison,
        rationale="the host's face census can enforce this lower bound",
    )


def _profiled_solid() -> cq.Workplane:
    points: list[tuple[float, float]] = []
    for sector in range(17):
        center = 2 * math.pi * sector / 17
        for angle_fraction, radius in (
            (-0.5, 14.0),
            (-0.18, 14.0),
            (0.18, 17.5),
            (0.5, 17.5),
        ):
            angle = center + angle_fraction * (2 * math.pi / 17)
            points.append((radius * math.cos(angle), radius * math.sin(angle)))
    scale_x = 17.5 / max(abs(x) for x, _ in points)
    scale_y = 17.5 / max(abs(y) for _, y in points)
    points = [(x * scale_x, y * scale_y) for x, y in points]
    return (
        cq.Workplane("XY")
        .polyline(points)
        .close()
        .extrude(25)
        .faces(">Z")
        .workplane()
        .hole(20)
    )


def _host_facts(
    workplane: cq.Workplane, directory: Path, name: str
) -> dict[str, object]:
    path = directory / f"{name}.step"
    cq.exporters.export(workplane, str(path))
    result = measure_step_file(path)
    assert result["status"] == "ok"
    return result["facts"]


def test_face_floor_fails_smooth_disc_and_passes_profiled_solid(tmp_path: Path):
    bored_disc = (
        cq.Workplane("XY")
        .circle(17.5)
        .extrude(25)
        .faces(">Z")
        .workplane()
        .hole(20)
    )
    facts_disc = _host_facts(bored_disc, tmp_path, "smooth-disc")
    facts_profile = _host_facts(_profiled_solid(), tmp_path, "profiled-solid")

    requirement = _requirement()
    disc_binding = bind_requirement(requirement, facts_disc)
    profile_binding = bind_requirement(requirement, facts_profile)

    assert facts_disc["scalar_measurements"]["face_count"] == 4.0
    assert disc_binding.verdict == "verified_wrong"
    assert facts_profile["scalar_measurements"]["face_count"] >= _FACE_FLOOR
    assert profile_binding.verdict == "verified_correct"
