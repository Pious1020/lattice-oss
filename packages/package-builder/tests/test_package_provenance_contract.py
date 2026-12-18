import hashlib
import json
import zipfile

from common.rundir import RunDir
from common.version import ENGINE_VERSION
from design_state import StateStore
from design_state.models import Artifact, DesignRun, ValidationResult
from package_builder.builder import build_run_package


class FakeStore:
    def __init__(self, entities):
        self.entities = entities
    def all_entities(self):
        return self.entities


def test_manifest_provenance_completeness(tmp_path):
    rundir = RunDir(tmp_path)
    
    # 1. Prepare directory structure and files
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    
    bom_content = b"bom,csv,content"
    report_content = b"# Validation Report"
    step_content = b"STEP CONTROL DATA"
    script_content = b"import cadquery"
    scene_content = b'{"scene": true}'
    viewer_content = b"<html>viewer</html>"
    glb_content = b"binary-glb-data"
    dxf_content = b"dxf-data"
    
    (rundir.artifacts / "bom.csv").write_bytes(bom_content)
    (rundir.artifacts / "report.md").write_bytes(report_content)
    (rundir.artifacts / "part.step").write_bytes(step_content)
    
    # Extra files in artifacts
    (rundir.artifacts / "script.py").write_bytes(script_content)
    (rundir.artifacts / "scene.json").write_bytes(scene_content)
    (rundir.artifacts / "viewer.html").write_bytes(viewer_content)
    (rundir.artifacts / "model.glb").write_bytes(glb_content)
    (rundir.artifacts / "layout.dxf").write_bytes(dxf_content)
    
    # Attempts directory
    attempts_dir = rundir.root / "attempts" / "bracket" / "attempt-001"
    attempts_dir.mkdir(parents=True, exist_ok=True)
    ir_content = b'{"ir": true}'
    post_content = b'{"post": true}'
    (attempts_dir / "part_ir.json").write_bytes(ir_content)
    (attempts_dir / "postconditions.json").write_bytes(post_content)
    
    # State directory
    entities_dir = rundir.state / "entities"
    entities_dir.mkdir(parents=True, exist_ok=True)
    entity_content = b'{"entity": 1}'
    (entities_dir / "ent-1.json").write_bytes(entity_content)
    
    versions_content = b'{"version": 1}\n'
    (rundir.state / "versions.jsonl").write_bytes(versions_content)
    
    # 2. Setup DesignRun and Artifacts
    run = DesignRun(id="run-12345", project="proj-abc", result="success")
    artifacts = [
        Artifact(
            id="art-1",
            run="run-12345",
            kind="bom_csv",
            path="artifacts/bom.csv",
            sha256=hashlib.sha256(bom_content).hexdigest(),
            producer="controller",
        ),
        Artifact(
            id="art-2",
            run="run-12345",
            kind="report_md",
            path="artifacts/report.md",
            sha256=hashlib.sha256(report_content).hexdigest(),
            producer="controller",
        ),
        Artifact(
            id="art-3",
            run="run-12345",
            kind="step",
            path="artifacts/part.step",
            sha256=hashlib.sha256(step_content).hexdigest(),
            producer="att-bracket-1",
        ),
        Artifact(
            id="art-4",
            run="run-12345",
            kind="script",
            path="artifacts/script.py",
            sha256=hashlib.sha256(script_content).hexdigest(),
            producer="bracket",
        ),
        Artifact(
            id="art-5",
            run="run-12345",
            kind="part_ir",
            path="attempts/bracket/attempt-001/part_ir.json",
            sha256=hashlib.sha256(ir_content).hexdigest(),
            producer="att-bracket-1",
        ),
        Artifact(
            id="art-6",
            run="run-12345",
            kind="postconditions",
            path="attempts/bracket/attempt-001/postconditions.json",
            sha256=hashlib.sha256(post_content).hexdigest(),
            producer="att-bracket-1",
        ),
    ]
    store = FakeStore(artifacts)
    
    # 3. Build the package
    out_zip = build_run_package(rundir, run, store)
    assert out_zip.exists()
    
    # 4. Verify Manifest Provenance
    with zipfile.ZipFile(out_zip) as z:
        # Load and parse manifest
        assert "manifest.json" in z.namelist()
        assert "README.md" in z.namelist()
        assert {
            "preview/scene.json",
            "preview/viewer.html",
            "meshes/model.glb",
            "layout.dxf",
            "state/entities/ent-1.json",
            "state/versions.jsonl",
        }.isdisjoint(z.namelist())
        assert "ir/att-bracket-1-part_ir.json" in z.namelist()
        assert "ir/att-bracket-1-postconditions.json" in z.namelist()
        
        manifest = json.loads(z.read("manifest.json").decode("utf-8"))
        
        # Verify run metadata
        assert manifest["run"] == "run-12345"
        assert manifest["result"] == "success"
        assert manifest["engine_version"] == ENGINE_VERSION
        
        # Collect zip contents excluding only the self-referential manifest.
        zip_files = set(z.namelist()) - {"manifest.json"}
        
        # Verify every file listed in the manifest actually exists in the zip and has matching hash
        manifest_files = manifest["files"]
        manifest_paths = set()
        
        for file_entry in manifest_files:
            file_path = file_entry["file"]
            kind = file_entry["kind"]
            sha256 = file_entry["sha256"]

            # File must be present in zip
            assert file_path in zip_files
            manifest_paths.add(file_path)

            # Full SHA-256 provenance: manifest must carry the complete 64-char
            # digest (no truncation) and it must match the extracted content.
            actual_content = z.read(file_path)
            assert len(sha256) == 64
            assert sha256 == hashlib.sha256(actual_content).hexdigest()
            
            # Kind validations
            if file_path == "bom.csv":
                assert kind == "bom_csv"
            elif file_path == "README.md":
                assert kind == "readme"
            elif file_path == "report.md":
                assert kind == "report_md"
            elif file_path == "part.step":
                assert kind == "step"
            elif file_path == "scripts/bracket-script.py":
                assert kind == "script"
            elif file_path == "preview/scene.json":
                assert kind == "scene_json"
            elif file_path == "preview/viewer.html":
                assert kind == "viewer_html"
            elif file_path == "meshes/model.glb":
                assert kind == "glb"
            elif file_path == "layout.dxf":
                assert kind == "dxf"
            elif file_path.endswith("part_ir.json"):
                assert kind == "part_ir"
            elif file_path.endswith("postconditions.json"):
                assert kind == "postconditions"
            elif file_path.startswith("state/"):
                assert kind == "state"

            if "artifact_id" in file_entry:
                assert file_entry["artifact_kind"] == kind
                assert file_entry["registered_sha256"] == sha256
                assert "producer" in file_entry
        
        # Ensure manifest completeness: manifest files must exactly match zip files
        assert manifest_paths == zip_files
        
        # Verify contents_summary matches files kind distribution
        contents_summary = manifest["contents_summary"]
        from collections import Counter
        expected_summary = dict(Counter(f["kind"] for f in manifest_files))
        assert contents_summary == expected_summary


def test_facts_and_validation_evidence_preserve_generation_links(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    files = {
        "bom": rundir.artifacts / "bom.csv",
        "report": rundir.artifacts / "report.md",
        "step": rundir.artifacts / "part.step",
        "facts": rundir.root / "attempts" / "base" / "attempt-002" / "facts.json",
    }
    files["facts"].parent.mkdir(parents=True)
    for name, path in files.items():
        path.write_bytes(name.encode())

    def artifact(artifact_id, kind, name, producer):
        path = files[name]
        return Artifact(
            id=artifact_id,
            run="run-child",
            kind=kind,
            path=path.relative_to(rundir.root).as_posix(),
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            producer=producer,
        )

    facts_artifact = artifact("art-facts", "facts", "facts", "att-base-2")
    evidence_link = {
        "kind": "facts",
        "artifact_id": facts_artifact.id,
        "sha256": facts_artifact.sha256,
        "path": facts_artifact.path,
    }
    generation = "ver-0000"
    result = ValidationResult(
        id="vr-clearance",
        check="chk-clearance",
        severity="hard",
        target={"component": "cmp-base"},
        status="pass",
        measured={"clearance_mm": 1.2},
        run="run-child",
        state_version=generation,
        producer="att-base-2",
        requires_geometry_evidence=True,
        evidence=[evidence_link],
    )
    foreign_result = ValidationResult(
        id="vr-foreign",
        check="chk-clearance",
        severity="hard",
        target={"component": "cmp-base"},
        status="pass",
        run="run-parent",
        state_version="ver-parent-1",
        producer="att-base-1",
        evidence=[],
    )
    run = DesignRun(
        id="run-child",
        project="proj-enclosure",
        result="success",
        artifacts=["art-bom", "art-report", "art-step", "art-facts"],
        validation_results=[result.id],
        final_version=generation,
    )
    entities = [
        artifact("art-bom", "bom_csv", "bom", "controller"),
        artifact("art-report", "report_md", "report", "controller"),
        artifact("art-step", "step", "step", "att-base-2"),
        facts_artifact,
        result,
        foreign_result,
        run,
    ]
    store = StateStore(rundir.state)
    store.save_many(entities)
    committed = store.commit(
        "test evidence generation",
        [entity.id for entity in entities],
        author={"kind": "test"},
    )
    assert committed.id == generation

    package = build_run_package(
        rundir,
        run,
        store,
        evidence_generation=generation,
    )

    with zipfile.ZipFile(package) as archive:
        assert "facts/att-base-2-facts.json" in archive.namelist()
        manifest = json.loads(archive.read("manifest.json"))

    facts_entry = next(
        entry for entry in manifest["files"] if entry.get("artifact_id") == "art-facts"
    )
    assert facts_entry["file"] == "facts/att-base-2-facts.json"
    assert facts_entry["kind"] == "facts"
    assert facts_entry["sha256"] == facts_artifact.sha256
    assert facts_entry["artifact_id"] == "art-facts"
    assert facts_entry["artifact_run"] == "run-child"
    assert facts_entry["producer"] == "att-base-2"
    assert facts_entry["artifact_kind"] == "facts"
    assert facts_entry["source_path"] == facts_artifact.path
    assert facts_entry["registered_sha256"] == facts_artifact.sha256
    assert facts_entry["ownership"] == {
        "type": "registered_artifact",
        "run": "run-child",
        "generation": generation,
        "artifact_id": "art-facts",
        "source_path": facts_artifact.path,
        "sha256": facts_artifact.sha256,
        "producer": "att-base-2",
    }
    assert manifest["evidence_generation"] == generation
    assert manifest["validation_evidence"] == [
        {
            "id": "vr-clearance",
            "check": "chk-clearance",
            "target": {"component": "cmp-base"},
            "status": "pass",
            "run": "run-child",
            "state_version": generation,
                "generation": generation,
                "producer": "att-base-2",
                "measured": {"clearance_mm": 1.2},
                "expected": {},
                "tolerance": {},
                "message": "",
                "requires_geometry_evidence": True,
                "evidence": [evidence_link],
        }
    ]
