from design_state import DesignBrief, Mate

from agent_orchestrator.controller import DesignRunController, RunState
from agent_orchestrator.enclosure_intake import (
    materialize_catalog_pcb_reference,
    plan_enclosure_state,
)


def _enclosure_state(run_root, *, lid_offset_mm: float = 0.0):
    brief = DesignBrief(
        id="brf-interference-e2e",
        project="prj-interference-e2e",
        text="Electronics enclosure used to verify the assembly release gate",
    )
    entities, stacks = plan_enclosure_state(
        brief,
        reference_components={"cmp-pcb"},
    )
    entities.append(
        materialize_catalog_pcb_reference(
            entities,
            run_root,
            artifact_id="inp-interference-e2e-catalog-pcb",
        )
    )
    if lid_offset_mm:
        entities = [
            entity.model_copy(update={"params": {"offset_mm": lid_offset_mm}})
            if isinstance(entity, Mate) and entity.id == "mate-lid-to-base"
            else entity
            for entity in entities
        ]
    return entities, stacks


def _execute(tmp_path, *, lid_offset_mm: float = 0.0):
    entities, stacks = _enclosure_state(
        tmp_path,
        lid_offset_mm=lid_offset_mm,
    )
    return DesignRunController(
        run_id=("run-interference-overlap" if lid_offset_mm else "run-interference-clear"),
        project_id="prj-interference-e2e",
        entities=entities,
        out_dir=tmp_path,
        joint_stacks=stacks,
    ).execute()


def test_real_overlapping_solids_block_release_through_controller(tmp_path):
    # The normal lid origin is above the base. Moving the lid mate 12 mm down
    # places the real generated plate inside the real generated enclosure wall.
    result = _execute(tmp_path, lid_offset_mm=-12.0)

    interference = [item for item in result.results if item.check == "chk-interference"]
    assert result.state == RunState.FAILED
    assert result.passed is False
    assert interference
    assert any(
        item.status == "fail" and item.severity == "hard" and item.measured["common_volume_mm3"] > 0
        for item in interference
    )


def test_clear_solids_and_catalog_reference_pass(tmp_path):
    result = _execute(tmp_path)

    interference = [item for item in result.results if item.check == "chk-interference"]
    omitted = [item for item in result.results if item.check == "chk-interference-not-evaluable"]
    assert result.state == RunState.PACKAGED
    assert result.passed is True
    assert interference
    assert all(item.status == "pass" for item in interference)
    assert omitted == []
