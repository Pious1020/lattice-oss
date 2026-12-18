"""Deterministic, bounded pre-geometry component and placement planning.

The planner screens approved catalog bounds against explicit canonical
constraints.  It does not execute CAD, inspect generated bodies, or make a
collision-free claim.  Every selected result therefore carries an immutable
``generate_execute_measure_validate`` next-stage requirement.
"""

from __future__ import annotations

import hashlib
import itertools
import json
from typing import Any

from .models import (
    ApprovedDatum,
    ApprovedGeometryBounds,
    CandidateInterface,
    ComponentCatalogCandidate,
    ComponentPlacementPlan,
    ComponentPlacementSelection,
    ComponentPlanningRequest,
    DeterministicPlannerScore,
    InterfaceCompatibility,
    KeepoutConstraint,
    PlacementOrientation,
    PlacementRegion,
    PlacementSite,
    PlannerRejection,
    PlannerRejectionCode,
    Quat,
    Vec3,
)

_ALGORITHM_VERSION = "component-planner-v1"

_REJECTION_ORDER: tuple[PlannerRejectionCode, ...] = (
    "component_family_mismatch",
    "missing_required_interface",
    "mounting_interface_incompatible",
    "orientation_not_approved_for_mount",
    "outside_placement_region",
    "region_clearance_not_met",
    "keepout_overlap",
)


def _canonical_digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _candidate_payload(candidate: ComponentCatalogCandidate) -> dict[str, Any]:
    payload = candidate.model_dump(mode="json")
    payload["interfaces"] = sorted(payload["interfaces"], key=lambda item: item["id"])
    payload["geometry"]["datums"] = sorted(
        payload["geometry"]["datums"], key=lambda item: item["id"]
    )
    return payload


def _site_payload(site: PlacementSite) -> dict[str, Any]:
    payload = site.model_dump(mode="json")
    payload["allowed_orientation_ids"] = sorted(payload["allowed_orientation_ids"])
    payload["keepout_ids"] = sorted(payload["keepout_ids"])
    return payload


def _request_payload(request: ComponentPlanningRequest) -> dict[str, Any]:
    return {
        "id": request.id,
        "family_key": request.family_key,
        "candidates": [
            _candidate_payload(candidate)
            for candidate in sorted(request.candidates, key=lambda item: item.id)
        ],
        "required_interfaces": [
            requirement.model_dump(mode="json")
            for requirement in sorted(
                request.required_interfaces,
                key=lambda item: (item.kind, item.compatibility_key),
            )
        ],
        "orientations": [
            orientation.model_dump(mode="json")
            for orientation in sorted(request.orientations, key=lambda item: item.id)
        ],
        "regions": [
            region.model_dump(mode="json")
            for region in sorted(request.regions, key=lambda item: item.id)
        ],
        "keepouts": [
            keepout.model_dump(mode="json")
            for keepout in sorted(request.keepouts, key=lambda item: item.id)
        ],
        "sites": [
            _site_payload(site)
            for site in sorted(request.sites, key=lambda item: item.id)
        ],
        "clearance": request.clearance.model_dump(mode="json"),
        "scoring": request.scoring.model_dump(mode="json"),
        "max_evaluations": request.max_evaluations,
    }


def _same_compatibility(
    left: InterfaceCompatibility, right: InterfaceCompatibility
) -> bool:
    return (
        left.kind == right.kind
        and left.compatibility_key == right.compatibility_key
    )


def _candidate_has_required_interfaces(
    candidate: ComponentCatalogCandidate,
    required: tuple[InterfaceCompatibility, ...],
) -> bool:
    return all(
        any(
            _same_compatibility(candidate_interface.compatibility, requirement)
            for candidate_interface in candidate.interfaces
        )
        for requirement in required
    )


def _mounting_interface(
    candidate: ComponentCatalogCandidate, site: PlacementSite
) -> CandidateInterface | None:
    matches = sorted(
        (
            candidate_interface
            for candidate_interface in candidate.interfaces
            if candidate_interface.role == "mounting"
            and _same_compatibility(
                candidate_interface.compatibility,
                site.mounting.required_interface,
            )
        ),
        key=lambda candidate_interface: candidate_interface.id,
    )
    return matches[0] if matches else None


def _rotation_matrix(quaternion: Quat) -> tuple[Vec3, Vec3, Vec3]:
    w, x, y, z = quaternion
    return (
        (
            1.0 - 2.0 * (y * y + z * z),
            2.0 * (x * y - z * w),
            2.0 * (x * z + y * w),
        ),
        (
            2.0 * (x * y + z * w),
            1.0 - 2.0 * (x * x + z * z),
            2.0 * (y * z - x * w),
        ),
        (
            2.0 * (x * z - y * w),
            2.0 * (y * z + x * w),
            1.0 - 2.0 * (x * x + y * y),
        ),
    )


def _transform_point(
    point: Vec3,
    datum: ApprovedDatum,
    anchor: Vec3,
    quaternion: Quat,
) -> Vec3:
    relative = tuple(
        coordinate - origin
        for coordinate, origin in zip(point, datum.origin_mm, strict=True)
    )
    matrix = _rotation_matrix(quaternion)
    rotated = tuple(
        sum(row[column] * relative[column] for column in range(3))
        for row in matrix
    )
    return tuple(
        anchor_coordinate + rotated_coordinate
        for anchor_coordinate, rotated_coordinate in zip(anchor, rotated, strict=True)
    )  # type: ignore[return-value]


def _placed_bounds(
    candidate: ComponentCatalogCandidate,
    mounting_interface: CandidateInterface,
    site: PlacementSite,
    orientation: PlacementOrientation,
) -> ApprovedGeometryBounds:
    datum_by_id = {datum.id: datum for datum in candidate.geometry.datums}
    mounting_datum = datum_by_id[mounting_interface.datum_id]
    source = candidate.geometry.bounds
    corners = (
        (x, y, z)
        for x, y, z in itertools.product(
            (source.min_mm[0], source.max_mm[0]),
            (source.min_mm[1], source.max_mm[1]),
            (source.min_mm[2], source.max_mm[2]),
        )
    )
    transformed = [
        _transform_point(
            corner,
            mounting_datum,
            site.mounting.anchor_mm,
            orientation.rotation_quat_wxyz,
        )
        for corner in corners
    ]
    return ApprovedGeometryBounds(
        min_mm=tuple(min(point[axis] for point in transformed) for axis in range(3)),
        max_mm=tuple(max(point[axis] for point in transformed) for axis in range(3)),
    )


def _contains(
    region: ApprovedGeometryBounds,
    body: ApprovedGeometryBounds,
    margin_mm: Vec3 = (0.0, 0.0, 0.0),
) -> bool:
    return all(
        body.min_mm[axis] >= region.min_mm[axis] + margin_mm[axis]
        and body.max_mm[axis] <= region.max_mm[axis] - margin_mm[axis]
        for axis in range(3)
    )


def _overlaps_keepout(
    body: ApprovedGeometryBounds,
    keepout: KeepoutConstraint,
    additional_margin_mm: float,
) -> bool:
    margin = keepout.clearance_mm + additional_margin_mm
    return all(
        body.max_mm[axis] >= keepout.bounds.min_mm[axis] - margin
        and body.min_mm[axis] <= keepout.bounds.max_mm[axis] + margin
        for axis in range(3)
    )


def _region_slack_um(
    region: ApprovedGeometryBounds,
    body: ApprovedGeometryBounds,
    margin_mm: Vec3,
) -> int:
    slack_mm = min(
        min(
            body.min_mm[axis] - (region.min_mm[axis] + margin_mm[axis]),
            (region.max_mm[axis] - margin_mm[axis]) - body.max_mm[axis],
        )
        for axis in range(3)
    )
    return max(0, int(round(slack_mm * 1000.0)))


def _placement_id(
    *,
    candidate: ComponentCatalogCandidate,
    site: PlacementSite,
    orientation: PlacementOrientation,
    mounting_interface: CandidateInterface,
    region: PlacementRegion,
    keepouts: tuple[KeepoutConstraint, ...],
    request: ComponentPlanningRequest,
) -> str:
    payload = {
        "algorithm": _ALGORITHM_VERSION,
        "candidate": _candidate_payload(candidate),
        "site": _site_payload(site),
        "orientation": orientation.model_dump(mode="json"),
        "mounting_interface": mounting_interface.model_dump(mode="json"),
        "region": region.model_dump(mode="json"),
        "keepouts": [keepout.model_dump(mode="json") for keepout in keepouts],
        "required_family": request.family_key,
        "required_interfaces": [
            requirement.model_dump(mode="json")
            for requirement in sorted(
                request.required_interfaces,
                key=lambda item: (item.kind, item.compatibility_key),
            )
        ],
        "clearance": request.clearance.model_dump(mode="json"),
        "scoring": request.scoring.model_dump(mode="json"),
    }
    return f"plc-{_canonical_digest(payload)[:24]}"


def _plan_id(request: ComponentPlanningRequest) -> str:
    payload = {
        "algorithm": _ALGORITHM_VERSION,
        "request": _request_payload(request),
    }
    return f"plan-{_canonical_digest(payload)[:24]}"


def _ordered_codes(codes: set[PlannerRejectionCode]) -> tuple[PlannerRejectionCode, ...]:
    return tuple(code for code in _REJECTION_ORDER if code in codes)


def plan_component_placement(
    request: ComponentPlanningRequest,
) -> ComponentPlacementPlan:
    """Select the best fully screened candidate/placement within a hard bound.

    Candidate, site, and orientation input ordering does not affect the result.
    If the complete search exceeds ``max_evaluations``, the planner returns
    ``search_limit_reached`` without selecting from the incomplete prefix.
    """

    candidates = sorted(request.candidates, key=lambda candidate: candidate.id)
    sites = sorted(request.sites, key=lambda site: site.id)
    orientations = {orientation.id: orientation for orientation in request.orientations}
    regions = {region.id: region for region in request.regions}
    keepouts = {keepout.id: keepout for keepout in request.keepouts}
    total_search_space = len(candidates) * sum(
        len(site.allowed_orientation_ids) for site in sites
    )
    search_space = (
        (candidate, site, orientations[orientation_id])
        for candidate in candidates
        for site in sites
        for orientation_id in sorted(site.allowed_orientation_ids)
    )

    rejections: list[PlannerRejection] = []
    feasible: list[
        tuple[
            tuple[int, int, int, int, str, str, str, str],
            ComponentPlacementSelection,
        ]
    ] = []
    evaluated_count = 0

    for candidate, site, orientation in itertools.islice(
        search_space, request.max_evaluations
    ):
        evaluated_count += 1
        codes: set[PlannerRejectionCode] = set()
        if candidate.family_key != request.family_key:
            codes.add("component_family_mismatch")
        if not _candidate_has_required_interfaces(candidate, request.required_interfaces):
            codes.add("missing_required_interface")

        mounting_interface = _mounting_interface(candidate, site)
        if mounting_interface is None:
            codes.add("mounting_interface_incompatible")
        elif orientation.id not in mounting_interface.approved_orientation_ids:
            codes.add("orientation_not_approved_for_mount")

        placed_bounds: ApprovedGeometryBounds | None = None
        region = regions[site.region_id]
        referenced_keepouts = tuple(
            keepouts[keepout_id] for keepout_id in sorted(site.keepout_ids)
        )
        if mounting_interface is not None:
            placed_bounds = _placed_bounds(
                candidate,
                mounting_interface,
                site,
                orientation,
            )
            if not _contains(region.bounds, placed_bounds):
                codes.add("outside_placement_region")
            elif not _contains(
                region.bounds,
                placed_bounds,
                request.clearance.region_margin_mm,
            ):
                codes.add("region_clearance_not_met")
            if any(
                _overlaps_keepout(
                    placed_bounds,
                    keepout,
                    request.clearance.keepout_margin_mm,
                )
                for keepout in referenced_keepouts
            ):
                codes.add("keepout_overlap")

        if codes:
            rejections.append(
                PlannerRejection(
                    candidate_id=candidate.id,
                    site_id=site.id,
                    orientation_id=orientation.id,
                    codes=_ordered_codes(codes),
                )
            )
            continue

        # Both are guaranteed by the absence of rejection codes above.
        assert mounting_interface is not None
        assert placed_bounds is not None
        score = DeterministicPlannerScore(
            candidate_preference_rank=candidate.preference_rank,
            site_priority=site.priority,
            orientation_priority=orientation.priority,
            region_slack_um=_region_slack_um(
                region.bounds,
                placed_bounds,
                request.clearance.region_margin_mm,
            ),
        )
        selection = ComponentPlacementSelection(
            id=_placement_id(
                candidate=candidate,
                site=site,
                orientation=orientation,
                mounting_interface=mounting_interface,
                region=region,
                keepouts=referenced_keepouts,
                request=request,
            ),
            candidate_id=candidate.id,
            site_id=site.id,
            orientation_id=orientation.id,
            mounting_interface_id=mounting_interface.id,
            frame_id=site.frame_id,
            anchor_mm=site.mounting.anchor_mm,
            rotation_quat_wxyz=orientation.rotation_quat_wxyz,
            score=score,
        )
        feasible.append(
            (
                (
                    *score.ordering_key(),
                    candidate.id,
                    site.id,
                    orientation.id,
                    mounting_interface.id,
                ),
                selection,
            )
        )

    common = {
        "id": _plan_id(request),
        "request_id": request.id,
        "candidate_ids": tuple(candidate.id for candidate in candidates),
        "evaluation_limit": request.max_evaluations,
        "total_search_space": total_search_space,
        "evaluated_count": evaluated_count,
        "feasible_evaluated_count": len(feasible),
        "rejections": tuple(rejections),
    }
    if evaluated_count < total_search_space:
        return ComponentPlacementPlan(status="search_limit_reached", **common)
    if not feasible:
        return ComponentPlacementPlan(status="no_feasible_candidate", **common)
    selection = min(feasible, key=lambda item: item[0])[1]
    return ComponentPlacementPlan(status="selected", selection=selection, **common)


__all__ = ["plan_component_placement"]
