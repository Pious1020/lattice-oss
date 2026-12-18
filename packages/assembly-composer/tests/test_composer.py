from __future__ import annotations

import hashlib
import json
from dataclasses import replace
import os
from pathlib import Path

import pytest
from cad_runner import CadResult
from design_planner import DesignPlan, RefusalReport
from design_planner.postcheck import postcheck_plan
from design_planner.prompts import FEW_SHOT_PLANS
from design_state import ArtifactEvidenceRef, Requirement, StateStore, ValidationResult
from fastapi.testclient import TestClient
from generation_loop import PartResult, Verdict
from package_builder import verify_package
from recipe_library import hand_authored_fixtures

from assembly_composer import (
    AssemblyComposer,
    EngineVerificationOutcome,
    EngineVerificationRequest,
)
from assembly_composer.composer import _recipe_database_path
from assembly_composer.tiered_controller import validation_tier_from_evidence


def test_noncanonical_family_with_complete_measured_evidence_is_proven() -> None:
    requirement = Requirement(
        id="req-airplane-engine-bore",
        text="airplane engine bore diameter",
        kind="geometric",
        verified_by=["chk-engine-bore"],
    )
    evidence = ArtifactEvidenceRef(
        artifact="art-engine-facts",
        artifact_kind="facts",
        sha256="a" * 64,
        run="run-engine",
        producer="fixture-metrology",
        generation="version-engine",
    )
    step_evidence = ArtifactEvidenceRef(
        artifact="art-engine-step",
        artifact_kind="step",
        sha256="b" * 64,
        run="run-engine",
        producer="fixture-authoring",
        generation="version-engine",
    )
    result = ValidationResult(
        id="vr-engine-bore",
        check="chk-engine-bore",
        severity="hard",
        status="pass",
        run="run-engine",
        measured={"diameter_mm": 86.0},
        evidence=[evidence, step_evidence],
        requires_geometry_evidence=True,
    )

    assert (
        validation_tier_from_evidence(
            [requirement],
            [result],
            run_passed=True,
        )
        == "proven"
    )


def test_generated_cad_authoring_requires_verifier_methods_and_provenance() -> None:
    requirement = Requirement(
        id="req-generated-piston-bore",
        text="generated piston bore diameter",
        kind="geometric",
        verified_by=["chk-generated-piston"],
    )
    refs = [
        ArtifactEvidenceRef(
            artifact=f"art-generated-{kind}",
            artifact_kind=kind,  # type: ignore[arg-type]
            sha256=character * 64,
            run="run-generated-piston",
            producer="generated-cad-authoring",
            generation="version-generated-piston",
        )
        for kind, character in (
            ("facts", "a"),
            ("step", "b"),
            ("stl", "c"),
            ("other", "d"),
        )
    ]
    result = ValidationResult(
        id="vr-generated-piston",
        check="chk-generated-piston",
        severity="hard",
        status="pass",
        run="run-generated-piston",
        measured={
            "method_class": "generated_cad_authoring",
            "verification_method_classes": [
                "measured_from_solid",
                "certified_by_replay_and_incidence",
            ],
        },
        evidence=refs,
        requires_geometry_evidence=True,
    )

    assert (
        validation_tier_from_evidence(
            [requirement],
            [result],
            run_passed=True,
        )
        == "proven"
    )
    missing_methods = result.model_copy(
        update={"measured": {"method_class": "generated_cad_authoring"}}
    )
    assert (
        validation_tier_from_evidence(
            [requirement],
            [missing_methods],
            run_passed=True,
        )
        == "mockup"
    )


def test_unverifiable_requirement_cannot_earn_proven_tier() -> None:
    requirement = Requirement(
        id="req-engine-unmeasured-clearance",
        text="engine internal clearance",
        kind="geometric",
        verified_by=[],
        unverifiable=True,
    )

    assert (
        validation_tier_from_evidence(
            [requirement],
            [],
            run_passed=True,
        )
        == "mockup"
    )


def test_canonical_enclosure_with_failed_required_check_is_mockup() -> None:
    requirement = Requirement(
        id="req-enclosure-wall",
        text="electronics enclosure wall thickness",
        kind="geometric",
        verified_by=["chk-wall-thickness"],
    )
    result = ValidationResult(
        id="vr-enclosure-wall",
        check="chk-wall-thickness",
        severity="hard",
        status="fail",
        run="run-enclosure",
        measured={"minimum_wall_mm": 1.0},
        expected={"minimum_wall_mm": 2.0},
        requires_geometry_evidence=True,
    )

    assert (
        validation_tier_from_evidence(
            [requirement],
            [result],
            run_passed=False,
        )
        == "mockup"
    )


def _headphone_plan() -> DesignPlan:
    payload = json.loads(json.dumps(FEW_SHOT_PLANS[2]["response"]["plan"]))
    payload["brief"]["text"] = "wall-mounted headphone stand with two M4 mounting holes"
    payload["interfaces"][0]["fastener"]["qty"] = 2
    return DesignPlan.model_validate(payload)


def _five_part_engine_plan() -> DesignPlan:
    plan = _headphone_plan()
    source_component = plan.components[0]
    source_brief = plan.part_briefs[0]
    roles = (
        "piston",
        "connecting_rod",
        "crankshaft_throw",
        "cylinder_liner",
        "wrist_pin",
    )
    components = [
        *plan.components,
        *[
            source_component.model_copy(
                update={
                    "id": f"cmp-{role.replace('_', '-')}",
                    "role": role.replace("_", " "),
                    "generation_brief_id": role.replace("_", "-"),
                    "interfaces": [],
                }
            )
            for role in roles
        ],
    ]
    briefs = [
        *plan.part_briefs,
        *[
            replace(
                source_brief,
                brief_id=role.replace("_", "-"),
                category=role,
                title=role.replace("_", " "),
                description=f"single-cylinder engine {role.replace('_', ' ')}",
            )
            for role in roles
        ],
    ]
    return plan.model_copy(
        update={
            "brief": plan.brief.model_copy(
                update={
                    "text": (
                        "single-cylinder engine with piston, connecting rod, crankshaft "
                        "throw, cylinder liner, and wrist pin"
                    )
                }
            ),
            "components": components,
            "part_briefs": briefs,
        }
    )


def _fake_generate(brief) -> PartResult:
    run_dir = brief.output_root / brief.brief_id / "fake-generation"
    artifacts = run_dir / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    step = artifacts / "part.step"
    stl = artifacts / "part.stl"
    step.write_bytes(b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")
    stl.write_bytes(b"fake watertight mesh")
    dimensions = [
        next(item.expected for item in brief.assertions if item.fact == f"bbox_size_{axis}_mm")
        for axis in "xyz"
    ]
    volume = dimensions[0] * dimensions[1] * dimensions[2]
    facts = {
        "bbox_mm": {"min": [0.0, 0.0, 0.0], "max": dimensions},
        "bbox_size_x_mm": dimensions[0],
        "bbox_size_y_mm": dimensions[1],
        "bbox_size_z_mm": dimensions[2],
        "fastener_clearance_holes": [],
        "hole_probes": [],
        "is_valid": True,
        "minimum_wall_mm": 2.4,
        "process": "FDM",
        "solid_count": 1,
        "stl_mesh": {"manifold_edge_count": 18, "triangle_count": 12},
        "volume_mm3": volume,
    }
    return PartResult(
        brief_id=brief.brief_id,
        brief_hash=brief.brief_hash,
        model_id="canned-generation",
        source=(
            "import cadquery as cq\n\n"
            "def build(params):\n"
            '    return cq.Workplane("XY").box(10, 10, 10)\n'
        ),
        stl_path=stl,
        step_path=step,
        measured_facts=facts,
        verdict=Verdict.PASS,
        evidence={},
        attempt_count=1,
        failure_reasons=(),
        run_dir=run_dir,
    )


def _repeated_occurrence_plan() -> DesignPlan:
    """One generation brief, two component occurrences.

    Modelled on how a real assembly repeats a part: the two occurrences are
    distinct components with their own identity, and they name the same brief
    because they are the same part appearing twice, not two different parts.
    """

    plan = _headphone_plan()
    source = next(
        component for component in plan.components if component.generation_brief_id is not None
    )
    duplicate = source.model_copy(
        update={
            "id": f"{source.id}-second-occurrence",
            "name": f"{source.name} second occurrence",
            "interfaces": [],
        }
    )
    return plan.model_copy(
        update={
            "project": plan.project.model_copy(
                update={"components": [*plan.project.components, duplicate.id]}
            ),
            "components": [*plan.components, duplicate],
        }
    )


def test_repeated_occurrences_share_one_definition(tmp_path) -> None:
    """Two occurrences of one part are generated once and staged twice.

    Generation is the expensive, non-deterministic step, so it must run per
    DEFINITION. Identity is what the assembly needs, so staging must run per
    OCCURRENCE. Collapsing the second occurrence into the first loses a real
    component; generating it twice can yield two different solids for one part.
    """

    plan = _repeated_occurrence_plan()
    shared_brief_id = next(
        component.generation_brief_id
        for component in plan.components
        if component.generation_brief_id is not None
    )
    occurrence_ids = [
        component.id
        for component in plan.components
        if component.generation_brief_id == shared_brief_id
    ]
    assert len(occurrence_ids) == 2
    assert postcheck_plan(plan) == []
    assert [spec.id for spec in plan.part_specs()].count(f"spec-{shared_brief_id}") == 1

    generated_brief_ids: list[str] = []

    def generate(brief) -> PartResult:
        generated_brief_ids.append(brief.brief_id)
        return _fake_generate(brief)

    result = AssemblyComposer(
        recipe_selector=lambda _brief: None,
        part_generator=generate,
        interference_runner=_fake_interference,
    ).compose(plan, run_id="repeated-definition", out_dir=tmp_path / "run")

    assert generated_brief_ids.count(shared_brief_id) == 1

    store = StateStore(result.run_dir / "state")
    entities = list(store.verify_generation(result.generation))
    part_specs = [
        entity
        for entity in entities
        if entity.type == "part_spec" and shared_brief_id in entity.id
    ]
    assert len(part_specs) == 1

    attempts_by_component = {
        entity.component: entity
        for entity in entities
        if entity.type == "attempt" and entity.component in occurrence_ids
    }
    assert set(attempts_by_component) == set(occurrence_ids)


def _fake_interference(pairs, **_kwargs) -> CadResult:
    records = []
    for pair in pairs:
        records.append(
            {
                "pair": [pair["id_a"], pair["id_b"]],
                "body_pair": [pair["body_id_a"], pair["body_id_b"]],
                "source_sha256_pair": [
                    hashlib.sha256(Path(pair["step_a"]).read_bytes()).hexdigest(),
                    hashlib.sha256(Path(pair["step_b"]).read_bytes()).hexdigest(),
                ],
                "length_unit": "mm",
                "coordinate_convention": "right-handed-z-up",
                "common_volume_mm3": 0.0,
            }
        )
    return CadResult(
        status="ok",
        facts={
            "kind": "interference_geometry",
            "length_unit": "mm",
            "coordinate_convention": "right-handed-z-up",
            "interference": records,
        },
        containment_backend="canned",
    )


def _failed_generate(brief) -> PartResult:
    return PartResult(
        brief_id=brief.brief_id,
        brief_hash=brief.brief_hash,
        model_id="canned-generation",
        source=None,
        stl_path=None,
        step_path=None,
        measured_facts={},
        verdict=Verdict.FAIL,
        evidence={},
        attempt_count=1,
        failure_reasons=("canned part failure",),
        run_dir=brief.output_root / brief.brief_id / "failed-generation",
    )


def test_composer_publishes_api_native_mockup_run(tmp_path) -> None:
    plan = _headphone_plan()
    result = AssemblyComposer(
        recipe_selector=lambda _brief: None,
        part_generator=_fake_generate,
        interference_runner=_fake_interference,
    ).compose(plan, run_id="headphone01", out_dir=tmp_path / "run")

    assert result.tier == "mockup"
    assert not result.passed and result.partial
    assert result.state == "PARTIAL"
    assert (
        "Assembly release verification did not run; no passing release can be claimed."
        in result.assumptions
    )
    assert len(result.parts) == 2
    assert all(part.status == "generated" for part in result.parts)
    assert result.assumptions

    scene = json.loads((result.run_dir / "artifacts" / "scene.json").read_text())
    assert scene["tier"] == "mockup"
    assert scene["assumptions"]
    assert len(scene["nodes"]) >= 2
    poses = {node["id"]: node["matrix"][12:15] for node in scene["nodes"]}
    assert poses["cmp-mount-plate"] == [0.0, 0.0, 0.0]
    assert poses["cmp-cradle-arm"] == [0.0, 0.0, 6.0]
    assert scene["passed"] is False
    assert scene["partial"] is True
    assert scene["production_release"] is None

    state = StateStore(result.run_dir / "state")
    run = state.load(result.run_id)
    checks = [state.load(result_id) for result_id in run.validation_results]
    release_checks = [
        check for check in checks if check.check == "chk-assembly-release-verification"
    ]
    assert len(release_checks) == 1
    release_check = release_checks[0]
    assert release_check.status == "not_evaluated"
    assert release_check.measured == {"executed": False}
    assert release_check.target == {"assembly": result.run_id}

    bom = (result.run_dir / "artifacts" / "bom.csv").read_text()
    assert "cmp-mount-plate" in bom
    assert "cmp-cradle-arm" in bom
    assert "M4x20 cap head screw, ISO 4762" in bom
    assert ",2.0," in bom
    report = (result.run_dir / "artifacts" / "report.md").read_text()
    assert "Validation tier: **MOCKUP**" in report
    assert "not a proven engineering design" in report
    verify_package(result.package_path)
    state.verify_generation(result.generation)


def test_engine_with_all_parts_blocks_release_when_assembly_checks_are_unwired(
    tmp_path,
) -> None:
    calls = []

    def verifier(request):
        calls.append(request)
        return EngineVerificationOutcome(
            mating_status="not_attempted",
            mating_reason="mating not run",
            mobility_status="not_attempted",
            mobility_reason="mobility not run",
            motion_status="not_attempted",
            motion_reason="motion not run",
        )

    result = AssemblyComposer(
        recipe_selector=lambda _brief: None,
        part_generator=_fake_generate,
        interference_runner=_fake_interference,
        engine_verification_runner=verifier,
    ).compose(
        _five_part_engine_plan(),
        run_id="engine-unverified",
        out_dir=tmp_path / "run",
    )

    assert len(calls) == 1
    assert {part.role for part in calls[0].parts} == {
        "piston",
        "connecting_rod",
        "crankshaft_throw",
        "cylinder_liner",
        "wrist_pin",
    }
    assert calls[0].assembly_pose_plan == tuple(_five_part_engine_plan().assembly_pose_plan)
    assert set(calls[0].resolved_component_poses) == {
        part.component_id for part in result.parts
    }
    posed_component = calls[0].assembly_pose_plan[0]
    resolved_pose = calls[0].resolved_component_poses["cmp-cradle-arm"]
    assert posed_component.insertion_direction == "+Z"
    assert resolved_pose.t == tuple(posed_component.transform.translation_mm)
    assert all(part.status == "generated" for part in result.parts)
    assert result.partial is False
    assert result.passed is False
    assert result.state == "FAILED"
    state = StateStore(result.run_dir / "state")
    run = state.load(result.run_id)
    assert run.result == "failed"
    checks = [state.load(result_id) for result_id in run.validation_results]
    required = {
        item.check: item
        for item in checks
        if item.check.startswith("chk-engine-")
    }
    assert set(required) == {
        "chk-engine-phase-c-mating",
        "chk-engine-assemblability",
        "chk-engine-mobility",
        "chk-engine-full-cycle-motion",
    }
    assert required["chk-engine-phase-c-mating"].measured["verdict_status"] == "not_verifiable"
    assemblability = required["chk-engine-assemblability"]
    assert assemblability.measured["verdict_status"] == "not_verifiable"
    assert "body-level install member IDs" in assemblability.message
    assert "final body poses" in assemblability.message
    assert "prerequisites and order" in assemblability.message
    assert "linear or rotational path candidates" in assemblability.message
    assert "allowed final contacts" in assemblability.message
    assert "capture relations" in assemblability.message
    assert required["chk-engine-mobility"].measured["verdict_status"] == "not_attempted"
    assert required["chk-engine-full-cycle-motion"].measured["verdict_status"] == "not_attempted"
    scene = json.loads((result.run_dir / "artifacts" / "scene.json").read_text())
    assert scene["passed"] is False
    assert scene["production_release"]["passed"] is False


def test_engine_request_retains_repeated_roles_and_requires_current_mating_evidence(
    tmp_path,
    monkeypatch,
) -> None:
    def fake_package(*_args, **_kwargs):
        package_path = tmp_path / "run" / "artifacts" / "package.zip"
        package_path.write_bytes(b"")
        return package_path

    monkeypatch.setattr("assembly_composer.composer.build_run_package", fake_package)
    plan = _five_part_engine_plan()
    wrist_pin_component = next(
        component for component in plan.components if component.role == "wrist pin"
    )
    wrist_pin_brief = next(
        brief for brief in plan.part_briefs if brief.brief_id == "wrist-pin"
    )
    duplicate_component = wrist_pin_component.model_copy(
        update={
            "id": "cmp-wrist-pin-secondary",
            "generation_brief_id": "wrist-pin-secondary",
            "interfaces": [],
        }
    )
    duplicate_brief = replace(
        wrist_pin_brief,
        brief_id="wrist-pin-secondary",
        title="wrist pin secondary",
        description="single-cylinder engine wrist pin secondary",
    )
    plan = plan.model_copy(
        update={
            "components": [*plan.components, duplicate_component],
            "part_briefs": [*plan.part_briefs, duplicate_brief],
        }
    )
    calls = []

    def verifier(request):
        calls.append(request)
        return EngineVerificationOutcome(
            mating_status="verified_correct",
            mating_reason="mating checked",
            mobility_status="not_attempted",
            mobility_reason="mobility not run",
            motion_status="not_attempted",
            motion_reason="motion not run",
        )

    result = AssemblyComposer(
        recipe_selector=lambda _brief: None,
        part_generator=_fake_generate,
        interference_runner=_fake_interference,
        engine_verification_runner=verifier,
    ).compose(
        plan,
        run_id="engine-repeated-role",
        out_dir=tmp_path / "run",
    )

    assert len(calls) == 1
    request = calls[0]
    assert [part.component_id for part in request.parts] == sorted(
        part.component_id for part in request.parts
    )
    assert [part.role for part in request.parts].count("wrist_pin") == 2
    assert set(request.artifact_sha256) == {
        part.component_id for part in request.parts
    }
    with pytest.raises(ValueError, match="component ids must be unique"):
        EngineVerificationRequest(
            assembly_id="duplicate-component-id",
            parts=(request.parts[0], request.parts[0]),
            valve_train_present=False,
            crankcase_present=False,
        )
    state = StateStore(result.run_dir / "state")
    run = state.load(result.run_id)
    mating = next(
        state.load(result_id)
        for result_id in run.validation_results
        if state.load(result_id).check == "chk-engine-phase-c-mating"
    )
    assert mating.measured["verdict_status"] == "not_verifiable"
    assert "no VerifiedMatingSet manifest" in mating.message
    assert result.passed is False
    assert result.state == "FAILED"


def test_engine_assemblability_evidence_reaches_the_release_ledger(tmp_path) -> None:
    calls = []

    def verifier(request):
        calls.append(request)
        return EngineVerificationOutcome(
            mating_status="not_attempted",
            mating_reason="mating not run",
            mobility_status="not_attempted",
            mobility_reason="mobility not run",
            motion_status="not_attempted",
            motion_reason="motion not run",
            assemblability_status="verified_correct",
            assemblability_reason="declared installation sequence was checked",
            assemblability_evidence={
                "install_members": ["declared members"],
                "final_body_poses": {
                    component_id: {
                        "translation_mm": list(pose.t),
                        "rotation_quat": list(pose.q),
                    }
                    for component_id, pose in request.resolved_component_poses.items()
                },
                "prerequisites_and_order": ["declared ordering"],
                "path_candidates": ["declared path"],
                "allowed_final_contacts": ["declared contact"],
                "capture_relations": ["declared capture relation"],
            },
        )

    result = AssemblyComposer(
        recipe_selector=lambda _brief: None,
        part_generator=_fake_generate,
        interference_runner=_fake_interference,
        engine_verification_runner=verifier,
    ).compose(
        _five_part_engine_plan(),
        run_id="engine-assemblability-evidence",
        out_dir=tmp_path / "run",
    )

    state = StateStore(result.run_dir / "state")
    run = state.load(result.run_id)
    checks = [state.load(result_id) for result_id in run.validation_results]
    assemblability = next(item for item in checks if item.check == "chk-engine-assemblability")
    assert len(calls) == 1
    assert assemblability.measured["verdict_status"] == "verified_correct"
    assert assemblability.measured["assembly_pose_plan"] == [
        pose.model_dump(mode="json") for pose in calls[0].assembly_pose_plan
    ]
    assert assemblability.measured["resolved_component_poses"] == {
        component_id: {
            "translation_mm": list(pose.t),
            "rotation_quat": list(pose.q),
        }
        for component_id, pose in calls[0].resolved_component_poses.items()
    }
    assert assemblability.measured["assemblability_evidence"] == {
        "install_members": ["declared members"],
        "final_body_poses": {
            component_id: {
                "translation_mm": list(pose.t),
                "rotation_quat": list(pose.q),
            }
            for component_id, pose in calls[0].resolved_component_poses.items()
        },
        "prerequisites_and_order": ["declared ordering"],
        "path_candidates": ["declared path"],
        "allowed_final_contacts": ["declared contact"],
        "capture_relations": ["declared capture relation"],
    }


def test_composer_refuses_requested_proven_tier_without_required_evidence(
    tmp_path,
) -> None:
    with pytest.raises(
        ValueError,
        match="required checks were not all derived, measured, and passing",
    ):
        AssemblyComposer(
            recipe_selector=lambda _brief: None,
            part_generator=_fake_generate,
            interference_runner=_fake_interference,
        ).compose(
            _headphone_plan(),
            run_id="headphone-proven-refusal",
            out_dir=tmp_path / "run",
            tier="proven",
        )


def test_retrieval_adapts_before_generation_fallback(tmp_path) -> None:
    plan = _headphone_plan()
    plate_recipe = hand_authored_fixtures()[1]
    adapted_calls = []

    def adapted(brief, source, recipe_id):
        adapted_calls.append((brief.brief_id, source, recipe_id))
        return _fake_generate(brief)

    result = AssemblyComposer(
        recipe_selector=lambda brief: (
            plate_recipe,
            {
                "length_mm": brief.parameters["width_mm"],
                "width_mm": brief.parameters["depth_mm"],
                "thickness_mm": brief.parameters["height_mm"],
            },
        ),
        part_generator=lambda _brief: pytest.fail("generation fallback should not run"),
        adapted_generator=adapted,
        interference_runner=_fake_interference,
    ).compose(plan, run_id="reuse01", out_dir=tmp_path / "run")

    assert [part.status for part in result.parts] == ["reused", "reused"]
    assert all(part.method_class == "recipe_adaptation" for part in result.parts)
    assert len(adapted_calls) == 2
    assert all(call[2] == plate_recipe.recipe_id for call in adapted_calls)
    assert all("params[" not in call[1] for call in adapted_calls)


def test_retrieval_prefers_configured_admitted_recipe_database(tmp_path, monkeypatch) -> None:
    fallback = tmp_path / "run" / "recipes.db"
    configured = tmp_path / "shared" / "admitted-recipes.db"
    brief = _headphone_plan().executable_part_briefs(
        output_root=tmp_path / "generation",
        recipe_db_path=fallback,
    )[0]

    monkeypatch.setenv("LATTICE_RECIPES_DB_PATH", str(configured))

    assert _recipe_database_path(brief) == configured.resolve()


def test_half_part_failure_returns_packaged_partial_with_refusal(tmp_path) -> None:
    plan = _headphone_plan()

    def generate(brief):
        return _failed_generate(brief) if brief.brief_id == "cradle-arm" else _fake_generate(brief)

    result = AssemblyComposer(
        recipe_selector=lambda _brief: None,
        part_generator=generate,
        interference_runner=_fake_interference,
    ).compose(plan, run_id="partial01", out_dir=tmp_path / "run")

    assert result.partial and not result.passed
    assert result.state == "PARTIAL"
    assert result.refusal is not None
    assert result.refusal.validation_errors
    assert [part.status for part in result.parts] == ["generated", "failed"]
    assert result.package_path is not None and result.package_path.is_file()
    scene = json.loads((result.run_dir / "artifacts" / "scene.json").read_text())
    assert scene["partial"] is True
    assert scene["refusal"]["status"] == "refusal"


def test_api_routes_unclassified_brief_to_composer_and_downloads_every_artifact(
    tmp_path, monkeypatch
) -> None:
    from api import main
    from api.jobs import JobStore
    import assembly_composer.composer as composer_module

    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    monkeypatch.setattr(main, "_plan_generic_design", lambda _text, _params: _headphone_plan())
    monkeypatch.setattr(
        composer_module,
        "generate_part_with_generated_cad",
        _fake_generate,
    )
    monkeypatch.setattr(composer_module, "run_interference", _fake_interference)

    with TestClient(main.app) as client:
        response = client.post(
            "/runs",
            json={
                "brief": {
                    "text": "wall-mounted headphone stand with two M4 mounting holes",
                    "params": {},
                }
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        run = client.get(f"/runs/{run_id}").json()
        assert run["status"] == "finished", run.get("error")
        assert run["tier"] == "mockup"
        assert run["assumptions"]
        assert run["partial"] is True
        assert run["passed"] is False
        assert run["state"] == "PARTIAL"
        assert (
            "Assembly release verification did not run; no passing release can be claimed."
            in run["assumptions"]
        )
        assert len(run["parts"]) == 2
        assert run["universal_project_id"].startswith("ups-")
        universal = client.get(f"/runs/{run_id}/universal")
        assert universal.status_code == 200
        universal_payload = universal.json()
        assert universal_payload["spec"]["original_user_request"] == (
            "wall-mounted headphone stand with two M4 mounting holes"
        )
        assert {node["node_type"] for node in universal_payload["graph"]["nodes"]} >= {
            "project",
            "assembly",
            "part",
            "task",
        }
        geometry_task = next(
            task
            for task in universal_payload["spec"]["tasks"]
            if task["task_type"] == "geometry_generation"
        )
        verification_task = next(
            task
            for task in universal_payload["spec"]["tasks"]
            if task["task_type"] == "requirement_verification"
        )
        assert geometry_task["result"] == "pass"
        assert geometry_task["evidence_ids"]
        assert verification_task["result"] == "not_evaluated"
        assert universal_payload["spec"]["artifacts"]

        status = client.get(f"/runs/{run_id}/status").json()
        assert status["tier"] == "mockup"
        assert status["assumptions"]
        scene = client.get(f"/runs/{run_id}/scene").json()
        assert scene["tier"] == "mockup"
        assert len(scene["nodes"]) >= 2
        assert client.get(f"/runs/{run_id}/artifacts/bom.csv").content
        checks = client.get(f"/runs/{run_id}/checks")
        assert checks.status_code == 200, checks.text
        release_checks = [
            result
            for result in checks.json()["results"]
            if result["check"] == "chk-assembly-release-verification"
        ]
        assert len(release_checks) == 1
        assert release_checks[0]["status"] == "not_evaluated"
        assert release_checks[0]["measured"] == {"executed": False}
        assert release_checks[0]["target"] == {"assembly": f"run-{run_id}"}
        assert client.get(f"/runs/{run_id}/parts").status_code == 200

        listing = client.get(f"/runs/{run_id}/artifacts").json()["artifacts"]
        assert {"bom.csv", "report.md", "scene.json", "package.zip"} <= set(listing)
        assert any(name.endswith(".step") for name in listing)
        assert any(name.endswith(".stl") for name in listing)
        for name in listing:
            download = client.get(f"/runs/{run_id}/artifacts/{name}")
            assert download.status_code == 200, name
            assert download.content, name
        assert client.get(f"/runs/{run_id}/package").status_code == 200


def test_api_planning_failure_is_terminal_partial_not_server_error(tmp_path, monkeypatch) -> None:
    from api import main
    from api.jobs import JobStore

    refusal = RefusalReport(
        brief="underspecified wall fixture",
        reasons=["Critical attachment geometry is missing."],
        ambiguous=["Wall material and load are unknown."],
        questions=["What wall material and design load should be used?"],
    )
    monkeypatch.setattr(main, "STORE", JobStore(tmp_path / "jobs" / "index.json"))
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    monkeypatch.setattr(main, "_plan_generic_design", lambda _text, _params: refusal)

    with TestClient(main.app) as client:
        response = client.post(
            "/runs",
            json={"brief": {"text": refusal.brief, "params": {}}},
        )
        assert response.status_code == 202
        run_id = response.json()["run_id"]
        run = client.get(f"/runs/{run_id}").json()
        assert run["status"] == "finished"
        assert run["state"] == "PARTIAL"
        assert run["partial"] is True
        assert run["tier"] == "mockup"
        assert run["refusal"]["reasons"] == refusal.reasons
        assert client.get(f"/runs/{run_id}/report").status_code == 200
        assert client.get(f"/runs/{run_id}/scene").json()["tier"] == "mockup"
        assert client.get(f"/runs/{run_id}/package").status_code == 200


@pytest.mark.skipif(not os.environ.get("ZAI_API_KEY"), reason="requires ZAI_API_KEY")
def test_live_headphone_smoke_behind_zai_key(tmp_path, monkeypatch) -> None:
    from api import main
    from api.jobs import JobStore

    monkeypatch.setattr(main, "STORE", JobStore(tmp_path / "jobs" / "index.json"))
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    with TestClient(main.app) as client:
        response = client.post(
            "/runs",
            json={
                "brief": {
                    "text": "wall-mounted headphone stand with two M4 mounting holes",
                    "params": {},
                }
            },
        )
        assert response.status_code == 202, response.text
        run = client.get(f"/runs/{response.json()['run_id']}").json()
        assert run["status"] == "finished"
        assert run["tier"] == "mockup"
        assert run["assumptions"]
