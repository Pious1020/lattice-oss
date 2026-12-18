"""A2 — full-hash provenance closure and artifact hashing (advisor CP-01 / A2).

Package manifests previously truncated sha256 to 16 hex chars and the design-state
Artifact.sha256 field was never populated, so a package could be tampered with or
mixed without detection. These tests prove: (1) every manifest file carries the
full 64-char digest, (2) a manifest-closure digest ties the whole file set together
and breaks on any tamper, (3) the controller stamps each registered artifact with
the full sha256 of its bytes.
"""
import hashlib
import json
import zipfile

from agent_orchestrator.controller import DesignRunController
from common.rundir import RunDir
from design_state.models import Artifact, DesignRun
from package_builder.builder import build_run_package


class FakeStore:
    def __init__(self, entities):
        self.entities = entities

    def all_entities(self):
        return self.entities


def _seed_run(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    (rundir.artifacts / "bom.csv").write_bytes(b"bom,csv,content")
    (rundir.artifacts / "report.md").write_bytes(b"# Validation Report")
    (rundir.artifacts / "part.step").write_bytes(b"STEP CONTROL DATA")
    run = DesignRun(id="run-prov", project="proj-prov", result="success")
    artifacts = [
        Artifact(
            id="art-1",
            run="run-prov",
            kind="bom_csv",
            path="artifacts/bom.csv",
            sha256=hashlib.sha256(b"bom,csv,content").hexdigest(),
            producer="controller",
        ),
        Artifact(
            id="art-2",
            run="run-prov",
            kind="report_md",
            path="artifacts/report.md",
            sha256=hashlib.sha256(b"# Validation Report").hexdigest(),
            producer="controller",
        ),
        Artifact(
            id="art-3",
            run="run-prov",
            kind="step",
            path="artifacts/part.step",
            sha256=hashlib.sha256(b"STEP CONTROL DATA").hexdigest(),
            producer="att-part-1",
        ),
    ]
    return rundir, run, FakeStore(artifacts)


def _closure(files):
    ordered = sorted((f["file"], f["sha256"]) for f in files)
    return hashlib.sha256(json.dumps(ordered, sort_keys=True).encode()).hexdigest()


def test_manifest_carries_full_hashes_and_closure(tmp_path):
    rundir, run, store = _seed_run(tmp_path)
    out = build_run_package(rundir, run, store)

    with zipfile.ZipFile(out) as z:
        manifest = json.loads(z.read("manifest.json"))
        # every file: full 64-char digest matching extracted content
        for entry in manifest["files"]:
            content = z.read(entry["file"])
            assert len(entry["sha256"]) == 64
            assert entry["sha256"] == hashlib.sha256(content).hexdigest()
        # closure digest present and derivable from the (extracted) file set
        assert manifest["hash_algo"] == "sha256"
        recomputed = sorted(
            (e["file"], hashlib.sha256(z.read(e["file"])).hexdigest())
            for e in manifest["files"]
        )
        expected = hashlib.sha256(json.dumps(recomputed, sort_keys=True).encode()).hexdigest()
        assert manifest["files_sha256"] == expected


def test_closure_detects_tamper(tmp_path):
    rundir, run, store = _seed_run(tmp_path)
    out = build_run_package(rundir, run, store)
    with zipfile.ZipFile(out) as z:
        manifest = json.loads(z.read("manifest.json"))

    # Simulate a tampered extraction: flip one file's content hash.
    tampered = [dict(f) for f in manifest["files"]]
    tampered[0]["sha256"] = hashlib.sha256(b"evil").hexdigest()
    assert _closure(tampered) != manifest["files_sha256"]
    # And a dropped file also breaks closure.
    assert _closure(manifest["files"][:-1]) != manifest["files_sha256"]


def test_controller_stamps_artifact_sha256(tmp_path):
    ctrl = DesignRunController(
        run_id="run-art", project_id="prj-art", entities=[], out_dir=tmp_path,
    )
    f = ctrl.rundir.artifacts / "thing.txt"
    ctrl.rundir.artifacts.mkdir(parents=True, exist_ok=True)
    content = b"artifact bytes"
    f.write_bytes(content)

    art = ctrl._register_artifact("report_md", f, "controller")
    assert art.sha256 == hashlib.sha256(content).hexdigest()
    assert len(art.sha256) == 64
