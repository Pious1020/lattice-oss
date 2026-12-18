"""API contract for durable controller-checkpoint recovery.

Controller-level tests prove that a checkpoint generation is immutable,
hash-bound, and safe to resume.  These tests cover the other half of the
contract: the durable job index must classify interrupted work conservatively,
and API startup must dispatch only jobs that carry an exact checkpoint pointer.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import agent_orchestrator.controller as controller_module
from agent_orchestrator import DesignRunController
from api import main
from api.jobs import JobStore
from common.rundir import RunDir
from design_state import (
    Artifact,
    ArtifactEvidenceRef,
    Attempt,
    Component,
    DesignRun,
    PartSpec,
    StateStore,
    Transform,
    ValidationResult,
)
from package_builder import build_run_package


class SimulatedProcessLoss(BaseException):
    """Stop execution only after a durable checkpoint callback has fired."""


def _assert_public_run_omits_private_state(run: dict) -> None:
    assert {
        "run_dir",
        "submission_client",
        "worker_active",
        "worker_epoch",
        "worker_owner",
    }.isdisjoint(run)


def _recoverable_job(run_id: str, run_dir: Path, *, status: str = "running") -> dict:
    return {
        "id": run_id,
        "example": "electronics_enclosure",
        "intake_kind": "brief",
        "status": status,
        "run_dir": str(run_dir),
        "checkpoint_generation": "ver-0003",
        "checkpoint_phase": "part_validated",
        "completed_part_specs": ["ps-base"],
    }


def _install_tiny_controller_harness(monkeypatch) -> list[str]:
    """Keep checkpoint/evidence mechanics real while replacing expensive CAD."""

    part_calls: list[str] = []
    monkeypatch.setattr(
        controller_module,
        "solve_assembly",
        lambda mates, interfaces, root_component: {
            component_id: SimpleNamespace(
                t=(0.0, 0.0, 0.0), q=(1.0, 0.0, 0.0, 0.0)
            )
            for component_id in ("cmp-api-resume-a", "cmp-api-resume-b")
        },
    )
    monkeypatch.setattr(controller_module, "run_suite", lambda *args, **kwargs: [])
    monkeypatch.setattr(controller_module, "hard_failures", lambda results: [])
    monkeypatch.setattr(
        controller_module, "build_part_ir", lambda spec, interfaces: spec.id
    )
    monkeypatch.setattr(controller_module, "ir_hash", lambda value: f"ir:{value}")
    monkeypatch.setattr(controller_module, "part_ir_from_json", lambda value: value["ir"])
    monkeypatch.setattr(controller_module, "derive_postconditions", lambda value: [])
    monkeypatch.setattr(
        DesignRunController,
        "_root_component",
        lambda self: "cmp-api-resume-a",
    )
    monkeypatch.setattr(
        DesignRunController,
        "_compute_interference",
        lambda self, facts_by_part, poses: ([], None),
    )
    monkeypatch.setattr(
        DesignRunController,
        "_finalize",
        lambda self, results, poses, report_only=False: None,
    )

    def fake_build_package(self, evidence_generation: str) -> Path:
        path = build_run_package(
            self.rundir,
            self.run,
            self.store,
            required_kinds=set(),
            evidence_generation=evidence_generation,
        )
        self._register_artifact("package_zip", path, "controller")
        return path

    monkeypatch.setattr(DesignRunController, "_build_package", fake_build_package)

    import bom.graph_bom
    import validator.checks_envelope
    import validator.checks_fasteners
    import validator.checks_requirements

    monkeypatch.setattr(
        validator.checks_envelope,
        "chk_component_height_envelope",
        lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(bom.graph_bom, "build_bom_from_state", lambda entities: [])
    monkeypatch.setattr(
        validator.checks_fasteners,
        "chk_bom_vs_used",
        lambda context, items: [],
    )
    monkeypatch.setattr(
        validator.checks_requirements,
        "chk_requirement_coverage",
        lambda entities, results, state_version: [],
    )

    def fake_part_loop(self: DesignRunController, spec: PartSpec):
        part_calls.append(spec.id)
        attempt_index = self.rundir.next_attempt_index(spec.component)
        attempt_id = (
            f"att-{self.run.id.removeprefix('run-')}-"
            f"{spec.component.removeprefix('cmp-')}-{attempt_index}"
        )
        attempt_dir = self.rundir.attempt(spec.component, attempt_index)
        step_path = attempt_dir / f"{spec.component}.step"
        step_path.write_bytes(f"STEP evidence for {spec.id}\n".encode())
        script_path = attempt_dir / "script.py"
        script_path.write_text(f"# generated for {spec.id}\n", encoding="utf-8")
        ir_path = attempt_dir / "part_ir.json"
        ir_path.write_text(json.dumps({"ir": spec.id}), encoding="utf-8")
        postconditions_path = attempt_dir / "postconditions.json"
        postconditions_path.write_text("[]", encoding="utf-8")
        facts = {
            "component": spec.component,
            "exports": {"step": str(step_path.resolve())},
            "solid_count": 1,
        }
        facts_path = attempt_dir / "facts.json"
        facts_path.write_text(json.dumps(facts, sort_keys=True), encoding="utf-8")

        attempt = Attempt(
            id=attempt_id,
            run=self.run.id,
            part_spec=spec.id,
            index=attempt_index,
            ir_hash=f"ir:{spec.id}",
            cad_status="ok",
            hard_failures=[],
        )
        self.store.save(attempt)
        ir_artifact = self._register_artifact("part_ir", ir_path, attempt_id)
        postconditions_artifact = self._register_artifact(
            "postconditions", postconditions_path, attempt_id
        )
        script_artifact = self._register_artifact("script", script_path, attempt_id)
        facts_artifact = self._register_artifact("facts", facts_path, attempt_id)
        step_artifact = self._register_artifact("step", step_path, attempt_id)
        attempt = attempt.model_copy(
            update={
                "ir_artifact": ir_artifact.id,
                "postconditions_artifact": postconditions_artifact.id,
                "script_artifact": script_artifact.id,
                "facts_artifact": facts_artifact.id,
                "geometry_artifacts": [step_artifact.id],
            }
        )
        self.store.save(attempt)

        evidence = [
            self._artifact_evidence(facts_artifact),
            self._artifact_evidence(step_artifact),
        ]
        result = ValidationResult(
            id=f"vr-{self._vr_index:04d}",
            check="chk-cad-exec",
            severity="hard",
            target={"component": spec.component},
            status="pass",
            measured={"status": "ok"},
            run=self.run.id,
        )
        self._vr_index += 1
        result = self._bind_geometry_results(
            [result], producer=attempt_id, evidence=evidence
        )[0]
        self.store.save(result)
        self._component_evidence[spec.component] = evidence
        return True, [result], facts

    monkeypatch.setattr(DesignRunController, "_part_loop", fake_part_loop)
    return part_calls


def _tiny_resume_entities() -> list[Component | PartSpec]:
    return [
        Component(
            id="cmp-api-resume-a",
            name="API resume part A",
            kind="generated",
        ),
        Component(
            id="cmp-api-resume-b",
            name="API resume part B",
            kind="generated",
        ),
        PartSpec(
            id="spec-api-resume-a",
            component="cmp-api-resume-a",
            description="first resumable part",
            must_satisfy_interfaces=[],
            process="FDM",
        ),
        PartSpec(
            id="spec-api-resume-b",
            component="cmp-api-resume-b",
            description="second resumable part",
            must_satisfy_interfaces=[],
            process="FDM",
        ),
    ]


def test_job_store_recovers_only_jobs_with_durable_run_directory(tmp_path):
    store = JobStore(tmp_path / "jobs" / "index.json")
    store.put(
        "running-checkpoint",
        _recoverable_job("running-checkpoint", tmp_path / "run-a"),
    )
    store.put(
        "recovering-checkpoint",
        _recoverable_job(
            "recovering-checkpoint", tmp_path / "run-b", status="recovering"
        ),
    )
    store.put(
        "run-dir-only",
        {
            "id": "run-dir-only",
            "example": "electronics_enclosure",
            "status": "running",
            "run_dir": str(tmp_path / "run-c"),
        },
    )
    store.put(
        "legacy-running",
        {
            "id": "legacy-running",
            "example": "camera_mount",
            "status": "running",
        },
    )
    store.put(
        "complete",
        {"id": "complete", "example": "camera_mount", "status": "finished"},
    )

    recoverable = store.recover_running()

    assert recoverable == [
        "running-checkpoint",
        "recovering-checkpoint",
        "run-dir-only",
    ]
    for run_id in recoverable:
        recovered = store.get(run_id)
        assert recovered["status"] == "recovering"
        assert recovered["previous_status"] in {"running", "recovering"}
    assert store.get("running-checkpoint")["checkpoint_generation"] == "ver-0003"

    rejected = store.get("legacy-running")
    assert rejected["status"] == "error"
    assert rejected["previous_status"] == "running"
    assert "checkpoint" in rejected["recovery_reason"].lower()
    assert rejected["error"] == rejected["recovery_reason"]

    assert store.get("complete")["status"] == "finished"

    # Classification and sequence ownership survive a second process open.
    reopened = JobStore(store.path)
    assert reopened.get("running-checkpoint")["status"] == "recovering"
    assert reopened.get("legacy-running")["status"] == "error"


def test_api_worker_lock_fails_second_process_owner_closed(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)

    with main._api_process_lock():
        lock_path = store.path.with_name(f"{store.path.name}.api-worker.lock")
        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import fcntl, os, sys; "
                    "fd=os.open(sys.argv[1], os.O_CREAT|os.O_RDWR, 0o600); "
                    "\ntry:\n fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)"
                    "\nexcept BlockingIOError:\n raise SystemExit(23)"
                    "\nraise SystemExit(0)"
                ),
                str(lock_path),
            ],
            check=False,
        )
    assert probe.returncode == 23


def test_api_worker_lock_rejects_a_second_in_process_runtime(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)

    with main._api_process_lock():
        with pytest.raises(RuntimeError, match="another Lattice API worker"):
            with main._api_process_lock():
                raise AssertionError("a second in-process runtime acquired the lock")


def test_unsafe_shutdown_quarantines_the_process_lock(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)

    try:
        with main._api_process_lock() as lease:
            lease.quarantine()
        with pytest.raises(RuntimeError, match="another Lattice API worker"):
            with main._api_process_lock():
                raise AssertionError("a quarantined runtime lock was released")
    finally:
        main._release_quarantined_api_locks_for_tests()

    with main._api_process_lock():
        pass


def test_lifespan_dispatches_recoverable_checkpoint_and_finishes(
    tmp_path, monkeypatch
):
    store = JobStore(tmp_path / "jobs" / "index.json")
    run_dir = tmp_path / "api-resumable"
    run_dir.mkdir()
    store.put("resumable", _recoverable_job("resumable", run_dir))
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    dispatched: list[str] = []

    def finish_recovery(run_id: str) -> None:
        dispatched.append(run_id)
        current = store.get(run_id)
        assert current["status"] == "recovering"
        assert current["run_dir"] == str(run_dir)
        assert current["checkpoint_generation"] == "ver-0003"
        store.update(
            run_id,
            status="finished",
            state="PACKAGED",
            passed=True,
            generation="ver-0007",
            resumed_from_generation=current["checkpoint_generation"],
        )

    monkeypatch.setattr(main, "_recover_job", finish_recovery, raising=False)

    with TestClient(main.app) as client:
        recovered = client.get("/runs/resumable")
        assert recovered.status_code == 200
        body = recovered.json()
        assert body["status"] == "finished"
        assert body["generation"] == "ver-0007"
        _assert_public_run_omits_private_state(body)

    assert dispatched == ["resumable"]
    persisted = JobStore(store.path).get("resumable")
    assert persisted["status"] == "finished"
    assert persisted["resumed_from_generation"] == "ver-0003"


def test_lifespan_really_resumes_exact_checkpoint_and_skips_completed_part(
    tmp_path, monkeypatch
):
    run_id = "api-real-resume"
    run_dir = tmp_path / run_id
    part_calls = _install_tiny_controller_harness(monkeypatch)
    checkpoints = []

    def interrupt_after_first_part(checkpoint) -> None:
        checkpoints.append(checkpoint)
        if checkpoint.completed_part_specs == ["spec-api-resume-a"]:
            raise SimulatedProcessLoss

    controller = DesignRunController(
        run_id=f"run-{run_id}",
        project_id="prj-api-real-resume",
        entities=_tiny_resume_entities(),
        out_dir=run_dir,
        checkpoint_callback=interrupt_after_first_part,
    )
    with pytest.raises(SimulatedProcessLoss):
        controller.execute()

    assert part_calls == ["spec-api-resume-a"]
    checkpoint = checkpoints[-1]
    assert checkpoint.completed_part_specs == ["spec-api-resume-a"]
    checkpoint_generation = checkpoint.generation

    store = JobStore(tmp_path / "jobs" / "index.json")
    store.put(
        run_id,
        {
            "id": run_id,
            "example": "electronics_enclosure",
            "intake_kind": "brief",
            "status": "running",
            "run_dir": str(run_dir),
            "checkpoint_generation": checkpoint_generation,
            "checkpoint_phase": checkpoint.phase,
            "completed_part_specs": list(checkpoint.completed_part_specs),
        },
    )
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")

    # No recovery helper is replaced: TestClient startup claims the job,
    # proves the immutable checkpoint, restores its head, and executes only the
    # remaining part through DesignRunController.resume_from_checkpoint.
    with TestClient(main.app) as client:
        recovered = client.get(f"/runs/{run_id}")
        assert recovered.status_code == 200
        body = recovered.json()
        assert body["status"] == "finished", body.get("error")
        assert body["passed"] is True
        assert body["resumed_from_generation"] == checkpoint_generation
        _assert_public_run_omits_private_state(body)
        final_generation = body["generation"]

    assert part_calls == ["spec-api-resume-a", "spec-api-resume-b"]
    assert part_calls.count("spec-api-resume-a") == 1
    assert final_generation != checkpoint_generation

    canonical = StateStore(run_dir / "state")
    assert canonical.generation_manifest(final_generation) is not None
    final_entities = canonical.restore_generation(final_generation)
    final_run = next(
        entity
        for entity in final_entities
        if isinstance(entity, DesignRun) and entity.id == f"run-{run_id}"
    )
    assert final_run.result == "success"
    assert final_run.final_version == final_generation
    assert final_run.resumed_from_generation == checkpoint_generation


def test_recovery_skips_incomplete_prepackage_generation_and_branches_from_checkpoint(
    tmp_path, monkeypatch
):
    run_id = "api-prepackage-resume"
    run_dir = tmp_path / run_id
    part_calls = _install_tiny_controller_harness(monkeypatch)
    complete_fake_package = DesignRunController._build_package
    checkpoints = []

    def lose_process_before_package(self, evidence_generation):
        raise SimulatedProcessLoss

    monkeypatch.setattr(
        DesignRunController, "_build_package", lose_process_before_package
    )
    controller = DesignRunController(
        run_id=f"run-{run_id}",
        project_id="prj-api-prepackage-resume",
        entities=_tiny_resume_entities(),
        out_dir=run_dir,
        checkpoint_callback=checkpoints.append,
    )
    with pytest.raises(SimulatedProcessLoss):
        controller.execute()
    assert part_calls == ["spec-api-resume-a", "spec-api-resume-b"]
    checkpoint_generation = checkpoints[-1].generation
    canonical = StateStore(run_dir / "state")
    abandoned_generation = canonical.latest_generation()["version"]
    assert abandoned_generation != checkpoint_generation
    abandoned_run = next(
        entity
        for entity in canonical.verify_generation(abandoned_generation)
        if isinstance(entity, DesignRun) and entity.id == f"run-{run_id}"
    )
    assert abandoned_run.result == "success"
    assert not any(
        isinstance(entity, Artifact) and entity.kind == "package_zip"
        for entity in canonical.verify_generation(abandoned_generation)
    )

    monkeypatch.setattr(
        DesignRunController, "_build_package", complete_fake_package
    )
    store = JobStore(tmp_path / "jobs" / "index.json")
    store.put(
        run_id,
        {
            "id": run_id,
            "example": "electronics_enclosure",
            "intake_kind": "brief",
            "status": "running",
            "run_dir": str(run_dir),
        },
    )
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")

    with TestClient(main.app) as client:
        recovered = client.get(f"/runs/{run_id}").json()
    assert recovered["status"] == "finished"
    assert recovered["resumed_from_generation"] == checkpoint_generation
    _assert_public_run_omits_private_state(recovered)
    assert part_calls == ["spec-api-resume-a", "spec-api-resume-b"]

    final_manifest = canonical.generation_manifest(recovered["generation"])
    evidence_manifest = canonical.generation_manifest(final_manifest["parent"])
    assert evidence_manifest["parent"] == checkpoint_generation


def test_lifespan_fails_closed_when_checkpoint_cannot_be_restored(
    tmp_path, monkeypatch
):
    store = JobStore(tmp_path / "jobs" / "index.json")
    missing_run_dir = tmp_path / "missing-run"
    store.put("tampered", _recoverable_job("tampered", missing_run_dir))
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")

    # Exercise the real recovery entry point. A missing state tree represents
    # the same API-level outcome as a malformed or hash-mismatched generation:
    # no controller work may start, and the durable job becomes actionable.
    with TestClient(main.app) as client:
        rejected = client.get("/runs/tampered")
        assert rejected.status_code == 200
        body = rejected.json()
        assert body["status"] == "error"
        assert "error" in body
        assert any(
            word in body["error"].lower()
            for word in ("checkpoint", "generation", "state", "complete")
        )
        _assert_public_run_omits_private_state(body)

    assert JobStore(store.path).get("tampered")["status"] == "error"


def test_lifespan_reconciles_terminal_generation_without_rerunning(
    tmp_path, monkeypatch
):
    run_id = "terminal"
    run_dir = tmp_path / "api-terminal"
    facts_path = run_dir / "attempts" / "terminal" / "facts.json"
    step_path = run_dir / "attempts" / "terminal" / "part.step"
    package_path = run_dir / "artifacts" / "package.zip"
    facts_path.parent.mkdir(parents=True)
    package_path.parent.mkdir(parents=True)
    facts_path.write_text('{"solid_count": 1}', encoding="utf-8")
    step_path.write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")

    state = StateStore(run_dir / "state")
    attempt = Attempt(
        id="att-terminal-part-1",
        run=f"run-{run_id}",
        part_spec="spec-terminal-part",
        index=1,
        ir_hash="sha256:terminal-ir",
        cad_status="ok",
        validation_status="validated_pass",
        validation_results=["vr-terminal"],
        facts_artifact="art-terminal-facts",
        geometry_artifacts=["art-terminal-step"],
        checkpoint_generation="ver-0000",
    )
    facts_artifact = Artifact(
        id="art-terminal-facts",
        run=f"run-{run_id}",
        kind="facts",
        path=str(facts_path.relative_to(run_dir)),
        sha256=hashlib.sha256(facts_path.read_bytes()).hexdigest(),
        producer=attempt.id,
    )
    step_artifact = Artifact(
        id="art-terminal-step",
        run=f"run-{run_id}",
        kind="step",
        path=str(step_path.relative_to(run_dir)),
        sha256=hashlib.sha256(step_path.read_bytes()).hexdigest(),
        producer=attempt.id,
    )
    validation = ValidationResult(
        id="vr-terminal",
        check="chk-release",
        severity="hard",
        status="pass",
        run=f"run-{run_id}",
        state_version="ver-0000",
        producer=attempt.id,
        expected={"solid_count": 1},
        measured={"solid_count": 1, "volume_mm3": 10.0},
        evidence=[
            ArtifactEvidenceRef(
                artifact=facts_artifact.id,
                artifact_kind="facts",
                sha256=facts_artifact.sha256,
                run=f"run-{run_id}",
                generation="ver-0000",
                producer=attempt.id,
            ),
            ArtifactEvidenceRef(
                artifact=step_artifact.id,
                artifact_kind="step",
                sha256=step_artifact.sha256,
                run=f"run-{run_id}",
                generation="ver-0000",
                producer=attempt.id,
            ),
        ],
    )
    run = DesignRun(
        id=f"run-{run_id}",
        project="prj-terminal",
        result="success",
        artifacts=[facts_artifact.id, step_artifact.id],
        validation_results=[validation.id],
        final_version="ver-0000",
    )
    state.save_many([attempt, facts_artifact, step_artifact, validation, run])
    evidence_commit = state.commit(
        "run passed with measured evidence",
        [run.id, attempt.id, facts_artifact.id, step_artifact.id, validation.id],
        author={"kind": "controller", "run": run.id},
    )
    assert evidence_commit.id == run.final_version

    built_package = build_run_package(
        RunDir(run_dir),
        run,
        state,
        required_kinds=set(),
        evidence_generation=evidence_commit.id,
    )
    assert built_package == package_path
    package_artifact = Artifact(
        id="art-terminal-package",
        run=run.id,
        kind="package_zip",
        path="artifacts/package.zip",
        sha256=hashlib.sha256(package_path.read_bytes()).hexdigest(),
        producer="controller",
    )
    final_generation = state.next_version_id()
    run = run.model_copy(
        update={
            "artifacts": [*run.artifacts, package_artifact.id],
            "final_version": final_generation,
        }
    )
    state.save_many([package_artifact, run])
    final_commit = state.commit(
        "run complete",
        [run.id, package_artifact.id],
        author={"kind": "controller", "run": run.id},
    )
    assert final_commit.id == final_generation
    terminal_entities = state.verify_generation(final_generation)
    mislabeled_entities = [
        entity.model_copy(update={"kind": "other"})
        if isinstance(entity, Artifact) and entity.id == facts_artifact.id
        else entity
        for entity in terminal_entities
    ]
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    with pytest.raises(ValueError, match="validation artifact ownership"):
        main._reconcile_terminal_generation(
            run_id, run_dir, final_generation, mislabeled_entities
        )

    state.save(Transform(id="xf-terminal-orphan", translation_mm=(9.0, 0.0, 0.0)))
    orphan = state.commit(
        "orphan complete generation after terminal ownership",
        ["xf-terminal-orphan"],
        author={"kind": "test"},
    )
    assert orphan.id != final_generation

    store.put(
        run_id,
        {
            "id": run_id,
            "example": "electronics_enclosure",
            "intake_kind": "brief",
            "status": "running",
            "run_dir": str(run_dir),
        },
    )
    monkeypatch.setenv("LATTICE_API_SYNC", "1")

    from agent_orchestrator import DesignRunController

    def forbidden_resume(*args, **kwargs):
        raise AssertionError("a terminal immutable generation must not rerun")

    monkeypatch.setattr(
        DesignRunController,
        "resume_from_checkpoint",
        forbidden_resume,
    )

    with TestClient(main.app) as client:
        recovered = client.get(f"/runs/{run_id}").json()
        assert recovered["status"] == "finished"
        assert recovered["passed"] is True
        assert recovered["generation"] == final_generation
        _assert_public_run_omits_private_state(recovered)

    persisted = JobStore(store.path).get(run_id)
    assert persisted["status"] == "finished"
    assert persisted["package"] == str(package_path)
