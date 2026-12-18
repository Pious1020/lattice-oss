from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

from agent_orchestrator import controller as controller_mod


@dataclass
class FakeStageRecord:
    stage: object
    status: str


class FakeDesignRun:
    def __init__(self, id: str, project: str, trigger: dict):
        self.id = id
        self.project = project
        self.trigger = trigger
        self.stages = []
        self.artifacts = []
        self.validation_results = []
        self.result = None
        self.final_version = None
        self.checkpoint = None
        self.resume_count = 0
        self.resumed_from_generation = None
        self.totals = {"cost_usd": 0.0}


class FakeStore:
    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.saved = []
        self.commits = []
        self._head = None

    def save(self, obj):
        self.saved.append(obj)

    def commit(self, message, ids, author):
        self.commits.append((message, list(ids), author))
        number = 0 if self._head is None else int(self._head.id.split("-")[1]) + 1
        self._head = SimpleNamespace(id=f"ver-{number:04d}")
        return self._head

    def head(self):
        return self._head


class FakeRunDir:
    def __init__(self, out_dir: str | Path):
        self.root = Path(out_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.state = self.root / "state"
        self.state.mkdir(exist_ok=True)
        self.events_file = self.root / "events.jsonl"
        self.events_file.touch()
        self.artifacts = self.root / "artifacts"
        self.artifacts.mkdir(exist_ok=True)

    def attempt(self, component: str, attempt_n: int) -> Path:
        path = self.root / "attempts" / component / str(attempt_n)
        path.mkdir(parents=True, exist_ok=True)
        return path


class FakeDependencyGraph:
    def __init__(self, entities):
        self.entities = entities

    def has_dirty_upstream(self, component, seen):
        return False


class FakeCheckContext:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


@dataclass
class FakePartSpec:
    id: str
    component: str


@dataclass
class FakeComponent:
    id: str
    kind: str = "part"


@dataclass
class FakeMateSide:
    component: str


@dataclass
class FakeMate:
    id: str
    a: FakeMateSide
    b: FakeMateSide


@pytest.mark.parametrize("value", [0, 601, -1, True, 1.5, "60"])
def test_controller_rejects_unbounded_cad_timeout(tmp_path, value):
    with pytest.raises(ValueError, match="cad_timeout_s"):
        controller_mod.DesignRunController(
            run_id="run-timeout-contract",
            project_id="prj-timeout-contract",
            entities=[],
            out_dir=tmp_path,
            cad_timeout_s=value,
        )


def test_controller_accepts_explicit_bounded_cad_timeout(tmp_path):
    controller = controller_mod.DesignRunController(
        run_id="run-timeout-contract",
        project_id="prj-timeout-contract",
        entities=[],
        out_dir=tmp_path,
        cad_timeout_s=180,
    )

    assert controller.cad_timeout_s == 180


def test_controller_keeps_the_product_cad_timeout_at_sixty_seconds(tmp_path):
    controller = controller_mod.DesignRunController(
        run_id="run-timeout-default",
        project_id="prj-timeout-default",
        entities=[],
        out_dir=tmp_path,
    )

    assert controller.cad_timeout_s == 60


def _patch_controller(monkeypatch, tmp_path, part_loop_result):
    monkeypatch.setattr(controller_mod, "DesignRun", FakeDesignRun)
    monkeypatch.setattr(controller_mod, "StageRecord", FakeStageRecord)
    monkeypatch.setattr(controller_mod, "StateStore", FakeStore)
    monkeypatch.setattr(controller_mod, "RunDir", FakeRunDir)
    monkeypatch.setattr(controller_mod, "DependencyGraph", FakeDependencyGraph)
    monkeypatch.setattr(controller_mod, "CheckContext", FakeCheckContext)
    monkeypatch.setattr(controller_mod, "PartSpec", FakePartSpec)
    monkeypatch.setattr(controller_mod, "Component", FakeComponent)
    monkeypatch.setattr(controller_mod, "Mate", FakeMate)
    monkeypatch.setattr(controller_mod, "Interface", FakeComponent)
    monkeypatch.setattr(
        controller_mod,
        "solve_assembly",
        lambda mates, interfaces, root_component: {
            root_component: SimpleNamespace(t=(0.0, 0.0, 0.0), q=(1.0, 0.0, 0.0, 0.0))
        },
    )
    monkeypatch.setattr(controller_mod, "run_suite", lambda *args, **kwargs: [])
    monkeypatch.setattr(controller_mod, "hard_failures", lambda results: [])
    monkeypatch.setattr(controller_mod, "summarize", lambda results: {"count": len(results)})
    monkeypatch.setitem(sys.modules, "bom.graph_bom", SimpleNamespace(build_bom_from_state=lambda entities: []))
    monkeypatch.setitem(
        sys.modules,
        "validator.checks_fasteners",
        SimpleNamespace(chk_bom_vs_used=lambda ctx, items: []),
    )

    calls = []

    def fake_finalize(self, results, poses, report_only=False):
        calls.append(
            {
                "report_only": report_only,
                "results": list(results),
                "poses": dict(poses),
            }
        )
        return None

    def fake_package(self, evidence_generation):
        calls.append({"package_generation": evidence_generation})
        return self.rundir.root / "package.zip"

    monkeypatch.setattr(controller_mod.DesignRunController, "_persist_solved_transforms", lambda self, poses: None)
    monkeypatch.setattr(controller_mod.DesignRunController, "_finalize", fake_finalize)
    monkeypatch.setattr(controller_mod.DesignRunController, "_build_package", fake_package)

    entities = [
        FakePartSpec(id="ps-1", component="part-1"),
        FakeMate(id="mt-1", a=FakeMateSide(component="part-1"), b=FakeMateSide(component="part-2")),
    ]
    controller = controller_mod.DesignRunController(
        run_id="run-1",
        project_id="proj-1",
        entities=entities,
        out_dir=tmp_path,
    )

    def fake_part_loop(spec):
        controller._stage(controller_mod.RunState.CAD_IR_CREATED, part=spec.component, attempt=1, ir_hash="hash-1", faulted=False)
        controller._stage(controller_mod.RunState.CAD_GENERATED, part=spec.component, attempt=1)
        controller._stage(controller_mod.RunState.CAD_EXECUTED, part=spec.component, attempt=1, status="ok")
        return part_loop_result, [], {}

    monkeypatch.setattr(controller, "_part_loop", fake_part_loop)

    def fake_publish_checkpoint(**kwargs):
        generation = controller._next_generation_id(controller.store)
        ordinal = controller.run.checkpoint.ordinal + 1 if controller.run.checkpoint else 0
        checkpoint = SimpleNamespace(
            generation=generation,
            ordinal=ordinal,
            phase=kwargs["phase"],
            completed_part_specs=list(kwargs["completed_attempts"]),
        )
        controller.run.checkpoint = checkpoint
        controller.store.commit(
            f"controller checkpoint: {checkpoint.phase}",
            [controller.run.id],
            author={"kind": "controller", "run": controller.run.id},
        )
        return checkpoint

    monkeypatch.setattr(controller, "_publish_checkpoint", fake_publish_checkpoint)
    monkeypatch.setattr(
        controller,
        "_latest_attempt_for_spec",
        lambda spec: SimpleNamespace(id=f"att-{spec.id}"),
    )
    return controller, calls


def test_execute_records_success_state_sequence(monkeypatch, tmp_path):
    controller, finalize_calls = _patch_controller(monkeypatch, tmp_path, True)

    result = controller.execute()

    assert result.state == controller_mod.RunState.PACKAGED
    assert result.passed is True
    assert controller.run.result == "success"
    assert [stage.stage for stage in controller.run.stages] == [
        controller_mod.RunState.REQUIREMENTS_PARSED,
        controller_mod.RunState.COMPONENTS_RESOLVED,
        controller_mod.RunState.ASSEMBLY_PLANNED,
        controller_mod.RunState.CAD_IR_CREATED,
        controller_mod.RunState.CAD_GENERATED,
        controller_mod.RunState.CAD_EXECUTED,
        controller_mod.RunState.VALIDATED,
        controller_mod.RunState.PASSED,
        controller_mod.RunState.PACKAGED,
    ]
    assert len(finalize_calls) == 2
    assert finalize_calls[0]["report_only"] is False
    assert finalize_calls[0]["results"] == []
    assert list(finalize_calls[0]["poses"]) == ["part-1"]
    assert finalize_calls[1] == {"package_generation": "ver-0002"}
    assert result.package_path == tmp_path / "package.zip"


def test_execute_records_failure_state_sequence_without_packaging(monkeypatch, tmp_path):
    controller, finalize_calls = _patch_controller(monkeypatch, tmp_path, False)

    result = controller.execute()

    assert result.state == controller_mod.RunState.FAILED
    assert result.passed is False
    assert controller.run.result == "failed"
    assert [stage.stage for stage in controller.run.stages] == [
        controller_mod.RunState.REQUIREMENTS_PARSED,
        controller_mod.RunState.COMPONENTS_RESOLVED,
        controller_mod.RunState.ASSEMBLY_PLANNED,
        controller_mod.RunState.CAD_IR_CREATED,
        controller_mod.RunState.CAD_GENERATED,
        controller_mod.RunState.CAD_EXECUTED,
        controller_mod.RunState.VALIDATED,
    ]
    assert len(finalize_calls) == 1
    assert finalize_calls[0]["report_only"] is True
    assert finalize_calls[0]["results"] == []
    assert list(finalize_calls[0]["poses"]) == ["part-1"]
    assert result.package_path is None
