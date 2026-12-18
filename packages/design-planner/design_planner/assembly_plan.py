"""Turn a spatial placement into the plan ``verify_assemblability`` requires.

``cad_runner.assemblability.verify_assemblability`` has been unreachable from
production since it was written -- 1,085 lines with no caller. The reason is not
that it is wrong; it is that its ``plan`` argument asks for things nothing in the
pipeline produced:

  final_poses        where each part ends up          -> spatial_placement
  initially_installed what is there before assembly   -> spatial_placement
  install_units      what moves, in what order, and along what path
  capture_constraints closed bores that trap a part

This module supplies the third. It derives install units from the placement's
assembly order and gives each one a candidate insertion path.

## The insertion direction is a HYPOTHESIS

A part's approach direction cannot be read off a final pose: a leg reaching a
corner could arrive from below, from outside, or straight down. So each unit is
given several candidate paths and ``verify_assemblability`` searches them,
reporting which -- if any -- is collision-free. Proposing one direction and
declaring it correct would be asserting the answer the verifier exists to find.

Where a placement has a stated contact (an interface), the touching pair is listed
in ``allowed_final_contacts``: parts are SUPPOSED to touch at an interface, and
without saying so the verifier reports intended seating as interference.

## What this does not do

It does not decide whether the assembly is valid. It builds the question. The
answer comes from measuring posed geometry, and a plan that produces no
collision-free order is a real negative result, not a bug in this module.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .spatial_placement import SpatialPlacement

# Candidate approach directions, as unit offsets scaled by the travel distance.
# Ordered most-to-least likely for a gravity-assembled object: straight down, then
# up from beneath, then the four lateral approaches.
_CANDIDATE_DIRECTIONS: tuple[tuple[str, tuple[float, float, float]], ...] = (
    ("down", (0.0, 0.0, 1.0)),
    ("up", (0.0, 0.0, -1.0)),
    ("from-x", (-1.0, 0.0, 0.0)),
    ("to-x", (1.0, 0.0, 0.0)),
    ("from-y", (0.0, -1.0, 0.0)),
    ("to-y", (0.0, 1.0, 0.0)),
)

# How far back along the approach a part starts. Must clear every already-installed
# part, so it is derived from the assembly's own extent rather than fixed: a fixed
# 100 mm would be inside a desk and outside a bearing.
_CLEARANCE_FACTOR = 1.5
_MIN_CLEARANCE_MM = 25.0


class AssemblyPlanError(ValueError):
    """The placement cannot be turned into a verifiable plan."""


def _assembly_extent_mm(
    placement: SpatialPlacement,
    sizes: Mapping[str, Sequence[float]],
) -> float:
    """Largest span of the assembled envelope, used to size approach travel."""

    extents: list[float] = []
    for part in placement.placements:
        size = sizes.get(part.part_key)
        if size is None:
            continue
        for axis in range(3):
            extents.append(abs(float(part.translation_mm[axis])) + abs(float(size[axis])))
    if not extents:
        raise AssemblyPlanError("no part sizes were supplied, so travel cannot be sized")
    return max(extents)


def _interface_partners(
    interfaces: Sequence[Mapping[str, str]],
) -> dict[str, set[str]]:
    """Map each part to the parts it is declared to touch."""

    partners: dict[str, set[str]] = {}
    for interface in interfaces:
        a = str(interface.get("a") or "").strip()
        b = str(interface.get("b") or "").strip()
        if not a or not b or a == b:
            continue
        partners.setdefault(a, set()).add(b)
        partners.setdefault(b, set()).add(a)
    return partners


def build_assemblability_plan(
    placement: SpatialPlacement,
    sizes: Mapping[str, Sequence[float]],
    interfaces: Sequence[Mapping[str, str]] = (),
    *,
    max_paths_per_unit: int = 4,
) -> dict[str, Any]:
    """Build the ``plan`` mapping ``verify_assemblability`` accepts.

    One install unit per part, ordered by the placement's ``assembly_order``, each
    depending on the unit before it. That is the simplest honest reading of an
    ordered assembly; it does not attempt to discover that two parts could be
    installed as one sub-assembly, which is a genuine capability this does not have.
    """

    if not placement.placements:
        raise AssemblyPlanError("placement contains no parts")
    if max_paths_per_unit < 1:
        raise AssemblyPlanError("max_paths_per_unit must be at least 1")

    placed = {part.part_key for part in placement.placements}
    initial = list(placement.initially_installed)
    if not initial:
        raise AssemblyPlanError(
            "the placement names no initially-installed part; assemblability needs a "
            "starting point and it cannot be inferred from geometry"
        )

    order = [key for key in placement.assembly_order if key not in set(initial)]
    remaining = [key for key in placed if key not in set(initial) and key not in set(order)]
    # Parts the placement did not order are appended rather than dropped: silently
    # omitting one would produce an assemblability PASS for an incomplete assembly.
    order.extend(sorted(remaining))
    if not order:
        raise AssemblyPlanError(
            "every part is initially installed, so there is no assembly to verify"
        )

    travel = max(_MIN_CLEARANCE_MM, _assembly_extent_mm(placement, sizes) * _CLEARANCE_FACTOR)
    partners = _interface_partners(interfaces)

    units: list[dict[str, Any]] = []
    previous_unit_id: str | None = None
    for index, part_key in enumerate(order):
        unit_id = f"unit-{index + 1:03d}-{part_key}"[:64]
        contacts = [
            {"moving_part_id": part_key, "obstacle_part_id": other}
            for other in sorted(partners.get(part_key, ()))
            if other in placed
        ]
        paths = [
            {
                "id": f"path-{name}",
                "kind": "linear",
                # Offset is where the part STARTS, so it is the reverse of travel.
                "start_offset_mm": [component * travel for component in direction],
                # Declared contacts are intended seating. Without them the verifier
                # reports a part resting on its own mating face as interference.
                "allowed_final_contacts": contacts,
            }
            for name, direction in _CANDIDATE_DIRECTIONS[:max_paths_per_unit]
        ]
        units.append(
            {
                "id": unit_id,
                "part_ids": [part_key],
                "candidate_paths": paths,
                "requires": [previous_unit_id] if previous_unit_id else [],
            }
        )
        previous_unit_id = unit_id

    return {
        "final_poses": placement.assemblability_poses(),
        "initially_installed": initial,
        "install_units": units,
        # No closed-bore capture constraints are asserted. A capture constraint is a
        # CLAIM that a part is trapped by a bore, and inventing one would either
        # fabricate a constraint the design does not have or mask a real escape.
        "capture_constraints": [],
    }


__all__ = ["AssemblyPlanError", "build_assemblability_plan"]
