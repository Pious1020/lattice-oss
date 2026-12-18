"""Measured reference evidence for the canonical camera-mount example."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import zipfile

import pytest
from design_state import (
    Artifact,
    Component,
    DesignRun,
    GeometryRef,
    InputArtifact,
    Interface,
    ReferenceDatum,
    StateStore,
)
from common import RunDir
from validator.checks import CheckContext, chk_hole_dia
from virtual_cad.catalog_identity import (
    CAMERA_CATALOG_SHA256,
    CAMERA_CATALOG_SIZE_BYTES,
)
from virtual_cad.scene import build_scene

from agent_orchestrator.controller import (
    DesignRunController,
    RunState,
    _materialize_catalog_camera_reference,
    _validated_catalog_reference_binding,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
STATE_BUILDER = REPO_ROOT / "examples" / "camera_mount" / "state_builder.py"


def _camera_state():
    spec = importlib.util.spec_from_file_location(
        "camera_mount_reference_state_builder",
        STATE_BUILDER,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build_state()


def _entity(entities, entity_type, entity_id):
    return next(
        entity
        for entity in entities
        if isinstance(entity, entity_type) and entity.id == entity_id
    )


class _EntityListStore:
    def __init__(self, entities) -> None:
        self._entities = list(entities)

    def all_entities(self):
        return list(self._entities)


def _scene_camera_node(scene):
    return next(node for node in scene["nodes"] if node["id"] == "cmp-picam-hq")


def test_catalog_camera_materialization_is_authenticated_and_placeholder_only(
    tmp_path: Path,
) -> None:
    entities, _stacks = _camera_state()
    prepared = _materialize_catalog_camera_reference(entities, tmp_path / "catalog")

    camera = _entity(prepared, Component, "cmp-picam-hq")
    interface = _entity(prepared, Interface, "ifc-picam-holes")
    artifact = _entity(prepared, InputArtifact, "inp-rpi-hq-camera-mount-v1")
    step_path = tmp_path / "catalog" / artifact.path

    assert camera.geometry.kind == "step_ref"
    assert camera.geometry.approval == "catalog_approved"
    assert camera.geometry.input_artifact == artifact.id
    assert camera.geometry.sha256 == artifact.sha256
    assert step_path.is_file()
    assert hashlib.sha256(step_path.read_bytes()).hexdigest() == artifact.sha256
    assert artifact.sha256 == CAMERA_CATALOG_SHA256
    assert step_path.stat().st_size == CAMERA_CATALOG_SIZE_BYTES
    assert artifact.path == "inputs/catalog-camera-rpi-hq-camera-mount-v1.step"
    assert artifact.provenance == {
        "source": "lattice.catalog.rpi_hq_camera_mount_fixture",
        "approval": "catalog_approved",
        "generator": "cadquery.rpi_hq_camera_mounting_board",
        "catalog_key": "rpi-hq-cam-v1",
        "scope": "mounting_interface_only",
        "dimensions_mm": [38.0, 38.0, 1.6],
        "mount_points_mm": [
            [-15.0, -15.0],
            [-15.0, 15.0],
            [15.0, -15.0],
            [15.0, 15.0],
        ],
        "hole_diameter_mm": 2.7,
    }
    assert _validated_catalog_reference_binding(
        camera,
        interface,
        artifact,
    ) == (38.0, 38.0, 1.6)

    repeated, _stacks = _camera_state()
    repeated = _materialize_catalog_camera_reference(
        repeated,
        tmp_path / "catalog-repeat",
    )
    repeated_artifact = _entity(
        repeated,
        InputArtifact,
        "inp-rpi-hq-camera-mount-v1",
    )
    repeated_path = tmp_path / "catalog-repeat" / repeated_artifact.path
    assert repeated_artifact.sha256 == artifact.sha256
    assert repeated_path.read_bytes() == step_path.read_bytes()

    forged = artifact.model_copy(
        update={
            "provenance": {
                **artifact.provenance,
                "source": "caller-asserted-camera-catalog",
            }
        }
    )
    with pytest.raises(RuntimeError, match="catalog-approved reference"):
        _validated_catalog_reference_binding(camera, interface, forged)

    explicit_artifact = InputArtifact(
        id="inp-user-camera-reference",
        kind="reference_step",
        path="inputs/user-camera.step",
        sha256="a" * 64,
        provenance={"source": "user-approved camera STEP"},
    )
    explicit_camera = _entity(entities, Component, "cmp-picam-hq").model_copy(
        update={
            "geometry": GeometryRef(
                kind="step_ref",
                input_artifact=explicit_artifact.id,
                sha256=explicit_artifact.sha256,
                source_datum=ReferenceDatum(),
                target_frame="frm-picam",
                target_interface="ifc-picam-holes",
                translation_mm=(1.0, 2.0, 3.0),
                rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
                units="mm",
                coordinate_convention="right-handed-z-up",
                approval="user_approved",
            )
        }
    )
    explicit_entities = [
        explicit_camera if entity.id == explicit_camera.id else entity
        for entity in entities
    ]
    explicit_entities.append(explicit_artifact)
    explicit_root = tmp_path / "explicit"

    assert (
        _materialize_catalog_camera_reference(explicit_entities, explicit_root)
        == explicit_entities
    )
    assert not explicit_root.exists()


def test_catalog_copy_is_accepted_but_different_shape_cannot_forge_identity(
    tmp_path: Path,
) -> None:
    """Catalog identity follows frozen bytes, never caller-supplied labels."""

    entities, stacks = _camera_state()
    trusted_root = tmp_path / "trusted-materialization"
    materialized = _materialize_catalog_camera_reference(entities, trusted_root)
    forged_camera = _entity(materialized, Component, "cmp-picam-hq")
    forged_artifact = _entity(
        materialized,
        InputArtifact,
        "inp-rpi-hq-camera-mount-v1",
    )

    incoming_root = tmp_path / "incoming-forgery"
    forged_path = incoming_root / forged_artifact.path
    forged_path.parent.mkdir(parents=True)
    shutil.copyfile(trusted_root / forged_artifact.path, forged_path)
    assert hashlib.sha256(forged_path.read_bytes()).hexdigest() == forged_artifact.sha256

    copied_entities = [
        forged_camera if entity.id == forged_camera.id else entity
        for entity in entities
    ] + [forged_artifact]
    assert (
        _materialize_catalog_camera_reference(copied_entities, incoming_root)
        == copied_entities
    )
    accepted_root = tmp_path / "accepted-catalog-copy"
    accepted_path = accepted_root / forged_artifact.path
    accepted_path.parent.mkdir(parents=True)
    shutil.copyfile(trusted_root / forged_artifact.path, accepted_path)

    class StopAfterAcceptedInput(Exception):
        pass

    def stop_after_accepted_input(checkpoint) -> None:
        if checkpoint.phase == "input_seeded":
            raise StopAfterAcceptedInput

    with pytest.raises(StopAfterAcceptedInput):
        DesignRunController(
            run_id="run-accepted-camera-catalog-copy",
            project_id="prj-cam-mount-01",
            entities=copied_entities,
            out_dir=accepted_root,
            joint_stacks=stacks,
            checkpoint_callback=stop_after_accepted_input,
        ).execute()

    import cadquery as cq

    different_shape = (
        cq.Workplane("XY")
        .box(38.0, 38.0, 2.0, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .pushPoints([(-15.0, -15.0), (-15.0, 15.0), (15.0, -15.0), (15.0, 15.0)])
        .hole(2.7)
    )
    cq.exporters.export(different_shape, str(forged_path))
    different_sha = hashlib.sha256(forged_path.read_bytes()).hexdigest()
    assert different_sha != CAMERA_CATALOG_SHA256
    different_artifact = forged_artifact.model_copy(update={"sha256": different_sha})
    different_camera = forged_camera.model_copy(
        update={
            "geometry": forged_camera.geometry.model_copy(
                update={"sha256": different_sha}
            )
        }
    )
    forged_entities = [
        different_camera if entity.id == different_camera.id else entity
        for entity in entities
    ] + [different_artifact]

    with pytest.raises(RuntimeError, match="catalog-approved reference"):
        DesignRunController(
            run_id="run-forged-camera-reference",
            project_id="prj-cam-mount-01",
            entities=forged_entities,
            out_dir=incoming_root,
            joint_stacks=stacks,
        ).execute()

    assert not (incoming_root / "cmp-picam-hq_facts.json").exists()
    assert not (incoming_root / "artifacts").exists()
    assert StateStore(incoming_root / "state").all_entities() == []


def test_resume_rejects_coherent_checkpoint_with_noncanonical_camera_bytes(
    tmp_path: Path,
) -> None:
    class StopAfterInputCheckpoint(Exception):
        pass

    entities, stacks = _camera_state()
    run_root = tmp_path / "forged-checkpoint"
    checkpoints = []

    def stop(checkpoint) -> None:
        checkpoints.append(checkpoint)
        if checkpoint.phase == "input_seeded":
            raise StopAfterInputCheckpoint

    with pytest.raises(StopAfterInputCheckpoint):
        DesignRunController(
            run_id="run-forged-camera-checkpoint",
            project_id="prj-cam-mount-01",
            entities=entities,
            out_dir=run_root,
            joint_stacks=stacks,
            checkpoint_callback=stop,
        ).execute()
    assert len(checkpoints) == 1
    canonical_resume = DesignRunController.resume_from_checkpoint(
        run_root,
        checkpoints[0].generation,
    )
    canonical_camera = _entity(
        canonical_resume.entities,
        Component,
        "cmp-picam-hq",
    )
    assert canonical_camera.geometry.sha256 == CAMERA_CATALOG_SHA256

    import cadquery as cq

    forged_path = run_root / "inputs" / "catalog-camera-rpi-hq-camera-mount-v1.step"
    forged_shape = (
        cq.Workplane("XY")
        .box(38.0, 38.0, 2.0, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .pushPoints([(-15.0, -15.0), (-15.0, 15.0), (15.0, -15.0), (15.0, 15.0)])
        .hole(2.7)
    )
    cq.exporters.export(forged_shape, str(forged_path))
    forged_sha = hashlib.sha256(forged_path.read_bytes()).hexdigest()

    store = StateStore(run_root / "state")
    camera = store.load("cmp-picam-hq")
    input_artifact = store.load("inp-rpi-hq-camera-mount-v1")
    run = store.load("run-forged-camera-checkpoint")
    assert isinstance(camera, Component)
    assert isinstance(input_artifact, InputArtifact)
    assert isinstance(run, DesignRun) and run.checkpoint is not None
    forged_generation = store.next_version_id()
    store.save(
        camera.model_copy(
            update={
                "geometry": camera.geometry.model_copy(update={"sha256": forged_sha})
            }
        )
    )
    store.save(input_artifact.model_copy(update={"sha256": forged_sha}))
    store.save(
        run.model_copy(
            update={
                "checkpoint": run.checkpoint.model_copy(
                    update={"generation": forged_generation}
                )
            }
        )
    )
    committed = store.commit(
        "adversarial coherent camera checkpoint",
        [camera.id, input_artifact.id, run.id],
        author={"kind": "test", "name": "adversary"},
    )
    assert committed.id == forged_generation

    with pytest.raises(
        ValueError,
        match="checkpoint camera catalog identity is not authentic",
    ):
        DesignRunController.resume_from_checkpoint(run_root, forged_generation)


def test_camera_run_measures_four_m25_holes_without_borrowing_or_envelope_claim(
    tmp_path: Path,
) -> None:
    entities, stacks = _camera_state()
    result = DesignRunController(
        run_id="run-camera-reference-evidence",
        project_id="prj-cam-mount-01",
        entities=entities,
        out_dir=tmp_path,
        joint_stacks=stacks,
    ).execute()

    assert result.state == RunState.PACKAGED
    assert result.passed is True
    assert [
        item
        for item in result.results
        if item.severity == "hard" and item.status != "pass"
    ] == []
    rail_access = next(
        item
        for item in result.results
        if item.check == "chk-screw-clearance"
        and item.target
        == {
            "fastener": "cmp-screws-rail",
            "interface": "ifc-plate-rail-holes",
        }
        and "required_tool_access_dia_mm" in item.measured
    )
    assert rail_access.status == "pass"
    assert rail_access.measured["installation_sequence"] == "preinstall_before_mating"
    reference = next(
        item
        for item in result.results
        if item.check == "chk-reference-geometry"
        and item.target == {"component": "cmp-picam-hq"}
    )
    assert reference.status == "pass"
    assert reference.measured["reference_scope"] == "mounting_interface_only"
    measured = reference.measured["measured_geometry"]["facts"]
    probes = measured["hole_probe_results"]
    assert measured["kind"] == "verified_step_measurements"
    assert [probe["id"] for probe in probes] == [
        "ifc-picam-holes-0",
        "ifc-picam-holes-1",
        "ifc-picam-holes-2",
        "ifc-picam-holes-3",
    ]
    assert all(probe["matched"] is True for probe in probes)
    assert measured["bounding_box_mm"]["z_min"] == pytest.approx(0.0)
    assert measured["bounding_box_mm"]["z_max"] == pytest.approx(1.6)

    hole = next(
        item
        for item in result.results
        if item.check == "chk-hole-dia"
        and item.target == {"interface": "ifc-picam-holes"}
    )
    assert hole.status == "pass"
    assert hole.measured["expected_count"] == 4
    assert len(hole.measured["measured_holes"]) == 4
    assert hole.measured["artifact_sha256"] == measured["source_sha256"]

    omitted = next(
        item
        for item in result.results
        if item.check == "chk-interference-not-evaluable"
        and item.target == {"component": "cmp-picam-hq"}
    )
    assert omitted.status == "warn"
    assert omitted.measured["reference_scope"] == "mounting_interface_only"
    assert "not the complete component envelope" in omitted.message
    assert all(
        "cmp-picam-hq" not in json.dumps(item.measured, sort_keys=True)
        for item in result.results
        if item.check == "chk-interference"
    )

    scene_path = result.run_dir / "artifacts" / "scene.json"
    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    camera_node = next(
        node for node in scene["nodes"] if node["id"] == "cmp-picam-hq"
    )
    assert camera_node["mesh"] is None
    assert camera_node["mesh_artifact"] is None
    assert camera_node["bbox_mm"] == [38.0, 38.0, 18.4]
    assert camera_node["bbox_source"] == "declared_unmeasured"
    assert camera_node["representation"] == "declared_bbox"
    assert "mounting-interface-only" in camera_node["representation_reason"]
    camera_provenance = camera_node["representation_provenance"]
    assert camera_provenance["scope_agreement"] == {
        "input": "mounting_interface_only",
        "measurement": "mounting_interface_only",
        "authenticated": True,
    }
    assert camera_provenance["declared_envelope"] == {
        "bbox_mm": [38.0, 38.0, 18.4],
        "catalog_key": "rpi-hq-cam-v1",
        "evidence_status": "declared_unmeasured",
    }
    assert camera_provenance["interface_measurement"]["result"] == reference.id
    assert camera_node["bbox_provenance"]["evidence_status"] == "declared_unmeasured"
    assert scene["assembly_bbox"]["max"][2] - scene["assembly_bbox"]["min"][2] >= 18.4

    assert result.package_path is not None
    with zipfile.ZipFile(result.package_path) as package:
        packaged_scene = json.loads(package.read("preview/scene.json"))
    packaged_camera = next(
        node for node in packaged_scene["nodes"] if node["id"] == "cmp-picam-hq"
    )
    assert packaged_camera == camera_node
    assert packaged_camera["bbox_mm"] != [38.0, 38.0, 1.6]
    assert packaged_camera["mesh"] is None

    final_entities = StateStore(tmp_path / "state").verify_generation(
        result.run.final_version
    )
    interface = _entity(final_entities, Interface, "ifc-picam-holes")
    fastener = _entity(final_entities, Component, "cmp-screws-cam")
    borrowed = chk_hole_dia(
        CheckContext(
            fasteners=[fastener],
            interfaces={interface.id: interface},
            facts={
                "parts": {
                    "cmp-other-camera": {
                        "measured_geometry": reference.measured["measured_geometry"],
                    }
                }
            },
        )
    )
    borrowed_hole = next(
        item
        for item in borrowed
        if item.target == {"interface": "ifc-picam-holes"}
    )
    assert borrowed_hole.status == "not_evaluated"
    assert borrowed_hole.measured["measured_holes"] == []

    state_store = StateStore(tmp_path / "state")
    store_entities = state_store.all_entities()
    run_dir = RunDir(tmp_path)

    forged_result = reference.model_copy(
        update={
            "measured": {
                **reference.measured,
                "source_sha256": "f" * 64,
            }
        }
    )
    forged_result_scene = build_scene(
        result.run.id,
        final_entities,
        result.poses,
        state_store,
        run_dir,
        [
            forged_result if item.id == reference.id else item
            for item in result.results
        ],
    )
    forged_result_node = _scene_camera_node(forged_result_scene)
    assert forged_result_node["bbox_mm"] is None
    assert forged_result_node["mesh"] is None
    assert forged_result_node["representation_provenance"]["scope_agreement"][
        "authenticated"
    ] is False

    facts_ref = next(
        ref for ref in reference.evidence if ref.artifact_kind == "facts"
    )
    facts_artifact = _entity(store_entities, Artifact, facts_ref.artifact)
    forged_artifact_store = _EntityListStore(
        [
            artifact.model_copy(update={"producer": "forged.reference"})
            if artifact.id == facts_artifact.id
            else artifact
            for artifact in store_entities
        ]
    )
    forged_artifact_scene = build_scene(
        result.run.id,
        final_entities,
        result.poses,
        forged_artifact_store,
        run_dir,
        result.results,
    )
    forged_artifact_node = _scene_camera_node(forged_artifact_scene)
    assert forged_artifact_node["bbox_mm"] is None
    assert forged_artifact_node["mesh"] is None
    assert forged_artifact_node["representation_provenance"]["scope_agreement"][
        "authenticated"
    ] is False

    camera_input = _entity(
        final_entities,
        InputArtifact,
        "inp-rpi-hq-camera-mount-v1",
    )
    byte_targets = [("input", tmp_path / camera_input.path)]
    for artifact_kind in ("facts", "step"):
        evidence_ref = next(
            ref for ref in reference.evidence if ref.artifact_kind == artifact_kind
        )
        artifact = _entity(store_entities, Artifact, evidence_ref.artifact)
        byte_targets.append((artifact_kind, tmp_path / artifact.path))

    for _kind, artifact_path in byte_targets:
        original_bytes = artifact_path.read_bytes()
        try:
            artifact_path.write_bytes(original_bytes + b"\n")
            forged_bytes_scene = build_scene(
                result.run.id,
                final_entities,
                result.poses,
                state_store,
                run_dir,
                result.results,
            )
        finally:
            artifact_path.write_bytes(original_bytes)
        forged_bytes_node = _scene_camera_node(forged_bytes_scene)
        assert forged_bytes_node["bbox_mm"] is None
        assert forged_bytes_node["mesh"] is None
        assert forged_bytes_node["representation_provenance"]["scope_agreement"][
            "authenticated"
        ] is False
