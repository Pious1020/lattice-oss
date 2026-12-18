from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from design_state import (
    HARD_MAX_COMPONENT_PLANNER_EVALUATIONS,
    ApprovedCandidateGeometry,
    ApprovedDatum,
    ApprovedGeometryBounds,
    CandidateInterface,
    CatalogProvenance,
    ClearanceConstraint,
    ComponentCatalogCandidate,
    ComponentPlanningRequest,
    InterfaceCompatibility,
    KeepoutConstraint,
    MountingConstraint,
    PlacementOrientation,
    PlacementRegion,
    PlacementSite,
    parse_entity,
    plan_component_placement,
)


PCB_MOUNT = InterfaceCompatibility(
    kind="hole_pattern",
    compatibility_key="compat-pcb-m3-grid",
)
USB_ACCESS = InterfaceCompatibility(
    kind="connector_keepout",
    compatibility_key="compat-usb-c-access",
)


def _provenance(source_id: str, marker: str) -> CatalogProvenance:
    return CatalogProvenance(
        source_kind="approved_library",
        source_id=source_id,
        revision_id="rev-2026-07-12",
        record_sha256=marker * 64,
        approval="catalog_approved",
    )


def _candidate(
    *,
    candidate_id: str,
    source_id: str,
    geometry_id: str,
    dimensions_mm: tuple[float, float, float],
    marker: str,
    preference_rank: int,
    family_key: str = "fam-controller-pcb",
    functional_interface: InterfaceCompatibility = USB_ACCESS,
) -> ComponentCatalogCandidate:
    provenance = _provenance(source_id, marker)
    return ComponentCatalogCandidate(
        id=candidate_id,
        family_key=family_key,
        provenance=provenance,
        geometry=ApprovedCandidateGeometry(
            id=geometry_id,
            provenance=provenance,
            bounds=ApprovedGeometryBounds(
                min_mm=(0.0, 0.0, 0.0),
                max_mm=dimensions_mm,
            ),
            datums=(
                ApprovedDatum(
                    id=f"dat-{marker}-body-origin",
                    kind="body_origin",
                    origin_mm=(0.0, 0.0, 0.0),
                ),
                ApprovedDatum(
                    id=f"dat-{marker}-mount-origin",
                    kind="mount",
                    origin_mm=(0.0, 0.0, 0.0),
                ),
            ),
        ),
        interfaces=(
            CandidateInterface(
                id=f"cif-{marker}-mount",
                role="mounting",
                compatibility=PCB_MOUNT,
                datum_id=f"dat-{marker}-mount-origin",
                approved_orientation_ids=("ori-flat", "ori-quarter-turn"),
            ),
            CandidateInterface(
                id=f"cif-{marker}-functional",
                role="functional",
                compatibility=functional_interface,
                datum_id=f"dat-{marker}-body-origin",
            ),
        ),
        preference_rank=preference_rank,
    )


@pytest.fixture
def existing_pcb() -> ComponentCatalogCandidate:
    return _candidate(
        candidate_id="cand-existing-controller-pcb",
        source_id="lib-existing-controller-pcb",
        geometry_id="geo-existing-controller-pcb",
        dimensions_mm=(80.0, 50.0, 15.0),
        marker="a",
        preference_rank=0,
    )


@pytest.fixture
def alternate_pcb() -> ComponentCatalogCandidate:
    return _candidate(
        candidate_id="cand-alternate-controller-pcb",
        source_id="lib-alternate-controller-pcb",
        geometry_id="geo-alternate-controller-pcb",
        dimensions_mm=(70.0, 60.0, 12.0),
        marker="b",
        preference_rank=5,
    )


@pytest.fixture
def alternate_component() -> ComponentCatalogCandidate:
    return _candidate(
        candidate_id="cand-alternate-sensor-module",
        source_id="lib-alternate-sensor-module",
        geometry_id="geo-alternate-sensor-module",
        dimensions_mm=(30.0, 20.0, 8.0),
        marker="c",
        preference_rank=0,
        family_key="fam-sensor-module",
        functional_interface=InterfaceCompatibility(
            kind="connector_keepout",
            compatibility_key="compat-sensor-flex-access",
        ),
    )


@pytest.fixture
def orientations() -> tuple[PlacementOrientation, PlacementOrientation]:
    half_sqrt = math.sqrt(0.5)
    return (
        PlacementOrientation(
            id="ori-flat",
            rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
            priority=0,
        ),
        PlacementOrientation(
            id="ori-quarter-turn",
            rotation_quat_wxyz=(half_sqrt, 0.0, 0.0, half_sqrt),
            priority=1,
        ),
    )


def _request(
    *,
    candidates: tuple[ComponentCatalogCandidate, ...],
    orientations: tuple[PlacementOrientation, ...],
    bounds: ApprovedGeometryBounds | None = None,
    anchor_mm: tuple[float, float, float] = (10.0, 10.0, 0.0),
    allowed_orientation_ids: tuple[str, ...] = ("ori-flat", "ori-quarter-turn"),
    keepouts: tuple[KeepoutConstraint, ...] = (),
    max_evaluations: int = 256,
) -> ComponentPlanningRequest:
    region = PlacementRegion(
        id="reg-enclosure-interior",
        frame_id="frm-enclosure-interior",
        bounds=bounds
        or ApprovedGeometryBounds(
            min_mm=(0.0, 0.0, -2.0),
            max_mm=(120.0, 100.0, 30.0),
        ),
    )
    return ComponentPlanningRequest(
        id="pqr-controller-pcb-placement",
        family_key="fam-controller-pcb",
        candidates=candidates,
        required_interfaces=(USB_ACCESS,),
        orientations=orientations,
        regions=(region,),
        keepouts=keepouts,
        sites=(
            PlacementSite(
                id="site-controller-pcb",
                frame_id=region.frame_id,
                region_id=region.id,
                mounting=MountingConstraint(
                    required_interface=PCB_MOUNT,
                    anchor_mm=anchor_mm,
                ),
                allowed_orientation_ids=allowed_orientation_ids,
                keepout_ids=tuple(keepout.id for keepout in keepouts),
            ),
        ),
        clearance=ClearanceConstraint(
            region_margin_mm=(2.0, 2.0, 1.0),
            keepout_margin_mm=1.0,
        ),
        max_evaluations=max_evaluations,
    )


def test_existing_and_alternate_pcb_are_scored_deterministically(
    existing_pcb: ComponentCatalogCandidate,
    alternate_pcb: ComponentCatalogCandidate,
    orientations: tuple[PlacementOrientation, PlacementOrientation],
) -> None:
    request = _request(
        candidates=(alternate_pcb, existing_pcb),
        orientations=tuple(reversed(orientations)),
    )

    plan = plan_component_placement(request)

    assert plan.status == "selected"
    assert plan.selection is not None
    assert plan.selection.candidate_id == existing_pcb.id
    assert plan.selection.orientation_id == "ori-flat"
    assert plan.selection.score.candidate_preference_rank == 0
    assert plan.evaluated_count == plan.total_search_space == 4
    assert plan.feasible_evaluated_count == 2


def test_mechanically_distinct_region_requires_quarter_turn_orientation(
    existing_pcb: ComponentCatalogCandidate,
    orientations: tuple[PlacementOrientation, PlacementOrientation],
) -> None:
    request = _request(
        candidates=(existing_pcb,),
        orientations=orientations,
        bounds=ApprovedGeometryBounds(
            min_mm=(0.0, 0.0, -2.0),
            max_mm=(60.0, 90.0, 30.0),
        ),
        anchor_mm=(55.0, 5.0, 0.0),
    )

    plan = plan_component_placement(request)

    assert plan.status == "selected"
    assert plan.selection is not None
    assert plan.selection.orientation_id == "ori-quarter-turn"
    assert plan.selection.anchor_mm == (55.0, 5.0, 0.0)
    assert len(plan.rejections) == 1
    assert plan.rejections[0].orientation_id == "ori-flat"
    assert "outside_placement_region" in plan.rejections[0].codes


def test_incompatible_alternate_component_has_explicit_rejection_reasons(
    alternate_component: ComponentCatalogCandidate,
    orientations: tuple[PlacementOrientation, PlacementOrientation],
) -> None:
    plan = plan_component_placement(
        _request(candidates=(alternate_component,), orientations=orientations)
    )

    assert plan.status == "no_feasible_candidate"
    assert plan.selection is None
    assert plan.feasible_evaluated_count == 0
    assert len(plan.rejections) == 2
    for rejection in plan.rejections:
        assert "component_family_mismatch" in rejection.codes
        assert "missing_required_interface" in rejection.codes


def test_none_feasible_is_honest_and_reports_spatial_rejections(
    existing_pcb: ComponentCatalogCandidate,
    alternate_pcb: ComponentCatalogCandidate,
    orientations: tuple[PlacementOrientation, PlacementOrientation],
) -> None:
    plan = plan_component_placement(
        _request(
            candidates=(existing_pcb, alternate_pcb),
            orientations=orientations,
            bounds=ApprovedGeometryBounds(
                min_mm=(0.0, 0.0, -2.0),
                max_mm=(20.0, 20.0, 20.0),
            ),
            anchor_mm=(2.0, 2.0, 0.0),
        )
    )

    assert plan.status == "no_feasible_candidate"
    assert plan.selection is None
    assert plan.evaluated_count == plan.total_search_space
    assert all(
        "outside_placement_region" in rejection.codes
        for rejection in plan.rejections
    )


def test_keepout_and_clearance_are_typed_hard_constraints(
    existing_pcb: ComponentCatalogCandidate,
    orientations: tuple[PlacementOrientation, PlacementOrientation],
) -> None:
    keepout = KeepoutConstraint(
        id="kpt-power-module",
        frame_id="frm-enclosure-interior",
        bounds=ApprovedGeometryBounds(
            min_mm=(5.0, 5.0, -1.0),
            max_mm=(95.0, 75.0, 20.0),
        ),
        clearance_mm=2.0,
    )
    plan = plan_component_placement(
        _request(
            candidates=(existing_pcb,),
            orientations=orientations,
            keepouts=(keepout,),
        )
    )

    assert plan.status == "no_feasible_candidate"
    assert all("keepout_overlap" in rejection.codes for rejection in plan.rejections)


def test_search_limit_never_selects_from_an_incomplete_prefix(
    existing_pcb: ComponentCatalogCandidate,
    alternate_pcb: ComponentCatalogCandidate,
    orientations: tuple[PlacementOrientation, PlacementOrientation],
) -> None:
    plan = plan_component_placement(
        _request(
            candidates=(existing_pcb, alternate_pcb),
            orientations=orientations,
            max_evaluations=2,
        )
    )

    assert plan.status == "search_limit_reached"
    assert plan.evaluated_count == plan.evaluation_limit == 2
    assert plan.total_search_space == 4
    assert plan.selection is None


def test_hard_search_ceiling_is_enforced_by_the_canonical_request(
    existing_pcb: ComponentCatalogCandidate,
    orientations: tuple[PlacementOrientation, PlacementOrientation],
) -> None:
    with pytest.raises(ValidationError, match="less than or equal"):
        _request(
            candidates=(existing_pcb,),
            orientations=orientations,
            max_evaluations=HARD_MAX_COMPONENT_PLANNER_EVALUATIONS + 1,
        )


def test_planning_is_order_independent_and_ids_are_stable(
    existing_pcb: ComponentCatalogCandidate,
    alternate_pcb: ComponentCatalogCandidate,
    orientations: tuple[PlacementOrientation, PlacementOrientation],
) -> None:
    forward = plan_component_placement(
        _request(
            candidates=(existing_pcb, alternate_pcb),
            orientations=orientations,
        )
    )
    reverse = plan_component_placement(
        _request(
            candidates=(alternate_pcb, existing_pcb),
            orientations=tuple(reversed(orientations)),
            allowed_orientation_ids=("ori-quarter-turn", "ori-flat"),
        )
    )

    assert forward == reverse
    assert forward.id.startswith("plan-")
    assert forward.selection is not None
    assert forward.selection.id.startswith("plc-")


def test_selected_plan_never_claims_collision_free_geometry(
    existing_pcb: ComponentCatalogCandidate,
    orientations: tuple[PlacementOrientation, PlacementOrientation],
) -> None:
    plan = plan_component_placement(
        _request(candidates=(existing_pcb,), orientations=orientations)
    )

    assert plan.selection is not None
    assert plan.assurance_scope == "constraint_screening_only"
    assert plan.collision_assessment == "not_claimed"
    assert plan.required_next_stage == "generate_execute_measure_validate"
    assert plan.selection.feasibility == "pre_geometry_feasible"
    assert plan.selection.collision_assessment == "not_claimed"
    assert plan.selection.required_next_stage == "generate_execute_measure_validate"
    assert "collision_free" not in str(plan.model_dump(mode="json"))


def test_catalog_authority_rejects_filename_display_and_prose_fields() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        CatalogProvenance.model_validate(
            {
                "source_kind": "approved_library",
                "source_id": "lib-controller-pcb",
                "revision_id": "rev-one",
                "record_sha256": "d" * 64,
                "approval": "catalog_approved",
                "filename": "controller.step",
            }
        )


def test_candidate_and_plan_are_canonical_parseable_entities(
    existing_pcb: ComponentCatalogCandidate,
    orientations: tuple[PlacementOrientation, PlacementOrientation],
) -> None:
    candidate_round_trip = parse_entity(existing_pcb.model_dump(mode="json"))
    plan = plan_component_placement(
        _request(candidates=(existing_pcb,), orientations=orientations)
    )
    plan_round_trip = parse_entity(plan.model_dump(mode="json"))

    assert candidate_round_trip == existing_pcb
    assert plan_round_trip == plan
    assert plan.depends_on() == [existing_pcb.id]
