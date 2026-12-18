from __future__ import annotations

import hashlib

import cadquery as cq
import pytest

from assembly_graph.archetypes import SliderCrankAssembly, build_planetary_gearset
from assembly_graph.contact import CollisionShape, ContactDetector, Sphere
from assembly_graph.provenance import (
    EvidenceProvenance,
    EvidenceScope,
    InstanceBinding,
    instance_source_sha256,
    pose_state_sha256,
)
from assembly_graph.ports import (
    AssemblyPart,
    CylindricalFitSpec,
    Port,
    PortIncidenceEvidence,
    PortMate,
    PortMateKind,
    port_contract_sha256,
    verify_all_port_mates,
    verify_port_mate,
)
from assembly_graph.tolerance import (
    ToleranceChain,
    ToleranceInterval,
    ToleranceTerm,
    interval_stackup,
)
from assembly_graph.transform import Pose
from assembly_graph.verdicts import AssemblyVerdict, VerdictStatus, aggregate_status
from assembly_graph.verification import (
    MinimumClearanceEvidence,
    measure_minimum_clearance,
    measure_posed_interference,
    verify_minimum_clearance,
    verify_posed_interference,
)


def _pair_provenance(
    pair: tuple[str, str],
    label: str,
    scope: EvidenceScope = EvidenceScope.IMPORTED_ARTIFACT,
    poses: dict[str, Pose] | None = None,
) -> EvidenceProvenance:
    digest = hashlib.sha256(label.encode()).hexdigest()
    instances = tuple(
        InstanceBinding(
            component_id,
            digest if scope is EvidenceScope.IMPORTED_ARTIFACT else None,
            body_id=f"body-{component_id}",
        )
        for component_id in pair
    )
    return EvidenceProvenance(
        assembly_revision_id=f"revision-{label}",
        instances=instances,
        pose_state_sha256=pose_state_sha256(
            poses or {component_id: Pose() for component_id in pair}
        ),
        source_sha256=(
            instance_source_sha256(instances)
            if scope is EvidenceScope.IMPORTED_ARTIFACT
            else digest
        ),
        scope=scope,
    )


def _passing_planetary_evidence():
    interference_body_a = cq.Compound.makeCompound(
        [
            cq.Workplane("XY").box(2.0, 2.0, 2.0).val(),
            cq.Workplane("XY").box(1.0, 1.0, 1.0).translate((0.0, 5.0, 0.0)).val(),
        ]
    )
    interference_body_b = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    interference_provenance = _pair_provenance(
        ("planet-1", "ring"),
        "planetary-interference",
        poses={
            "planet-1": Pose(),
            "ring": Pose(t=(10.0, 0.0, 0.0)),
        },
    )
    clearance_provenance = _pair_provenance(
        ("sun", "ring"),
        "planetary-clearance",
    )
    interference = measure_posed_interference(
        ("planet-1", "ring"),
        interference_body_a,
        Pose(),
        interference_body_b,
        Pose(t=(10.0, 0.0, 0.0)),
        provenance=interference_provenance,
    )
    clearance = MinimumClearanceEvidence(
        pair=("sun", "ring"),
        clearance_mm=0.8,
        location_mm=(0.0, 0.0, 0.0),
        witness_points_mm=((-0.4, 0.0, 0.0), (0.4, 0.0, 0.0)),
        provenance=clearance_provenance,
    )
    tolerance = ToleranceChain(
        "planetary-axial-location",
        "sun",
        "ring",
        (
            ToleranceTerm("sun-bearing", "sun", ToleranceInterval(-0.05, 0.05)),
            ToleranceTerm("ring-bearing", "ring", ToleranceInterval(-0.05, 0.05)),
        ),
        ToleranceInterval(-0.15, 0.15),
        location_mm=(0.0, 0.0, 0.0),
    )
    return (
        interference,
        clearance,
        tolerance,
        interference_provenance,
        clearance_provenance,
    )


def test_declared_planetary_cannot_verify_compatibility_without_imported_artifacts() -> None:
    gearset = build_planetary_gearset()
    (
        interference,
        clearance,
        tolerance,
        interference_provenance,
        clearance_provenance,
    ) = _passing_planetary_evidence()
    ledger = gearset.verify(
        interference=interference,
        clearance=clearance,
        tolerance_chain=tolerance,
        interference_provenance=interference_provenance,
        clearance_provenance=clearance_provenance,
    )

    assert set(gearset.poses) == {"sun", "planet-1", "planet-2", "planet-3", "ring"}
    assert len(gearset.parts) == 5
    assert len(ledger.verdicts) == 6
    assert ledger.counts == {
        "verified_correct": 3,
        "verified_wrong": 0,
        "not_attempted": 2,
        "not_verifiable": 1,
    }
    serialized = ledger.to_dict()
    assert serialized["status_by_scope"]["declared_tolerance"] == "verified_correct"
    assert serialized["counts_by_scope"]["declared_tolerance"] == {
        "verified_correct": 1,
        "verified_wrong": 0,
        "not_attempted": 0,
        "not_verifiable": 0,
    }
    assert serialized["witnessed_count_by_scope"]["declared_tolerance"] == 1
    compatibility = ledger.by_category("port_compatibility")[0]
    assert compatibility.status is VerdictStatus.NOT_VERIFIABLE
    assert "no imported part artifact" in compatibility.reason
    assert {
        item.category for item in ledger.verdicts if item.status is VerdictStatus.NOT_ATTEMPTED
    } == {"kinematic_mobility", "swept_motion_clearance"}


def test_wrong_planetary_declarations_do_not_override_missing_artifact_evidence() -> None:
    center_distance = build_planetary_gearset(
        center_distance_mm=31.2
    ).compatibility_verdict()
    hands = build_planetary_gearset(planet_hand="right").compatibility_verdict()

    assert center_distance.status is VerdictStatus.NOT_VERIFIABLE
    assert hands.status is VerdictStatus.NOT_VERIFIABLE
    assert "no imported part artifact" in center_distance.reason
    assert "no imported part artifact" in hands.reason


def test_seeded_exact_compound_interference_is_verified_wrong() -> None:
    gearset = build_planetary_gearset()
    body_a = cq.Compound.makeCompound(
        [
            cq.Workplane("XY").box(4.0, 4.0, 4.0).val(),
            cq.Workplane("XY").box(1.0, 1.0, 1.0).translate((8.0, 0.0, 0.0)).val(),
        ]
    )
    body_b = cq.Workplane("XY").box(4.0, 4.0, 4.0).val()
    provenance = _pair_provenance(
        ("planet-1", "ring"),
        "seeded-interference",
        poses={
            "planet-1": Pose(),
            "ring": Pose(t=(3.0, 0.0, 0.0)),
        },
    )
    evidence = measure_posed_interference(
        ("planet-1", "ring"),
        body_a,
        Pose(),
        body_b,
        Pose(t=(3.0, 0.0, 0.0)),
        provenance=provenance,
    )
    ledger = gearset.verify(
        interference=evidence,
        interference_provenance=provenance,
    )
    verdict = ledger.by_category("posed_interference")[0]

    assert evidence.solid_count_pair == (2, 1)
    assert verdict.status is VerdictStatus.VERIFIED_WRONG
    assert verdict.pair == ("planet-1", "ring")
    assert verdict.location_mm is not None
    assert verdict.reason == "posed bodies interfere by 16 mm^3"


def test_seeded_stackup_violation_is_verified_wrong() -> None:
    gearset = build_planetary_gearset()
    chain = ToleranceChain(
        "carrier-location",
        "sun",
        "ring",
        (
            ToleranceTerm("sun-seat", "sun", ToleranceInterval(-0.12, 0.12)),
            ToleranceTerm("ring-seat", "ring", ToleranceInterval(-0.10, 0.10)),
        ),
        ToleranceInterval(-0.15, 0.15),
        location_mm=(31.5, 0.0, 0.0),
    )
    verdict = gearset.verify(tolerance_chain=chain).by_category("tolerance_stackup")[0]

    assert interval_stackup(chain) == ToleranceInterval(-0.22, 0.22)
    assert verdict.status is VerdictStatus.VERIFIED_WRONG
    assert verdict.pair == ("sun", "ring")
    assert verdict.location_mm == (31.5, 0.0, 0.0)
    assert verdict.reason == (
        "worst-case interval [-0.22, 0.22] mm exceeds allowed [-0.15, 0.15] mm"
    )


def test_synthesized_hash_cannot_masquerade_as_an_imported_part_artifact(
    tmp_path,
) -> None:
    fake_step = tmp_path / "invented.step"
    fake_step.write_bytes(b"this is not a STEP artifact")
    digest = hashlib.sha256(fake_step.read_bytes()).hexdigest()
    gearset = build_planetary_gearset()
    parts = tuple(
        AssemblyPart(
            part.id,
            digest,
            body_id=part.body_id,
            artifact_path=str(fake_step),
        )
        for part in gearset.parts
    )
    incidence = tuple(
        PortIncidenceEvidence(
            port_id=port.id,
            component_id=port.component_id,
            artifact_sha256=digest,
            port_contract_sha256=port_contract_sha256(port),
            status=VerdictStatus.VERIFIED_CORRECT,
            reason="fabricated evidence with a matching synthesized hash",
        )
        for port in gearset.ports
    )
    altered = type(gearset)(parts, gearset.ports, gearset.mates, incidence, gearset.poses)

    verdict = altered.compatibility_verdict()
    assert verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert "could not be independently imported" in verdict.reason
    assert verdict.witnessed is False


@pytest.mark.parametrize(
    ("duplicate_kind", "message"),
    [
        ("part", "part ids must be unique"),
        ("port", "port ids must be unique"),
        ("mate", "mate ids must be unique"),
        ("incidence", "incidence port ids must be unique"),
    ],
)
def test_port_verification_rejects_duplicate_population_entries(
    duplicate_kind: str,
    message: str,
) -> None:
    gearset = build_planetary_gearset()
    parts = gearset.parts
    ports = gearset.ports
    mates = gearset.mates
    incidence: tuple[PortIncidenceEvidence, ...] = ()
    if duplicate_kind == "part":
        parts = (*parts, parts[0])
    elif duplicate_kind == "port":
        ports = (*ports, ports[0])
    elif duplicate_kind == "mate":
        mates = (*mates, mates[0])
    else:
        port = ports[0]
        item = PortIncidenceEvidence(
            port_id=port.id,
            component_id=port.component_id,
            artifact_sha256="0" * 64,
            port_contract_sha256=port_contract_sha256(port),
            status=VerdictStatus.VERIFIED_CORRECT,
            reason="duplicate evidence",
        )
        incidence = (item, item)

    with pytest.raises(ValueError, match=message):
        verify_all_port_mates(mates, ports, parts, gearset.poses, incidence)


@pytest.mark.parametrize("mutation", ["spec", "pose", "witness"])
def test_port_incidence_is_invalidated_by_contract_edits(
    tmp_path,
    mutation: str,
) -> None:
    artifact = tmp_path / "fit.step"
    cq.exporters.export(cq.Workplane("XY").box(10.0, 10.0, 10.0), str(artifact))
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    parts = {
        component_id: AssemblyPart(
            component_id,
            digest,
            artifact_path=str(artifact),
        )
        for component_id in ("shaft", "bore")
    }
    original_ports = {
        "shaft-port": Port(
            "shaft-port",
            "shaft",
            CylindricalFitSpec(10.0, 5.0, "shaft"),
        ),
        "bore-port": Port(
            "bore-port",
            "bore",
            CylindricalFitSpec(10.0, 5.0, "bore"),
        ),
    }
    incidence = {
        port.id: PortIncidenceEvidence(
            port_id=port.id,
            component_id=port.component_id,
            artifact_sha256=digest,
            port_contract_sha256=port_contract_sha256(port),
            status=VerdictStatus.VERIFIED_CORRECT,
            reason="measured before the declaration edit",
        )
        for port in original_ports.values()
    }
    mate = PortMate(
        "fit",
        "shaft-port",
        "bore-port",
        PortMateKind.CONCENTRIC,
    )
    current = verify_port_mate(
        mate,
        original_ports,
        parts,
        {"shaft": Pose(), "bore": Pose()},
        incidence,
    )
    assert current.status is VerdictStatus.VERIFIED_CORRECT
    assert current.evidence_scope is EvidenceScope.ARTIFACT_CERTIFIED_DECLARATION

    ports = dict(original_ports)
    if mutation == "spec":
        ports["shaft-port"] = Port(
            "shaft-port",
            "shaft",
            CylindricalFitSpec(12.0, 5.0, "shaft"),
        )
    elif mutation == "pose":
        ports["shaft-port"] = Port(
            "shaft-port",
            "shaft",
            CylindricalFitSpec(10.0, 5.0, "shaft"),
            pose=Pose(t=(0.5, 0.0, 0.0)),
        )
    else:
        ports["shaft-port"] = Port(
            "shaft-port",
            "shaft",
            CylindricalFitSpec(10.0, 5.0, "shaft"),
            witness_id="replacement-witness",
        )
    verdict = verify_port_mate(
        mate,
        ports,
        parts,
        {"shaft": Pose(), "bore": Pose()},
        incidence,
    )

    assert verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert "stale for its witness, spec, or pose" in verdict.reason


def test_slider_crank_has_one_dof_and_samples_full_360_clearance_cycle() -> None:
    slider_crank = SliderCrankAssembly(crank_radius_mm=10.0, rod_length_mm=40.0)
    detector = ContactDetector(
        (
            CollisionShape("crank", Sphere((0.0, 0.0, 0.0), 5.0)),
            CollisionShape("piston", Sphere((0.0, 0.0, 0.0), 5.0)),
        )
    )
    evidence = slider_crank.swept_clearance_evidence(detector, ("crank", "piston"), step_deg=1.0)
    ledger = slider_crank.verify(
        evidence,
        required_clearance_mm=19.0,
        expected_provenance=evidence.provenance,
    )

    swept_verdict = ledger.by_category("swept_motion_clearance")[0]
    assert swept_verdict.evidence_scope is EvidenceScope.DECLARED_COLLISION_PROXY
    assert len(evidence.parameters_deg) == 361
    assert evidence.parameters_deg[0] == 0.0
    assert evidence.parameters_deg[-1] == 360.0
    assert evidence.minimum_clearance_mm == pytest.approx(20.0)
    assert ledger.counts == {
        "verified_correct": 2,
        "verified_wrong": 0,
        "not_attempted": 0,
        "not_verifiable": 0,
    }


def test_swept_clearance_rejects_stale_proxy_and_pose_provenance() -> None:
    detector = ContactDetector(
        (
            CollisionShape("crank", Sphere((0.0, 0.0, 0.0), 5.0)),
            CollisionShape("piston", Sphere((0.0, 0.0, 0.0), 5.0)),
        )
    )
    measured_assembly = SliderCrankAssembly(
        crank_radius_mm=10.0,
        rod_length_mm=40.0,
    )
    current_assembly = SliderCrankAssembly(
        crank_radius_mm=10.0,
        rod_length_mm=41.0,
    )
    stale = measured_assembly.swept_clearance_evidence(
        detector,
        ("crank", "piston"),
        step_deg=1.0,
    )
    current = current_assembly.swept_clearance_evidence(
        detector,
        ("crank", "piston"),
        step_deg=1.0,
    )

    verdict = current_assembly.verify(
        stale,
        required_clearance_mm=0.0,
        expected_provenance=current.provenance,
    ).by_category("swept_motion_clearance")[0]

    assert verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert "does not match the current assembly state" in verdict.reason


def test_exact_minimum_clearance_returns_named_witness_points() -> None:
    body_a = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    body_b = cq.Compound.makeCompound([cq.Workplane("XY").box(2.0, 2.0, 2.0).val()])
    evidence = measure_minimum_clearance(
        ("piston", "crank"),
        body_a,
        Pose(),
        body_b,
        Pose(t=(5.0, 0.0, 0.0)),
        provenance=_pair_provenance(
            ("piston", "crank"),
            "exact-clearance",
            poses={
                "piston": Pose(),
                "crank": Pose(t=(5.0, 0.0, 0.0)),
            },
        ),
    )

    assert evidence.clearance_mm == pytest.approx(3.0)
    assert evidence.witness_points_mm[0][0] == pytest.approx(1.0)
    assert evidence.witness_points_mm[1][0] == pytest.approx(4.0)
    assert evidence.location_mm[0] == pytest.approx(2.5)


def test_exact_pair_evidence_rejects_stale_assembly_provenance() -> None:
    pair = ("piston", "crank")
    poses = {
        "piston": Pose(),
        "crank": Pose(t=(5.0, 0.0, 0.0)),
    }
    old_provenance = _pair_provenance(
        pair,
        "pair-old-revision",
        poses=poses,
    )
    current_provenance = _pair_provenance(
        pair,
        "pair-current-revision",
        poses=poses,
    )
    body_a = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    body_b = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    interference = measure_posed_interference(
        pair,
        body_a,
        Pose(),
        body_b,
        Pose(t=(5.0, 0.0, 0.0)),
        provenance=old_provenance,
    )
    clearance = measure_minimum_clearance(
        pair,
        body_a,
        Pose(),
        body_b,
        Pose(t=(5.0, 0.0, 0.0)),
        provenance=old_provenance,
    )

    interference_verdict = verify_posed_interference(
        "stale-interference",
        pair,
        interference,
        expected_provenance=current_provenance,
    )
    clearance_verdict = verify_minimum_clearance(
        "stale-clearance",
        pair,
        1.0,
        clearance,
        expected_provenance=current_provenance,
    )

    assert interference_verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert clearance_verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert "does not match the current assembly state" in interference_verdict.reason
    assert "does not match the current assembly state" in clearance_verdict.reason


def test_verdict_invariants_and_precedence_preserve_four_counts() -> None:
    with pytest.raises(ValueError, match="requires witnessed=True"):
        AssemblyVerdict(
            "invalid-green",
            "port_compatibility",
            VerdictStatus.VERIFIED_CORRECT,
            "invalid",
            witnessed=False,
        )

    assert (
        aggregate_status([VerdictStatus.NOT_VERIFIABLE, VerdictStatus.NOT_ATTEMPTED])
        is VerdictStatus.NOT_ATTEMPTED
    )
    assert (
        aggregate_status([VerdictStatus.VERIFIED_WRONG, VerdictStatus.NOT_ATTEMPTED])
        is VerdictStatus.VERIFIED_WRONG
    )
