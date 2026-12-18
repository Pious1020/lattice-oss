"""Front-door contracts for approved reference STEP geometry.

Reference geometry is executable design input, not descriptive metadata.  The
API must bind one approved upload to the canonical PCB component by immutable
input ID and SHA-256, then remeasure those bytes for every owning run.  A path
is deliberately absent from ``GeometryRef`` so a stale parent path cannot
become engineering truth in a child generation.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import zipfile
from pathlib import Path

os.environ["LATTICE_API_SYNC"] = "1"

import cadquery as cq  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402
from design_state import Artifact, Component, InputArtifact, StateStore  # noqa: E402

from apps.api.tests.test_cp07_product_contract import PARAMS  # noqa: E402


REFERENCE_FILENAME = "approved-pcb.step"
REFERENCE_BINDING = {
    "filename": REFERENCE_FILENAME,
    "target_component": "cmp-pcb",
    "source_datum": {"id": "dat-step-origin", "kind": "step_origin"},
    "target_frame": "frm-pcb",
    "target_interface": "ifc-pcb-holes",
    "translation_mm": [0.0, 0.0, 0.0],
    "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
    "units": "mm",
    "coordinate_convention": "right-handed-z-up",
    "approval": "user_approved",
}


@pytest.fixture
def api(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    with TestClient(main.app) as client:
        yield client, store


@pytest.fixture
def pcb_step_bytes(tmp_path: Path) -> bytes:
    """A PCB body whose source datum is the top-center of the board.

    The four mounting holes prevent the imported body from inventing an
    interference with the canonical standoff interfaces.  Exporting real
    CadQuery geometry also proves intake does not accept a magic byte fixture.
    """

    board = (
        cq.Workplane("XY")
        .box(60.0, 40.0, 1.6)
        .translate((0.0, 0.0, -0.8))
        .faces(">Z")
        .workplane()
        .pushPoints(
            [
                (-25.0, -16.0),
                (-25.0, 16.0),
                (25.0, -16.0),
                (25.0, 16.0),
            ]
        )
        .hole(3.4)
    )
    path = tmp_path / REFERENCE_FILENAME
    cq.exporters.export(board, str(path))
    content = path.read_bytes()
    assert len(content) > 1_000
    return content


def _brief(
    content: bytes,
    *,
    filename: str = REFERENCE_FILENAME,
    kind: str = "reference_step",
    binding: dict | None = REFERENCE_BINDING,
) -> dict:
    return {
        "text": "Verified enclosure around an approved customer PCB STEP body",
        "params": copy.deepcopy(PARAMS),
        "input_artifacts": [
            {
                "filename": filename,
                "kind": kind,
                "content_base64": base64.b64encode(content).decode("ascii"),
                "provenance": {
                    "source": "customer",
                    "revision": "PCB-A",
                    "approval_ticket": "REF-001",
                },
            }
        ],
        "reference_geometry": copy.deepcopy([binding] if binding is not None else []),
    }


def _create(client: TestClient, brief: dict) -> tuple[str, dict]:
    response = client.post("/runs", json={"brief": brief})
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    run = client.get(f"/runs/{run_id}").json()
    assert run["status"] == "finished", run.get("error")
    assert run["passed"] is True, run.get("failures")
    assert {"run_dir", "worker_active", "worker_epoch", "worker_owner"}.isdisjoint(
        run
    )
    return run_id, run


def _run_root(store: JobStore, run_id: str) -> Path:
    persisted = store.get(run_id)
    assert persisted is not None
    return Path(persisted["run_dir"])


def _canonical_reference(
    store: JobStore,
    run_id: str,
    run: dict,
) -> tuple[InputArtifact, Component]:
    entities = StateStore(_run_root(store, run_id) / "state").verify_generation(
        run["generation"]
    )
    inputs = [entity for entity in entities if isinstance(entity, InputArtifact)]
    assert len(inputs) == 1
    pcb = next(
        entity
        for entity in entities
        if isinstance(entity, Component) and entity.id == "cmp-pcb"
    )
    return inputs[0], pcb


def _reference_interference_result(
    client: TestClient, run_id: str, expected_sha: str
) -> dict:
    response = client.get(f"/runs/{run_id}/checks")
    assert response.status_code == 200, response.text
    candidates = [
        item
        for item in response.json()["results"]
        if item["check"]
        in {
            "chk-reference-geometry",
            "chk-interference",
            "chk-interference-exec",
        }
        and "cmp-pcb" in json.dumps(item.get("measured", {}), sort_keys=True)
    ]
    assert candidates, "no measured interference result names the imported PCB body"
    result = next(
        (
            item
            for item in candidates
            if expected_sha in json.dumps(item.get("measured", {}), sort_keys=True)
        ),
        None,
    )
    assert result is not None, (
        "reference measurement does not name the approved input hash"
    )
    assert result["status"] == "pass", result
    assert "omitted" not in result["message"].lower()
    assert result["producer"]
    assert result["generation"]
    assert result["requires_geometry_evidence"] is True
    assert result["evidence"]
    assert all(ref["run"] == f"run-{run_id}" for ref in result["evidence"])
    assert all(ref["generation"] == result["generation"] for ref in result["evidence"])
    return result


def _assert_exact_reference_body_pairs(
    client: TestClient,
    store: JobStore,
    run_id: str,
    expected_sha: str,
) -> None:
    response = client.get(f"/runs/{run_id}/checks")
    assert response.status_code == 200, response.text
    payload = response.json()["results"]
    reference = next(
        item
        for item in payload
        if item["check"] == "chk-reference-geometry"
        and item.get("measured", {}).get("source_sha256") == expected_sha
    )
    step_evidence = [
        ref for ref in reference["evidence"] if ref["artifact_kind"] == "step"
    ]
    assert len(step_evidence) == 1
    posed_sha = step_evidence[0]["sha256"]
    run = client.get(f"/runs/{run_id}").json()
    assert {"run_dir", "worker_active", "worker_epoch", "worker_owner"}.isdisjoint(
        run
    )
    run_root = _run_root(store, run_id)
    entities = StateStore(run_root / "state").verify_generation(
        run["generation"]
    )
    artifacts = {
        entity.id: entity for entity in entities if isinstance(entity, Artifact)
    }
    step_artifact = artifacts[step_evidence[0]["artifact"]]
    assert step_artifact.kind == "step"
    assert step_artifact.producer == "controller.reference"
    inputs = [entity for entity in entities if isinstance(entity, InputArtifact)]
    assert step_artifact.path not in {item.path for item in inputs}
    posed_path = run_root / step_artifact.path
    assert hashlib.sha256(posed_path.read_bytes()).hexdigest() == posed_sha
    provenance = reference["measured"]["posed_export"]
    assert "path" not in provenance
    assert provenance["sha256"] == posed_sha
    assert provenance["source_sha256"] == expected_sha
    assert provenance["reimport_verified"] is True
    solid = cq.importers.importStep(str(posed_path)).solids().vals()
    assert len(solid) == 1
    bbox = solid[0].BoundingBox()
    assert [bbox.xmin, bbox.ymin, bbox.zmin] == pytest.approx(
        provenance["bbox_mm"]["min"], abs=1e-7
    )
    assert [bbox.xmax, bbox.ymax, bbox.zmax] == pytest.approx(
        provenance["bbox_mm"]["max"], abs=1e-7
    )
    scene_artifact = next(
        entity
        for entity in artifacts.values()
        if entity.kind == "scene_json" and not entity.stale
    )
    scene = json.loads((run_root / scene_artifact.path).read_text())
    scene_node = next(node for node in scene["nodes"] if node["id"] == "cmp-pcb")
    expected_bbox_size = [
        high - low
        for low, high in zip(
            provenance["bbox_mm"]["min"],
            provenance["bbox_mm"]["max"],
            strict=True,
        )
    ]
    assert scene_node["representation"] == "measured_bbox"
    assert scene_node["bbox_source"] == "measured"
    assert scene_node["bbox_mm"] == pytest.approx(expected_bbox_size, abs=1e-7)
    scene_step_evidence = [
        ref
        for ref in scene_node["bbox_provenance"]["evidence"]
        if ref["artifact_kind"] == "step"
    ]
    assert scene_step_evidence == [
        {
            "artifact": step_artifact.id,
            "artifact_kind": "step",
            "generation": reference["generation"],
            "producer": "controller.reference",
            "sha256": posed_sha,
        }
    ]
    package_artifact = next(
        entity
        for entity in artifacts.values()
        if entity.kind == "package_zip" and not entity.stale
    )
    with zipfile.ZipFile(run_root / package_artifact.path) as package:
        input_members = [
            name for name in package.namelist() if name.startswith("inputs/")
        ]
        assert len(input_members) == 1
        assert hashlib.sha256(package.read(input_members[0])).hexdigest() == expected_sha
        posed_members = [
            name
            for name in package.namelist()
            if name.endswith("cmp-pcb-posed-reference.step")
        ]
        assert len(posed_members) == 1
        assert hashlib.sha256(package.read(posed_members[0])).hexdigest() == posed_sha
        assert posed_members[0] != input_members[0]

    interference = [
        item
        for item in payload
        if item["check"] == "chk-interference"
    ]
    by_pair = {tuple(item["measured"]["pair"]): item for item in interference}
    expected_pairs = {
        ("cmp-enc-base", "cmp-pcb"): (
            "body:cmp-enc-base:solid:0",
            "body:cmp-pcb:solid:0",
        ),
        ("cmp-enc-lid", "cmp-pcb"): (
            "body:cmp-enc-lid:solid:0",
            "body:cmp-pcb:solid:0",
        ),
    }
    assert expected_pairs.keys() <= by_pair.keys()
    for pair, body_pair in expected_pairs.items():
        measured = by_pair[pair]["measured"]
        assert tuple(measured["body_pair"]) == body_pair
        assert posed_sha in measured["source_sha256_pair"]
        assert measured["length_unit"] == "mm"
        assert measured["coordinate_convention"] == "right-handed-z-up"


def _assert_canonical_binding(
    input_artifact: InputArtifact,
    pcb: Component,
    *,
    expected_sha: str,
) -> None:
    assert input_artifact.kind == "reference_step"
    assert input_artifact.sha256 == expected_sha
    assert input_artifact.provenance == {
        "source": "customer",
        "revision": "PCB-A",
        "approval_ticket": "REF-001",
        "transport": "api_inline_base64",
        "original_filename": REFERENCE_FILENAME,
    }

    geometry = pcb.geometry.model_dump(mode="json")
    assert geometry["kind"] == "step_ref"
    assert geometry.get("path") is None
    assert geometry["input_artifact"] == input_artifact.id
    assert geometry["sha256"] == expected_sha
    assert geometry["source_datum"] == {
        "id": "dat-step-origin",
        "kind": "step_origin",
    }
    assert geometry["target_frame"] == "frm-pcb"
    assert geometry["target_interface"] == "ifc-pcb-holes"
    assert geometry["translation_mm"] == [0.0, 0.0, 0.0]
    assert geometry["rotation_quat_wxyz"] == [1.0, 0.0, 0.0, 0.0]
    assert geometry["units"] == "mm"
    assert geometry["coordinate_convention"] == "right-handed-z-up"
    assert geometry["approval"] == "user_approved"


def test_approved_reference_step_is_measured_and_child_owned(api, pcb_step_bytes):
    client, jobs = api
    expected_sha = hashlib.sha256(pcb_step_bytes).hexdigest()
    parent_id, parent = _create(client, _brief(pcb_step_bytes))

    listing = client.get(f"/runs/{parent_id}/inputs")
    assert listing.status_code == 200, listing.text
    assert listing.json()["inputs"][0]["sha256"] == expected_sha
    downloaded = client.get(f"/runs/{parent_id}/inputs/{REFERENCE_FILENAME}")
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content == pcb_step_bytes

    parent_input, parent_pcb = _canonical_reference(jobs, parent_id, parent)
    _assert_canonical_binding(parent_input, parent_pcb, expected_sha=expected_sha)
    parent_result = _reference_interference_result(client, parent_id, expected_sha)
    assert any(ref["sha256"] for ref in parent_result["evidence"])
    _assert_exact_reference_body_pairs(client, jobs, parent_id, expected_sha)

    response = client.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent["generation"],
            "edits": [
                {
                    "entity": "ifc-base-usb-c-port",
                    "field": "spec.cutout.width_mm",
                    "new": 11.0,
                }
            ],
        },
    )
    assert response.status_code == 202, response.text
    child_id = response.json()["run_id"]
    child = client.get(f"/runs/{child_id}").json()
    assert child["status"] == "finished", child.get("error")
    assert child["passed"] is True, child.get("failures")
    assert child["parent"] == parent_id
    assert child["parent_generation"] == parent["generation"]

    child_input, child_pcb = _canonical_reference(jobs, child_id, child)
    _assert_canonical_binding(child_input, child_pcb, expected_sha=expected_sha)
    child_content = _run_root(jobs, child_id) / child_input.path
    assert child_content.read_bytes() == pcb_step_bytes
    child_result = _reference_interference_result(client, child_id, expected_sha)
    assert all(ref["run"] == f"run-{child_id}" for ref in child_result["evidence"])
    _assert_exact_reference_body_pairs(client, jobs, child_id, expected_sha)

    # The child copied immutable bytes; it did not make the parent component or
    # input path authoritative for the child run.
    assert parent_pcb.geometry.model_dump(mode="json") == child_pcb.geometry.model_dump(
        mode="json"
    )
    assert _run_root(jobs, parent_id) != _run_root(jobs, child_id)


def test_stp_suffix_is_an_approved_reference_format(api, pcb_step_bytes):
    client, jobs = api
    filename = "approved-pcb.stp"
    binding = {**REFERENCE_BINDING, "filename": filename}
    run_id, run = _create(
        client,
        _brief(
            pcb_step_bytes,
            filename=filename,
            binding=binding,
        ),
    )
    expected_sha = hashlib.sha256(pcb_step_bytes).hexdigest()
    input_artifact, pcb = _canonical_reference(jobs, run_id, run)
    assert Path(input_artifact.path).suffix == ".stp"
    assert pcb.geometry.input_artifact == input_artifact.id
    _reference_interference_result(client, run_id, expected_sha)


@pytest.mark.parametrize(
    ("translation", "rotation"),
    [
        ([0.0, 0.0, 0.25], [1.0, 0.0, 0.0, 0.0]),
        ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0]),
    ],
    ids=["translated-clear", "rotated-clear"],
)
def test_nonidentity_reference_pose_is_measured_and_passes(
    api, pcb_step_bytes, translation, rotation
):
    client, jobs = api
    binding = {
        **REFERENCE_BINDING,
        "translation_mm": translation,
        "rotation_quat_wxyz": rotation,
    }
    run_id, run = _create(client, _brief(pcb_step_bytes, binding=binding))
    expected_sha = hashlib.sha256(pcb_step_bytes).hexdigest()
    _input, pcb = _canonical_reference(jobs, run_id, run)
    assert list(pcb.geometry.translation_mm) == translation
    assert list(pcb.geometry.rotation_quat_wxyz) == rotation
    _reference_interference_result(client, run_id, expected_sha)
    _assert_exact_reference_body_pairs(client, jobs, run_id, expected_sha)


@pytest.mark.parametrize(
    ("brief_mutation", "expected_error"),
    [
        (
            lambda brief: brief["reference_geometry"][0].pop("approval"),
            "approval",
        ),
        (
            lambda brief: brief["reference_geometry"][0].update(
                {"target_component": "cmp-not-pcb"}
            ),
            "target_component",
        ),
        (
            lambda brief: brief["reference_geometry"][0].update(
                {"source_datum": ""}
            ),
            "source_datum",
        ),
        (
            lambda brief: brief["reference_geometry"][0].update(
                {"source_datum": {"id": "dat-invented", "kind": "step_origin"}}
            ),
            "dat-step-origin",
        ),
        (
            lambda brief: brief["reference_geometry"][0].update(
                {"target_frame": "frm-unknown"}
            ),
            "does not exist",
        ),
        (
            lambda brief: brief["reference_geometry"][0].update(
                {"target_interface": "ifc-base-standoffs"}
            ),
            "does not belong",
        ),
        (
            lambda brief: brief["reference_geometry"][0].update(
                {"translation_mm": [1_000_001.0, 0.0, 0.0]}
            ),
            "bounded",
        ),
        (
            lambda brief: brief["reference_geometry"][0].update(
                {"translation_mm": ["0", 0.0, 0.0]}
            ),
            "numbers",
        ),
        (
            lambda brief: brief["reference_geometry"][0].update(
                {"rotation_quat_wxyz": [2.0, 0.0, 0.0, 0.0]}
            ),
            "quaternion",
        ),
        (
            lambda brief: brief["reference_geometry"][0].update(
                {"units": "in"}
            ),
            "units",
        ),
        (
            lambda brief: brief["reference_geometry"][0].update(
                {"coordinate_convention": "left-handed-z-up"}
            ),
            "coordinate_convention",
        ),
    ],
    ids=[
        "missing-approval",
        "foreign-target",
        "empty-source-datum",
        "invented-source-datum",
        "unknown-target-frame",
        "foreign-target-interface",
        "unbounded-translation",
        "string-translation",
        "nonunit-quaternion",
        "foreign-units",
        "foreign-coordinate-convention",
    ],
)
def test_malformed_reference_binding_is_rejected_before_job_creation(
    api,
    pcb_step_bytes,
    brief_mutation,
    expected_error,
):
    client, jobs = api
    brief = _brief(pcb_step_bytes)
    brief_mutation(brief)
    response = client.post("/runs", json={"brief": brief})
    assert response.status_code == 400, response.text
    assert expected_error in response.text
    assert jobs.list() == []


@pytest.mark.parametrize(
    ("filename", "kind", "expected_error"),
    [
        ("approved-pcb.csv", "reference_step", "suffix"),
        (REFERENCE_FILENAME, "board_outline", "kind"),
    ],
    ids=["wrong-suffix", "wrong-kind"],
)
def test_reference_binding_requires_matching_step_input_kind(
    api,
    pcb_step_bytes,
    filename,
    kind,
    expected_error,
):
    client, jobs = api
    binding = {**REFERENCE_BINDING, "filename": filename}
    response = client.post(
        "/runs",
        json={
            "brief": _brief(
                pcb_step_bytes,
                filename=filename,
                kind=kind,
                binding=binding,
            )
        },
    )
    assert response.status_code == 400, response.text
    assert expected_error in response.text.lower()
    assert jobs.list() == []


def test_malformed_step_bytes_are_rejected_before_job_creation(api):
    client, jobs = api
    response = client.post(
        "/runs",
        json={"brief": _brief(b"not a STEP exchange file")},
    )
    assert response.status_code == 400, response.text
    assert "STEP" in response.text
    assert any(word in response.text.lower() for word in ("parse", "solid", "geometry"))
    assert jobs.list() == []
