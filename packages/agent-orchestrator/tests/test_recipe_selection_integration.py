"""Connected proof for flag-gated recipe retrieval and learning telemetry."""

from __future__ import annotations

import json

from design_state import DesignBrief, DesignRun, StateStore
from recipe_library import RecipeFeatureConfig, hand_authored_fixtures
from recipe_library.learning import get_recipe_stats

from agent_orchestrator.controller import DesignRunController, RunState
from agent_orchestrator.enclosure_intake import (
    materialize_catalog_pcb_reference,
    plan_enclosure_state,
)
from agent_orchestrator.recipe_selection import OrchestratorConfig


class _BundledFixtureStore:
    """Expose bundled metadata as admitted without persisting or executing source."""

    def __init__(self) -> None:
        self.list_calls = 0

    def list(self):
        self.list_calls += 1
        return tuple(
            recipe.model_copy(update={"admission_status": "admitted"})
            for recipe in hand_authored_fixtures()
        )


def _enclosure_state(run_root):
    brief = DesignBrief(
        id="brf-recipe-integration",
        project="prj-recipe-integration",
        text="Electronics enclosure for a generic 60x40 mm PCB",
        params={
            "pcb_x_mm": 60.0,
            "pcb_y_mm": 40.0,
            "pcb_thickness_mm": 1.6,
            "pcb_hole_pitch_x_mm": 50.0,
            "pcb_hole_pitch_y_mm": 32.0,
            "floor_thickness_mm": 2.0,
            "wall_thickness_mm": 2.0,
            "enclosure_height_mm": 20.0,
            "inner_clearance_mm": 12.0,
            "standoff_height_mm": 5.0,
            "standoff_od_mm": 7.0,
            "lid_thickness_mm": 2.0,
            "corner_inset_mm": 12.0,
            "fillet_mm": 3.0,
        },
    )
    entities, stacks = plan_enclosure_state(
        brief,
        reference_components={"cmp-pcb"},
    )
    entities.append(
        materialize_catalog_pcb_reference(
            entities,
            run_root,
            artifact_id="inp-recipe-integration-catalog-pcb",
        )
    )
    return brief, entities, stacks


def _run(tmp_path, config: OrchestratorConfig):
    run_root = tmp_path / "run"
    brief, entities, stacks = _enclosure_state(run_root)
    return DesignRunController(
        run_id="run-recipe-integration",
        project_id=brief.project,
        entities=entities,
        out_dir=run_root,
        joint_stacks=stacks,
        config=config,
    ).execute()


def test_enabled_retrieval_records_candidate_and_writes_learning_row(
    tmp_path,
    monkeypatch,
) -> None:
    learning_db = tmp_path / "learning.sqlite3"
    monkeypatch.setenv("LATTICE_RECIPES_DB_PATH", str(learning_db))
    store = _BundledFixtureStore()
    config = OrchestratorConfig(
        recipe_feature=RecipeFeatureConfig(enabled=True),
        recipe_store=store,
    )

    result = _run(tmp_path, config)

    assert result.state == RunState.PACKAGED
    assert store.list_calls == 1
    persisted_run = next(
        entity
        for entity in StateStore(result.run_dir / "state").all_entities()
        if isinstance(entity, DesignRun) and entity.id == result.run.id
    )
    assert persisted_run.trigger["recipe_id"] == "rcp-local-box"
    assert json.loads(persisted_run.trigger["recipe_candidate"]) == {
        "compatibility_score": 1300,
        "measured_pass_count": 0,
        "part_spec_id": "spec-enc-base",
        "recipe_id": "rcp-local-box",
    }
    # This used to assert that a bare success boolean produced
    # ``verified_pass_rate: 1.0``.  That WAS the defect: a caller-supplied
    # boolean could manufacture a "verified" statistic with no verification
    # report behind it, and recipe selection then ranked on that number.  With
    # recipe composition now the main reliability path, a self-certifying
    # statistic would let unverified recipes win selection and propagate.
    # ``record_run_result`` now demands proof-bound verification evidence and
    # fails closed on a boolean, so no row is written at all.
    #
    # Asserting the absence is the point: it pins the safety property rather
    # than the hole.  This call site cannot yet supply a real report, and until
    # it can, refusing to record is the only honest outcome.
    assert get_recipe_stats("rcp-local-box") is None

    # The refusal must also be legible.  A silently missing statistic reads as
    # "no runs happened", which is the opposite of "we declined to certify these
    # runs", so the controller emits the reason into the run events.
    events = [
        json.loads(line)
        for line in (result.run_dir / "events.jsonl").read_text().splitlines()
        if line.strip()
    ]
    refusals = [event for event in events if event["kind"] == "recipe_result_not_recorded"]
    assert refusals, "a refused learning write must be visible in the run events"
    assert refusals[0]["recipe_id"] == "rcp-local-box"


def test_disabled_flag_never_reads_store_or_writes_learning_row(
    tmp_path,
    monkeypatch,
) -> None:
    learning_db = tmp_path / "learning.sqlite3"
    monkeypatch.setenv("LATTICE_RECIPES_DB_PATH", str(learning_db))
    store = _BundledFixtureStore()
    config = OrchestratorConfig(recipe_store=store)

    result = _run(tmp_path, config)

    assert result.state == RunState.PACKAGED
    assert store.list_calls == 0
    assert "recipe_id" not in result.run.trigger
    assert "recipe_candidate" not in result.run.trigger
    assert not learning_db.exists()
    assert get_recipe_stats("rcp-local-box") is None
