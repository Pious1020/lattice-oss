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
import pytest

from agent_orchestrator.cad_verification import (
    ACKNOWLEDGED_GAP_CHECK_ID,
    ARTIFACT_WHOLE_FEATURE_ID,
    CONNECTING_ROD_CHECK_ID,
    SECTION_SYMMETRY_CHECK_ID,
    CheckRequirement,
    VerificationContractError,
    _evaluate_check,
    derive_acknowledged_gap_requirements,
    derive_artifact_verification_requirements,
    unverified_artifact_quantitative_requirement_fragment,
    unverified_artifact_quantitative_requirements,
)
from agent_orchestrator.verification_adapters import (
    ARTIFACT_VERIFICATION_CONTRACT_VERSION,
    ArtifactMeasurementRunner,
)
from agent_orchestrator.construction_replay import (
    construction_record_bytes,
    create_construction_record,
)
from agent_orchestrator.witness_incidence import witness_manifest_bytes
from cad_runner import run_generated_part_source, verify_generated_step_artifact
from engineering_workspaces.artifacts import (
    ArtifactBatchItem,
    ContentAddressedArtifactStore,
)
from generation_loop import (
    construction_source_without_witnesses,
    extract_construction_witnesses,
)


ARCHETYPE_PATH = Path(__file__).parents[3] / "scripts" / "cad_reliability_archetypes.v2.json"
HARD_BRIEF_IDS = {
    "turbocharger-compressor-wheel",
    "helical-planetary-gearset",
    "four-into-one-exhaust-manifold",
    "connecting-rod",
    "radial-pump-volute",
    "inline-four-crankshaft",
}


def _brief(brief_id: str) -> dict[str, object]:
    payload = json.loads(ARCHETYPE_PATH.read_text(encoding="utf-8"))
    return next(item for item in payload["briefs"] if item["id"] == brief_id)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _connecting_rod(*, center_distance_mm: float = 145.0, web_mm: float = 6.0) -> cq.Shape:
    big_end = cq.Workplane("XY").circle(35.0).extrude(10.0)
    small_end = cq.Workplane("XY").center(center_distance_mm, 0.0).circle(20.0).extrude(10.0)
    shank_length = center_distance_mm - 43.0
    web = (
        cq.Workplane("XY")
        .center(25.0 + shank_length / 2.0, 0.0)
        .rect(shank_length, web_mm)
        .extrude(10.0)
    )
    lower_flange = (
        cq.Workplane("XY")
        .center(25.0 + shank_length / 2.0, 0.0)
        .rect(shank_length, 16.0)
        .extrude(2.0)
    )
    upper_flange = lower_flange.translate((0.0, 0.0, 8.0))
    result = big_end.union(small_end).union(web).union(lower_flange).union(upper_flange)
    bores = cq.Workplane("XY", origin=(0.0, 0.0, -1.0)).circle(26.0).extrude(12.0)
    bores = bores.union(
        cq.Workplane("XY", origin=(center_distance_mm, 0.0, -1.0)).circle(11.0).extrude(12.0)
    )
    result = result.cut(bores).clean()
    solids = result.solids().vals()
    assert len(solids) == 1
    return solids[0]


def _compressor_wheel(*, population: int = 11) -> cq.Shape:
    import math

    result = cq.Workplane("XY").circle(18.0).extrude(6.5)
    result = result.union(cq.Workplane("XY").circle(10.0).extrude(12.0))
    total = population * 2
    sweep_slope = math.tan(math.radians(30.0))
    for blade_index in range(total):
        inner_radius = 9.0 if blade_index % 2 == 0 else 17.0
        center_angle = blade_index * math.tau / total
        upper: list[tuple[float, float]] = []
        lower: list[tuple[float, float]] = []
        for point_index in range(17):
            radius = inner_radius + (27.0 - inner_radius) * point_index / 16.0
            angle = center_angle + sweep_slope * math.log(radius / 27.0)
            center_x = radius * math.cos(angle)
            center_y = radius * math.sin(angle)
            normal_x = -math.sin(angle)
            normal_y = math.cos(angle)
            upper.append((center_x + 0.5 * normal_x, center_y + 0.5 * normal_y))
            lower.append((center_x - 0.5 * normal_x, center_y - 0.5 * normal_y))
        blade = (
            cq.Workplane("XY", origin=(0.0, 0.0, 6.0))
            .polyline(upper + list(reversed(lower)))
            .close()
            .extrude(6.0)
        )
        result = result.union(blade)
    bore = cq.Workplane("XY", origin=(0.0, 0.0, -1.0)).circle(4.5).extrude(14.0)
    result = result.cut(bore).clean()
    solids = result.solids().vals()
    assert len(solids) == 1
    return solids[0]


def _crankshaft(*, throw_mm: float = 43.0) -> cq.Shape:
    result: cq.Workplane | None = None
    for x_position in (0.0, 40.0, 80.0, 120.0, 160.0):
        journal = cq.Workplane("YZ", origin=(x_position, 0.0, 0.0)).circle(24.0).extrude(10.0)
        result = journal if result is None else result.union(journal)
    assert result is not None
    rod_positions = ((20.0, throw_mm), (60.0, -throw_mm), (100.0, -throw_mm), (140.0, throw_mm))
    for x_position, offset in rod_positions:
        rod = cq.Workplane("YZ", origin=(x_position, offset, 0.0)).circle(22.0).extrude(10.0)
        y_min = min(-25.0, offset - 24.0)
        y_max = max(25.0, offset + 24.0)
        left_web = (
            cq.Workplane("XY")
            .box(12.0, y_max - y_min, 50.0, centered=(True, True, True))
            .translate((15.0 + x_position - 20.0, (y_min + y_max) / 2.0, 0.0))
        )
        right_web = (
            cq.Workplane("XY")
            .box(12.0, y_max - y_min, 50.0, centered=(True, True, True))
            .translate((35.0 + x_position - 20.0, (y_min + y_max) / 2.0, 0.0))
        )
        result = result.union(rod).union(left_web).union(right_web)
    result = result.clean()
    solids = result.solids().vals()
    assert len(solids) == 1
    return solids[0]


def _manifold_source() -> str:
    starts = ((-25.0, -25.0), (-25.0, 25.0), (25.0, -25.0), (25.0, 25.0))
    witnesses = [
        {
            "id": f"runner-{index + 1:02d}",
            "kind": "swept_centerline",
            "curve": {
                "family": "polyline",
                "points_mm": [[0.0, y, z], [190.0, y, z]],
            },
            "merge_point_mm": [190.0, 0.0, 0.0],
            "premerge_end_fraction": 0.85,
        }
        for index, (y, z) in enumerate(starts)
    ]
    declaration = json.dumps(
        {"witnesses": witnesses},
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return (
        f'"""LATTICE_CONSTRUCTION_WITNESSES_V1\n{declaration}\n"""\n'
        "import cadquery as cq\n\n"
        "def build(params):\n"
        f"    starts = {starts!r}\n"
        '    result = cq.Workplane("XY").box(\n'
        "        250.0, 140.0, 140.0, centered=(False, True, True)\n"
        "    )\n"
        "    for y, z in starts:\n"
        '        cutter = cq.Workplane("YZ").center(y, z).circle(21.0).extrude(190.0)\n'
        "        result = result.cut(cutter)\n"
        '    collector = (cq.Workplane("YZ").circle(31.5).extrude(80.0)\n'
        "        .translate((170.0, 0.0, 0.0)))\n"
        "    return result.cut(collector).clean()\n"
    )


def _volute_source() -> str:
    points = []
    for index in range(73):
        fraction = index / 72.0
        angle = math.pi * fraction
        radius = 70.0 + 20.0 * fraction
        points.append(
            [
                radius * math.cos(angle),
                radius * math.sin(angle),
                0.0,
            ]
        )
    tangent_x = points[-1][0] - points[-2][0]
    tangent_y = points[-1][1] - points[-2][1]
    tangent_length = math.hypot(tangent_x, tangent_y)
    witness = {
        "id": "volute-passage",
        "kind": "spiral_centerline_throat_section",
        "curve": {
            "family": "polyline",
            "points_mm": points[20:],
        },
        "axis_origin_mm": [0.0, 0.0, 0.0],
        "axis": [0.0, 0.0, 1.0],
        "passage_height_direction": [0.0, 0.0, 1.0],
        "throat": {
            "origin_mm": points[-1],
            "normal": [
                tangent_x / tangent_length,
                tangent_y / tangent_length,
                0.0,
            ],
            "radial_reference": [0.0, 0.0, 1.0],
        },
        "cutwater_direction": [0.0, -1.0, 0.0],
    }
    declaration = json.dumps(
        {"witnesses": [witness]},
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    path_points = [(point[0], point[1]) for point in points]
    half_section = math.sqrt(600.0) / 2.0
    return (
        f'"""LATTICE_CONSTRUCTION_WITNESSES_V1\n{declaration}\n"""\n'
        "import cadquery as cq\n"
        "import math\n\n"
        "def build(params):\n"
        f"    points = {path_points!r}\n"
        f"    half = {half_section!r}\n"
        '    casing = cq.Workplane("XY").circle(115.0).extrude(40.0)\n'
        "    casing = casing.translate((0.0, 0.0, -20.0))\n"
        '    cavity = cq.Workplane("XY").circle(63.0).extrude(42.0)\n'
        "    cavity = cavity.translate((0.0, 0.0, -21.0))\n"
        "    left = []\n"
        "    right = []\n"
        "    for index, (x, y) in enumerate(points):\n"
        "        previous = points[max(0, index - 1)]\n"
        "        following = points[min(len(points) - 1, index + 1)]\n"
        "        dx = following[0] - previous[0]\n"
        "        dy = following[1] - previous[1]\n"
        "        length = math.hypot(dx, dy)\n"
        "        normal_x = -dy / length\n"
        "        normal_y = dx / length\n"
        "        left.append((x + half * normal_x, y + half * normal_y))\n"
        "        right.append((x - half * normal_x, y - half * normal_y))\n"
        '    passage = cq.Workplane("XY").polyline(left + list(reversed(right)))\n'
        "    passage = passage.close().extrude(2.0 * half)\n"
        "    passage = passage.translate((0.0, 0.0, -half))\n"
        "    return casing.cut(cavity).cut(passage).clean()\n"
    )


def _published_witness_model(
    tmp_path: Path,
    brief: str,
    *,
    source: str,
    name: str,
) -> dict[str, object]:
    generated_root = tmp_path / "generated"
    generated_root.mkdir()
    generated = run_generated_part_source(
        source,
        {},
        generated_root,
        name=name,
        timeout_s=120,
    )
    assert generated.ok, generated
    step_path = Path(generated.facts["exports"]["step"])
    step_sha256, step_size = _identity(step_path)
    canonical_stl_path = tmp_path / f"{name}-canonical.stl"
    imported = cq.importers.importStep(str(step_path)).solids().vals()
    assert len(imported) == 1
    cq.exporters.export(
        cq.Workplane(obj=imported[0]),
        str(canonical_stl_path),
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
    stl_sha256, _ = _identity(canonical_stl_path)

    stripped_source = construction_source_without_witnesses(source)
    construction_record = create_construction_record(
        source=stripped_source,
        parameters={},
        artifact_sha256=step_sha256,
        artifact_size_bytes=step_size,
    )
    assert construction_record["recipe"]["source"] == stripped_source
    record_payload = construction_record_bytes(construction_record)
    record_sha256 = hashlib.sha256(record_payload).hexdigest()
    witness_manifest = {
        "artifact_sha256": step_sha256,
        "construction_record_sha256": record_sha256,
        "contract_version": "lattice.construction-witness/1",
        "witnesses": list(extract_construction_witnesses(source)),
    }
    witness_payload = witness_manifest_bytes(
        witness_manifest,
        expected_artifact_sha256=step_sha256,
        expected_construction_record_sha256=record_sha256,
    )

    store_root = tmp_path / "published"
    store_root.mkdir(mode=0o700)
    store = ContentAddressedArtifactStore(store_root)
    published = store.publish_batch(
        (
            ArtifactBatchItem(
                kind="construction_record",
                media_type="application/json",
                content=record_payload,
                generation=f"{name}-product-e2e",
                suffix=".json",
            ),
            ArtifactBatchItem(
                kind="construction_witness",
                media_type="application/json",
                content=witness_payload,
                generation=f"{name}-product-e2e",
                suffix=".json",
            ),
            ArtifactBatchItem(
                kind="step",
                media_type="model/step",
                content=step_path.read_bytes(),
                generation=f"{name}-product-e2e",
                suffix=".step",
            ),
            ArtifactBatchItem(
                kind="stl",
                media_type="model/stl",
                content=canonical_stl_path.read_bytes(),
                generation=f"{name}-product-e2e",
                suffix=".stl",
            ),
        )
    )
    by_kind = {item.kind: item for item in published}
    resolved = {
        kind: store.resolve(
            item.id,
            expected_sha256=item.sha256,
            generation=item.generation,
        )
        for kind, item in by_kind.items()
    }
    requirements = derive_artifact_verification_requirements(brief)
    return {
        "construction_record_path": str(resolved["construction_record"].path),
        "construction_record_sha256": by_kind["construction_record"].sha256,
        "construction_witness_path": str(resolved["construction_witness"].path),
        "construction_witness_sha256": by_kind["construction_witness"].sha256,
        "contract_version": ARTIFACT_VERIFICATION_CONTRACT_VERSION,
        "original_brief": brief,
        "step_path": str(resolved["step"].path),
        "step_sha256": by_kind["step"].sha256,
        "step_size_bytes": by_kind["step"].size_bytes,
        "stl_path": str(resolved["stl"].path),
        "stl_sha256": by_kind["stl"].sha256,
        "stl_size_bytes": by_kind["stl"].size_bytes,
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


def _published_manifold_model(tmp_path: Path, brief: str) -> dict[str, object]:
    return _published_witness_model(
        tmp_path,
        brief,
        source=_manifold_source(),
        name="manifold",
    )


def _published_volute_model(tmp_path: Path, brief: str) -> dict[str, object]:
    return _published_witness_model(
        tmp_path,
        brief,
        source=_volute_source(),
        name="volute",
    )


def _artifact_model(tmp_path: Path, shape: cq.Shape, brief: str) -> dict[str, object]:
    step_path = tmp_path / "connecting-rod.step"
    stl_path = tmp_path / "connecting-rod.stl"
    cq.exporters.export(shape, str(step_path))
    step_sha256, step_size = _identity(step_path)
    canonical = verify_generated_step_artifact(
        step_path,
        expected_sha256=step_sha256,
        expected_size_bytes=step_size,
        canonical_stl_path=stl_path,
    )
    assert canonical.ok, canonical
    stl_sha256, stl_size = _identity(stl_path)
    requirements = derive_artifact_verification_requirements(brief)
    construction_record_path = tmp_path / "construction-record.json"
    construction_record_path.write_bytes(b"{}\n")
    construction_record_sha256, _ = _identity(construction_record_path)
    return {
        "construction_record_path": str(construction_record_path),
        "construction_record_sha256": construction_record_sha256,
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


def test_six_hard_briefs_derive_all_benchmark_check_kinds() -> None:
    briefs = [_brief(brief_id) for brief_id in HARD_BRIEF_IDS]

    for brief in briefs:
        requirements = derive_artifact_verification_requirements(str(brief["brief"]))
        expected_kinds = {str(check["check_kind"]) for check in brief["checks"]}
        assert requirements.required_feature_ids == (ARTIFACT_WHOLE_FEATURE_ID,)
        assert set(requirements.required_check_ids) == expected_kinds
        for requirement in requirements.required_checks:
            contracts = [
                check for check in brief["checks"] if check["check_kind"] == requirement.check_id
            ]
            for contract in contracts:
                expected_binding = {
                    **contract["expected"],
                    **contract["tolerance"]["values"],
                }
                assert {
                    key: requirement.expected[key] for key in expected_binding
                } == expected_binding


def test_omitted_hard_requirements_are_explicit_with_exact_gap_reasons() -> None:
    expected_reasons = {
        "contoured_hub_profile": "no metrology exists for contoured hub profile",
        "physical_mesh_contact": "no contact metrology exists for planetary meshing",
        "equal_planet_angular_spacing": "no angular-spacing metrology exists for planetary members",
        "smooth_manifold_merge": "no metrology exists for smooth manifold merge profile",
        "counterweight_adjacency": "no metrology exists for counterweight adjacency to rod-journal throws",
        "continuous_volute_flow_passage": "no metrology exists for global continuity of the volute flow passage",
    }
    observed: dict[str, dict[str, object]] = {}

    for brief_id in HARD_BRIEF_IDS:
        brief = str(_brief(brief_id)["brief"])
        requirements = derive_acknowledged_gap_requirements(brief)
        assert len(requirements) == 1
        requirement = requirements[0]
        assert requirement.check_id == ACKNOWLEDGED_GAP_CHECK_ID
        measured = _evaluate_check(
            requirement,
            {
                "implementation_status": "implemented",
                "actual": {"one_piece_construction": True},
                "method": "verifier_owned_acknowledged_requirement_ledger",
                "tool_id": ACKNOWLEDGED_GAP_CHECK_ID,
            },
        )
        observed.update(measured.actual["assertions"])

    assert observed["one_piece_construction"]["status"] == "verified_correct"
    assert observed["one_piece_construction"]["method_class"] == "measured_from_solid"
    for assertion_id, reason in expected_reasons.items():
        assertion = observed[assertion_id]
        assert assertion["status"] == "not_verifiable"
        assert assertion["reason"] == reason
        assert assertion["method_class"] == "no_available_metrology"


def test_one_piece_gap_contract_uses_imported_solid_count(
    tmp_path: Path,
) -> None:
    brief = str(_brief("connecting-rod")["brief"])
    model = _artifact_model(tmp_path, _connecting_rod(), brief)
    requirement = derive_acknowledged_gap_requirements(brief)[0]

    measured = _evaluate_check(
        requirement,
        ArtifactMeasurementRunner(workspace_root=tmp_path).run(
            model,
            ACKNOWLEDGED_GAP_CHECK_ID,
        ),
    )

    assert measured.status == "verified_correct"
    assert measured.actual["assertions"]["one_piece_construction"] == {
        "expected": True,
        "measured": True,
        "method_class": "measured_from_solid",
        "status": "verified_correct",
    }


@pytest.mark.parametrize(
    "fragment",
    [
        "Create a turbocharger compressor wheel",
        "Create a meshing helical planetary gearset",
        "Create a one-piece connecting rod",
    ],
)
def test_hard_part_requirement_fragments_do_not_parse_as_complete_briefs(
    fragment: str,
) -> None:
    with pytest.raises(VerificationContractError, match="missing from the hard-part brief"):
        unverified_artifact_quantitative_requirements(fragment)

    assert unverified_artifact_quantitative_requirement_fragment(fragment) == ()


def test_real_emitted_manifold_promotes_four_product_contracts(
    tmp_path: Path,
) -> None:
    archetype = _brief("four-into-one-exhaust-manifold")
    brief = str(archetype["brief"])
    model = _published_manifold_model(tmp_path, brief)
    requirements = derive_artifact_verification_requirements(brief)
    runner = ArtifactMeasurementRunner(workspace_root=tmp_path)
    measured = {
        requirement.check_id: _evaluate_check(
            requirement,
            runner.run(model, requirement.check_id),
        )
        for requirement in requirements.required_checks
    }

    exhaust = measured["exhaust_manifold_metrology"]
    topology = measured["runner_topology_metrology"]
    assert exhaust.actual["assertions"]["runner_count"]["status"] == "verified_correct"
    assert exhaust.actual["assertions"]["primary_bore_diameters"]["status"] == "verified_correct"
    assert exhaust.actual["assertions"]["runner_centerline_lengths"]["status"] == "verified_correct"
    assert exhaust.actual["assertions"]["runner_length_equality"]["status"] == "verified_correct"
    assert topology.status == "verified_correct"
    assert (
        topology.actual["assertions"]["premerge_runner_intersections"]["status"]
        == "verified_correct"
    )
    assert exhaust.actual["assertions"]["distinct_runner_count"]["status"] == "verified_correct"
    assert exhaust.actual["assertions"]["collector_outlet_diameter"]["status"] == "not_verifiable"

    assertions_by_kind = {
        check_id: result.actual["assertions"] for check_id, result in measured.items()
    }
    promoted = {
        str(contract["id"])
        for contract in archetype["checks"]
        if all(
            assertions_by_kind[str(contract["check_kind"])][assertion_id]["status"]
            == "verified_correct"
            for assertion_id in contract["required_assertion_ids"]
        )
    }
    assert promoted == {
        "manifold-runner-count",
        "manifold-primary-bore",
        "manifold-runner-length-equality",
        "manifold-runner-nonintersection",
    }
    certified_assertions = {
        "distinct_runner_count",
        "runner_count",
        "primary_bore_diameters",
        "runner_centerline_lengths",
        "runner_length_equality",
    }
    assert {
        exhaust.actual["assertions"][assertion_id]["method_class"]
        for assertion_id in certified_assertions
    } == {"certified_by_replay_and_incidence"}
    assert {
        topology.actual["assertions"][assertion_id]["method_class"]
        for assertion_id in ("runner_count", "premerge_runner_intersections")
    } == {"certified_by_replay_and_incidence"}
    assert 16 + len(promoted) == 20


def test_real_emitted_volute_promotes_four_product_contracts(
    tmp_path: Path,
) -> None:
    archetype = _brief("radial-pump-volute")
    brief = str(archetype["brief"])
    model = _published_volute_model(tmp_path, brief)
    requirement = derive_artifact_verification_requirements(brief).required_checks[0]
    measured = _evaluate_check(
        requirement,
        ArtifactMeasurementRunner(workspace_root=tmp_path).run(
            model,
            requirement.check_id,
        ),
    )

    assert measured.status == "verified_correct"
    assertions = measured.actual["assertions"]
    assert {assertion["status"] for assertion in assertions.values()} == {"verified_correct"}
    assert {value["method_class"] for value in assertions.values()} == {
        "certified_by_replay_and_incidence"
    }
    promoted = {
        str(contract["id"])
        for contract in archetype["checks"]
        if all(
            assertions[
                (
                    "casing_accommodates_impeller_envelope"
                    if assertion_id == "impeller_envelope_diameter"
                    else assertion_id
                )
            ]["status"]
            == "verified_correct"
            for assertion_id in contract["required_assertion_ids"]
        )
    }
    assert promoted == {
        "volute-impeller-envelope",
        "volute-outlet-throat-area",
        "volute-monotonic-radius-growth",
        "volute-cutwater-clearance",
    }
    assert 20 + len(promoted) == 24


@pytest.mark.parametrize(
    "brief_id",
    ["helical-planetary-gearset", "radial-pump-volute"],
)
def test_absent_witnesses_report_not_verifiable_instead_of_not_attempted(
    tmp_path: Path,
    brief_id: str,
) -> None:
    brief = str(_brief(brief_id)["brief"])
    model = _artifact_model(tmp_path, _connecting_rod(), brief)
    requirements = derive_artifact_verification_requirements(brief)
    runner = ArtifactMeasurementRunner(workspace_root=tmp_path)

    measured = [
        _evaluate_check(requirement, runner.run(model, requirement.check_id))
        for requirement in requirements.required_checks
    ]

    assert {item.status for item in measured} == {"not_verifiable"}
    assert {
        assertion["method_class"]
        for item in measured
        for assertion in item.actual["assertions"].values()
    } == {"certified_by_replay_and_incidence"}


def test_connecting_rod_compound_step_measures_ground_truth(tmp_path: Path) -> None:
    brief = str(_brief("connecting-rod")["brief"])
    model = _artifact_model(tmp_path, _connecting_rod(), brief)
    requirements = derive_artifact_verification_requirements(brief)
    runner = ArtifactMeasurementRunner(workspace_root=tmp_path)

    rod_requirement = next(
        item for item in requirements.required_checks if item.check_id == CONNECTING_ROD_CHECK_ID
    )
    rod = _evaluate_check(
        rod_requirement,
        runner.run(model, CONNECTING_ROD_CHECK_ID),
    )
    symmetry_requirement = next(
        item for item in requirements.required_checks if item.check_id == SECTION_SYMMETRY_CHECK_ID
    )
    symmetry = _evaluate_check(
        symmetry_requirement,
        runner.run(model, SECTION_SYMMETRY_CHECK_ID),
    )

    assert rod.status == "verified_correct"
    assert rod.actual["bore_center_distance_mm"] == pytest.approx(145.0)
    assert rod.actual["big_end_bore_diameter_mm"] == pytest.approx(52.0)
    assert rod.actual["small_end_bore_diameter_mm"] == pytest.approx(22.0)
    assert rod.actual["minimum_web_thickness_mm"] == pytest.approx(6.0)
    assert rod.actual["section_type"] == "i_beam"
    assert symmetry.status == "verified_correct"
    assert symmetry.actual["longitudinal_mirror_symmetric"] is True


@pytest.mark.parametrize(
    ("center_distance_mm", "web_mm", "wrong_assertion"),
    [
        (142.0, 6.0, "bore_center_distance"),
        (145.0, 4.0, "minimum_web_thickness"),
    ],
)
def test_connecting_rod_measurement_rejects_wrong_geometry(
    tmp_path: Path,
    center_distance_mm: float,
    web_mm: float,
    wrong_assertion: str,
) -> None:
    brief = str(_brief("connecting-rod")["brief"])
    model = _artifact_model(
        tmp_path,
        _connecting_rod(center_distance_mm=center_distance_mm, web_mm=web_mm),
        brief,
    )
    requirement = next(
        item
        for item in derive_artifact_verification_requirements(brief).required_checks
        if item.check_id == CONNECTING_ROD_CHECK_ID
    )

    measured = _evaluate_check(
        requirement,
        ArtifactMeasurementRunner(workspace_root=tmp_path).run(
            model,
            CONNECTING_ROD_CHECK_ID,
        ),
    )

    assert measured.status == "verified_wrong"
    assert measured.actual["assertions"][wrong_assertion]["status"] == "verified_wrong"


@pytest.mark.parametrize(
    ("population", "expected_pattern_status"),
    [(11, "verified_correct"), (10, "verified_wrong")],
)
def test_compressor_compound_step_measures_and_rejects_blade_population(
    tmp_path: Path,
    population: int,
    expected_pattern_status: str,
) -> None:
    brief = str(_brief("turbocharger-compressor-wheel")["brief"])
    model = _artifact_model(tmp_path, _compressor_wheel(population=population), brief)
    requirements = derive_artifact_verification_requirements(brief)
    runner = ArtifactMeasurementRunner(workspace_root=tmp_path)
    measured = {
        requirement.check_id: _evaluate_check(
            requirement,
            runner.run(model, requirement.check_id),
        )
        for requirement in requirements.required_checks
    }

    pattern = measured["compressor_blade_pattern"]
    assert pattern.status == expected_pattern_status, pattern.actual
    assert pattern.actual["total_blade_count"] == population * 2
    assert pattern.actual["main_blade_count"] == population
    assert pattern.actual["splitter_blade_count"] == population
    if population == 11:
        assert measured["compressor_wheel_metrology"].status == "verified_correct"
        assert measured["compressor_blade_metrology"].status == "verified_correct"
        assert measured["axial_bore_metrology"].status == "verified_correct"


@pytest.mark.parametrize(
    ("throw_mm", "expected_status"),
    [(43.0, "verified_correct"), (40.0, "verified_wrong")],
)
def test_crankshaft_compound_step_measures_and_rejects_throw(
    tmp_path: Path,
    throw_mm: float,
    expected_status: str,
) -> None:
    brief = str(_brief("inline-four-crankshaft")["brief"])
    model = _artifact_model(tmp_path, _crankshaft(throw_mm=throw_mm), brief)
    requirement = derive_artifact_verification_requirements(brief).required_checks[0]

    measured = _evaluate_check(
        requirement,
        ArtifactMeasurementRunner(workspace_root=tmp_path).run(
            model,
            "crankshaft_metrology",
        ),
    )

    assert measured.status == expected_status
    assert measured.actual["main_journal_count"] == 5
    assert measured.actual["rod_journal_count"] == 4
    assert measured.actual["crank_throw_offsets_mm"] == pytest.approx([throw_mm] * 4)
    assert measured.actual["assertions"]["crank_throw_offsets"]["status"] == expected_status


def test_each_typed_hard_part_assertion_can_report_correct() -> None:
    briefs = [_brief(brief_id) for brief_id in HARD_BRIEF_IDS]
    for brief in briefs:
        requirements = derive_artifact_verification_requirements(str(brief["brief"]))
        for requirement in requirements.required_checks:
            measured = _evaluate_check(
                requirement,
                {
                    "implementation_status": "implemented",
                    "actual": _correct_actual(requirement),
                    "method": "fixture_actual_geometry_observation",
                    "tool_id": requirement.check_id,
                },
            )
            assert measured.status == "verified_correct", requirement.check_id
            assert {
                assertion["status"] for assertion in measured.actual["assertions"].values()
            } == {"verified_correct"}


def test_each_typed_hard_part_assertion_can_report_wrong() -> None:
    briefs = [_brief(brief_id) for brief_id in HARD_BRIEF_IDS]
    for brief in briefs:
        requirements = derive_artifact_verification_requirements(str(brief["brief"]))
        for requirement in requirements.required_checks:
            wrong_actual = _wrong_actual(requirement)
            measured = _evaluate_check(
                requirement,
                {
                    "implementation_status": "implemented",
                    "actual": wrong_actual,
                    "method": "fixture_actual_geometry_observation",
                    "tool_id": requirement.check_id,
                },
            )
            assert measured.status == "verified_wrong", requirement.check_id
            assert any(
                assertion["status"] == "verified_wrong"
                for assertion in measured.actual["assertions"].values()
            )


def _correct_actual(requirement: CheckRequirement) -> dict[str, object]:
    kind = requirement.kind
    if kind == "compressor_blade_pattern":
        return {
            "total_blade_count": 22,
            "main_blade_count": 11,
            "splitter_blade_count": 11,
            "alternating_main_splitter": True,
            "angular_spacings_deg": [360.0 / 22.0] * 22,
        }
    if kind == "compressor_wheel_metrology":
        return {"exducer_diameter_mm": 54.0}
    if kind == "compressor_blade_metrology":
        return {"tip_backsweep_angles_deg": [30.0] * 22}
    if kind == "axial_bore_metrology":
        return {"bore_diameter_mm": 9.0, "bore_through": True}
    if kind == "helical_gear_metrology":
        return {
            "sun_teeth": 24,
            "planet_count": 3,
            "planet_teeth": 18,
            "ring_teeth": 60,
            "sun_pitch_diameter_mm": 36.0,
            "planet_pitch_diameter_mm": 27.0,
            "ring_pitch_diameter_mm": 90.0,
            "derived_modules_mm": [1.5, 1.5, 1.5],
            "normal_pressure_angles_deg": [20.0] * 4,
            "helix_angles_deg": [15.0] * 4,
            "compatible_mesh_hands": True,
        }
    if kind == "planetary_mesh_metrology":
        return {
            "planet_count": 3,
            "sun_planet_center_distances_mm": [31.5] * 3,
            "sun_teeth": 24,
            "planet_teeth": 18,
            "ring_teeth": 60,
        }
    if kind == "exhaust_manifold_metrology":
        return {
            "distinct_runner_count": 4,
            "runner_count": 4,
            "primary_bore_diameters_mm": [42.0] * 4,
            "runner_centerline_lengths_mm": [500.0, 505.0, 510.0, 515.0],
            "collector_outlet_diameter_mm": 63.0,
        }
    if kind == "runner_topology_metrology":
        return {"runner_count": 4, "premerge_runner_intersections": []}
    if kind == "connecting_rod_metrology":
        return {
            "bore_center_distance_mm": 145.0,
            "big_end_bore_diameter_mm": 52.0,
            "small_end_bore_diameter_mm": 22.0,
            "section_type": "i_beam",
            "minimum_web_thickness_mm": 6.0,
        }
    if kind == "section_symmetry_metrology":
        return {"longitudinal_mirror_symmetric": True, "maximum_asymmetry_mm": 0.05}
    if kind == "pump_volute_metrology":
        return {
            "minimum_available_envelope_radius_mm": 63.0,
            "outlet_throat_area_mm2": 600.0,
            "radius_by_wrap_angle_mm": [60.0, 62.0, 65.0],
            "cutwater_present": True,
            "cutwater_clearance_mm": 3.0,
        }
    if kind == "crankshaft_metrology":
        return {
            "main_journal_count": 5,
            "rod_journal_count": 4,
            "main_journal_diameters_mm": [48.0] * 5,
            "rod_journal_diameters_mm": [44.0] * 4,
            "crank_throw_offsets_mm": [43.0] * 4,
            "rod_journal_phase_angles_deg": [20.0, 200.0, 200.0, 20.0],
            "counterweights_present": True,
        }
    raise AssertionError(kind)


def _wrong_actual(requirement: CheckRequirement) -> dict[str, object]:
    kind = requirement.kind
    if kind == "compressor_blade_pattern":
        return {
            "total_blade_count": 21,
            "main_blade_count": 11,
            "splitter_blade_count": 10,
            "alternating_main_splitter": False,
            "angular_spacings_deg": [17.0] * 21,
        }
    if kind == "compressor_wheel_metrology":
        return {"exducer_diameter_mm": 50.0}
    if kind == "compressor_blade_metrology":
        return {"tip_backsweep_angles_deg": [20.0] * 22}
    if kind == "axial_bore_metrology":
        return {"bore_diameter_mm": 8.0, "bore_through": False}
    if kind == "helical_gear_metrology":
        return {
            "sun_teeth": 23,
            "planet_count": 3,
            "planet_teeth": 18,
            "ring_teeth": 60,
            "sun_pitch_diameter_mm": 34.5,
            "planet_pitch_diameter_mm": 27.0,
            "ring_pitch_diameter_mm": 90.0,
            "derived_modules_mm": [1.5, 1.5, 1.5],
            "normal_pressure_angles_deg": [19.0] * 4,
            "helix_angles_deg": [14.0] * 4,
            "compatible_mesh_hands": False,
        }
    if kind == "planetary_mesh_metrology":
        return {
            "planet_count": 3,
            "sun_planet_center_distances_mm": [30.0] * 3,
            "sun_teeth": 24,
            "planet_teeth": 18,
            "ring_teeth": 59,
        }
    if kind == "exhaust_manifold_metrology":
        return {
            "distinct_runner_count": 3,
            "runner_count": 3,
            "primary_bore_diameters_mm": [40.0] * 3,
            "runner_centerline_lengths_mm": [100.0, 120.0, 140.0],
            "collector_outlet_diameter_mm": 60.0,
        }
    if kind == "runner_topology_metrology":
        return {"runner_count": 4, "premerge_runner_intersections": [[0, 1]]}
    if kind == "connecting_rod_metrology":
        return {
            "bore_center_distance_mm": 140.0,
            "big_end_bore_diameter_mm": 50.0,
            "small_end_bore_diameter_mm": 20.0,
            "section_type": "rectangular",
            "minimum_web_thickness_mm": 4.0,
        }
    if kind == "section_symmetry_metrology":
        return {"longitudinal_mirror_symmetric": False, "maximum_asymmetry_mm": 2.0}
    if kind == "pump_volute_metrology":
        return {
            "minimum_available_envelope_radius_mm": 55.0,
            "outlet_throat_area_mm2": 500.0,
            "radius_by_wrap_angle_mm": [60.0, 65.0, 64.0],
            "cutwater_present": False,
            "cutwater_clearance_mm": 6.0,
        }
    if kind == "crankshaft_metrology":
        return {
            "main_journal_count": 4,
            "rod_journal_count": 3,
            "main_journal_diameters_mm": [46.0] * 4,
            "rod_journal_diameters_mm": [42.0] * 3,
            "crank_throw_offsets_mm": [40.0] * 3,
            "rod_journal_phase_angles_deg": [0.0, 90.0, 180.0],
            "counterweights_present": False,
        }
    raise AssertionError(kind)
