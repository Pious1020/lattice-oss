"""Legacy resume diagnostics must never authorize mutable-tail reuse."""

import json
from pathlib import Path

from agent_orchestrator.resume import analyze_run, plan_resume
from design_state import Component, DesignRun, PartSpec, RunCheckpoint, StateStore


def test_empty_analysis_does_not_create_state(tmp_path: Path):
    result = analyze_run(tmp_path)

    assert result["resumable"] is False
    assert result["checkpoint_candidate"] is False
    assert not (tmp_path / "state").exists()


def test_events_attempt_folders_and_parseable_facts_never_authorize_skip(tmp_path: Path):
    (tmp_path / "events.jsonl").write_text(
        json.dumps({"kind": "stage", "state": "CAD_EXECUTED"}) + "\n",
        encoding="utf-8",
    )
    attempt = tmp_path / "attempts" / "cmp-unsafe" / "attempt-1"
    attempt.mkdir(parents=True)
    (attempt / "facts.json").write_text("{}", encoding="utf-8")
    entities = {
        "spec-unsafe": {
            "id": "spec-unsafe",
            "type": "part_spec",
            "component": "cmp-unsafe",
        }
    }

    analysis = analyze_run(tmp_path)
    plan = plan_resume(tmp_path, entities)

    assert analysis["checkpoint_candidate"] is False
    assert plan["skip"] == []
    assert plan["rerun"] == ["spec-unsafe"]


def test_immutable_checkpoint_is_only_a_candidate_for_controller_verification(tmp_path: Path):
    state = StateStore(tmp_path / "state")
    component = Component(id="cmp-safe", name="safe", kind="generated")
    spec = PartSpec(
        id="spec-safe",
        component=component.id,
        description="safe part",
        must_satisfy_interfaces=[],
        process="FDM",
    )
    checkpoint = RunCheckpoint(
        phase="input_seeded",
        generation="ver-0000",
        ordinal=0,
        part_spec_order=[spec.id],
        completed_part_specs=[],
        completed_attempts={},
        validation_results=[],
        next_part_spec=spec.id,
        next_validation_index=0,
    )
    run = DesignRun(
        id="run-safe-candidate",
        project="prj-safe-candidate",
        checkpoint=checkpoint,
    )
    state.save_many([component, spec, run])
    committed = state.commit("input checkpoint", [component.id, spec.id, run.id])
    assert committed.id == checkpoint.generation

    analysis = analyze_run(tmp_path)
    plan = plan_resume(
        tmp_path,
        {spec.id: spec.model_dump(mode="json")},
    )

    assert analysis["checkpoint_candidate"] is True
    assert analysis["resumable"] is False
    assert analysis["generation"] == checkpoint.generation
    assert plan["skip"] == []
    assert plan["rerun"] == [spec.id]
