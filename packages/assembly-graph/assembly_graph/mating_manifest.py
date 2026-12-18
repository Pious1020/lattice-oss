"""Canonical, fail-closed manifest for measured reciprocating-engine mating.

A ``VerifiedMatingSet`` is the Phase C/Phase D seam.  It binds the host-owned
basic-size plan to measurements from the exact STEP artifacts and recomputes all
four fit verdicts.  Motion and mobility consumers must validate the canonical
hash and current artifact map before using any placement quantity.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .closure import (
    ClosureDeclarationSet,
    ClosureEvidence,
    verify_relation_derived_closure,
)
from .fits import (
    CylindricalFeatureSelector,
    CylindricalFitRequirement,
    HostOwnedSizeFact,
    MeasuredCylindricalFeature,
    MeasuredPlanarFeature,
    PlanarFeatureSelector,
    PlaneSelection,
    measure_cylindrical_feature,
    measure_planar_feature,
    verify_cylindrical_fit,
)
from .ports import AssemblyPart
from .provenance import EvidenceScope
from .verdicts import AssemblyVerdict, VerdictStatus

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
CONTRACT_VERSION = "lattice.verified-mating-set/2"
_REQUIRED_INTERFACE_IDS = frozenset(
    {
        "pin-to-piston-boss",
        "pin-to-rod-small-end",
        "rod-big-end-to-crank-journal",
        "piston-to-cylinder-bore",
    }
)
_REQUIRED_FEATURES = frozenset(
    {
        ("piston", "wrist_pin_bore"),
        ("piston", "outer_diameter"),
        ("connecting_rod", "small_end_bore"),
        ("connecting_rod", "big_end_bore"),
        ("wrist_pin", "outer_diameter"),
        ("crankshaft_throw", "rod_journal"),
        ("crankshaft_throw", "main_journal"),
        ("cylinder_liner", "cylinder_bore"),
    }
)


class PlacementEvidenceKind(StrEnum):
    MEASURED = "measured"
    DECLARED = "declared"


@dataclass(frozen=True, slots=True)
class ArtifactBinding:
    component_id: str
    artifact_sha256: str

    def __post_init__(self) -> None:
        if not self.component_id:
            raise ValueError("mating artifact component id must not be empty")
        if not _SHA256.fullmatch(self.artifact_sha256):
            raise ValueError("mating artifact SHA-256 is invalid")


@dataclass(frozen=True, slots=True)
class FeatureReference:
    component_id: str
    feature_id: str

    def __post_init__(self) -> None:
        if not self.component_id or not self.feature_id:
            raise ValueError("placement feature reference must not be empty")


@dataclass(frozen=True, slots=True)
class MeasuredQuantity:
    id: str
    value: float
    unit: str
    method: str

    def __post_init__(self) -> None:
        if not self.id or not self.unit or not self.method:
            raise ValueError("measured placement quantity fields must not be empty")
        if not math.isfinite(self.value):
            raise ValueError("measured placement quantity must be finite")


@dataclass(frozen=True, slots=True)
class PlacementRelationEvidence:
    """One measured or explicitly declared placement relation.

    The same shape supports today's declared crank-to-ground relation and a
    future measured crankshaft-main-journal to crankcase-bearing relation.
    """

    id: str
    relation_kind: str
    feature_refs: tuple[FeatureReference, ...]
    evidence_kind: PlacementEvidenceKind | str
    status: VerdictStatus | str
    reason: str
    artifact_bindings: tuple[ArtifactBinding, ...]
    quantities: tuple[MeasuredQuantity, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence_kind", PlacementEvidenceKind(self.evidence_kind))
        object.__setattr__(self, "status", VerdictStatus(self.status))
        if not self.id or not self.relation_kind or not self.reason:
            raise ValueError("placement relation fields must not be empty")
        refs = [(item.component_id, item.feature_id) for item in self.feature_refs]
        if not refs or len(refs) != len(set(refs)):
            raise ValueError("placement feature references must be unique and non-empty")
        artifacts = [item.component_id for item in self.artifact_bindings]
        if not artifacts or len(artifacts) != len(set(artifacts)):
            raise ValueError("placement artifact bindings must be unique and non-empty")
        quantity_ids = [item.id for item in self.quantities]
        if len(quantity_ids) != len(set(quantity_ids)):
            raise ValueError("placement measured quantity ids must be unique")
        if self.evidence_kind is PlacementEvidenceKind.MEASURED:
            if self.status not in {
                VerdictStatus.VERIFIED_CORRECT,
                VerdictStatus.VERIFIED_WRONG,
            }:
                raise ValueError("measured placement requires a witnessed verdict")
            if not self.quantities:
                raise ValueError("measured placement requires measured quantities")
        elif self.status is not VerdictStatus.NOT_VERIFIABLE:
            raise ValueError("declared placement must remain not_verifiable")


@dataclass(frozen=True, slots=True)
class CrankcasePlacementMeasurement:
    """Measured crankcase datums and the manifest relations derived from them."""

    main_bearing_bore: MeasuredCylindricalFeature
    cylinder_deck: MeasuredPlanarFeature
    ground_relation: PlacementRelationEvidence
    deck_relation: PlacementRelationEvidence

    def __post_init__(self) -> None:
        if (
            self.main_bearing_bore.component_id,
            self.main_bearing_bore.feature_id,
        ) != ("crankcase", "main_bearing_bore"):
            raise ValueError("crankcase placement requires the measured main-bearing bore")
        if (self.cylinder_deck.component_id, self.cylinder_deck.feature_id) != (
            "crankcase",
            "cylinder_deck",
        ):
            raise ValueError("crankcase placement requires the measured cylinder deck")
        if self.ground_relation.id != "crankshaft-main-axis-to-ground":
            raise ValueError("crankcase placement ground relation id is invalid")
        if self.deck_relation.id != "cylinder-deck-to-crank-main-axis":
            raise ValueError("crankcase placement deck relation id is invalid")


@dataclass(frozen=True, slots=True)
class PassiveMotionDOF:
    id: str
    component_id: str
    motion_kind: str
    feature_ref: FeatureReference
    related_interface_ids: tuple[str, ...]
    rationale: str

    def __post_init__(self) -> None:
        if not all((self.id, self.component_id, self.motion_kind, self.rationale)):
            raise ValueError("passive motion DOF fields must not be empty")
        if self.feature_ref.component_id != self.component_id:
            raise ValueError("passive motion feature must belong to its component")
        if not self.related_interface_ids:
            raise ValueError("passive motion DOF must name its bearing interfaces")


@dataclass(frozen=True, slots=True)
class FunctionalMobilityContract:
    expected_functional_dof: int
    passive_dofs: tuple[PassiveMotionDOF, ...]
    accounting_rule: str
    rationale: str

    def __post_init__(self) -> None:
        if self.expected_functional_dof < 0:
            raise ValueError("expected functional mobility must be non-negative")
        if not self.accounting_rule or not self.rationale:
            raise ValueError("functional mobility accounting must be explicit")
        ids = [item.id for item in self.passive_dofs]
        if len(ids) != len(set(ids)):
            raise ValueError("passive motion DOF ids must be unique")


@dataclass(frozen=True, slots=True)
class VerifiedMatingSet:
    contract_version: str
    mating_set_id: str
    size_facts: tuple[HostOwnedSizeFact, ...]
    requirements: tuple[CylindricalFitRequirement, ...]
    artifacts: tuple[ArtifactBinding, ...]
    measured_features: tuple[MeasuredCylindricalFeature, ...]
    fit_verdicts: tuple[AssemblyVerdict, ...]
    placement_relations: tuple[PlacementRelationEvidence, ...]
    ground_relation: PlacementRelationEvidence
    deck_relation: PlacementRelationEvidence
    mobility_contract: FunctionalMobilityContract
    closure_declarations: ClosureDeclarationSet | None
    closure_evidence: ClosureEvidence
    canonical_sha256: str

    def __post_init__(self) -> None:
        if self.contract_version != CONTRACT_VERSION:
            raise ValueError("unsupported verified mating-set contract version")
        if not self.mating_set_id:
            raise ValueError("verified mating-set id must not be empty")
        if not _SHA256.fullmatch(self.canonical_sha256):
            raise ValueError("verified mating-set canonical SHA-256 is invalid")
        if self.canonical_sha256 != _canonical_sha256(_manifest_payload(self)):
            raise ValueError("verified mating-set canonical SHA-256 does not match its content")

    def to_dict(self) -> dict[str, Any]:
        payload = _manifest_payload(self)
        payload["canonical_sha256"] = self.canonical_sha256
        return payload



def declared_crank_ground_relation(
    crankshaft_artifact_sha256: str,
    *,
    reason: str = "no measured crankcase/main-bearing interface is present",
) -> PlacementRelationEvidence:
    """Expose current crank grounding as declared, never as measured evidence."""

    return PlacementRelationEvidence(
        id="crankshaft-main-axis-to-ground",
        relation_kind="revolute_axis_to_ground",
        feature_refs=(FeatureReference("crankshaft_throw", "main_journal"),),
        evidence_kind=PlacementEvidenceKind.DECLARED,
        status=VerdictStatus.NOT_VERIFIABLE,
        reason=reason,
        artifact_bindings=(
            ArtifactBinding("crankshaft_throw", crankshaft_artifact_sha256),
        ),
    )


def declared_cylinder_deck_relation(
    crankshaft_artifact_sha256: str,
    cylinder_liner_artifact_sha256: str,
    *,
    reason: str = "liner deck plane is not placed from a measured crankcase datum chain",
) -> PlacementRelationEvidence:
    """Expose deck-to-crank placement as declared until its datum chain is measured."""

    return PlacementRelationEvidence(
        id="cylinder-deck-to-crank-main-axis",
        relation_kind="axis_to_datum_plane_distance",
        feature_refs=(
            FeatureReference("crankshaft_throw", "main_journal"),
            FeatureReference("cylinder_liner", "deck_plane"),
        ),
        evidence_kind=PlacementEvidenceKind.DECLARED,
        status=VerdictStatus.NOT_VERIFIABLE,
        reason=reason,
        artifact_bindings=(
            ArtifactBinding("crankshaft_throw", crankshaft_artifact_sha256),
            ArtifactBinding("cylinder_liner", cylinder_liner_artifact_sha256),
        ),
    )


def deck_height_is_adequate(
    height_mm: float,
    required_height_mm: float | None,
) -> bool:
    """Does this deck actually clear the mechanism beneath it?

    `height > 0` only asks whether a deck EXISTS above the crank axis. It cannot tell
    an adequate deck from one 117 mm too low -- which is exactly how AC-06's -117 mm
    deck clearance passed every upstream check and surfaced only as a collision in the
    720-degree sweep.

    `required_height_mm` is the kinematic stack-up: throw + rod centres + compression
    height + clearance. When it is known the deck must reach it. When it is not, only
    existence can be checked, and the caller is responsible for not presenting that
    as a full verdict.
    """

    if not isinstance(height_mm, (int, float)) or isinstance(height_mm, bool):
        return False
    if not math.isfinite(float(height_mm)) or float(height_mm) <= 0.0:
        return False
    if required_height_mm is None:
        return True
    if not isinstance(required_height_mm, (int, float)) or isinstance(
        required_height_mm, bool
    ):
        return False
    if not math.isfinite(float(required_height_mm)):
        return False
    return float(height_mm) >= float(required_height_mm)


def _dot(left: Sequence[float], right: Sequence[float]) -> float:
    return sum(a * b for a, b in zip(left, right))


def _axis_error_deg(left: Sequence[float], right: Sequence[float], target_dot: float) -> float:
    dot = abs(_dot(left, right))
    dot = min(1.0, max(0.0, dot))
    if target_dot == 1.0:
        return math.degrees(math.acos(dot))
    return abs(90.0 - math.degrees(math.acos(dot)))


def _feature_map(
    features: Sequence[MeasuredCylindricalFeature],
) -> dict[tuple[str, str], MeasuredCylindricalFeature]:
    result = {(item.component_id, item.feature_id): item for item in features}
    if len(result) != len(features):
        raise ValueError("measured mating feature identities must be unique")
    return result


def _bindings_for(
    component_ids: Sequence[str], artifacts: Mapping[str, str]
) -> tuple[ArtifactBinding, ...]:
    return tuple(ArtifactBinding(component_id, artifacts[component_id]) for component_id in component_ids)


def _measured_relation(
    relation_id: str,
    relation_kind: str,
    refs: tuple[FeatureReference, ...],
    artifacts: Mapping[str, str],
    quantities: tuple[MeasuredQuantity, ...],
    reason: str,
    *,
    status: VerdictStatus = VerdictStatus.VERIFIED_CORRECT,
) -> PlacementRelationEvidence:
    components = tuple(dict.fromkeys(item.component_id for item in refs))
    return PlacementRelationEvidence(
        id=relation_id,
        relation_kind=relation_kind,
        feature_refs=refs,
        evidence_kind=PlacementEvidenceKind.MEASURED,
        status=status,
        reason=reason,
        artifact_bindings=_bindings_for(components, artifacts),
        quantities=quantities,
    )


def _coordinate_quantities(
    prefix: str,
    values: Sequence[float],
    *,
    unit: str,
    method: str,
) -> tuple[MeasuredQuantity, ...]:
    return tuple(
        MeasuredQuantity(f"{prefix}_{axis}", float(value), unit, method)
        for axis, value in zip(("x", "y", "z"), values)
    )


def measure_crankcase_placement(
    crankcase: AssemblyPart,
    crankshaft_main_journal: MeasuredCylindricalFeature,
    *,
    perpendicularity_tolerance_deg: float = 1e-5,
    required_deck_height_mm: float | None = None,
) -> CrankcasePlacementMeasurement:
    """Measure the bearing-axis and deck datums from a hash-bound crankcase STEP.

    The generic cylindrical and planar selectors contain no target diameter, deck
    height, or plane position. The crankshaft journal is independently measured by
    the same STEP-cylinder seam and supplies the second artifact binding needed to
    ground that moving axis in the measured crankcase bearing axis.
    """

    if crankcase.id != "crankcase":
        raise ValueError("crankcase placement part must have component id 'crankcase'")
    if (
        crankshaft_main_journal.component_id,
        crankshaft_main_journal.feature_id,
        crankshaft_main_journal.role,
    ) != ("crankshaft_throw", "main_journal", "shaft"):
        raise ValueError("crankcase placement requires a measured crankshaft main journal")
    if (
        not math.isfinite(perpendicularity_tolerance_deg)
        or perpendicularity_tolerance_deg < 0.0
    ):
        raise ValueError("perpendicularity tolerance must be finite and non-negative")

    bearing = measure_cylindrical_feature(
        crankcase,
        CylindricalFeatureSelector(
            "main_bearing_bore",
            "bore",
            (1.0, 0.0, 0.0),
        ),
    )
    deck = measure_planar_feature(
        crankcase,
        PlanarFeatureSelector(
            "cylinder_deck",
            (0.0, 0.0, 1.0),
            PlaneSelection.FARTHEST_ALONG_DIRECTION,
            (0.0, 0.0, 1.0),
        ),
    )
    artifact_sha256 = {
        crankcase.id: crankcase.artifact_sha256,
        crankshaft_main_journal.component_id: crankshaft_main_journal.artifact_sha256,
    }

    clearance = bearing.diameter_mm - crankshaft_main_journal.diameter_mm
    ground_status = (
        VerdictStatus.VERIFIED_CORRECT
        if clearance > 0.0
        else VerdictStatus.VERIFIED_WRONG
    )
    ground_reason = (
        "measured crankcase bearing bore grounds the measured crankshaft main axis"
        if ground_status is VerdictStatus.VERIFIED_CORRECT
        else "measured crankshaft main journal does not fit inside the measured bearing bore"
    )
    ground_quantities = (
        *_coordinate_quantities(
            "ground_axis_point_mm",
            bearing.axis_offset_mm,
            unit="mm",
            method="closest_point_on_measured_main_bearing_bore_axis",
        ),
        *_coordinate_quantities(
            "ground_axis_direction",
            bearing.axis,
            unit="1",
            method="opencascade_main_bearing_cylindrical_surface_axis",
        ),
        *_coordinate_quantities(
            "crank_axis_point_mm",
            crankshaft_main_journal.axis_offset_mm,
            unit="mm",
            method="closest_point_on_measured_main_journal_axis_in_artifact_frame",
        ),
        *_coordinate_quantities(
            "crank_axis_direction",
            crankshaft_main_journal.axis,
            unit="1",
            method="opencascade_main_journal_cylindrical_surface_axis",
        ),
        MeasuredQuantity(
            "main_bearing_bore_diameter_mm",
            bearing.diameter_mm,
            "mm",
            "opencascade_main_bearing_cylindrical_surface_radius_times_two",
        ),
        MeasuredQuantity(
            "main_journal_diameter_mm",
            crankshaft_main_journal.diameter_mm,
            "mm",
            "opencascade_main_journal_cylindrical_surface_radius_times_two",
        ),
        MeasuredQuantity(
            "diametral_clearance_mm",
            clearance,
            "mm",
            "measured_bore_diameter_minus_measured_journal_diameter",
        ),
    )
    ground = _measured_relation(
        "crankshaft-main-axis-to-ground",
        "measured_bearing_axis_to_ground",
        (
            FeatureReference("crankcase", "main_bearing_bore"),
            FeatureReference("crankshaft_throw", "main_journal"),
        ),
        artifact_sha256,
        ground_quantities,
        ground_reason,
        status=ground_status,
    )

    perpendicular_error = _axis_error_deg(bearing.axis, deck.normal, 0.0)
    separation = tuple(
        deck.point_mm[index] - bearing.axis_offset_mm[index] for index in range(3)
    )
    deck_height = abs(_dot(separation, deck.normal))
    # The SAME false green that was in the validator, at the producer. `> 0.0` asks
    # only whether a deck exists above the crank axis; it cannot tell an adequate deck
    # from one 117 mm too low. Both places had to be fixed, because either one alone
    # still lets the other report a clean verdict.
    deck_height_ok = deck_height_is_adequate(deck_height, required_deck_height_mm)
    deck_status = (
        VerdictStatus.VERIFIED_CORRECT
        if deck_height_ok and perpendicular_error <= perpendicularity_tolerance_deg
        else VerdictStatus.VERIFIED_WRONG
    )
    if deck_status is VerdictStatus.VERIFIED_CORRECT:
        deck_reason = (
            "deck height and deck-normal perpendicularity are measured from crankcase "
            "BREP datums"
            + (
                f", and the {deck_height:g} mm deck clears the "
                f"{float(required_deck_height_mm):g} mm the kinematic chain requires"
                if required_deck_height_mm is not None
                else "; NO required height was supplied, so only the deck's EXISTENCE "
                "was checked, not whether it clears the mechanism"
            )
        )
    elif not deck_height_ok and required_deck_height_mm is not None:
        deck_reason = (
            f"measured deck height {deck_height:g} mm does not reach the "
            f"{float(required_deck_height_mm):g} mm the kinematic chain requires"
        )
    else:
        deck_reason = (
            "measured crankcase deck is not a positive-height plane perpendicular to "
            "the main axis"
        )
    deck_quantities = (
        *_coordinate_quantities(
            "deck_plane_point_mm",
            deck.point_mm,
            unit="mm",
            method="closest_point_on_measured_cylinder_deck_plane",
        ),
        *_coordinate_quantities(
            "deck_plane_normal",
            deck.normal,
            unit="1",
            method="opencascade_cylinder_deck_planar_surface_normal",
        ),
        *_coordinate_quantities(
            "main_bearing_axis_point_mm",
            bearing.axis_offset_mm,
            unit="mm",
            method="closest_point_on_measured_main_bearing_bore_axis",
        ),
        *_coordinate_quantities(
            "main_bearing_axis_direction",
            bearing.axis,
            unit="1",
            method="opencascade_main_bearing_cylindrical_surface_axis",
        ),
        MeasuredQuantity(
            "deck_height_mm",
            deck_height,
            "mm",
            "normal_distance_from_measured_main_bearing_axis_to_measured_deck_plane",
        ),
        MeasuredQuantity(
            "axis_to_deck_normal_perpendicular_error_deg",
            perpendicular_error,
            "deg",
            "angle_between_measured_main_bearing_axis_and_measured_deck_normal",
        ),
        MeasuredQuantity(
            "perpendicularity_tolerance_deg",
            perpendicularity_tolerance_deg,
            "deg",
            "phase_d_crankcase_datum_perpendicularity_contract",
        ),
        # Emitted so a downstream reader can re-derive the verdict rather than
        # trusting it. Absent when no requirement was supplied -- and its absence is
        # exactly what tells the validator only existence could be checked.
        *(
            ()
            if required_deck_height_mm is None
            else (
                MeasuredQuantity(
                    "required_deck_height_mm",
                    float(required_deck_height_mm),
                    "mm",
                    "slider_crank_deck_stack_up_throw_plus_rod_plus_compression_plus_clearance",
                ),
            )
        ),
        MeasuredQuantity(
            "deck_planar_area_mm2",
            deck.area_mm2,
            "mm2",
            "sum_of_coplanar_brep_face_areas_at_selected_deck_plane",
        ),
    )
    deck_relation = _measured_relation(
        "cylinder-deck-to-crank-main-axis",
        "measured_axis_to_datum_plane_distance",
        (
            FeatureReference("crankcase", "main_bearing_bore"),
            FeatureReference("crankcase", "cylinder_deck"),
        ),
        artifact_sha256,
        deck_quantities,
        deck_reason,
        status=deck_status,
    )
    return CrankcasePlacementMeasurement(
        main_bearing_bore=bearing,
        cylinder_deck=deck,
        ground_relation=ground,
        deck_relation=deck_relation,
    )


def _measure_placement_relations(
    features: Mapping[tuple[str, str], MeasuredCylindricalFeature],
    artifacts: Mapping[str, str],
) -> tuple[PlacementRelationEvidence, ...]:
    rod_big = features[("connecting_rod", "big_end_bore")]
    rod_small = features[("connecting_rod", "small_end_bore")]
    crank_main = features[("crankshaft_throw", "main_journal")]
    crank_rod = features[("crankshaft_throw", "rod_journal")]
    piston_pin = features[("piston", "wrist_pin_bore")]
    piston_outer = features[("piston", "outer_diameter")]
    liner_bore = features[("cylinder_liner", "cylinder_bore")]

    rod_axis_error = _axis_error_deg(rod_big.axis, rod_small.axis, 1.0)
    crank_axis_error = _axis_error_deg(crank_main.axis, crank_rod.axis, 1.0)
    pin_perpendicular_error = _axis_error_deg(piston_pin.axis, piston_outer.axis, 0.0)
    piston_liner_axis_error = _axis_error_deg(piston_outer.axis, liner_bore.axis, 1.0)
    piston_liner_offset = math.dist(piston_outer.axis_offset_mm, liner_bore.axis_offset_mm)
    if max(rod_axis_error, crank_axis_error, pin_perpendicular_error, piston_liner_axis_error) > 1e-5:
        raise ValueError("measured engine joint axes do not have the required orientation")
    if piston_liner_offset > 1e-5:
        raise ValueError("measured piston and liner axes are not coaxial in their recipe frames")

    rod_distance = math.dist(rod_big.axis_offset_mm, rod_small.axis_offset_mm)
    crank_throw = math.dist(crank_main.axis_offset_mm, crank_rod.axis_offset_mm)
    piston_datum = min(lower for lower, _upper in piston_outer.axial_intervals_mm)
    pin_axis_level = _dot(piston_pin.axis_offset_mm, piston_outer.axis)
    pin_height = pin_axis_level - piston_datum
    if min(rod_distance, crank_throw, pin_height) <= 0.0:
        raise ValueError("measured engine placement dimensions must be positive")

    return (
        _measured_relation(
            "connecting-rod-centre-distance",
            "parallel_axis_distance",
            (
                FeatureReference("connecting_rod", "big_end_bore"),
                FeatureReference("connecting_rod", "small_end_bore"),
            ),
            artifacts,
            (
                MeasuredQuantity(
                    "centre_distance_mm",
                    rod_distance,
                    "mm",
                    "distance_between_measured_bore_axes",
                ),
                MeasuredQuantity(
                    "axis_parallel_error_deg",
                    rod_axis_error,
                    "deg",
                    "angle_between_measured_bore_axes",
                ),
            ),
            "rod centre distance is measured between its two produced bore axes",
        ),
        _measured_relation(
            "crank-throw",
            "parallel_axis_distance",
            (
                FeatureReference("crankshaft_throw", "main_journal"),
                FeatureReference("crankshaft_throw", "rod_journal"),
            ),
            artifacts,
            (
                MeasuredQuantity(
                    "throw_mm",
                    crank_throw,
                    "mm",
                    "distance_between_measured_journal_axes",
                ),
                MeasuredQuantity(
                    "axis_parallel_error_deg",
                    crank_axis_error,
                    "deg",
                    "angle_between_measured_journal_axes",
                ),
            ),
            "crank throw is measured between main- and rod-journal axes",
        ),
        _measured_relation(
            "piston-pin-axis-height",
            "axis_height_from_open_end",
            (
                FeatureReference("piston", "wrist_pin_bore"),
                FeatureReference("piston", "outer_diameter"),
            ),
            artifacts,
            (
                MeasuredQuantity(
                    "pin_axis_height_mm",
                    pin_height,
                    "mm",
                    "bore_axis_projection_minus_outer_cylinder_lower_bound",
                ),
                MeasuredQuantity(
                    "axis_perpendicular_error_deg",
                    pin_perpendicular_error,
                    "deg",
                    "angle_between_measured_pin_and_piston_axes",
                ),
            ),
            "piston pin height is measured from the produced open-end datum",
        ),
        _measured_relation(
            "piston-liner-common-axis",
            "coaxial_sliding_axis",
            (
                FeatureReference("piston", "outer_diameter"),
                FeatureReference("cylinder_liner", "cylinder_bore"),
            ),
            artifacts,
            (
                MeasuredQuantity(
                    "axis_offset_mm",
                    piston_liner_offset,
                    "mm",
                    "distance_between_measured_cylinder_axes",
                ),
                MeasuredQuantity(
                    "axis_parallel_error_deg",
                    piston_liner_axis_error,
                    "deg",
                    "angle_between_measured_cylinder_axes",
                ),
            ),
            "piston and liner produced cylinders establish one sliding axis",
        ),
    )


def default_functional_mobility_contract() -> FunctionalMobilityContract:
    """Quotient fully-floating wrist-pin spin from functional slider-crank DOF."""

    passive = PassiveMotionDOF(
        id="floating-wrist-pin-spin",
        component_id="wrist_pin",
        motion_kind="rotation_about_measured_pin_axis",
        feature_ref=FeatureReference("wrist_pin", "outer_diameter"),
        related_interface_ids=("pin-to-piston-boss", "pin-to-rod-small-end"),
        rationale=(
            "The fully floating pin may spin inside both measured clearance fits, but that "
            "spin changes no crank, rod, or piston generalized coordinate."
        ),
    )
    return FunctionalMobilityContract(
        expected_functional_dof=1,
        passive_dofs=(passive,),
        accounting_rule=(
            "functional_dof = geometrically verified total_dof - independently free "
            "passive bearing-member rotations"
        ),
        rationale=(
            "Report the slider-crank input/output mobility, while listing and reproducibly "
            "quotienting bearing-member spin that does not actuate the mechanism."
        ),
    )


def build_verified_mating_set(
    *,
    mating_set_id: str,
    size_facts: Sequence[HostOwnedSizeFact],
    requirements: Sequence[CylindricalFitRequirement],
    artifact_sha256: Mapping[str, str],
    measured_features: Sequence[MeasuredCylindricalFeature],
    ground_relation: PlacementRelationEvidence,
    deck_relation: PlacementRelationEvidence,
    mobility_contract: FunctionalMobilityContract | None = None,
    closure_declarations: ClosureDeclarationSet | None = None,
) -> VerifiedMatingSet:
    """Build with local fits plus hash-bound whole-set closure evidence."""

    artifacts = tuple(
        ArtifactBinding(component_id, digest)
        for component_id, digest in sorted(artifact_sha256.items())
    )
    artifact_map = {item.component_id: item.artifact_sha256 for item in artifacts}
    features = tuple(
        sorted(measured_features, key=lambda item: (item.component_id, item.feature_id))
    )
    by_feature = _feature_map(features)
    if not _REQUIRED_FEATURES.issubset(by_feature):
        missing = sorted(_REQUIRED_FEATURES - set(by_feature))
        raise ValueError(f"verified mating set is missing measured features: {missing}")
    if any(
        feature.component_id not in artifact_map
        or feature.artifact_sha256 != artifact_map[feature.component_id]
        for feature in features
    ):
        raise ValueError("measured mating features are stale for the artifact map")

    ordered_requirements = tuple(sorted(requirements, key=lambda item: item.id))
    if {item.id for item in ordered_requirements} != _REQUIRED_INTERFACE_IDS:
        raise ValueError("verified engine mating set must contain exactly four interfaces")
    facts = tuple(sorted(size_facts, key=lambda item: item.id))
    if {item.host_fact_id for item in ordered_requirements} - {item.id for item in facts}:
        raise ValueError("mating requirement references an unknown host-owned size fact")

    verdicts = []
    for requirement in ordered_requirements:
        hole = by_feature[(requirement.hole_component_id, requirement.hole_feature_id)]
        shaft = by_feature[(requirement.shaft_component_id, requirement.shaft_feature_id)]
        verdict = verify_cylindrical_fit(
            requirement,
            hole,
            shaft,
            expected_artifact_sha256=artifact_map,
        )
        if verdict.status is not VerdictStatus.VERIFIED_CORRECT:
            raise ValueError(f"{requirement.id}: measured mating fit is {verdict.status.value}")
        verdicts.append(verdict)

    if ground_relation.id != "crankshaft-main-axis-to-ground":
        raise ValueError("mating set requires an explicit crankshaft-to-ground relation")
    if deck_relation.id != "cylinder-deck-to-crank-main-axis":
        raise ValueError("mating set requires an explicit cylinder-deck datum relation")
    for relation in (ground_relation, deck_relation):
        if any(
            binding.component_id not in artifact_map
            or binding.artifact_sha256 != artifact_map[binding.component_id]
            for binding in relation.artifact_bindings
        ):
            raise ValueError(f"{relation.id}: relation is stale for the artifact map")

    placement = _measure_placement_relations(by_feature, artifact_map)
    mobility = mobility_contract or default_functional_mobility_contract()
    raw: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "mating_set_id": mating_set_id,
        "size_facts": facts,
        "requirements": ordered_requirements,
        "artifacts": artifacts,
        "measured_features": features,
        "fit_verdicts": tuple(verdicts),
        "placement_relations": placement,
        "ground_relation": ground_relation,
        "deck_relation": deck_relation,
        "mobility_contract": mobility,
    }
    source_evidence_sha256 = _canonical_sha256(_base_manifest_payload(raw))
    closure_evidence = verify_relation_derived_closure(
        closure_declarations,
        expected_artifact_sha256=artifact_map,
        source_evidence_sha256=source_evidence_sha256,
    )
    raw["closure_declarations"] = closure_declarations
    raw["closure_evidence"] = closure_evidence
    digest = _canonical_sha256(_manifest_payload(raw))
    return VerifiedMatingSet(canonical_sha256=digest, **raw)


def _fit_dict(requirement: CylindricalFitRequirement) -> dict[str, Any]:
    fit = requirement.fit
    return {
        "id": requirement.id,
        "host_fact_id": requirement.host_fact_id,
        "hole_component_id": requirement.hole_component_id,
        "hole_feature_id": requirement.hole_feature_id,
        "shaft_component_id": requirement.shaft_component_id,
        "shaft_feature_id": requirement.shaft_feature_id,
        "running_fit_required": requirement.running_fit_required,
        "fit": {
            "basic_size_mm": fit.basic_size_mm,
            "designation": fit.designation,
            "fit_class": fit.fit_class.value,
            "hole_limits_mm": [fit.hole_limits.lower_mm, fit.hole_limits.upper_mm],
            "shaft_limits_mm": [fit.shaft_limits.lower_mm, fit.shaft_limits.upper_mm],
            "standard_basis": fit.standard_basis,
        },
    }


def _feature_dict(feature: MeasuredCylindricalFeature) -> dict[str, Any]:
    return {
        "component_id": feature.component_id,
        "feature_id": feature.feature_id,
        "role": feature.role,
        "diameter_mm": feature.diameter_mm,
        "artifact_sha256": feature.artifact_sha256,
        "axis": list(feature.axis),
        "axis_offset_mm": list(feature.axis_offset_mm),
        "axial_intervals_mm": [list(item) for item in feature.axial_intervals_mm],
        "method": feature.method,
    }


def _relation_dict(relation: PlacementRelationEvidence) -> dict[str, Any]:
    return {
        "id": relation.id,
        "relation_kind": relation.relation_kind,
        "feature_refs": [
            {"component_id": item.component_id, "feature_id": item.feature_id}
            for item in relation.feature_refs
        ],
        "evidence_kind": relation.evidence_kind.value,
        "status": relation.status.value,
        "reason": relation.reason,
        "artifact_bindings": [
            {
                "component_id": item.component_id,
                "artifact_sha256": item.artifact_sha256,
            }
            for item in relation.artifact_bindings
        ],
        "quantities": [
            {
                "id": item.id,
                "value": item.value,
                "unit": item.unit,
                "method": item.method,
            }
            for item in relation.quantities
        ],
    }


def _mobility_dict(contract: FunctionalMobilityContract) -> dict[str, Any]:
    return {
        "expected_functional_dof": contract.expected_functional_dof,
        "accounting_rule": contract.accounting_rule,
        "rationale": contract.rationale,
        "passive_dofs": [
            {
                "id": item.id,
                "component_id": item.component_id,
                "motion_kind": item.motion_kind,
                "feature_ref": {
                    "component_id": item.feature_ref.component_id,
                    "feature_id": item.feature_ref.feature_id,
                },
                "related_interface_ids": list(item.related_interface_ids),
                "rationale": item.rationale,
            }
            for item in contract.passive_dofs
        ],
    }


def _base_manifest_payload(manifest: VerifiedMatingSet | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(manifest, Mapping):
        return {
            "contract_version": manifest["contract_version"],
            "mating_set_id": manifest["mating_set_id"],
            "size_facts": [
                {
                    "id": item.id,
                    "basic_size_mm": item.basic_size_mm,
                    "shaft_component_id": item.shaft_component_id,
                    "shaft_parameter_key": item.shaft_parameter_key,
                }
                for item in manifest["size_facts"]
            ],
            "requirements": [_fit_dict(item) for item in manifest["requirements"]],
            "artifacts": [
                {
                    "component_id": item.component_id,
                    "artifact_sha256": item.artifact_sha256,
                }
                for item in manifest["artifacts"]
            ],
            "measured_features": [
                _feature_dict(item) for item in manifest["measured_features"]
            ],
            "fit_verdicts": [item.to_dict() for item in manifest["fit_verdicts"]],
            "placement_relations": [
                _relation_dict(item) for item in manifest["placement_relations"]
            ],
            "ground_relation": _relation_dict(manifest["ground_relation"]),
            "deck_relation": _relation_dict(manifest["deck_relation"]),
            "mobility_contract": _mobility_dict(manifest["mobility_contract"]),
        }
    return {
        "contract_version": manifest.contract_version,
        "mating_set_id": manifest.mating_set_id,
        "size_facts": [
            {
                "id": item.id,
                "basic_size_mm": item.basic_size_mm,
                "shaft_component_id": item.shaft_component_id,
                "shaft_parameter_key": item.shaft_parameter_key,
            }
            for item in manifest.size_facts
        ],
        "requirements": [_fit_dict(item) for item in manifest.requirements],
        "artifacts": [
            {
                "component_id": item.component_id,
                "artifact_sha256": item.artifact_sha256,
            }
            for item in manifest.artifacts
        ],
        "measured_features": [_feature_dict(item) for item in manifest.measured_features],
        "fit_verdicts": [item.to_dict() for item in manifest.fit_verdicts],
        "placement_relations": [
            _relation_dict(item) for item in manifest.placement_relations
        ],
        "ground_relation": _relation_dict(manifest.ground_relation),
        "deck_relation": _relation_dict(manifest.deck_relation),
        "mobility_contract": _mobility_dict(manifest.mobility_contract),
    }


def _manifest_payload(manifest: VerifiedMatingSet | Mapping[str, Any]) -> dict[str, Any]:
    payload = _base_manifest_payload(manifest)
    if isinstance(manifest, Mapping):
        declarations = manifest["closure_declarations"]
        evidence = manifest["closure_evidence"]
    else:
        declarations = manifest.closure_declarations
        evidence = manifest.closure_evidence
    payload["closure_declarations"] = (
        declarations.to_dict() if declarations is not None else None
    )
    payload["closure_evidence"] = evidence.to_dict()
    return payload


def _serialized_closure_source_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: payload[key]
        for key in (
            "contract_version",
            "mating_set_id",
            "size_facts",
            "requirements",
            "artifacts",
            "measured_features",
            "fit_verdicts",
            "placement_relations",
            "ground_relation",
            "deck_relation",
            "mobility_contract",
        )
    }


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _measured_datum_relation_problem(
    relation: Mapping[str, Any],
    *,
    expected_refs: set[tuple[str, str]],
    expected_components: set[str],
    required_quantities: set[str],
) -> tuple[str | None, dict[str, float]]:
    if relation.get("evidence_kind") != PlacementEvidenceKind.MEASURED.value:
        return "relation is not measured", {}
    if relation.get("status") not in {
        VerdictStatus.VERIFIED_CORRECT.value,
        VerdictStatus.VERIFIED_WRONG.value,
    }:
        return "measured relation lacks a witnessed verdict", {}
    refs = {
        (str(item["component_id"]), str(item["feature_id"]))
        for item in relation["feature_refs"]
    }
    if refs != expected_refs:
        return "measured relation feature references are invalid", {}
    components = {str(item["component_id"]) for item in relation["artifact_bindings"]}
    if components != expected_components:
        return "measured relation artifact bindings are incomplete", {}
    raw_quantities = relation["quantities"]
    quantities = {str(item["id"]): float(item["value"]) for item in raw_quantities}
    if (
        len(quantities) != len(raw_quantities)
        or not required_quantities.issubset(quantities)
        or any(not math.isfinite(value) for value in quantities.values())
        or any(not str(item["unit"]) or not str(item["method"]) for item in raw_quantities)
    ):
        return "measured relation quantities are incomplete or invalid", {}
    return None, quantities


def _quantity_vector(quantities: Mapping[str, float], prefix: str) -> tuple[float, float, float]:
    return tuple(quantities[f"{prefix}_{axis}"] for axis in ("x", "y", "z"))  # type: ignore[return-value]


def _manifest_semantic_problem(
    payload: Mapping[str, Any],
    artifacts: Mapping[str, str],
) -> str | None:
    requirements = {item["id"]: item for item in payload["requirements"]}
    if set(requirements) != _REQUIRED_INTERFACE_IDS:
        return "verified mating-set requirements do not cover exactly four interfaces"
    features = {
        (item["component_id"], item["feature_id"]): item
        for item in payload["measured_features"]
    }
    if not _REQUIRED_FEATURES.issubset(features):
        return "verified mating-set is missing required measured cylindrical features"
    for feature in features.values():
        if feature["artifact_sha256"] != artifacts.get(feature["component_id"]):
            return "verified mating-set feature is stale for its artifact"
        intervals = feature["axial_intervals_mm"]
        if not intervals or any(
            len(interval) != 2
            or not all(math.isfinite(float(value)) for value in interval)
            or float(interval[0]) >= float(interval[1])
            for interval in intervals
        ):
            return "verified mating-set feature lacks bounded axial intervals"

    verdicts = {item["check_id"]: item for item in payload["fit_verdicts"]}
    for interface_id, requirement in requirements.items():
        check_id = f"cylindrical-fit:{interface_id}"
        verdict = verdicts[check_id]
        hole = features[
            (requirement["hole_component_id"], requirement["hole_feature_id"])
        ]
        shaft = features[
            (requirement["shaft_component_id"], requirement["shaft_feature_id"])
        ]
        hole_diameter = float(hole["diameter_mm"])
        shaft_diameter = float(shaft["diameter_mm"])
        fit = requirement["fit"]
        hole_limits = tuple(float(value) for value in fit["hole_limits_mm"])
        shaft_limits = tuple(float(value) for value in fit["shaft_limits_mm"])
        observed = verdict["observed"]
        if (
            verdict["status"] != VerdictStatus.VERIFIED_CORRECT.value
            or fit["fit_class"] != "clearance"
            or hole_diameter <= shaft_diameter
            or not hole_limits[0] - 1e-5 <= hole_diameter <= hole_limits[1] + 1e-5
            or not shaft_limits[0] - 1e-5 <= shaft_diameter <= shaft_limits[1] + 1e-5
            or float(observed["measured_hole_diameter_mm"]) != hole_diameter
            or float(observed["measured_shaft_diameter_mm"]) != shaft_diameter
            or observed["hole_artifact_sha256"] != hole["artifact_sha256"]
            or observed["shaft_artifact_sha256"] != shaft["artifact_sha256"]
            or observed["host_fact_id"] != requirement["host_fact_id"]
        ):
            return f"{interface_id}: serialized fit evidence is inconsistent"

    placement = {item["id"]: item for item in payload["placement_relations"]}
    if set(placement) != {
        "connecting-rod-centre-distance",
        "crank-throw",
        "piston-pin-axis-height",
        "piston-liner-common-axis",
    }:
        return "verified mating-set placement evidence is incomplete"
    if any(
        relation["evidence_kind"] != PlacementEvidenceKind.MEASURED.value
        or relation["status"] != VerdictStatus.VERIFIED_CORRECT.value
        or not relation["quantities"]
        for relation in placement.values()
    ):
        return "verified mating-set local placement evidence is not measured correct"

    ground = payload["ground_relation"]
    deck = payload["deck_relation"]
    if ground["id"] != "crankshaft-main-axis-to-ground":
        return "verified mating-set ground relation is missing"
    if deck["id"] != "cylinder-deck-to-crank-main-axis":
        return "verified mating-set deck relation is missing"
    for relation in (ground, deck):
        if any(
            item["artifact_sha256"] != artifacts.get(item["component_id"])
            for item in relation["artifact_bindings"]
        ):
            return f"{relation['id']}: measured datum relation is stale"

    if ground["evidence_kind"] == PlacementEvidenceKind.MEASURED.value:
        coordinate_ids = {
            f"{prefix}_{axis}"
            for prefix in (
                "ground_axis_point_mm",
                "ground_axis_direction",
                "crank_axis_point_mm",
                "crank_axis_direction",
            )
            for axis in ("x", "y", "z")
        }
        problem, quantities = _measured_datum_relation_problem(
            ground,
            expected_refs={
                ("crankcase", "main_bearing_bore"),
                ("crankshaft_throw", "main_journal"),
            },
            expected_components={"crankcase", "crankshaft_throw"},
            required_quantities={
                *coordinate_ids,
                "main_bearing_bore_diameter_mm",
                "main_journal_diameter_mm",
                "diametral_clearance_mm",
            },
        )
        if problem is not None:
            return f"{ground['id']}: {problem}"
        bore = quantities["main_bearing_bore_diameter_mm"]
        journal = quantities["main_journal_diameter_mm"]
        clearance = quantities["diametral_clearance_mm"]
        direction = _quantity_vector(quantities, "ground_axis_direction")
        crank_direction = _quantity_vector(quantities, "crank_axis_direction")
        expected_status = (
            VerdictStatus.VERIFIED_CORRECT.value
            if clearance > 0.0
            else VerdictStatus.VERIFIED_WRONG.value
        )
        if (
            bore <= 0.0
            or journal <= 0.0
            or not math.isclose(clearance, bore - journal, abs_tol=1e-9)
            or not math.isclose(_dot(direction, direction), 1.0, abs_tol=1e-7)
            or not math.isclose(_dot(crank_direction, crank_direction), 1.0, abs_tol=1e-7)
            or ground["status"] != expected_status
        ):
            return "verified mating-set measured ground relation is inconsistent"

    if deck["evidence_kind"] == PlacementEvidenceKind.MEASURED.value:
        coordinate_ids = {
            f"{prefix}_{axis}"
            for prefix in (
                "deck_plane_point_mm",
                "deck_plane_normal",
                "main_bearing_axis_point_mm",
                "main_bearing_axis_direction",
            )
            for axis in ("x", "y", "z")
        }
        problem, quantities = _measured_datum_relation_problem(
            deck,
            expected_refs={
                ("crankcase", "main_bearing_bore"),
                ("crankcase", "cylinder_deck"),
            },
            expected_components={"crankcase"},
            required_quantities={
                *coordinate_ids,
                "deck_height_mm",
                "axis_to_deck_normal_perpendicular_error_deg",
                "perpendicularity_tolerance_deg",
                "deck_planar_area_mm2",
            },
        )
        if problem is not None:
            return f"{deck['id']}: {problem}"
        plane_point = _quantity_vector(quantities, "deck_plane_point_mm")
        normal = _quantity_vector(quantities, "deck_plane_normal")
        axis_point = _quantity_vector(quantities, "main_bearing_axis_point_mm")
        axis_direction = _quantity_vector(quantities, "main_bearing_axis_direction")
        separation = tuple(plane_point[index] - axis_point[index] for index in range(3))
        height = quantities["deck_height_mm"]
        error = quantities["axis_to_deck_normal_perpendicular_error_deg"]
        tolerance = quantities["perpendicularity_tolerance_deg"]
        # `height > 0.0` only asks whether a deck EXISTS above the crank axis. It
        # cannot tell an adequate deck from one 117 mm too low, which is exactly how
        # AC-06's -117 mm deck clearance passed every upstream check and only
        # surfaced as a collision in the 720-degree sweep.
        #
        # `required_deck_height_mm` is the kinematic stack-up
        # (throw + rod centres + compression height + clearance). When the manifest
        # declares it, the deck must actually reach it. When it does not, the height
        # is only checked for existence -- and that limitation is surfaced below
        # rather than being allowed to read as a clean pass.
        height_adequate = deck_height_is_adequate(
            height, quantities.get("required_deck_height_mm")
        )
        expected_status = (
            VerdictStatus.VERIFIED_CORRECT.value
            if height_adequate and error <= tolerance
            else VerdictStatus.VERIFIED_WRONG.value
        )
        if (
            tolerance < 0.0
            or quantities["deck_planar_area_mm2"] <= 0.0
            or not math.isclose(_dot(normal, normal), 1.0, abs_tol=1e-7)
            or not math.isclose(_dot(axis_direction, axis_direction), 1.0, abs_tol=1e-7)
            or not math.isclose(height, abs(_dot(separation, normal)), abs_tol=1e-9)
            or not math.isclose(error, _axis_error_deg(axis_direction, normal, 0.0), abs_tol=1e-9)
            or deck["status"] != expected_status
        ):
            return "verified mating-set measured deck relation is inconsistent"

    mobility = payload["mobility_contract"]
    passive = {item["id"]: item for item in mobility["passive_dofs"]}
    if (
        mobility["expected_functional_dof"] != 1
        or "floating-wrist-pin-spin" not in passive
        or set(passive["floating-wrist-pin-spin"]["related_interface_ids"])
        != {"pin-to-piston-boss", "pin-to-rod-small-end"}
        or "functional_dof" not in mobility["accounting_rule"]
    ):
        return "verified mating-set functional mobility accounting is invalid"

    source_evidence_sha256 = _canonical_sha256(
        _serialized_closure_source_payload(payload)
    )
    expected_closure = verify_relation_derived_closure(
        payload.get("closure_declarations"),
        expected_artifact_sha256=artifacts,
        source_evidence_sha256=source_evidence_sha256,
    )
    if payload.get("closure_evidence") != expected_closure.to_dict():
        return "verified mating-set whole-set closure evidence is absent or inconsistent"
    return None


def _serialized_problem(
    manifest: VerifiedMatingSet | Mapping[str, Any] | None,
    expected_artifact_sha256: Mapping[str, str],
) -> tuple[str | None, Mapping[str, Any] | None]:
    if manifest is None:
        return "verified mating-set manifest was not supplied", None
    try:
        payload = manifest.to_dict() if isinstance(manifest, VerifiedMatingSet) else dict(manifest)
        digest = payload.pop("canonical_sha256")
        if not isinstance(digest, str) or digest != _canonical_sha256(payload):
            return "verified mating-set canonical digest is invalid", None
        if payload.get("contract_version") != CONTRACT_VERSION:
            return "verified mating-set contract version is unsupported", None
        artifacts = {
            item["component_id"]: item["artifact_sha256"]
            for item in payload["artifacts"]
        }
        if artifacts != dict(expected_artifact_sha256):
            return "verified mating-set artifact bindings are absent or stale", None
        statuses = {
            item["check_id"]: item["status"] for item in payload["fit_verdicts"]
        }
        expected_checks = {f"cylindrical-fit:{item}" for item in _REQUIRED_INTERFACE_IDS}
        if set(statuses) != expected_checks:
            return "verified mating-set does not cover exactly four required fits", None
        if any(status != VerdictStatus.VERIFIED_CORRECT.value for status in statuses.values()):
            return "verified mating-set contains a non-correct fit verdict", None
        semantic_problem = _manifest_semantic_problem(payload, artifacts)
        if semantic_problem is not None:
            return semantic_problem, None
        return None, payload
    except (KeyError, TypeError, ValueError):
        return "verified mating-set structure is invalid", None


def verify_mating_set_binding(
    manifest: VerifiedMatingSet | Mapping[str, Any] | None,
    *,
    expected_artifact_sha256: Mapping[str, str],
) -> AssemblyVerdict:
    """Verify presence, integrity, freshness, and four measured fit verdicts."""

    problem, payload = _serialized_problem(manifest, expected_artifact_sha256)
    if problem is not None:
        return AssemblyVerdict(
            check_id="verified-mating-set:binding",
            category="verified_mating_set",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=problem,
            observed={"expected_artifact_sha256": dict(expected_artifact_sha256)},
            method_class="canonical_measured_mating_manifest",
            evidence_scope=EvidenceScope.MEASURED_MATING_INTERFACE,
        )
    assert payload is not None
    return AssemblyVerdict(
        check_id="verified-mating-set:binding",
        category="verified_mating_set",
        status=VerdictStatus.VERIFIED_CORRECT,
        reason="canonical mating manifest binds four measured fits to current artifacts",
        observed={
            "mating_set_id": payload["mating_set_id"],
            "canonical_sha256": (
                manifest.canonical_sha256
                if isinstance(manifest, VerifiedMatingSet)
                else manifest["canonical_sha256"]
            ),
        },
        method_class="canonical_measured_mating_manifest",
        evidence_scope=EvidenceScope.MEASURED_MATING_INTERFACE,
    )


def verify_mating_set_for_motion(
    manifest: VerifiedMatingSet | Mapping[str, Any] | None,
    *,
    expected_artifact_sha256: Mapping[str, str],
) -> AssemblyVerdict:
    """Phase D prerequisite: current mating plus measured crank grounding."""

    binding = verify_mating_set_binding(
        manifest,
        expected_artifact_sha256=expected_artifact_sha256,
    )
    if binding.status is not VerdictStatus.VERIFIED_CORRECT:
        return AssemblyVerdict(
            check_id="verified-mating-set:motion-prerequisite",
            category="motion_mating_prerequisite",
            status=binding.status,
            reason=binding.reason,
            observed=binding.observed,
            method_class=binding.method_class,
            evidence_scope=binding.evidence_scope,
        )
    payload = manifest.to_dict() if isinstance(manifest, VerifiedMatingSet) else dict(manifest)
    ground = payload["ground_relation"]
    deck = payload["deck_relation"]
    unmeasured = [
        relation
        for relation in (ground, deck)
        if relation["evidence_kind"] != PlacementEvidenceKind.MEASURED.value
    ]
    if unmeasured:
        return AssemblyVerdict(
            check_id="verified-mating-set:motion-prerequisite",
            category="motion_mating_prerequisite",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=(
                "engine ground/deck placement is declared, not fully measured from "
                "crankcase bearings and the liner deck datum chain"
            ),
            observed={
                "mating_set_sha256": payload["canonical_sha256"],
                "unmeasured_relations": unmeasured,
            },
            method_class="canonical_measured_mating_manifest",
            evidence_scope=EvidenceScope.DECLARED_PLACEMENT,
        )
    wrong = [
        relation
        for relation in (ground, deck)
        if relation["status"] == VerdictStatus.VERIFIED_WRONG.value
    ]
    if wrong:
        return AssemblyVerdict(
            check_id="verified-mating-set:motion-prerequisite",
            category="motion_mating_prerequisite",
            status=VerdictStatus.VERIFIED_WRONG,
            reason="measured crankcase ground/deck placement violates its geometric contract",
            observed={
                "mating_set_sha256": payload["canonical_sha256"],
                "wrong_relations": wrong,
            },
            method_class="canonical_measured_mating_manifest",
            evidence_scope=EvidenceScope.MEASURED_MATING_INTERFACE,
        )

    closure = payload["closure_evidence"]
    closure_status = VerdictStatus(closure["status"])
    if closure_status is not VerdictStatus.VERIFIED_CORRECT:
        closure_reasons = [
            item["reason"]
            for item in closure["verdicts"]
            if item["status"] != VerdictStatus.VERIFIED_CORRECT.value
        ]
        return AssemblyVerdict(
            check_id="verified-mating-set:motion-prerequisite",
            category="motion_mating_prerequisite",
            status=closure_status,
            reason="whole-set relation-derived closure failed: " + "; ".join(closure_reasons),
            observed={
                "mating_set_sha256": payload["canonical_sha256"],
                "closure_evidence_sha256": closure["canonical_sha256"],
                "closure_verdicts": closure["verdicts"],
            },
            method_class="relation_derived_continuous_interval_closure",
            evidence_scope=EvidenceScope.KINEMATIC_MODEL,
        )
    return AssemblyVerdict(
        check_id="verified-mating-set:motion-prerequisite",
        category="motion_mating_prerequisite",
        status=VerdictStatus.VERIFIED_CORRECT,
        reason=(
            "all moving and grounding interfaces are measured, current, and satisfy "
            "whole-set relation-derived closure"
        ),
        observed={
            "mating_set_sha256": payload["canonical_sha256"],
            "closure_evidence_sha256": closure["canonical_sha256"],
        },
        method_class="relation_derived_continuous_interval_closure",
        evidence_scope=EvidenceScope.KINEMATIC_MODEL,
    )


__all__ = [
    "ArtifactBinding",
    "CONTRACT_VERSION",
    "CrankcasePlacementMeasurement",
    "FeatureReference",
    "FunctionalMobilityContract",
    "MeasuredQuantity",
    "PassiveMotionDOF",
    "PlacementEvidenceKind",
    "PlacementRelationEvidence",
    "VerifiedMatingSet",
    "build_verified_mating_set",
    "declared_crank_ground_relation",
    "declared_cylinder_deck_relation",
    "default_functional_mobility_contract",
    "measure_crankcase_placement",
    "verify_mating_set_binding",
    "verify_mating_set_for_motion",
]
