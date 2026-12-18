"""CP-01 north-star evidence: a real controller run publishes immutable,
restorable, parent-linked generations as part of its actual commit flow.

This is the connected-flow counterpart to design-state's unit tests for
generations — it proves the substrate is exercised by the enclosure
brief -> controller -> packaged pipeline, not only in isolation.
"""

from design_state import DesignBrief
from design_state.store import StateStore

from agent_orchestrator.controller import DesignRunController, RunState
from agent_orchestrator.enclosure_intake import (
    materialize_catalog_pcb_reference,
    plan_enclosure_state,
)


def _run(tmp_path):
    brief = DesignBrief(
        id="brf-gen-01",
        project="prj-gen-01",
        text="Electronics enclosure for generic 60x40mm PCB",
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
            tmp_path,
            artifact_id="inp-generation-e2e-catalog-pcb",
        )
    )
    result = DesignRunController(
        run_id="run-gen-e2e-01",
        project_id=brief.project,
        entities=entities,
        out_dir=tmp_path.resolve(),
        joint_stacks=stacks,
    ).execute()
    return result


def test_real_run_publishes_restorable_parent_linked_generations(tmp_path):
    result = _run(tmp_path)
    assert result.passed is True
    assert result.state == RunState.PACKAGED

    store = StateStore(result.run_dir / "state")
    gens = store.generations()
    # The controller commits input state then final state -> at least two
    # generations, each an immutable published snapshot.
    assert len(gens) >= 2

    # Parent linkage forms an unbroken chain rooted at a parentless generation.
    manifests = [store.generation_manifest(g) for g in gens]
    assert manifests[0]["parent"] is None
    for child, parent in zip(manifests[1:], gens[:-1]):
        assert child["parent"] == parent

    # The latest complete generation is selectable (resume contract) and its
    # snapshot restores the full committed design state, including the project.
    latest = store.latest_generation()
    assert latest is not None
    assert latest["version"] == gens[-1]
    restored = store.restore_generation(latest["version"])
    assert any(e.id == "prj-gen-01" for e in restored)
    assert any(e.id == "spec-enc-base" for e in restored)


def test_generation_snapshot_is_immutable_against_later_head_writes(tmp_path):
    result = _run(tmp_path)
    store = StateStore(result.run_dir / "state")
    first_gen = store.generations()[0]
    before = {e.id for e in store.restore_generation(first_gen)}

    # Mutate the live head after the run; the earliest snapshot is unchanged.
    from design_state import Transform

    store.save(Transform(id="xf-intruder", translation_mm=(1.0, 2.0, 3.0)))
    after = {e.id for e in store.restore_generation(first_gen)}
    assert after == before
    assert "xf-intruder" not in after
