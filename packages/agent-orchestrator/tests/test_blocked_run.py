from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from agent_orchestrator import controller as controller_mod
from bom import graph_bom
from validator import checks_fasteners


@dataclass
class _Link:
    component: str


@dataclass
class _Geometry:
    kind: str = "none"


@dataclass
class _Component:
    id: str
    kind: str = "part"
    frame: str | None = None
    geometry: _Geometry = field(default_factory=_Geometry)


@dataclass
class _PartSpec:
    id: str
    component: str


@dataclass
class _Mate:
    id: str
    a: _Link
    b: _Link


@dataclass
class _DesignRun:
    id: str
    project: str
    trigger: dict
    stages: list = field(default_factory=list)
    artifacts: list = field(default_factory=list)
    validation_results: list = field(default_factory=list)
    result: str | None = None
    final_version: str | None = None


@dataclass
class _StageRecord:
    stage: object
    status: str


class _RunDir:
    def __init__(self, out_dir: str | Path):
        self.root = Path(out_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.state = self.root / "state"
        self.state.mkdir(exist_ok=True)
        self.events_file = self.root / "events.jsonl"
        self.attempts = self.root / "attempts"
        self.attempts.mkdir(exist_ok=True)
        self.artifacts = self.root / "artifacts"
        self.artifacts.mkdir(exist_ok=True)

    def attempt(self, component: str, attempt_n: int) -> Path:
        path = self.attempts / component / str(attempt_n)
        path.mkdir(parents=True, exist_ok=True)
        return path


class _StateStore:
    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self._head = None

    def save(self, _obj) -> None:
        pass

    def commit(self, _message: str, _ids: list[str], author: dict | None = None):
        number = 0 if self._head is None else int(self._head.id.split("-")[1]) + 1
        self._head = type("Version", (), {"id": f"ver-{number:04d}"})()
        return self._head

    def head(self):
        return self._head


class _DependencyGraph:
    def __init__(self, _entities):
        pass

    def has_dirty_upstream(self, _component: str, _seen: set[str]) -> bool:
        return False


def test_blocked_run_stops_in_failed_state(monkeypatch, tmp_path):
    monkeypatch.setattr(controller_mod, "Component", _Component)
    monkeypatch.setattr(controller_mod, "PartSpec", _PartSpec)
    monkeypatch.setattr(controller_mod, "Mate", _Mate)
    monkeypatch.setattr(controller_mod, "DesignRun", _DesignRun)
    monkeypatch.setattr(controller_mod, "StageRecord", _StageRecord)
    monkeypatch.setattr(controller_mod, "RunDir", _RunDir)
    monkeypatch.setattr(controller_mod, "StateStore", _StateStore)
    monkeypatch.setattr(controller_mod, "DependencyGraph", _DependencyGraph)
    monkeypatch.setattr(
        controller_mod,
        "solve_assembly",
        lambda mates, interfaces, root_component: {root_component: object()},
    )
    monkeypatch.setattr(controller_mod, "run_suite", lambda *args, **kwargs: [])
    monkeypatch.setattr(graph_bom, "build_bom_from_state", lambda _entities: [])
    monkeypatch.setattr(checks_fasteners, "chk_bom_vs_used", lambda ctx, bom_items: [])
    monkeypatch.setattr(
        controller_mod.DesignRunController, "_part_loop", lambda self, spec: (False, [], {})
    )
    monkeypatch.setattr(
        controller_mod.DesignRunController,
        "_finalize",
        lambda self, results, poses, report_only=False: None,
    )

    entities = [
        _Component(id="comp-root"),
        _Component(id="comp-child"),
        _PartSpec(id="part-root", component="comp-root"),
        _Mate(id="mate-1", a=_Link(component="comp-root"), b=_Link(component="comp-child")),
    ]

    ctrl = controller_mod.DesignRunController(
        run_id="run-blocked",
        project_id="proj-blocked",
        entities=entities,
        out_dir=tmp_path,
    )

    result = ctrl.execute()

    assert result.state == controller_mod.RunState.FAILED
    assert result.run.result == "failed"
    assert not result.passed
    assert [stage.stage for stage in result.run.stages] == [
        controller_mod.RunState.REQUIREMENTS_PARSED,
        controller_mod.RunState.COMPONENTS_RESOLVED,
        controller_mod.RunState.ASSEMBLY_PLANNED,
        controller_mod.RunState.VALIDATED,
    ]
    assert result.run.stages[-1].stage == controller_mod.RunState.VALIDATED
