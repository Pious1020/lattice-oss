from __future__ import annotations

import ast
import hashlib
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import cadquery as cq
import pytest

import agent_orchestrator.verification_adapters as verification_adapters
from agent_orchestrator.cad_verification import (
    EXHAUST_MANIFOLD_CHECK_ID,
    HELICAL_GEAR_CHECK_ID,
    PLANETARY_MESH_CHECK_ID,
    PUMP_VOLUTE_CHECK_ID,
    RUNNER_TOPOLOGY_CHECK_ID,
    VerificationContractError as CadVerificationContractError,
    _WITNESS_ASSERTION_IDS_BY_KIND,
    _hard_part_status,
)
from agent_orchestrator.witness_incidence import (
    AnalyticGearFlankWitness,
    IncidenceCheck,
    IncidenceChecker,
    IncidencePolicy,
    Polyline,
    SpiralCenterlineWitness,
    SweptCenterlineWitness,
    TriangleBoundaryOracle,
    WitnessClaim,
    WitnessContractError,
    _gear_surface_samples,
    validate_witness_manifest,
    verify_witness_incidence,
    witness_manifest_bytes,
)


ARTIFACT_SHA256 = "a" * 64
CONSTRUCTION_RECORD_SHA256 = "c" * 64


def _raw_manifest() -> dict[str, object]:
    return {
        "contract_version": "lattice.construction-witness/1",
        "artifact_sha256": ARTIFACT_SHA256,
        "construction_record_sha256": CONSTRUCTION_RECORD_SHA256,
        "witnesses": [
            {
                "id": "runner-a",
                "kind": "swept_centerline",
                "curve": {
                    "family": "polyline",
                    "points_mm": [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]],
                },
                "merge_point_mm": [10.0, 0.0, 0.0],
                "premerge_end_fraction": 0.9,
            },
            {
                "id": "sun-drive-flank",
                "kind": "analytic_gear_flank_pitch_cylinder",
                "origin_mm": [0.0, 0.0, 0.0],
                "axis": [0.0, 0.0, 1.0],
                "radial_reference": [1.0, 0.0, 0.0],
                "pitch_radius_mm": 18.0,
                "normal_pressure_angle_deg": 20.0,
                "helix_angle_deg": 15.0,
                "hand": "right",
                "flank": "drive",
                "tooth_phase_deg": 0.0,
                "face_width_mm": 12.0,
                "roll_range": [0.2, 0.8],
            },
            {
                "id": "volute-passage",
                "kind": "spiral_centerline_throat_section",
                "curve": {
                    "family": "polyline",
                    "points_mm": [
                        [
                            (65.0 + 10.0 * index / 36.0) * math.cos(math.pi * index / 36.0),
                            (65.0 + 10.0 * index / 36.0) * math.sin(math.pi * index / 36.0),
                            0.0,
                        ]
                        for index in range(37)
                    ],
                },
                "axis_origin_mm": [0.0, 0.0, 0.0],
                "axis": [0.0, 0.0, 1.0],
                "passage_height_direction": [0.0, 0.0, 1.0],
                "throat": {
                    "origin_mm": [30.0, 0.0, 0.0],
                    "normal": [0.0, 1.0, 0.0],
                    "radial_reference": [1.0, 0.0, 0.0],
                },
                "cutwater_direction": [1.0, 0.0, 0.0],
            },
        ],
    }


def test_manifest_is_strict_hash_bound_and_locator_only() -> None:
    manifest = validate_witness_manifest(
        _raw_manifest(),
        expected_artifact_sha256=ARTIFACT_SHA256,
        expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
    )

    payload = witness_manifest_bytes(
        _raw_manifest(),
        expected_artifact_sha256=ARTIFACT_SHA256,
        expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
    )
    assert len(manifest.witnesses) == 3
    assert payload.endswith(b"\n")
    assert manifest.canonical_sha256 == hashlib.sha256(payload).hexdigest()

    wrong_artifact = _raw_manifest()
    wrong_artifact["artifact_sha256"] = "b" * 64
    with pytest.raises(WitnessContractError, match="STEP artifact"):
        validate_witness_manifest(
            wrong_artifact,
            expected_artifact_sha256=ARTIFACT_SHA256,
            expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
        )

    wrong_record = _raw_manifest()
    wrong_record["construction_record_sha256"] = "d" * 64
    with pytest.raises(WitnessContractError, match="construction record"):
        validate_witness_manifest(
            wrong_record,
            expected_artifact_sha256=ARTIFACT_SHA256,
            expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
        )

    missing_record = _raw_manifest()
    missing_record.pop("construction_record_sha256")
    with pytest.raises(WitnessContractError, match="fields do not match"):
        validate_witness_manifest(
            missing_record,
            expected_artifact_sha256=ARTIFACT_SHA256,
            expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
        )

    declared_result = _raw_manifest()
    declared_result["witnesses"][0]["measured_length_mm"] = 10.0  # type: ignore[index]
    with pytest.raises(WitnessContractError, match="fields do not match"):
        validate_witness_manifest(
            declared_result,
            expected_artifact_sha256=ARTIFACT_SHA256,
            expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
        )


def _typed_witness(kind: type[object]) -> object:
    manifest = validate_witness_manifest(
        _raw_manifest(),
        expected_artifact_sha256=ARTIFACT_SHA256,
        expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
    )
    return next(item for item in manifest.witnesses if isinstance(item, kind))


class _TubeOracle:
    def __init__(self, *, wander_after_x_mm: float | None = None) -> None:
        self.wander_after_x_mm = wander_after_x_mm

    def _offset(self, x_position: float) -> float:
        return (
            1.0
            if self.wander_after_x_mm is not None and x_position >= self.wander_after_x_mm
            else 0.0
        )

    def is_material(self, point_mm: tuple[float, float, float]) -> bool:
        offset = self._offset(point_mm[0])
        return math.hypot(point_mm[1] - offset, point_mm[2]) >= 2.0

    def ray_boundary_distance_mm(
        self,
        origin_mm: tuple[float, float, float],
        direction: tuple[float, float, float],
        maximum_distance_mm: float,
    ) -> float | None:
        offset = self._offset(origin_mm[0])
        relative_y = origin_mm[1] - offset
        relative_z = origin_mm[2]
        b = 2.0 * (relative_y * direction[1] + relative_z * direction[2])
        c = relative_y * relative_y + relative_z * relative_z - 4.0
        discriminant = b * b - 4.0 * c
        if discriminant < 0.0:
            return None
        roots = [(-b - math.sqrt(discriminant)) / 2.0, (-b + math.sqrt(discriminant)) / 2.0]
        valid = [value for value in roots if 0.0 < value <= maximum_distance_mm]
        return min(valid) if valid else None

    def distance_to_boundary_mm(self, point_mm: tuple[float, float, float]) -> float:
        offset = self._offset(point_mm[0])
        return abs(math.hypot(point_mm[1] - offset, point_mm[2]) - 2.0)

    def boundary_points_near(
        self,
        points_mm: Sequence[tuple[float, float, float]],
        radius_mm: float,
    ) -> Sequence[tuple[float, float, float]]:
        x_position = sum(point[0] for point in points_mm) / len(points_mm)
        offset = self._offset(x_position)
        return tuple(
            (
                x_position,
                offset + 2.0 * math.cos(math.tau * index / 32),
                2.0 * math.sin(math.tau * index / 32),
            )
            for index in range(32)
        )


def test_swept_centreline_proves_actual_void_before_using_curve_length() -> None:
    witness = _typed_witness(SweptCenterlineWitness)
    assert isinstance(witness, SweptCenterlineWitness)

    correct = IncidenceChecker(_TubeOracle(), replay_admissible=True).verify_swept_centerline(
        witness,
        expected_bore_diameter_mm=4.0,
    )
    liar = IncidenceChecker(
        _TubeOracle(wander_after_x_mm=5.0),
        replay_admissible=True,
    ).verify_swept_centerline(witness, expected_bore_diameter_mm=4.0)

    assert correct.status == "verified_correct"
    assert correct.observed["centreline_length_mm"] == pytest.approx(10.0)
    assert liar.status == "verified_wrong"
    assert "wanders" in liar.reason


def test_under_sampled_curved_runner_could_not_verify() -> None:
    witness = SweptCenterlineWitness(
        "runner-coarse",
        Polyline(((0.0, 0.0, 0.0), (5.0, 5.0, 0.0), (10.0, 0.0, 0.0))),
        (10.0, 0.0, 0.0),
        0.9,
    )

    result = IncidenceChecker(_TubeOracle(), replay_admissible=True).verify_swept_centerline(
        witness,
        expected_bore_diameter_mm=4.0,
    )

    assert result.status == "not_verifiable"
    assert result.claim_verdict == "could_not_verify"
    assert result.observed["maximum_chord_sag_mm"] > 0.15


def test_unreplayed_witness_fails_closed() -> None:
    witness = _typed_witness(SweptCenterlineWitness)
    assert isinstance(witness, SweptCenterlineWitness)

    result = IncidenceChecker(_TubeOracle(), replay_admissible=False).verify_swept_centerline(
        witness,
        expected_bore_diameter_mm=4.0,
    )

    assert result.status == "not_verifiable"
    assert result.claim_verdict == "could_not_verify"
    assert result.method_class == "certified_by_replay_and_incidence"


def test_standalone_api_enforces_replay_then_binding_then_incidence_precedence() -> None:
    claim = WitnessClaim(
        "runner-bore",
        "swept_centerline",
        ("runner-a",),
        {"bore_diameter_mm": 4.0},
    )

    unreplayed = verify_witness_incidence(
        object(),
        {"malformed": "ignored because replay failed first"},
        claims=(claim,),
        expected_artifact_sha256=ARTIFACT_SHA256,
        expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
        replay_admissible=False,
    )
    mismatched = _raw_manifest()
    mismatched["construction_record_sha256"] = "d" * 64
    unbound = verify_witness_incidence(
        _TubeOracle(),
        mismatched,
        claims=(claim,),
        expected_artifact_sha256=ARTIFACT_SHA256,
        expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
        replay_admissible=True,
    )
    mismatched_step = _raw_manifest()
    mismatched_step["artifact_sha256"] = "b" * 64
    unbound_step = verify_witness_incidence(
        _TubeOracle(),
        mismatched_step,
        claims=(claim,),
        expected_artifact_sha256=ARTIFACT_SHA256,
        expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
        replay_admissible=True,
    )
    correct = verify_witness_incidence(
        _TubeOracle(),
        _raw_manifest(),
        claims=(claim,),
        expected_artifact_sha256=ARTIFACT_SHA256,
        expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
        replay_admissible=True,
    )
    liar = verify_witness_incidence(
        _TubeOracle(wander_after_x_mm=5.0),
        _raw_manifest(),
        claims=(claim,),
        expected_artifact_sha256=ARTIFACT_SHA256,
        expected_construction_record_sha256=CONSTRUCTION_RECORD_SHA256,
        replay_admissible=True,
    )

    assert unreplayed[0].claim_verdict == "could_not_verify"
    assert unbound[0].claim_verdict == "could_not_verify"
    assert unbound_step[0].claim_verdict == "could_not_verify"
    assert correct[0].status == "verified_correct"
    assert correct[0].method_class == "certified_by_replay_and_incidence"
    assert liar[0].status == "verified_wrong"


def test_compound_tessellation_checks_the_type_production_passes() -> None:
    tube = cq.Workplane("YZ").circle(3.0).circle(2.0).extrude(10.0).findSolid()
    compound = cq.Compound.makeCompound([tube])
    boundary = TriangleBoundaryOracle.from_cadquery_shape(compound)
    witness = _typed_witness(SweptCenterlineWitness)
    assert isinstance(witness, SweptCenterlineWitness)

    result = IncidenceChecker(boundary, replay_admissible=True).verify_swept_centerline(
        witness,
        expected_bore_diameter_mm=4.0,
    )

    assert result.status == "verified_correct"
    assert result.observed["bore_diameters_mm"] == pytest.approx([4.0] * 17, abs=0.01)


class _TopologyOracle:
    def is_material(self, point_mm: tuple[float, float, float]) -> bool:
        return False

    def ray_boundary_distance_mm(
        self,
        origin_mm: tuple[float, float, float],
        direction: tuple[float, float, float],
        maximum_distance_mm: float,
    ) -> float | None:
        return 1.0

    def distance_to_boundary_mm(self, point_mm: tuple[float, float, float]) -> float:
        return 1.0

    def boundary_points_near(
        self,
        points_mm: Sequence[tuple[float, float, float]],
        radius_mm: float,
    ) -> Sequence[tuple[float, float, float]]:
        return ()


class _TopologyChecker(IncidenceChecker):
    def verify_swept_centerline(
        self,
        witness: SweptCenterlineWitness,
        *,
        expected_bore_diameter_mm: float,
    ) -> IncidenceCheck:
        return IncidenceCheck(
            f"{witness.witness_id}:swept_centerline_incidence",
            "verified_correct",
            "fixture proves child incidence independently",
            {"centreline_length_mm": witness.curve.length_mm},
        )


def _runner(
    witness_id: str,
    start: tuple[float, float, float],
    end: tuple[float, float, float],
) -> SweptCenterlineWitness:
    return SweptCenterlineWitness(
        witness_id,
        Polyline((start, end)),
        (1.0, 0.0, 0.0),
        0.9,
    )


def test_runner_topology_executes_prefix_and_exact_segment_distance_paths() -> None:
    checker = _TopologyChecker(_TopologyOracle(), replay_admissible=True)
    separate = (
        _runner("runner-a", (-10.0, -3.0, 0.0), (0.0, -3.0, 0.0)),
        _runner("runner-b", (-10.0, 3.0, 0.0), (0.0, 3.0, 0.0)),
    )
    crossing = (
        _runner("runner-a", (-10.0, -3.0, 0.0), (0.0, 3.0, 0.0)),
        _runner("runner-b", (-10.0, 3.0, 0.0), (0.0, -3.0, 0.0)),
    )

    correct = checker.verify_runner_topology(separate, expected_bore_diameter_mm=4.0)
    liar = checker.verify_runner_topology(crossing, expected_bore_diameter_mm=4.0)

    assert correct.status == "verified_correct"
    assert liar.status == "verified_wrong"
    assert liar.observed["premerge_runner_intersections"] == [["runner-a", "runner-b"]]


class _GearSurfaceOracle:
    def __init__(
        self,
        surface: Sequence[tuple[float, float, float]],
        *,
        one_sided_lie: bool = False,
    ) -> None:
        self.surface = tuple(surface)
        self.one_sided_lie = one_sided_lie

    def is_material(self, point_mm: tuple[float, float, float]) -> bool:
        return False

    def ray_boundary_distance_mm(
        self,
        origin_mm: tuple[float, float, float],
        direction: tuple[float, float, float],
        maximum_distance_mm: float,
    ) -> float | None:
        return None

    def distance_to_boundary_mm(self, point_mm: tuple[float, float, float]) -> float:
        if self.one_sided_lie:
            return 0.0
        return min(math.dist(point_mm, sample) for sample in self.surface)

    def boundary_points_near(
        self,
        points_mm: Sequence[tuple[float, float, float]],
        radius_mm: float,
    ) -> Sequence[tuple[float, float, float]]:
        if self.one_sided_lie:
            # An unrelated plane intersects the master along one line but departs
            # elsewhere.  Forward incidence alone would accept it.
            return tuple((point[0], point[1] + 1.0, point[2]) for point in points_mm)
        return tuple(
            sample
            for sample in self.surface
            if any(math.dist(sample, point) <= radius_mm for point in points_mm)
        )


def _gear_with_helix(
    witness: AnalyticGearFlankWitness, helix_angle_deg: float
) -> AnalyticGearFlankWitness:
    return AnalyticGearFlankWitness(
        witness_id=witness.witness_id,
        origin_mm=witness.origin_mm,
        axis=witness.axis,
        radial_reference=witness.radial_reference,
        pitch_radius_mm=witness.pitch_radius_mm,
        normal_pressure_angle_deg=witness.normal_pressure_angle_deg,
        helix_angle_deg=helix_angle_deg,
        hand=witness.hand,
        flank=witness.flank,
        tooth_phase_deg=witness.tooth_phase_deg,
        face_width_mm=witness.face_width_mm,
        roll_range=witness.roll_range,
    )


def test_gear_liar_15_degree_declaration_over_12_degree_flank_is_wrong() -> None:
    witness = _typed_witness(AnalyticGearFlankWitness)
    assert isinstance(witness, AnalyticGearFlankWitness)
    policy = IncidencePolicy(boundary_tolerance_mm=0.08)
    actual_surface = _gear_surface_samples(_gear_with_helix(witness, 12.0), policy)

    result = IncidenceChecker(
        _GearSurfaceOracle(actual_surface),
        replay_admissible=True,
        policy=policy,
    ).verify_gear_flank(witness, tooth_count=24)

    assert result.status == "verified_wrong"
    assert "not incident" in result.reason


def test_one_sided_gear_incidence_is_insufficient_and_wrong() -> None:
    witness = _typed_witness(AnalyticGearFlankWitness)
    assert isinstance(witness, AnalyticGearFlankWitness)
    master = _gear_surface_samples(witness, IncidencePolicy())

    result = IncidenceChecker(
        _GearSurfaceOracle(master, one_sided_lie=True),
        replay_admissible=True,
    ).verify_gear_flank(witness, tooth_count=24)

    assert result.status == "verified_wrong"
    assert "not the declared involute" in result.reason


def test_two_sided_analytic_gear_flank_returns_verified_measurements() -> None:
    witness = _typed_witness(AnalyticGearFlankWitness)
    assert isinstance(witness, AnalyticGearFlankWitness)
    master = _gear_surface_samples(witness, IncidencePolicy())

    result = IncidenceChecker(
        _GearSurfaceOracle(master),
        replay_admissible=True,
    ).verify_gear_flank(witness, tooth_count=24)

    assert result.status == "verified_correct"
    assert result.observed["module_from_pitch_diameter_mm"] == pytest.approx(1.5)
    assert result.observed["helix_angle_deg"] == pytest.approx(15.0)
    assert result.observed["hand"] == "right"


def test_under_sampled_analytic_gear_grid_could_not_verify() -> None:
    witness = _typed_witness(AnalyticGearFlankWitness)
    assert isinstance(witness, AnalyticGearFlankWitness)
    demanding = AnalyticGearFlankWitness(
        witness_id=witness.witness_id,
        origin_mm=witness.origin_mm,
        axis=witness.axis,
        radial_reference=witness.radial_reference,
        pitch_radius_mm=witness.pitch_radius_mm,
        normal_pressure_angle_deg=witness.normal_pressure_angle_deg,
        helix_angle_deg=60.0,
        hand=witness.hand,
        flank=witness.flank,
        tooth_phase_deg=witness.tooth_phase_deg,
        face_width_mm=100.0,
        roll_range=witness.roll_range,
    )
    coarse_policy = IncidencePolicy(
        gear_roll_sample_count=3,
        gear_axial_sample_count=3,
    )
    surface = _gear_surface_samples(demanding, coarse_policy)

    result = IncidenceChecker(
        _GearSurfaceOracle(surface),
        replay_admissible=True,
        policy=coarse_policy,
    ).verify_gear_flank(demanding, tooth_count=24)

    assert result.status == "not_verifiable"
    assert result.claim_verdict == "could_not_verify"
    assert result.observed["maximum_sampling_sag_mm"] > 0.15


class _VoluteOracle:
    def __init__(self, *, throat_a_mm: float, throat_b_mm: float) -> None:
        self.throat_a_mm = throat_a_mm
        self.throat_b_mm = throat_b_mm

    def is_material(self, point_mm: tuple[float, float, float]) -> bool:
        return False

    def ray_boundary_distance_mm(
        self,
        origin_mm: tuple[float, float, float],
        direction: tuple[float, float, float],
        maximum_distance_mm: float,
    ) -> float | None:
        if math.dist(origin_mm, (0.0, 0.0, 0.0)) < 1.0e-7:
            return 63.0
        if math.dist(origin_mm, (30.0, 0.0, 0.0)) < 1.0e-7:
            denominator = math.sqrt(
                (direction[0] / self.throat_a_mm) ** 2 + (direction[2] / self.throat_b_mm) ** 2
            )
            return None if denominator <= 1.0e-12 else 1.0 / denominator
        return 6.0 if abs(direction[2]) > 0.7 else 5.0

    def distance_to_boundary_mm(self, point_mm: tuple[float, float, float]) -> float:
        return 5.0

    def boundary_points_near(
        self,
        points_mm: Sequence[tuple[float, float, float]],
        radius_mm: float,
    ) -> Sequence[tuple[float, float, float]]:
        return ()


class _UnderSampledThroatOracle(_VoluteOracle):
    def ray_boundary_distance_mm(
        self,
        origin_mm: tuple[float, float, float],
        direction: tuple[float, float, float],
        maximum_distance_mm: float,
    ) -> float | None:
        if math.dist(origin_mm, (30.0, 0.0, 0.0)) < 1.0e-7:
            angle = math.atan2(direction[2], direction[0])
            return 10.0 * (1.0 + 0.25 * math.cos(16.0 * angle))
        return super().ray_boundary_distance_mm(origin_mm, direction, maximum_distance_mm)


def test_under_sampled_throat_section_could_not_verify() -> None:
    witness = _typed_witness(SpiralCenterlineWitness)
    assert isinstance(witness, SpiralCenterlineWitness)

    result = IncidenceChecker(
        _UnderSampledThroatOracle(throat_a_mm=10.0, throat_b_mm=10.0),
        replay_admissible=True,
        policy=IncidencePolicy(throat_ray_count=16),
    ).verify_spiral_passage(
        witness,
        expected_throat_area_mm2=math.pi * 100.0,
        expected_impeller_envelope_diameter_mm=120.0,
    )

    assert result.status == "not_verifiable"
    assert result.claim_verdict == "could_not_verify"
    assert result.observed["throat_area_sampling_error_mm2"] > 1.0


def test_declared_throat_area_is_not_used_and_wrong_actual_section_fails() -> None:
    witness = _typed_witness(SpiralCenterlineWitness)
    assert isinstance(witness, SpiralCenterlineWitness)
    checker = IncidenceChecker(
        _VoluteOracle(throat_a_mm=10.0, throat_b_mm=10.0),
        replay_admissible=True,
    )

    result = checker.verify_spiral_passage(
        witness,
        expected_throat_area_mm2=600.0,
        expected_impeller_envelope_diameter_mm=120.0,
    )

    assert result.status == "verified_wrong"
    assert result.observed["outlet_throat_area_mm2"] == pytest.approx(math.pi * 100.0, rel=0.01)
    assert "actual throat" in result.reason


def test_spiral_passage_reaches_verified_correct_return_path() -> None:
    witness = _typed_witness(SpiralCenterlineWitness)
    assert isinstance(witness, SpiralCenterlineWitness)

    result = IncidenceChecker(
        _VoluteOracle(throat_a_mm=10.0, throat_b_mm=10.0),
        replay_admissible=True,
    ).verify_spiral_passage(
        witness,
        expected_throat_area_mm2=math.pi * 100.0,
        expected_impeller_envelope_diameter_mm=120.0,
    )

    assert result.status == "verified_correct"
    assert result.observed["radius_monotonically_growing"] is True
    assert result.observed["cutwater_clearance_mm"] == pytest.approx(3.0)
    assert result.observed["minimum_available_envelope_radius_mm"] == pytest.approx(63.0)
    assert "impeller_envelope_diameter_mm" not in result.observed


class _IntrudingEnvelopeOracle(_VoluteOracle):
    def ray_boundary_distance_mm(
        self,
        origin_mm: tuple[float, float, float],
        direction: tuple[float, float, float],
        maximum_distance_mm: float,
    ) -> float | None:
        if math.dist(origin_mm, (0.0, 0.0, 0.0)) < 1.0e-7 and direction[1] > 0.99:
            return 59.0
        return super().ray_boundary_distance_mm(origin_mm, direction, maximum_distance_mm)


class _NonClosingEnvelopeOracle(_VoluteOracle):
    def ray_boundary_distance_mm(
        self,
        origin_mm: tuple[float, float, float],
        direction: tuple[float, float, float],
        maximum_distance_mm: float,
    ) -> float | None:
        if math.dist(origin_mm, (0.0, 0.0, 0.0)) < 1.0e-7 and direction[1] > 0.99:
            return None
        return super().ray_boundary_distance_mm(origin_mm, direction, maximum_distance_mm)


def test_impeller_envelope_intrusion_is_verified_wrong_with_measured_evidence() -> None:
    witness = _typed_witness(SpiralCenterlineWitness)
    assert isinstance(witness, SpiralCenterlineWitness)

    result = IncidenceChecker(
        _IntrudingEnvelopeOracle(throat_a_mm=10.0, throat_b_mm=10.0),
        replay_admissible=True,
    ).verify_spiral_passage(
        witness,
        expected_throat_area_mm2=math.pi * 100.0,
        expected_impeller_envelope_diameter_mm=120.0,
    )

    assert result.status == "verified_wrong"
    assert "casing boundary intrudes" in result.reason
    assert result.observed == {
        "minimum_available_envelope_radius_mm": 59.0,
        "required_envelope_radius_mm": 60.0,
    }


def test_nonclosing_impeller_envelope_probe_could_not_verify() -> None:
    witness = _typed_witness(SpiralCenterlineWitness)
    assert isinstance(witness, SpiralCenterlineWitness)

    result = IncidenceChecker(
        _NonClosingEnvelopeOracle(throat_a_mm=10.0, throat_b_mm=10.0),
        replay_admissible=True,
    ).verify_spiral_passage(
        witness,
        expected_throat_area_mm2=math.pi * 100.0,
        expected_impeller_envelope_diameter_mm=120.0,
    )

    assert result.status == "not_verifiable"
    assert result.claim_verdict == "could_not_verify"
    assert "probe does not close" in result.reason


def _spiral_witness_with_points(
    witness: SpiralCenterlineWitness,
    points: Sequence[tuple[float, float, float]],
) -> SpiralCenterlineWitness:
    return SpiralCenterlineWitness(
        witness_id=witness.witness_id,
        curve=Polyline(tuple(points)),
        axis_origin_mm=witness.axis_origin_mm,
        axis=witness.axis,
        passage_height_direction=witness.passage_height_direction,
        throat=witness.throat,
        cutwater_direction=witness.cutwater_direction,
    )


def test_under_sampled_monotonic_spiral_could_not_verify() -> None:
    witness = _typed_witness(SpiralCenterlineWitness)
    assert isinstance(witness, SpiralCenterlineWitness)
    coarse = _spiral_witness_with_points(
        witness,
        (
            (65.0, 0.0, 0.0),
            (0.0, 70.0, 0.0),
            (-75.0, 0.0, 0.0),
        ),
    )

    result = IncidenceChecker(
        _VoluteOracle(throat_a_mm=10.0, throat_b_mm=10.0),
        replay_admissible=True,
    ).verify_spiral_passage(
        coarse,
        expected_throat_area_mm2=math.pi * 100.0,
        expected_impeller_envelope_diameter_mm=120.0,
    )

    assert result.status == "not_verifiable"
    assert result.claim_verdict == "could_not_verify"
    assert result.observed["maximum_chord_sag_mm"] > 0.15


def test_nonmonotonic_certified_spiral_is_verified_wrong() -> None:
    witness = _typed_witness(SpiralCenterlineWitness)
    assert isinstance(witness, SpiralCenterlineWitness)
    points = []
    for index in range(73):
        radius = 65.0 + 5.0 * index / 36.0 if index <= 36 else 70.0 - 10.0 * (index - 36) / 36.0
        angle = math.pi * index / 72.0
        points.append((radius * math.cos(angle), radius * math.sin(angle), 0.0))
    nonmonotonic = _spiral_witness_with_points(witness, points)

    result = IncidenceChecker(
        _VoluteOracle(throat_a_mm=10.0, throat_b_mm=10.0),
        replay_admissible=True,
    ).verify_spiral_passage(
        nonmonotonic,
        expected_throat_area_mm2=math.pi * 100.0,
        expected_impeller_envelope_diameter_mm=120.0,
    )

    assert result.status == "verified_wrong"
    assert "not monotonic" in result.reason


def test_verification_adapters_has_no_duplicate_top_level_definitions() -> None:
    module_path_value = verification_adapters.__file__
    assert module_path_value is not None
    module_path = Path(module_path_value)
    tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
    names = [
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    duplicates = {name: count for name, count in Counter(names).items() if count > 1}

    assert duplicates == {}


def test_manifold_transport_returns_not_verifiable_overrides_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runners = tuple(
        _runner(
            f"runner-{index + 1}",
            (0.0, float(index * 6), 0.0),
            (10.0, float(index * 6), 0.0),
        )
        for index in range(4)
    )
    monkeypatch.setattr(
        verification_adapters,
        "_bounded_file_digest",
        lambda path, *, maximum_bytes, label: (
            ("a" * 64, 2) if label == "construction record" else ("b" * 64, 2)
        ),
    )
    monkeypatch.setattr(
        verification_adapters,
        "_bounded_file_bytes",
        lambda *args, **kwargs: b"{}",
    )
    monkeypatch.setattr(
        verification_adapters,
        "replay_construction_record",
        lambda *args, **kwargs: SimpleNamespace(admissible=True),
    )
    monkeypatch.setattr(
        verification_adapters,
        "validate_witness_manifest",
        lambda *args, **kwargs: SimpleNamespace(witnesses=runners),
    )
    monkeypatch.setattr(
        verification_adapters,
        "verify_witness_incidence",
        lambda *args, **kwargs: (
            IncidenceCheck(
                "runner-01-incidence",
                "not_verifiable",
                "centreline sampling is inadequate",
                {},
            ),
        ),
    )
    normalized = {
        "construction_record_path": "record.json",
        "construction_record_sha256": "a" * 64,
        "construction_record_size_bytes": 2,
        "construction_witness_path": "witness.json",
        "construction_witness_sha256": "b" * 64,
        "construction_witness_size_bytes": 2,
        "step_path": "part.step",
        "step_sha256": "c" * 64,
        "verification_checks": [
            {
                "check_id": EXHAUST_MANIFOLD_CHECK_ID,
                "expected": {
                    "primary_bore_diameter_mm": 4.0,
                    "runner_count": 4,
                },
            }
        ],
    }

    actual = verification_adapters._manifold_witness_observation(
        normalized,
        object(),
        cancel_probe=None,
        deadline=None,
    )

    by_check = actual["witness_assertion_verdicts_by_check"]
    assert set(by_check) == {
        EXHAUST_MANIFOLD_CHECK_ID,
        RUNNER_TOPOLOGY_CHECK_ID,
    }
    assert {
        verdict["status"] for assertions in by_check.values() for verdict in assertions.values()
    } == {"not_verifiable"}
    assert {
        verdict["method_class"]
        for assertions in by_check.values()
        for verdict in assertions.values()
    } == {"certified_by_replay_and_incidence"}


def _planetary_witnesses() -> tuple[AnalyticGearFlankWitness, ...]:
    template = _typed_witness(AnalyticGearFlankWitness)
    assert isinstance(template, AnalyticGearFlankWitness)

    def member(
        witness_id: str,
        origin: tuple[float, float, float],
        pitch_radius: float,
        hand: str,
    ) -> AnalyticGearFlankWitness:
        return AnalyticGearFlankWitness(
            witness_id=witness_id,
            origin_mm=origin,
            axis=template.axis,
            radial_reference=template.radial_reference,
            pitch_radius_mm=pitch_radius,
            normal_pressure_angle_deg=20.0,
            helix_angle_deg=15.0,
            hand=hand,  # type: ignore[arg-type]
            flank=template.flank,
            tooth_phase_deg=template.tooth_phase_deg,
            face_width_mm=template.face_width_mm,
            roll_range=template.roll_range,
        )

    return (
        member("sun", (0.0, 0.0, 0.0), 18.0, "right"),
        member("planet-1", (31.5, 0.0, 0.0), 13.5, "left"),
        member("planet-2", (-15.75, 27.2798, 0.0), 13.5, "left"),
        member("planet-3", (-15.75, -27.2798, 0.0), 13.5, "left"),
        member("ring", (0.0, 0.0, 0.0), 45.0, "left"),
    )


def _gear_transport_model() -> dict[str, object]:
    return {
        "construction_record_sha256": "a" * 64,
        "step_sha256": "b" * 64,
        "verification_checks": [
            {
                "check_id": HELICAL_GEAR_CHECK_ID,
                "expected": {
                    "diameter_tolerance_mm": 0.1,
                    "planet_count": 3,
                    "planet_pitch_diameter_mm": 27.0,
                    "ring_pitch_diameter_mm": 90.0,
                    "sun_pitch_diameter_mm": 36.0,
                },
            }
        ],
    }


def test_gear_transport_carries_correct_wrong_and_inadequate_incidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    witnesses = _planetary_witnesses()
    monkeypatch.setattr(
        verification_adapters,
        "_load_bound_witness_evidence",
        lambda *args, **kwargs: ({}, SimpleNamespace(witnesses=witnesses)),
    )

    class _WrappedSolid:
        def __init__(self, identity: str) -> None:
            self.identity = identity

        def IsSame(self, other: _WrappedSolid) -> bool:
            return self.identity == other.identity

    solids = {
        witness.witness_id: SimpleNamespace(wrapped=_WrappedSolid(witness.witness_id))
        for witness in witnesses
    }
    monkeypatch.setattr(
        verification_adapters,
        "_gear_solid_for_witness",
        lambda shape, witness: solids[witness.witness_id],
    )
    monkeypatch.setattr(
        verification_adapters,
        "_gear_tooth_count_from_solid",
        lambda shape, witness, **kwargs: (
            24 if witness.witness_id == "sun" else 60 if witness.witness_id == "ring" else 18
        ),
    )

    current_status = {"value": "verified_correct"}

    class _Checker:
        policy = IncidencePolicy()

        def result(self, witness: AnalyticGearFlankWitness, *, module: bool) -> IncidenceCheck:
            observed = (
                {"module_from_pitch_diameter_mm": 1.5}
                if module
                else {"pitch_diameter_mm": 2.0 * witness.pitch_radius_mm}
            )
            return IncidenceCheck(
                f"{witness.witness_id}:gear_flank_incidence",
                current_status["value"],  # type: ignore[arg-type]
                "seeded gear incidence verdict",
                observed,
            )

        def verify_gear_flank_geometry(
            self,
            witness: AnalyticGearFlankWitness,
        ) -> IncidenceCheck:
            return self.result(witness, module=False)

        def verify_gear_flank(
            self,
            witness: AnalyticGearFlankWitness,
            *,
            tooth_count: int,
        ) -> IncidenceCheck:
            return self.result(witness, module=True)

    monkeypatch.setattr(
        verification_adapters.TriangleBoundaryOracle,
        "from_cadquery_shape",
        lambda shape: object(),
    )
    monkeypatch.setattr(
        verification_adapters,
        "IncidenceChecker",
        lambda *args, **kwargs: _Checker(),
    )
    correct = verification_adapters._gear_witness_observation(
        _gear_transport_model(),
        object(),
        cancel_probe=None,
        deadline=None,
    )
    current_status["value"] = "verified_wrong"
    wrong = verification_adapters._gear_witness_observation(
        _gear_transport_model(),
        object(),
        cancel_probe=None,
        deadline=None,
    )
    current_status["value"] = "not_verifiable"
    inadequate = verification_adapters._gear_witness_observation(
        _gear_transport_model(),
        object(),
        cancel_probe=None,
        deadline=None,
    )

    for check_id in (HELICAL_GEAR_CHECK_ID, PLANETARY_MESH_CHECK_ID):
        assert {
            item["status"]
            for item in correct["witness_assertion_verdicts_by_check"][check_id].values()
        } == {"verified_correct"}
        assert {
            item["method_class"]
            for item in correct["witness_assertion_verdicts_by_check"][check_id].values()
        } == {"certified_by_replay_and_incidence"}
        assert {
            item["status"]
            for item in wrong["witness_assertion_verdicts_by_check"][check_id].values()
        } == {"verified_wrong"}
        assert {
            item["status"]
            for item in inadequate["witness_assertion_verdicts_by_check"][check_id].values()
        } == {"not_verifiable"}
        assert {
            item["reason"]
            for item in inadequate["witness_assertion_verdicts_by_check"][check_id].values()
        } == {"seeded gear incidence verdict"}


def test_duplicate_planet_witnesses_cannot_satisfy_member_population(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unique_witnesses = _planetary_witnesses()
    shared_planet_origin = unique_witnesses[1].origin_mm
    witnesses = (
        unique_witnesses[0],
        unique_witnesses[1],
        replace(unique_witnesses[2], origin_mm=shared_planet_origin),
        replace(unique_witnesses[3], origin_mm=shared_planet_origin),
        unique_witnesses[4],
    )
    monkeypatch.setattr(
        verification_adapters,
        "_load_bound_witness_evidence",
        lambda *args, **kwargs: ({}, SimpleNamespace(witnesses=witnesses)),
    )

    class _Checker:
        policy = IncidencePolicy()

        def verify_gear_flank_geometry(
            self,
            witness: AnalyticGearFlankWitness,
        ) -> IncidenceCheck:
            return IncidenceCheck(
                f"{witness.witness_id}:gear_flank_incidence",
                "verified_correct",
                "seeded incident gear region",
                {"pitch_diameter_mm": 2.0 * witness.pitch_radius_mm},
            )

    monkeypatch.setattr(
        verification_adapters.TriangleBoundaryOracle,
        "from_cadquery_shape",
        lambda shape: object(),
    )
    monkeypatch.setattr(
        verification_adapters,
        "IncidenceChecker",
        lambda *args, **kwargs: _Checker(),
    )
    monkeypatch.setattr(
        verification_adapters,
        "_gear_solid_for_witness",
        lambda shape, witness: SimpleNamespace(),
    )
    monkeypatch.setattr(
        verification_adapters,
        "_gear_tooth_count_from_solid",
        lambda *args, **kwargs: pytest.fail(
            "overlapping certified regions must fail before tooth measurement"
        ),
    )

    actual = verification_adapters._gear_witness_observation(
        _gear_transport_model(),
        object(),
        cancel_probe=None,
        deadline=None,
    )

    for check_id in (HELICAL_GEAR_CHECK_ID, PLANETARY_MESH_CHECK_ID):
        verdicts = actual["witness_assertion_verdicts_by_check"][check_id]
        assert {item["status"] for item in verdicts.values()} == {"not_verifiable"}
        assert {item["reason"] for item in verdicts.values()} == {
            "certified planet pitch-cylinder regions overlap or share an axis"
        }

    monkeypatch.setattr(
        verification_adapters,
        "_load_bound_witness_evidence",
        lambda *args, **kwargs: (
            {},
            SimpleNamespace(witnesses=unique_witnesses),
        ),
    )
    monkeypatch.setattr(
        verification_adapters,
        "_gear_solid_for_witness",
        lambda shape, witness: SimpleNamespace(),
    )
    monkeypatch.setattr(
        verification_adapters,
        "_gear_tooth_count_from_solid",
        lambda shape, witness, **kwargs: (
            24
            if witness.witness_id == "sun"
            else 60
            if witness.witness_id == "ring"
            else 19
            if witness.witness_id == "planet-2"
            else 18
        ),
    )
    heterogeneous = verification_adapters._gear_witness_observation(
        _gear_transport_model(),
        object(),
        cancel_probe=None,
        deadline=None,
    )

    for check_id in (HELICAL_GEAR_CHECK_ID, PLANETARY_MESH_CHECK_ID):
        verdicts = heterogeneous["witness_assertion_verdicts_by_check"][check_id]
        assert {item["status"] for item in verdicts.values()} == {"verified_wrong"}
        assert {item["reason"] for item in verdicts.values()} == {
            "independently measured planet tooth populations are heterogeneous"
        }


def test_volute_transport_carries_nonclosing_probe_as_not_verifiable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    witness = _typed_witness(SpiralCenterlineWitness)
    assert isinstance(witness, SpiralCenterlineWitness)
    monkeypatch.setattr(
        verification_adapters,
        "_load_bound_witness_evidence",
        lambda *args, **kwargs: ({}, SimpleNamespace(witnesses=(witness,))),
    )
    monkeypatch.setattr(
        verification_adapters,
        "verify_witness_incidence",
        lambda *args, **kwargs: (
            IncidenceCheck(
                "volute-passage-incidence",
                "not_verifiable",
                "impeller-envelope probe does not close",
                {},
            ),
        ),
    )
    normalized = {
        "construction_record_sha256": "a" * 64,
        "step_sha256": "b" * 64,
        "verification_checks": [
            {
                "check_id": PUMP_VOLUTE_CHECK_ID,
                "expected": {
                    "impeller_envelope_diameter_mm": 120.0,
                    "outlet_throat_area_mm2": 600.0,
                },
            }
        ],
    }

    actual = verification_adapters._volute_witness_observation(
        normalized,
        object(),
        cancel_probe=None,
        deadline=None,
    )
    verdicts = actual["witness_assertion_verdicts_by_check"][PUMP_VOLUTE_CHECK_ID]

    assert {verdict["status"] for verdict in verdicts.values()} == {"not_verifiable"}
    assert {verdict["reason"] for verdict in verdicts.values()} == {
        "impeller-envelope probe does not close"
    }
    assert {verdict["method_class"] for verdict in verdicts.values()} == {
        "certified_by_replay_and_incidence"
    }


def _witness_assertion_verdict(status: str) -> dict[str, str]:
    return {
        "method_class": "certified_by_replay_and_incidence",
        "reason": "verifier-owned fixture verdict",
        "status": status,
    }


def test_verdict_bridge_covers_all_stage_one_grouped_assertions() -> None:
    assert _WITNESS_ASSERTION_IDS_BY_KIND == {
        HELICAL_GEAR_CHECK_ID: frozenset(
            {
                "sun_tooth_count",
                "planet_count",
                "planet_tooth_count",
                "ring_tooth_count",
                "pitch_diameters",
                "module_from_pitch_diameters",
                "normal_pressure_angle",
                "helix_angle",
                "mesh_helix_hands",
            }
        ),
        PLANETARY_MESH_CHECK_ID: frozenset(
            {
                "planet_count",
                "sun_planet_center_distances",
                "tooth_count_mesh_constraint",
            }
        ),
        EXHAUST_MANIFOLD_CHECK_ID: frozenset(
            {
                "distinct_runner_count",
                "runner_count",
                "primary_bore_diameters",
                "runner_centerline_lengths",
                "runner_length_equality",
                "collector_outlet_diameter",
            }
        ),
        RUNNER_TOPOLOGY_CHECK_ID: frozenset({"runner_count", "premerge_runner_intersections"}),
        PUMP_VOLUTE_CHECK_ID: frozenset(
            {
                "casing_accommodates_impeller_envelope",
                "outlet_throat_area",
                "radius_by_wrap_angle",
                "monotonic_radius_growth",
                "cutwater_presence",
                "cutwater_clearance",
            }
        ),
    }


def _runner_topology_verdicts(
    assertions: dict[str, dict[str, str]],
) -> dict[str, object]:
    return {
        "witness_assertion_verdicts_by_check": {
            RUNNER_TOPOLOGY_CHECK_ID: assertions,
        }
    }


def test_verdict_bridge_preserves_not_verifiable_cause_and_method_class() -> None:
    status, _, evaluated = _hard_part_status(
        RUNNER_TOPOLOGY_CHECK_ID,
        {"runner_count": 4},
        {
            "premerge_runner_intersections": [],
            "runner_count": 4,
            **_runner_topology_verdicts(
                {"premerge_runner_intersections": _witness_assertion_verdict("not_verifiable")}
            ),
        },
    )

    assertions = evaluated["assertions"]
    assert status == "not_verifiable"
    assert assertions["runner_count"]["status"] == "verified_correct"
    assert assertions["runner_count"]["method_class"] == "measured_from_solid"
    incidence = assertions["premerge_runner_intersections"]
    assert incidence["status"] == "not_verifiable"
    assert incidence["method_class"] == "certified_by_replay_and_incidence"
    assert incidence["witness_reason"] == "verifier-owned fixture verdict"


def test_verdict_bridge_records_certified_correct_without_promoting_missing_values() -> None:
    correct_status, _, correct = _hard_part_status(
        RUNNER_TOPOLOGY_CHECK_ID,
        {"runner_count": 4},
        {
            "premerge_runner_intersections": [],
            "runner_count": 4,
            **_runner_topology_verdicts(
                {"premerge_runner_intersections": _witness_assertion_verdict("verified_correct")}
            ),
        },
    )
    missing_status, _, missing = _hard_part_status(
        RUNNER_TOPOLOGY_CHECK_ID,
        {"runner_count": 4},
        {
            "premerge_runner_intersections": [],
            **_runner_topology_verdicts(
                {"runner_count": _witness_assertion_verdict("verified_correct")}
            ),
        },
    )

    certified = correct["assertions"]["premerge_runner_intersections"]
    assert correct_status == "verified_correct"
    assert certified["method_class"] == "certified_by_replay_and_incidence"
    assert missing_status == "not_attempted"
    assert missing["assertions"]["runner_count"]["status"] == "not_attempted"


def test_verdict_bridge_keeps_wrong_over_not_attempted_precedence() -> None:
    status, _, evaluated = _hard_part_status(
        RUNNER_TOPOLOGY_CHECK_ID,
        {"runner_count": 4},
        {
            "premerge_runner_intersections": [],
            **_runner_topology_verdicts(
                {"premerge_runner_intersections": _witness_assertion_verdict("verified_wrong")}
            ),
        },
    )

    assert evaluated["assertions"]["runner_count"]["status"] == "not_attempted"
    assert status == "verified_wrong"


def test_verdict_bridge_rejects_generator_selected_assertion_ids() -> None:
    with pytest.raises(
        CadVerificationContractError,
        match="verifier-owned sufficiency map",
    ):
        _hard_part_status(
            RUNNER_TOPOLOGY_CHECK_ID,
            {"runner_count": 4},
            {
                "premerge_runner_intersections": [],
                "runner_count": 4,
                **_runner_topology_verdicts(
                    {"collector_outlet_diameter": _witness_assertion_verdict("verified_correct")}
                ),
            },
        )
