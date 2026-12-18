"""Promoted verifiable assembly archetypes used by seeded-defect fixtures."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from .contact import ContactDetector, ContactSet
from .kinematics import DOFReport, DriveSample
from .provenance import EvidenceProvenance, EvidenceScope, InstanceBinding
from .ports import (
    AssemblyPart,
    CylindricalFitSpec,
    GearMeshSpec,
    Port,
    PortIncidenceEvidence,
    PortMate,
    PortMateKind,
    solve_port_assembly,
    verify_all_port_mates,
)
from .tolerance import ToleranceChain, verify_tolerance_chain
from .transform import Pose, quat_between_vectors, quat_from_axis_angle
from .verdicts import AssemblyLedger, AssemblyVerdict, VerdictStatus, aggregate_status
from .verification import (
    MinimumClearanceEvidence,
    PosedInterferenceEvidence,
    SweptClearanceEvidence,
    verify_minimum_clearance,
    verify_mobility,
    verify_posed_interference,
    verify_swept_clearance,
)

Vec3 = tuple[float, float, float]


def _artifact(component_id: str) -> str:
    return hashlib.sha256(f"assembly-fixture:{component_id}".encode()).hexdigest()


def _midpoint(a: Vec3, b: Vec3) -> Vec3:
    return tuple((left + right) / 2.0 for left, right in zip(a, b))  # type: ignore[return-value]


@dataclass(frozen=True, slots=True)
class PlanetaryGearset:
    """Five bodies: one sun, three planets, and one internal ring."""

    parts: tuple[AssemblyPart, ...]
    ports: tuple[Port, ...]
    mates: tuple[PortMate, ...]
    incidence: tuple[PortIncidenceEvidence, ...]
    poses: Mapping[str, Pose]

    def compatibility_verdict(self) -> AssemblyVerdict:
        verdicts = verify_all_port_mates(
            self.mates, self.ports, self.parts, self.poses, self.incidence
        )
        status = aggregate_status(item.status for item in verdicts)
        decisive = next((item for item in verdicts if item.status is status), verdicts[0])
        port_by_id = {port.id: port for port in self.ports}
        sun = port_by_id["sun-mesh"].spec
        planet = port_by_id["planet-1-mesh"].spec
        ring = port_by_id["ring-mesh"].spec
        assert isinstance(sun, GearMeshSpec)
        assert isinstance(planet, GearMeshSpec)
        assert isinstance(ring, GearMeshSpec)
        relation_correct = sun.tooth_count + 2 * planet.tooth_count == ring.tooth_count
        if not relation_correct and status is VerdictStatus.VERIFIED_CORRECT:
            status = VerdictStatus.VERIFIED_WRONG
            decisive = AssemblyVerdict(
                check_id="planetary-tooth-relation",
                category="port_compatibility",
                status=status,
                reason=(
                    f"tooth relation fails: {sun.tooth_count} + 2 x {planet.tooth_count} "
                    f"!= {ring.tooth_count}"
                ),
                pair=("sun", "ring"),
                location_mm=self.poses["sun"].t,
                observed={},
                method_class="certified_by_replay_and_incidence",
                evidence_scope=EvidenceScope.ARTIFACT_CERTIFIED_DECLARATION,
            )
        reason = (
            "all six external/internal gear meshes and the sun + 2 x planet = ring "
            "relation are compatible"
            if status is VerdictStatus.VERIFIED_CORRECT
            else decisive.reason
        )
        return AssemblyVerdict(
            check_id="planetary:port-compatibility",
            category="port_compatibility",
            status=status,
            reason=reason,
            pair=decisive.pair,
            location_mm=decisive.location_mm,
            observed={
                "mate_checks": [item.to_dict() for item in verdicts],
                "tooth_relation": {
                    "sun": sun.tooth_count,
                    "planet": planet.tooth_count,
                    "ring": ring.tooth_count,
                    "satisfied": relation_correct,
                },
            },
            method_class="certified_by_replay_and_incidence",
            evidence_scope=EvidenceScope.ARTIFACT_CERTIFIED_DECLARATION,
        )

    def verify(
        self,
        *,
        interference: PosedInterferenceEvidence | None = None,
        clearance: MinimumClearanceEvidence | None = None,
        tolerance_chain: ToleranceChain | None = None,
        interference_provenance: EvidenceProvenance | None = None,
        clearance_provenance: EvidenceProvenance | None = None,
        interference_pair: tuple[str, str] = ("planet-1", "ring"),
        clearance_pair: tuple[str, str] = ("sun", "ring"),
        required_clearance_mm: float = 0.5,
    ) -> AssemblyLedger:
        verdicts = [self.compatibility_verdict()]
        verdicts.append(
            verify_posed_interference(
                "planetary:posed-interference",
                interference_pair,
                interference,
                expected_provenance=interference_provenance,
            )
        )
        verdicts.append(
            verify_minimum_clearance(
                "planetary:minimum-clearance",
                clearance_pair,
                required_clearance_mm,
                clearance,
                expected_provenance=clearance_provenance,
            )
        )
        verdicts.append(
            verify_tolerance_chain(tolerance_chain)
            if tolerance_chain is not None
            else AssemblyVerdict(
                check_id="planetary:tolerance-stackup",
                category="tolerance_stackup",
                status=VerdictStatus.NOT_ATTEMPTED,
                reason="no declared worst-case tolerance chain was supplied",
                pair=("sun", "ring"),
                method_class="calculated_from_declared_tolerances",
                evidence_scope=EvidenceScope.DECLARED_TOLERANCE,
            )
        )
        verdicts.append(
            verify_mobility(
                "planetary:kinematic-mobility",
                expected_dof=1,
                report=None,
                reason_if_not_attempted=(
                    "planetary rotational coupling equations have not been bound to the five posed bodies"
                ),
            )
        )
        verdicts.append(
            verify_swept_clearance(
                "planetary:swept-clearance",
                ("planet-1", "ring"),
                required_clearance_mm=0.0,
                evidence=None,
                reason_if_not_attempted=(
                    "no carrier/sun drive cycle was executed for the planetary assembly"
                ),
            )
        )
        return AssemblyLedger("helical-planetary-gearset", tuple(verdicts))


def build_planetary_gearset(
    *,
    center_distance_mm: float = 31.5,
    sun_hand: Literal["left", "right"] = "right",
    planet_hand: Literal["left", "right"] = "left",
    ring_hand: Literal["left", "right"] = "left",
    sun_teeth: int = 24,
    planet_teeth: int = 18,
    ring_teeth: int = 60,
) -> PlanetaryGearset:
    """Build the benchmark's actual five-body placement and typed mesh graph."""

    parts = tuple(
        AssemblyPart(id, _artifact(id), body_id=f"body-{id}")
        for id in ("sun", "planet-1", "planet-2", "planet-3", "ring")
    )
    mesh_specs = {
        "sun": GearMeshSpec(sun_teeth, 1.5, 20.0, 15.0, sun_hand, "external", 12.0),
        "planet": GearMeshSpec(planet_teeth, 1.5, 20.0, 15.0, planet_hand, "external", 12.0),
        "ring": GearMeshSpec(ring_teeth, 1.5, 20.0, 15.0, ring_hand, "internal", 12.0),
    }
    ports: list[Port] = [
        Port("sun-mesh", "sun", mesh_specs["sun"]),
        Port("sun-axis", "sun", CylindricalFitSpec(10.0, 12.0, "shaft")),
        Port("ring-axis", "ring", CylindricalFitSpec(10.0, 12.0, "bore")),
        Port("ring-mesh", "ring", mesh_specs["ring"]),
    ]
    ports.extend(
        Port(f"planet-{index}-mesh", f"planet-{index}", mesh_specs["planet"])
        for index in range(1, 4)
    )
    mates: list[PortMate] = [
        PortMate(
            f"place-planet-{index}",
            "sun-mesh",
            f"planet-{index}-mesh",
            PortMateKind.GEAR_MESH,
            center_distance_mm=center_distance_mm,
            azimuth_deg=(index - 1) * 120.0,
        )
        for index in range(1, 4)
    ]
    mates.append(PortMate("place-ring", "sun-axis", "ring-axis", PortMateKind.CONCENTRIC))
    mates.extend(
        PortMate(
            f"check-ring-planet-{index}",
            "ring-mesh",
            f"planet-{index}-mesh",
            PortMateKind.GEAR_MESH,
            places_component=False,
            center_distance_mm=center_distance_mm,
        )
        for index in range(1, 4)
    )
    poses = solve_port_assembly(parts, ports, mates, "sun")
    # This fixture has declarations and solved nominal poses, but no imported
    # artifacts. Compatibility therefore remains not verifiable until a caller
    # supplies independently measured, artifact-bound port incidence evidence.
    return PlanetaryGearset(parts, tuple(ports), tuple(mates), (), poses)


@dataclass(frozen=True, slots=True)
class SliderCrankAssembly:
    crank_radius_mm: float
    rod_length_mm: float

    def __post_init__(self) -> None:
        if self.crank_radius_mm <= 0.0:
            raise ValueError("crank radius must be positive")
        if self.rod_length_mm <= self.crank_radius_mm:
            raise ValueError("rod length must exceed crank radius for a full cycle")

    def poses_at(self, angle_deg: float) -> Mapping[str, Pose]:
        theta = math.radians(angle_deg)
        crank_pin = (
            self.crank_radius_mm * math.cos(theta),
            self.crank_radius_mm * math.sin(theta),
            0.0,
        )
        piston_x = self.crank_radius_mm * math.cos(theta) + math.sqrt(
            self.rod_length_mm**2 - (self.crank_radius_mm * math.sin(theta)) ** 2
        )
        piston_pin = (piston_x, 0.0, 0.0)
        rod_vector: Vec3 = (
            piston_pin[0] - crank_pin[0],
            piston_pin[1] - crank_pin[1],
            piston_pin[2] - crank_pin[2],
        )
        return {
            "crank": Pose(q=quat_from_axis_angle((0.0, 0.0, 1.0), angle_deg)),
            "rod": Pose(
                t=crank_pin,
                q=quat_between_vectors((1.0, 0.0, 0.0), rod_vector),
            ),
            "piston": Pose(t=piston_pin),
        }

    def sample_cycle(self, *, step_deg: float = 1.0) -> tuple[DriveSample, ...]:
        if step_deg <= 0.0 or step_deg > 360.0:
            raise ValueError("slider-crank sample step must be in (0, 360]")
        count = math.ceil(360.0 / step_deg)
        parameters = tuple(360.0 * index / count for index in range(count + 1))
        return tuple(
            DriveSample(
                index=index,
                time_s=parameter / 360.0,
                parameter=parameter,
                joint_positions={"crank-angle": parameter},
                poses=self.poses_at(parameter),
            )
            for index, parameter in enumerate(parameters)
        )

    def mobility_report(self) -> DOFReport:
        return DOFReport(
            total=1,
            by_joint={"crank-angle": 1},
            fixed_components=(),
            moving_components=("crank", "piston", "rod"),
            closed_loop_edges=("crank-rod", "piston-rod"),
            detail="analytic slider-crank closure has one independent crank coordinate",
        )

    def swept_clearance_evidence(
        self,
        detector: ContactDetector,
        pair: tuple[str, str],
        *,
        step_deg: float = 1.0,
    ) -> SweptClearanceEvidence:
        samples = self.sample_cycle(step_deg=step_deg)
        contact_set = ContactSet("slider-crank-clearance", pairs=(pair,))
        observations = [detector.observe(contact_set, sample.poses)[0] for sample in samples]
        index, observation = min(
            enumerate(observations), key=lambda item: item[1].clearance_mm
        )
        location = _midpoint(observation.witness_a, observation.witness_b)
        pose_state = repr(
            [
                (
                    sample.parameter,
                    [
                        (component_id, pose.t, pose.q)
                        for component_id, pose in sorted(sample.poses.items())
                    ],
                )
                for sample in samples
            ]
        ).encode()
        source = repr(detector.shapes).encode()
        provenance = EvidenceProvenance(
            assembly_revision_id=(
                f"slider-crank:{self.crank_radius_mm:g}:{self.rod_length_mm:g}"
            ),
            instances=tuple(
                InstanceBinding(component_id, None, body_id=f"proxy-{component_id}")
                for component_id in sorted(pair)
            ),
            pose_state_sha256=hashlib.sha256(pose_state).hexdigest(),
            source_sha256=hashlib.sha256(source).hexdigest(),
            scope=EvidenceScope.DECLARED_COLLISION_PROXY,
        )
        return SweptClearanceEvidence(
            pair=pair,
            minimum_clearance_mm=observation.clearance_mm,
            minimum_location_mm=location,
            minimum_parameter_deg=samples[index].parameter,
            parameters_deg=tuple(sample.parameter for sample in samples),
            witness_points_mm=(observation.witness_a, observation.witness_b),
            provenance=provenance,
            method="analytic_contact_over_full_360_cycle",
        )

    def verify(
        self,
        swept_evidence: SweptClearanceEvidence,
        *,
        required_clearance_mm: float,
        expected_provenance: EvidenceProvenance,
    ) -> AssemblyLedger:
        return AssemblyLedger(
            "piston-rod-crank-slider-crank",
            (
                verify_mobility(
                    "slider-crank:kinematic-mobility",
                    expected_dof=1,
                    report=self.mobility_report(),
                ),
                verify_swept_clearance(
                    "slider-crank:swept-clearance",
                    swept_evidence.pair,
                    required_clearance_mm,
                    swept_evidence,
                    expected_provenance=expected_provenance,
                ),
            ),
        )


__all__ = [
    "PlanetaryGearset",
    "SliderCrankAssembly",
    "build_planetary_gearset",
]
