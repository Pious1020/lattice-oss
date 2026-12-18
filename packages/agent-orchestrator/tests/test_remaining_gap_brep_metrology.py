from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import cadquery as cq
from cad_runner.generated_artifact import (
    _TESSELLATION_ANGULAR_TOLERANCE,
    _TESSELLATION_TOLERANCE_MM,
)

from agent_orchestrator import cad_verification as verification
from agent_orchestrator.verification_adapters import (
    ARTIFACT_VERIFICATION_CONTRACT_VERSION,
    ArtifactMeasurementRunner,
)


ARCHETYPE_PATH = Path(__file__).parents[3] / "scripts" / "cad_reliability_archetypes.v2.json"
GAP_INVENTORY_PATH = (
    Path(__file__).parents[3] / "scripts" / "cad_reliability_acknowledged_gaps.v1.json"
)


def _brief(brief_id: str) -> str:
    payload = json.loads(ARCHETYPE_PATH.read_text(encoding="utf-8"))
    return str(next(item for item in payload["briefs"] if item["id"] == brief_id)["brief"])


def _digest(path: Path) -> tuple[str, int]:
    content = path.read_bytes()
    return hashlib.sha256(content).hexdigest(), len(content)


def _artifact_model(
    tmp_path: Path,
    *,
    name: str,
    shape: cq.Shape,
    brief: str,
) -> dict[str, object]:
    step_path = tmp_path / f"{name}.step"
    stl_path = tmp_path / f"{name}.stl"
    record_path = tmp_path / f"{name}-construction.json"
    cq.exporters.export(shape, str(step_path))
    imported = cq.importers.importStep(str(step_path))
    cq.exporters.export(
        imported,
        str(stl_path),
        # The CANONICAL tessellation, imported rather than restated. This fixture
        # hardcoded angularTolerance=0.1 while the canonical derivation uses 0.05, so
        # the STL it wrote genuinely did not match its own STEP and the binding check
        # was right to reject it -- "canonical STL does not match its contained STEP
        # derivation". Two copies of a constant that must agree, drifted. Importing
        # them means a change to the canonical value cannot silently invalidate every
        # fixture in this file.
        tolerance=_TESSELLATION_TOLERANCE_MM,
        angularTolerance=_TESSELLATION_ANGULAR_TOLERANCE,
    )
    record_path.write_bytes(b"{}\n")
    step_sha256, step_size = _digest(step_path)
    stl_sha256, stl_size = _digest(stl_path)
    record_sha256, _record_size = _digest(record_path)
    requirements = verification.derive_artifact_verification_requirements(brief)
    return {
        "construction_record_path": str(record_path),
        "construction_record_sha256": record_sha256,
        "construction_witness_path": None,
        "construction_witness_sha256": None,
        "contract_version": ARTIFACT_VERIFICATION_CONTRACT_VERSION,
        "original_brief": brief,
        "step_path": str(step_path),
        "step_sha256": step_sha256,
        "step_size_bytes": step_size,
        "stl_path": str(stl_path),
        "stl_sha256": stl_sha256,
        "stl_size_bytes": stl_size,
        "verification_checks": [
            {
                "check_id": requirement.check_id,
                "expected": dict(requirement.expected),
                "kind": requirement.kind,
                "parameters": {},
            }
            for requirement in requirements.required_checks
        ],
    }


def _measure_gap(
    tmp_path: Path,
    *,
    model: dict[str, object],
    brief_id: str,
    brief: str,
) -> verification.MeasuredCheck:
    inventory = json.loads(GAP_INVENTORY_PATH.read_text(encoding="utf-8"))
    immutable_contract = inventory["briefs"][brief_id][0]
    requirement = verification.derive_acknowledged_gap_requirements(brief)[0]
    assert requirement.check_id == immutable_contract["check_kind"]
    assert dict(requirement.expected) == immutable_contract["expected"]
    assert list(requirement.expected) == immutable_contract["required_assertion_ids"]
    result = verification._safe_measurement_result(
        ArtifactMeasurementRunner(workspace_root=tmp_path),
        model,
        verification.ACKNOWLEDGED_GAP_CHECK_ID,
    )
    return verification._evaluate_check(requirement, result)


def _compressor_hub(*, contoured: bool) -> cq.Shape:
    base = cq.Workplane("XY").circle(15.0).extrude(20.0)
    if contoured:
        profile = (
            cq.Workplane("XY", origin=(0.0, 0.0, 20.0))
            .circle(15.0)
            .workplane(offset=5.0)
            .circle(10.0)
            .loft(combine=True)
        )
        hub = base.union(profile)
    else:
        hub = base.union(
            cq.Workplane("XY", origin=(0.0, 0.0, 20.0)).circle(15.0).extrude(5.0)
        )
    return hub.cut(cq.Workplane("XY").circle(2.0).extrude(25.0)).clean().val()


def _tooth(
    *,
    radial_length: float,
    radius: float,
    angle_deg: float,
    center: tuple[float, float] = (0.0, 0.0),
) -> cq.Workplane:
    return (
        cq.Workplane("XY")
        .box(radial_length, 2.0, 4.0, centered=(True, True, False))
        .translate((radius, 0.0, 0.0))
        .rotate((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), angle_deg)
        .translate((center[0], center[1], 0.0))
    )


def _external_gear(
    *,
    center: tuple[float, float],
    root_radius: float,
    tip_radius: float,
    tooth_count: int,
    phase_deg: float,
) -> cq.Shape:
    gear = cq.Workplane("XY").center(*center).circle(root_radius).extrude(4.0)
    radial_length = tip_radius - root_radius + 0.6
    tooth_radius = (root_radius + tip_radius - 0.6) / 2.0
    for index in range(tooth_count):
        gear = gear.union(
            _tooth(
                radial_length=radial_length,
                radius=tooth_radius,
                angle_deg=phase_deg + 360.0 * index / tooth_count,
                center=center,
            )
        )
    return gear.clean().val()


def _internal_ring_gear() -> cq.Shape:
    ring = cq.Workplane("XY").circle(42.0).circle(27.0).extrude(4.0)
    for index in range(12):
        ring = ring.union(
            _tooth(
                radial_length=3.3,
                radius=25.65,
                angle_deg=30.0 * index,
            )
        )
    return ring.clean().val()


def _planetary_gearset(
    *,
    planet_angles_deg: tuple[float, float, float],
    center_distance_mm: float,
) -> cq.Shape:
    members = [
        _external_gear(
            center=(0.0, 0.0),
            root_radius=8.0,
            tip_radius=10.0,
            tooth_count=12,
            phase_deg=0.0,
        ),
        _internal_ring_gear(),
    ]
    for angle_deg in planet_angles_deg:
        angle = math.radians(angle_deg)
        center = (
            center_distance_mm * math.cos(angle),
            center_distance_mm * math.sin(angle),
        )
        members.append(
            _external_gear(
                center=center,
                root_radius=5.0,
                tip_radius=7.0,
                tooth_count=8,
                phase_deg=angle_deg + 180.0,
            )
        )
    result = cq.Workplane(obj=members[0])
    for member in members[1:]:
        result = result.union(member)
    for angle_deg in planet_angles_deg:
        carrier = (
            cq.Workplane("XY")
            .box(42.0, 1.0, 1.0, centered=(True, True, False))
            .translate((21.0, 0.0, 3.5))
            .rotate((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), angle_deg)
        )
        result = result.union(carrier)
    solid = result.clean().val()
    assert len(solid.Solids()) == 1
    return solid


def _crankshaft(*, counterweights_on_throws: bool) -> cq.Shape:
    result: cq.Workplane | None = None
    for x_position in (0.0, 40.0, 80.0, 120.0, 160.0):
        journal = cq.Workplane("YZ", origin=(x_position, 0.0, 0.0)).circle(24.0).extrude(10.0)
        result = journal if result is None else result.union(journal)
    assert result is not None
    rod_positions = ((20.0, 43.0), (60.0, -43.0), (100.0, -43.0), (140.0, 43.0))
    for x_position, offset in rod_positions:
        rod = cq.Workplane("YZ", origin=(x_position, offset, 0.0)).circle(22.0).extrude(10.0)
        y_min = min(-25.0, offset - 24.0)
        y_max = max(25.0, offset + 24.0)
        left_web = (
            cq.Workplane("XY")
            .box(12.0, y_max - y_min, 50.0, centered=(True, True, True))
            .translate((x_position - 5.0, (y_min + y_max) / 2.0, 0.0))
        )
        right_web = (
            cq.Workplane("XY")
            .box(12.0, y_max - y_min, 50.0, centered=(True, True, True))
            .translate((x_position + 15.0, (y_min + y_max) / 2.0, 0.0))
        )
        counterweight_x = x_position - 4.0 if counterweights_on_throws else x_position - 20.0
        counterweight_y = -35.0 if offset > 0.0 else 35.0
        counterweight = (
            cq.Workplane("XY")
            .box(8.0, 50.0, 36.0, centered=(True, True, True))
            .translate((counterweight_x, counterweight_y, 0.0))
        )
        result = result.union(rod).union(left_web).union(right_web).union(counterweight)
    return result.clean().val()


def _spiral_channel(start_index: int, end_index: int) -> cq.Workplane:
    outside: list[tuple[float, float]] = []
    inside: list[tuple[float, float]] = []
    for index in range(start_index, end_index + 1):
        fraction = index / 40.0
        angle = math.pi * fraction
        radius = 21.0 + 20.0 * fraction
        outside.append(((radius + 4.0) * math.cos(angle), (radius + 4.0) * math.sin(angle)))
        inside.append(((radius - 4.0) * math.cos(angle), (radius - 4.0) * math.sin(angle)))
    return cq.Workplane("XY").polyline(outside + list(reversed(inside))).close().extrude(10.0)


def _volute(*, continuous: bool) -> cq.Shape:
    casing = cq.Workplane("XY").circle(50.0).extrude(10.0)
    casing = casing.cut(cq.Workplane("XY").circle(20.0).extrude(10.0))
    if continuous:
        casing = casing.cut(_spiral_channel(0, 40))
    else:
        casing = casing.cut(_spiral_channel(0, 17)).cut(_spiral_channel(23, 40))
    return casing.clean().val()


def _cylinder_between(
    start: tuple[float, float, float],
    end: tuple[float, float, float],
    radius_mm: float,
) -> cq.Shape:
    direction = tuple(end[index] - start[index] for index in range(3))
    length = math.sqrt(sum(value * value for value in direction))
    unit = tuple(value / length for value in direction)
    return cq.Solid.makeCylinder(
        radius_mm,
        length,
        cq.Vector(*start),
        cq.Vector(*unit),
    )


def _manifold(*, smooth_merge: bool, disconnect_branch: bool = False) -> cq.Shape:
    fluid: cq.Shape | None = None
    merge = (75.0, 0.0, 0.0)
    for y, z in ((-20.0, -20.0), (-20.0, 20.0), (20.0, -20.0), (20.0, 20.0)):
        runner = _cylinder_between((0.0, y, z), merge, 7.0)
        fluid = runner if fluid is None else fluid.fuse(runner)
    assert fluid is not None
    collector = cq.Solid.makeCylinder(
        22.0,
        50.0,
        cq.Vector(70.0, 0.0, 0.0),
        cq.Vector(1.0, 0.0, 0.0),
    )
    fluid = fluid.fuse(collector)
    if smooth_merge:
        transition_edges = [
            edge for edge in fluid.Edges() if 45.0 < edge.Center().x < 85.0
        ]
        fluid = cq.Workplane(obj=fluid).newObject(transition_edges).fillet(0.5).val()
    if disconnect_branch:
        barrier = (
            cq.Workplane("XY")
            .box(4.0, 20.0, 20.0, centered=(True, True, True))
            .translate((20.0, -14.67, -14.67))
            .val()
        )
        fluid = fluid.cut(barrier)
    casing = cq.Workplane("XY").box(
        120.0,
        100.0,
        100.0,
        centered=(False, True, True),
    )
    result = casing.cut(fluid).clean().val()
    assert result.isValid()
    return result


def test_contoured_hub_profile_is_measured_and_rejects_cylindrical_hub(
    tmp_path: Path,
) -> None:
    brief = _brief("turbocharger-compressor-wheel")
    correct = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="contoured-hub",
            shape=_compressor_hub(contoured=True),
            brief=brief,
        ),
        brief_id="turbocharger-compressor-wheel",
        brief=brief,
    )
    wrong = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="cylindrical-hub",
            shape=_compressor_hub(contoured=False),
            brief=brief,
        ),
        brief_id="turbocharger-compressor-wheel",
        brief=brief,
    )

    assertion = correct.actual["assertions"]["contoured_hub_profile"]
    assert correct.status == "verified_correct"
    assert assertion["method"] == "opencascade_coaxial_varying_radius_hub_surface"
    assert assertion["evidence"]["maximum_radial_change_mm"] == 5.0
    assert wrong.status == "verified_wrong"
    assert wrong.actual["assertions"]["contoured_hub_profile"]["status"] == "verified_wrong"


def test_planet_spacing_is_falsifiable_while_mesh_contact_remains_unverifiable(
    tmp_path: Path,
) -> None:
    brief = _brief("helical-planetary-gearset")
    correct = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="equal-planets",
            shape=_planetary_gearset(
                planet_angles_deg=(0.0, 120.0, 240.0),
                center_distance_mm=17.0,
            ),
            brief=brief,
        ),
        brief_id="helical-planetary-gearset",
        brief=brief,
    )
    unequal = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="unequal-planets",
            shape=_planetary_gearset(
                planet_angles_deg=(0.0, 100.0, 240.0),
                center_distance_mm=17.0,
            ),
            brief=brief,
        ),
        brief_id="helical-planetary-gearset",
        brief=brief,
    )

    assertions = correct.actual["assertions"]
    assert correct.status == "not_verifiable"
    assert assertions["equal_planet_angular_spacing"]["status"] == "verified_correct"
    assert assertions["equal_planet_angular_spacing"]["method"] == (
        "opencascade_parallel_axis_angular_spacing"
    )
    assert assertions["physical_mesh_contact"]["status"] == "not_verifiable"
    assert unequal.status == "verified_wrong"
    assert unequal.actual["assertions"]["equal_planet_angular_spacing"]["status"] == (
        "verified_wrong"
    )


def test_counterweight_adjacency_rejects_weights_on_wrong_throws(tmp_path: Path) -> None:
    brief = _brief("inline-four-crankshaft")
    correct = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="adjacent-counterweights",
            shape=_crankshaft(counterweights_on_throws=True),
            brief=brief,
        ),
        brief_id="inline-four-crankshaft",
        brief=brief,
    )
    wrong = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="misplaced-counterweights",
            shape=_crankshaft(counterweights_on_throws=False),
            brief=brief,
        ),
        brief_id="inline-four-crankshaft",
        brief=brief,
    )

    assertion = correct.actual["assertions"]["counterweight_adjacency"]
    assert correct.status == "verified_correct"
    assert assertion["method"] == "opencascade_rod_throw_opposed_mass_adjacency"
    assert assertion["evidence"]["rod_journal_count"] == 4
    assert wrong.status == "verified_wrong"
    assert wrong.actual["assertions"]["counterweight_adjacency"]["status"] == (
        "verified_wrong"
    )


def test_segmented_manifold_void_rejects_sharp_collector_merge(tmp_path: Path) -> None:
    brief = _brief("four-into-one-exhaust-manifold")
    correct = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="smooth-manifold",
            shape=_manifold(smooth_merge=True),
            brief=brief,
        ),
        brief_id="four-into-one-exhaust-manifold",
        brief=brief,
    )
    wrong = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="sharp-manifold",
            shape=_manifold(smooth_merge=False),
            brief=brief,
        ),
        brief_id="four-into-one-exhaust-manifold",
        brief=brief,
    )
    discontinuous = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="discontinuous-manifold",
            shape=_manifold(smooth_merge=True, disconnect_branch=True),
            brief=brief,
        ),
        brief_id="four-into-one-exhaust-manifold",
        brief=brief,
    )

    assertion = correct.actual["assertions"]["smooth_manifold_merge"]
    assert correct.status == "verified_correct"
    assert assertion["method"] == "opencascade_segmented_void_junction_g1_continuity"
    assert assertion["evidence"]["four_runner_one_collector_segmentation"] is True
    assert assertion["evidence"]["all_openings_share_one_void_component"] is True
    assert len(assertion["evidence"]["runner_openings"]) == 4
    assert len(assertion["evidence"]["junction_transition_edges"]) >= 4
    assert all(
        edge["g1_or_better"]
        for edge in assertion["evidence"]["junction_transition_edges"]
    )
    assert wrong.status == "verified_wrong"
    wrong_assertion = wrong.actual["assertions"]["smooth_manifold_merge"]
    assert wrong_assertion["status"] == "verified_wrong"
    assert any(
        not edge["g1_or_better"]
        for edge in wrong_assertion["evidence"]["junction_transition_edges"]
    )
    assert discontinuous.status == "verified_wrong"
    discontinuous_evidence = discontinuous.actual["assertions"][
        "smooth_manifold_merge"
    ]["evidence"]
    assert discontinuous_evidence["contained_void_component_count"] == 2
    assert discontinuous_evidence["all_openings_share_one_void_component"] is False


def test_volute_void_connectivity_rejects_discontinuous_spiral_passage(
    tmp_path: Path,
) -> None:
    brief = _brief("radial-pump-volute")
    correct = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="continuous-volute",
            shape=_volute(continuous=True),
            brief=brief,
        ),
        brief_id="radial-pump-volute",
        brief=brief,
    )
    wrong = _measure_gap(
        tmp_path,
        model=_artifact_model(
            tmp_path,
            name="discontinuous-volute",
            shape=_volute(continuous=False),
            brief=brief,
        ),
        brief_id="radial-pump-volute",
        brief=brief,
    )

    assertion = correct.actual["assertions"]["continuous_volute_flow_passage"]
    assert correct.status == "verified_correct"
    assert assertion["method"] == "opencascade_contained_void_component_continuity"
    assert assertion["evidence"]["contained_void_component_count"] == 1
    assert wrong.status == "verified_wrong"
    wrong_assertion = wrong.actual["assertions"]["continuous_volute_flow_passage"]
    assert wrong_assertion["status"] == "verified_wrong"
    assert wrong_assertion["evidence"]["contained_void_component_count"] == 2


def test_no_archetype_requirement_remains_in_acknowledged_gap_table() -> None:
    assert verification._ACKNOWLEDGED_GAP_REASONS == {
        "unmeasured_brief_requirement": (
            "no requirement-specific metrology was derived from the brief"
        ),
    }
