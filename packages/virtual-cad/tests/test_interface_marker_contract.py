from assembly_graph import Pose
from design_state import (
    Artifact,
    ArtifactEvidenceRef,
    Attempt,
    Component,
    GeometryRef,
    InputArtifact,
    Interface,
    PartSpec,
    ValidationResult,
)
from virtual_cad.scene import build_scene


class MockStore:
    def __init__(self, entities=None):
        self.entities = entities or []

    def all_entities(self):
        return self.entities


def test_interface_marker_serialization_basic():
    # Setup simple component and interface
    comp = Component(id="cmp-1", name="Comp 1", kind="standard")
    ifc = Interface(
        id="ifc-1",
        component="cmp-1",
        kind="hole_pattern",
        frame="frame-1",
        spec={"origin_in_frame": [1.0, 2.0, 3.0]},
        stable_key="key-1"
    )

    entities = [comp, ifc]
    poses = {
        "cmp-1": Pose(t=(10.0, 20.0, 30.0), q=(1.0, 0.0, 0.0, 0.0))
    }
    store = MockStore()
    results = []

    scene = build_scene(
        run_id="run-test",
        entities=entities,
        poses=poses,
        store=store,
        rundir=None,
        results=results
    )

    # Verify scene structure and markers
    assert "markers" in scene
    markers = scene["markers"]
    assert len(markers) == 1
    
    marker = markers[0]
    assert marker["type"] == "interface"
    assert marker["id"] == "ifc-1"
    assert marker["kind"] == "hole_pattern"
    assert marker["component"] == "cmp-1"
    # Position = pose.t + origin_in_frame = [10+1, 20+2, 30+3] = [11.0, 22.0, 33.0]
    assert marker["position"] == [11.0, 22.0, 33.0]
    assert marker["holes"] == []
    assert marker["kind_color"] == "#4a90d9"

def test_interface_marker_serialization_no_pose():
    # If the component pose is not provided, it should default to Pose()
    comp = Component(id="cmp-1", name="Comp 1", kind="standard")
    ifc = Interface(
        id="ifc-1",
        component="cmp-1",
        kind="boss_pattern",
        frame="frame-1",
        spec={"origin_in_frame": [5.0, 5.0, 5.0]},
        stable_key="key-1"
    )

    entities = [comp, ifc]
    poses = {}  # Empty poses map
    store = MockStore()
    results = []

    scene = build_scene(
        run_id="run-test",
        entities=entities,
        poses=poses,
        store=store,
        rundir=None,
        results=results
    )

    markers = scene["markers"]
    assert len(markers) == 1
    marker = markers[0]
    # Since pose defaults to Pose() (identity), position is just origin_in_frame
    assert marker["position"] == [5.0, 5.0, 5.0]

def test_interface_marker_serialization_default_origin():
    # If origin_in_frame is not provided in spec, it should default to [0, 0, 0]
    comp = Component(id="cmp-1", name="Comp 1", kind="standard")
    ifc = Interface(
        id="ifc-1",
        component="cmp-1",
        kind="plane_contact",
        frame="frame-1",
        spec={}, # No origin_in_frame
        stable_key="key-1"
    )

    entities = [comp, ifc]
    poses = {
        "cmp-1": Pose(t=(2.0, 4.0, 6.0), q=(1.0, 0.0, 0.0, 0.0))
    }
    store = MockStore()
    results = []

    scene = build_scene(
        run_id="run-test",
        entities=entities,
        poses=poses,
        store=store,
        rundir=None,
        results=results
    )

    markers = scene["markers"]
    assert len(markers) == 1
    marker = markers[0]
    assert marker["position"] == [2.0, 4.0, 6.0]

def test_interface_marker_serialization_with_pattern():
    comp = Component(id="cmp-1", name="Comp 1", kind="standard")
    ifc = Interface(
        id="ifc-1",
        component="cmp-1",
        kind="hole_pattern",
        frame="frame-1",
        spec={
            "origin_in_frame": [0.0, 0.0, 0.0],
            "pattern": "line",
            "n": 2,
            "pitch_mm": 10.0,
            "axis": "x",
            "center_mm": (0.0, 0.0)
        },
        stable_key="key-1"
    )

    entities = [comp, ifc]
    poses = {
        "cmp-1": Pose(t=(0.0, 0.0, 0.0), q=(1.0, 0.0, 0.0, 0.0))
    }
    store = MockStore()
    results = []

    scene = build_scene(
        run_id="run-test",
        entities=entities,
        poses=poses,
        store=store,
        rundir=None,
        results=results
    )

    markers = scene["markers"]
    assert len(markers) == 1
    marker = markers[0]
    # expand_pattern should expand the linear pattern to the relative holes
    assert len(marker["holes"]) == 2
    # For pattern "line" with n=2, pitch=10, axis='x', center=(0.0, 0.0):
    # center + (i - (n - 1) / 2) * pitch = 0.0 + (i - 0.5) * 10
    # i=0: -5.0, i=1: 5.0
    assert marker["holes"][0] == [-5.0, 0.0]
    assert marker["holes"][1] == [5.0, 0.0]


def _reference_entities():
    input_sha = "a" * 64
    input_artifact = InputArtifact(
        id="inp-reference",
        kind="reference_step",
        path="inputs/approved.step",
        sha256=input_sha,
        provenance={"source": "customer", "approval_ticket": "REF-001"},
    )
    component = Component(
        id="cmp-reference",
        name="Approved customer reference",
        kind="reference",
        source={"customer_part_number": "PCB-A"},
        frame="frm-reference",
        geometry=GeometryRef(
            kind="step_ref",
            input_artifact=input_artifact.id,
            sha256=input_sha,
            source_datum={"id": "dat-step-origin", "kind": "step_origin"},
            target_frame="frm-reference",
            target_interface="ifc-reference-datum",
            translation_mm=(0.0, 0.0, 0.0),
            rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
            units="mm",
            coordinate_convention="right-handed-z-up",
            approval="user_approved",
        ),
    )
    return input_artifact, component


def test_reference_scene_uses_measured_bbox_with_exact_pose_and_provenance():
    input_artifact, component = _reference_entities()
    facts_artifact = Artifact(
        id="art-reference-facts",
        run="run-test",
        kind="facts",
        path="cmp-reference_facts.json",
        sha256="b" * 64,
        producer="controller.reference",
    )
    step_artifact = Artifact(
        id="art-reference-step",
        run="run-test",
        kind="step",
        path=input_artifact.path,
        sha256=input_artifact.sha256,
        producer="controller.reference",
    )
    # A path that happens to contain the component ID is not a canonical link.
    misleading_stl = Artifact(
        id="art-unrelated-stl",
        run="run-test",
        kind="stl",
        path="artifacts/cmp-reference.stl",
        sha256="c" * 64,
        producer="att-unrelated",
    )
    result = ValidationResult(
        id="vr-reference-geometry",
        check="chk-reference-geometry",
        severity="hard",
        target={"component": component.id},
        status="pass",
        measured={
            "component": component.id,
            "input_sha256": input_artifact.sha256,
            "bbox": {
                "min": [5.0, -12.0, 2.0],
                "max": [65.0, 28.0, 3.6],
            },
        },
        message="measured reference STEP geometry",
        run="run-test",
        state_version="ver-0007",
        producer="controller.reference",
        evidence=[
            ArtifactEvidenceRef(
                artifact=facts_artifact.id,
                artifact_kind="facts",
                sha256=facts_artifact.sha256,
                run="run-test",
                producer="controller.reference",
                generation="ver-0007",
            ),
            ArtifactEvidenceRef(
                artifact=step_artifact.id,
                artifact_kind="step",
                sha256=step_artifact.sha256,
                run="run-test",
                producer="controller.reference",
                generation="ver-0007",
            ),
        ],
    )
    pose = Pose(t=(10.0, 20.0, 30.0), q=(0.0, 0.0, 0.0, 1.0))
    component_before = component.model_dump(mode="json")
    result_before = result.model_dump(mode="json")

    scene = build_scene(
        run_id="run-test",
        entities=[input_artifact, component],
        poses={component.id: pose},
        store=MockStore([facts_artifact, step_artifact, misleading_stl]),
        rundir=None,
        results=[result],
    )

    assert scene["up"] == "z"
    assert len(scene["nodes"]) == 1
    node = scene["nodes"][0]
    assert node["id"] == component.id
    assert node["matrix"] == [
        -1.0, 0.0, 0.0, 0.0,
        0.0, -1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        10.0, 20.0, 30.0, 1.0,
    ]
    assert node["mesh"] is None
    assert node["mesh_artifact"] is None
    assert node["bbox_mm"] == [60.0, 40.0, 1.6]
    assert node["bbox_center_mm"] == [35.0, 8.0, 2.8]
    assert node["bbox_source"] == "measured"
    assert node["representation"] == "measured_bbox"
    assert node["bbox_provenance"]["result"] == result.id
    provenance = node["representation_provenance"]
    assert provenance["input_artifact"] == input_artifact.id
    assert provenance["input_sha256"] == input_artifact.sha256
    assert provenance["input_provenance"] == input_artifact.provenance
    assert provenance["measurement"]["generation"] == "ver-0007"
    assert scene["validation"][0]["evidence"][0]["artifact"] == facts_artifact.id
    assert scene["assembly_bbox"]["min"] == [-55.0, -8.0, 32.0]
    assert scene["assembly_bbox"]["max"] == [5.0, 32.0, 33.6]
    assert component.model_dump(mode="json") == component_before
    assert result.model_dump(mode="json") == result_before


def _camera_interface_scope_fixture(
    *,
    measurement_scope: str = "mounting_interface_only",
):
    input_sha = "1" * 64
    input_artifact = InputArtifact(
        id="inp-rpi-hq-camera-mount-v1",
        kind="reference_step",
        path="inputs/catalog-camera-rpi-hq-camera-mount-v1.step",
        sha256=input_sha,
        provenance={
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
        },
    )
    component = Component(
        id="cmp-picam-hq",
        name="Raspberry Pi HQ Camera board",
        kind="reference",
        frame="frm-picam",
        source={"library": "lattice-std", "key": "rpi-hq-cam-v1"},
        geometry=GeometryRef(
            kind="step_ref",
            input_artifact=input_artifact.id,
            sha256=input_sha,
            source_datum={"id": "dat-step-origin", "kind": "step_origin"},
            target_frame="frm-picam",
            target_interface="ifc-picam-holes",
            translation_mm=(0.0, 0.0, 0.0),
            rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
            units="mm",
            coordinate_convention="right-handed-z-up",
            approval="catalog_approved",
        ),
    )
    facts_artifact = Artifact(
        id="art-camera-facts",
        run="run-camera-scene",
        kind="facts",
        path="cmp-picam-hq_facts.json",
        sha256="2" * 64,
        producer="controller.reference",
    )
    step_artifact = Artifact(
        id="art-camera-step",
        run="run-camera-scene",
        kind="step",
        path="artifacts/cmp-picam-hq-posed-reference.step",
        sha256="3" * 64,
        producer="controller.reference",
    )
    # Even if a coupon STL is present and cited, it is not a full-camera mesh.
    coupon_stl = Artifact(
        id="art-camera-coupon-stl",
        run="run-camera-scene",
        kind="stl",
        path="artifacts/cmp-picam-hq-coupon.stl",
        sha256="4" * 64,
        producer="controller.reference",
    )
    result = ValidationResult(
        id="vr-camera-reference",
        check="chk-reference-geometry",
        severity="hard",
        target={"component": component.id},
        status="pass",
        measured={
            "component": component.id,
            "input_sha256": input_sha,
            "reference_scope": measurement_scope,
            "bbox_mm": {
                "min": [-19.0, -19.0, 0.0],
                "max": [19.0, 19.0, 1.6],
            },
        },
        message="measured mounting-interface coupon",
        run="run-camera-scene",
        state_version="ver-camera-scene",
        producer="controller.reference",
        requires_geometry_evidence=True,
        evidence=[
            ArtifactEvidenceRef(
                artifact=facts_artifact.id,
                artifact_kind="facts",
                sha256=facts_artifact.sha256,
                run="run-camera-scene",
                producer="controller.reference",
                generation="ver-camera-scene",
            ),
            ArtifactEvidenceRef(
                artifact=step_artifact.id,
                artifact_kind="step",
                sha256=step_artifact.sha256,
                run="run-camera-scene",
                producer="controller.reference",
                generation="ver-camera-scene",
            ),
            ArtifactEvidenceRef(
                artifact=coupon_stl.id,
                artifact_kind="stl",
                sha256=coupon_stl.sha256,
                run="run-camera-scene",
                producer="controller.reference",
                generation="ver-camera-scene",
            ),
        ],
    )
    return (
        input_artifact,
        component,
        result,
        [facts_artifact, step_artifact, coupon_stl],
    )


def test_camera_coupon_metadata_without_run_bytes_cannot_promote_geometry():
    input_artifact, component, result, artifacts = _camera_interface_scope_fixture()

    scene = build_scene(
        run_id="run-camera-scene",
        entities=[input_artifact, component],
        poses={component.id: Pose()},
        store=MockStore(artifacts),
        rundir=None,
        results=[result],
    )

    node = scene["nodes"][0]
    assert node["mesh"] is None
    assert node["mesh_artifact"] is None
    assert node["bbox_mm"] is None
    assert node["bbox_source"] == "missing"
    assert node["representation"] == "none"
    assert node["representation_provenance"]["scope_agreement"] == {
        "input": "mounting_interface_only",
        "measurement": "mounting_interface_only",
        "authenticated": False,
    }
    assert scene["assembly_bbox"] == {
        "min": [0.0, 0.0, 0.0],
        "max": [0.0, 0.0, 0.0],
    }


def test_camera_coupon_scope_mismatch_cannot_promote_bbox_or_mesh():
    input_artifact, component, result, artifacts = _camera_interface_scope_fixture(
        measurement_scope="full_component",
    )

    scene = build_scene(
        run_id="run-camera-scene",
        entities=[input_artifact, component],
        poses={component.id: Pose()},
        store=MockStore(artifacts),
        rundir=None,
        results=[result],
    )

    node = scene["nodes"][0]
    assert node["mesh"] is None
    assert node["mesh_artifact"] is None
    assert node["bbox_mm"] is None
    assert node["bbox_source"] == "missing"
    assert node["representation"] == "none"
    assert node["representation_provenance"]["scope_agreement"] == {
        "input": "mounting_interface_only",
        "measurement": "full_component",
        "authenticated": False,
    }
    assert "does not agree" in node["representation_reason"]
    assert scene["assembly_bbox"] == {
        "min": [0.0, 0.0, 0.0],
        "max": [0.0, 0.0, 0.0],
    }


def test_reference_scene_does_not_fabricate_missing_measured_geometry():
    input_artifact, component = _reference_entities()
    component = component.model_copy(
        update={
            "name": "60x40x1.6 approved.step",
            "source": {"bbox_mm": [60.0, 40.0, 1.6]},
        }
    )
    misleading_stl = Artifact(
        id="art-unrelated-stl",
        run="run-test",
        kind="stl",
        path="artifacts/cmp-reference.stl",
        sha256="c" * 64,
        producer="att-unrelated",
    )
    stale_measurement = ValidationResult(
        id="vr-stale-reference",
        check="chk-reference-geometry",
        severity="hard",
        target={"component": component.id},
        status="pass",
        measured={
            "component": component.id,
            "input_sha256": "e" * 64,
            "bbox_mm": [60.0, 40.0, 1.6],
        },
    )

    scene = build_scene(
        run_id="run-test",
        entities=[input_artifact, component],
        poses={component.id: Pose(t=(1.0, 2.0, 3.0))},
        store=MockStore([misleading_stl]),
        rundir=None,
        results=[stale_measurement],
    )

    node = scene["nodes"][0]
    assert node["id"] == component.id
    assert node["matrix"][12:15] == [1.0, 2.0, 3.0]
    assert node["mesh"] is None
    assert node["bbox_mm"] is None
    assert node["bbox_source"] == "missing"
    assert node["representation"] == "none"
    assert "no registered STL or measured bounding box" in node["representation_reason"]


def test_generated_scene_mesh_uses_attempt_and_part_spec_identity():
    component = Component(id="cmp-generated", name="Printed part", kind="generated")
    part_spec = PartSpec(
        id="spec-generated",
        component=component.id,
        description="Printed part",
        must_satisfy_interfaces=[],
    )
    mesh = Artifact(
        id="art-generated-stl",
        run="run-test",
        kind="stl",
        path="artifacts/not-the-component-name.stl",
        sha256="d" * 64,
        producer="att-generated",
    )
    attempt = Attempt(
        id="att-generated",
        run="run-test",
        part_spec=part_spec.id,
        index=1,
        geometry_artifacts=[mesh.id],
    )

    scene = build_scene(
        run_id="run-test",
        entities=[component, part_spec],
        poses={component.id: Pose()},
        store=MockStore([mesh, attempt]),
        rundir=None,
        results=[],
    )

    node = scene["nodes"][0]
    assert node["mesh"] == mesh.path
    assert node["mesh_artifact"] == mesh.id
    assert node["representation"] == "mesh"
    assert node["representation_provenance"]["mesh"]["artifact"] == mesh.id
