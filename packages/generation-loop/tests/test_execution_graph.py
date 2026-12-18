from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
from pathlib import Path

import pytest
from generation_loop import (
    CancellationToken,
    EngineeringCacheValidator,
    EngineeringExecutionGraph,
    EngineeringNodeSpec,
    EngineeringNodeStatus,
    ExecutionCancelled,
    ExecutionGraphError,
)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _node(
    node_id: str,
    *,
    dependencies: tuple[str, ...] = (),
    inputs: dict | None = None,
    tool_hash: str | None = None,
    policy_hash: str | None = None,
    prompt_hash: str | None = None,
    plugin_hash: str | None = None,
) -> EngineeringNodeSpec:
    return EngineeringNodeSpec(
        node_id=node_id,
        dependencies=dependencies,
        inputs=inputs or {},
        tool_hash=tool_hash or _hash("tool-v1"),
        policy_hash=policy_hash or _hash("policy-v1"),
        prompt_hash=prompt_hash or _hash("prompt-v1"),
        plugin_hash=plugin_hash or _hash("plugin-v1"),
    )


class MemoryCheckpointStore:
    def __init__(self, payload: bytes | None = None) -> None:
        self.payload = payload
        self.loaded_paths: list[Path] = []
        self.saved_paths: list[Path] = []

    def load_checkpoint(self, *, checkpoint_path: Path) -> bytes | None:
        self.loaded_paths.append(checkpoint_path)
        return self.payload

    def save_checkpoint(self, *, checkpoint_path: Path, payload: bytes) -> None:
        assert type(payload) is bytes
        self.saved_paths.append(checkpoint_path)
        self.payload = payload

    def document(self) -> dict:
        assert self.payload is not None
        return json.loads(self.payload.decode("utf-8"))


class DeterministicExecutor:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def execute(
        self,
        node,
        *,
        dependency_results,
        scratch_dir,
        cancellation,
    ):
        del scratch_dir
        cancellation.raise_if_requested()
        with self._lock:
            self.calls.append(node.node_id)
        return json.dumps(
            {
                "specification_hash": node.specification_hash,
                "dependencies": {
                    node_id: result.output_hash
                    for node_id, result in sorted(dependency_results.items())
                },
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")


class OverlapExecutor:
    def __init__(self) -> None:
        self.barrier = threading.Barrier(2, timeout=5)
        self.scratch_dirs: dict[str, Path] = {}
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def execute(
        self,
        node,
        *,
        dependency_results,
        scratch_dir,
        cancellation,
    ):
        assert dependency_results == {}
        with self._lock:
            self.scratch_dirs[node.node_id] = scratch_dir
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            (scratch_dir / "owner.txt").write_text(node.node_id, encoding="utf-8")
            self.barrier.wait()
            cancellation.raise_if_requested()
            return node.node_id.encode("utf-8")
        finally:
            with self._lock:
                self.active -= 1


def test_independent_nodes_really_overlap_in_isolated_scratch_directories(tmp_path):
    executor = OverlapExecutor()
    result = EngineeringExecutionGraph(
        tmp_path,
        executor,
        max_workers=2,
    ).run((_node("part-a"), _node("part-b")))

    assert result.status == EngineeringNodeStatus.PASS
    assert executor.max_active == 2
    assert set(executor.scratch_dirs) == {"part-a", "part-b"}
    first = executor.scratch_dirs["part-a"]
    second = executor.scratch_dirs["part-b"]
    assert first != second
    assert first.parent == second.parent
    assert (first / "owner.txt").read_text(encoding="utf-8") == "part-a"
    assert (second / "owner.txt").read_text(encoding="utf-8") == "part-b"


def test_graph_and_result_hashes_do_not_depend_on_input_order(tmp_path):
    first_nodes = (
        _node("left", inputs={"z": [2, 3], "a": 1}),
        _node("right"),
        _node("join", dependencies=("right", "left")),
    )
    second_nodes = (
        _node("join", dependencies=("left", "right")),
        _node("right"),
        _node("left", inputs={"a": 1, "z": [2, 3]}),
    )

    first = EngineeringExecutionGraph(
        tmp_path / "first",
        DeterministicExecutor(),
        max_workers=2,
    ).run(first_nodes)
    second = EngineeringExecutionGraph(
        tmp_path / "second",
        DeterministicExecutor(),
        max_workers=2,
    ).run(second_nodes)

    assert first.graph_hash == second.graph_hash
    assert first.root_hash == second.root_hash
    assert {node_id: result.result_hash for node_id, result in first.results_by_node.items()} == {
        node_id: result.result_hash for node_id, result in second.results_by_node.items()
    }


def test_injected_checkpoint_store_preserves_independent_node_determinism(tmp_path):
    nodes = (
        _node("left", inputs={"length": 10}),
        _node("right", inputs={"length": 20}),
        _node("join", dependencies=("right", "left")),
    )
    first_store = MemoryCheckpointStore()
    second_store = MemoryCheckpointStore()
    first_executor = DeterministicExecutor()
    second_executor = DeterministicExecutor()

    first = EngineeringExecutionGraph(
        tmp_path / "first",
        first_executor,
        max_workers=2,
        checkpoint_store=first_store,
    ).run(nodes)
    second = EngineeringExecutionGraph(
        tmp_path / "second",
        second_executor,
        max_workers=2,
        checkpoint_store=second_store,
    ).run(tuple(reversed(nodes)))

    assert first.root_hash == second.root_hash
    assert first.graph_hash == second.graph_hash
    assert set(first_executor.calls) == {"left", "right", "join"}
    assert set(second_executor.calls) == {"left", "right", "join"}
    assert first_store.document()["last_run"]["root_hash"] == first.root_hash
    assert second_store.document()["last_run"]["root_hash"] == second.root_hash
    assert not first.checkpoint_path.exists()
    assert not second.checkpoint_path.exists()


def test_changed_node_reuses_independent_branch_and_invalidates_descendants(tmp_path):
    executor = DeterministicExecutor()
    graph = EngineeringExecutionGraph(tmp_path, executor, max_workers=2)
    original = (
        _node("left"),
        _node("right"),
        _node("join", dependencies=("left", "right")),
    )
    graph.run(original)
    executor.calls.clear()

    changed = (
        _node("left", prompt_hash=_hash("prompt-v2")),
        _node("right"),
        _node("join", dependencies=("left", "right")),
    )
    result = graph.run(changed)

    assert set(executor.calls) == {"left", "join"}
    assert result.executed_nodes == ("join", "left")
    assert result.reused_nodes == ("right",)


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("tool_hash", _hash("tool-v2")),
        ("policy_hash", _hash("policy-v2")),
        ("prompt_hash", _hash("prompt-v2")),
        ("plugin_hash", _hash("plugin-v2")),
    ],
)
def test_each_governed_implementation_hash_participates_in_cache_key(
    field,
    replacement,
    tmp_path,
):
    executor = DeterministicExecutor()
    graph = EngineeringExecutionGraph(tmp_path, executor, max_workers=1)
    original = graph.run((_node("calculation"),)).result_for("calculation")
    executor.calls.clear()

    changed = graph.run((_node("calculation", **{field: replacement}),)).result_for("calculation")

    assert executor.calls == ["calculation"]
    assert not changed.reused
    assert changed.cache_key != original.cache_key


class RecordingCacheValidator:
    def __init__(
        self,
        *,
        accepted: bool = True,
        error: Exception | None = None,
    ) -> None:
        self.accepted = accepted
        self.error = error
        self.calls: list[tuple[str, bytes, dict[str, bytes], CancellationToken]] = []

    def validate_cached_output(
        self,
        node,
        *,
        output,
        dependency_results,
        cancellation,
    ):
        self.calls.append(
            (
                node.node_id,
                output,
                {
                    dependency: result.output
                    for dependency, result in dependency_results.items()
                },
                cancellation,
            )
        )
        if self.error is not None:
            raise self.error
        return self.accepted


def test_cache_validator_accepts_semantically_valid_outputs_for_reuse(tmp_path):
    executor = DeterministicExecutor()
    validator: EngineeringCacheValidator = RecordingCacheValidator()
    graph = EngineeringExecutionGraph(
        tmp_path,
        executor,
        max_workers=1,
        cache_validator=validator,
    )
    nodes = (
        _node("source"),
        _node("dependent", dependencies=("source",)),
    )
    first = graph.run(nodes)
    executor.calls.clear()

    second = graph.run(nodes)

    assert executor.calls == []
    assert second.reused_nodes == ("dependent", "source")
    assert [
        (node_id, output, dependencies)
        for node_id, output, dependencies, _cancellation in validator.calls
    ] == [
        ("source", first.result_for("source").output, {}),
        (
            "dependent",
            first.result_for("dependent").output,
            {"source": first.result_for("source").output},
        ),
    ]
    assert all(
        cancellation is validator.calls[0][3]
        for *_call, cancellation in validator.calls
    )


def test_cache_validator_rejects_coherently_forged_output_and_executes_live(tmp_path):
    store = MemoryCheckpointStore()
    original = EngineeringExecutionGraph(
        tmp_path,
        DeterministicExecutor(),
        checkpoint_store=store,
    ).run((_node("part"),))
    forged_output = b'{"forged":true}'
    document = store.document()
    cache_entry = next(iter(document["cache"].values()))
    cache_entry["output_base64"] = base64.b64encode(forged_output).decode("ascii")
    cache_entry["output_hash"] = hashlib.sha256(forged_output).hexdigest()
    store.payload = json.dumps(document).encode("utf-8")
    executor = DeterministicExecutor()
    validator = RecordingCacheValidator(accepted=False)

    result = EngineeringExecutionGraph(
        tmp_path,
        executor,
        checkpoint_store=store,
        cache_validator=validator,
    ).run((_node("part"),))

    assert [call[1] for call in validator.calls] == [forged_output]
    assert executor.calls == ["part"]
    assert result.reused_nodes == ()
    assert result.result_for("part").output == original.result_for("part").output
    assert result.result_for("part").output != forged_output
    assert next(iter(store.document()["cache"].values()))["output_hash"] == hashlib.sha256(
        result.result_for("part").output
    ).hexdigest()


def test_cache_validator_exception_fails_closed_without_reuse_or_execution(tmp_path):
    executor = DeterministicExecutor()
    graph = EngineeringExecutionGraph(tmp_path, executor, max_workers=1)
    graph.run((_node("part"),))
    executor.calls.clear()

    result = EngineeringExecutionGraph(
        tmp_path,
        executor,
        max_workers=1,
        cache_validator=RecordingCacheValidator(
            error=RuntimeError("validator unavailable")
        ),
    ).run((_node("part"),))

    assert executor.calls == []
    assert result.status is EngineeringNodeStatus.FAILURE
    assert result.result_for("part").error_type == RuntimeError.__name__
    assert result.executed_nodes == ()
    assert result.reused_nodes == ()
    checkpoint = json.loads(result.checkpoint_path.read_text(encoding="utf-8"))
    assert checkpoint["cache"] == {}


def test_cache_validator_cancellation_uses_node_cancellation_semantics(tmp_path):
    nodes = (
        _node("source"),
        _node("dependent", dependencies=("source",)),
    )
    EngineeringExecutionGraph(tmp_path, DeterministicExecutor(), max_workers=1).run(nodes)
    executor = DeterministicExecutor()
    validator = RecordingCacheValidator(error=ExecutionCancelled("cancel validation"))

    result = EngineeringExecutionGraph(
        tmp_path,
        executor,
        max_workers=1,
        cache_validator=validator,
    ).run(nodes)

    assert [call[0] for call in validator.calls] == ["source"]
    assert executor.calls == []
    assert result.status is EngineeringNodeStatus.CANCELLED
    assert result.result_for("source").status is EngineeringNodeStatus.CANCELLED
    assert result.result_for("source").error_type == ExecutionCancelled.__name__
    assert result.result_for("dependent").status is EngineeringNodeStatus.SUPPRESSED


class CancellingExecutor:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def execute(
        self,
        node,
        *,
        dependency_results,
        scratch_dir,
        cancellation,
    ):
        del dependency_results, scratch_dir
        self.calls.append(node.node_id)
        if node.node_id == "a-cancel":
            cancellation.cancel()
            cancellation.raise_if_requested()
        return node.node_id.encode("utf-8")


class ConcurrentCancellationExecutor:
    def __init__(self) -> None:
        self.output_completed = threading.Event()

    def execute(
        self,
        node,
        *,
        dependency_results,
        scratch_dir,
        cancellation,
    ):
        del dependency_results, scratch_dir
        if node.node_id == "z-complete":
            output = b"immutable-completed-output"
            self.output_completed.set()
            return output
        assert self.output_completed.wait(timeout=5)
        cancellation.cancel()
        cancellation.raise_if_requested()


def test_cooperative_cancellation_suppresses_descendants_without_executing_them(tmp_path):
    executor = CancellingExecutor()
    cancellation = CancellationToken()
    result = EngineeringExecutionGraph(
        tmp_path,
        executor,
        max_workers=1,
    ).run(
        (
            _node("descendant", dependencies=("a-cancel",)),
            _node("grandchild", dependencies=("descendant",)),
            _node("z-independent"),
            _node("a-cancel"),
        ),
        cancellation=cancellation,
    )

    assert executor.calls == ["a-cancel"]
    assert result.status == EngineeringNodeStatus.CANCELLED
    assert result.result_for("a-cancel").status == EngineeringNodeStatus.CANCELLED
    assert result.result_for("z-independent").status == EngineeringNodeStatus.CANCELLED
    assert result.result_for("descendant").status == EngineeringNodeStatus.SUPPRESSED
    assert result.result_for("grandchild").status == EngineeringNodeStatus.SUPPRESSED
    checkpoint = json.loads(result.checkpoint_path.read_text(encoding="utf-8"))
    assert checkpoint["last_run"]["pending_nodes"] == []
    assert checkpoint["last_run"]["cancellation_requested"] is True


def test_cancellation_preserves_outputs_that_completed_concurrently(tmp_path):
    result = EngineeringExecutionGraph(
        tmp_path,
        ConcurrentCancellationExecutor(),
        max_workers=2,
    ).run((_node("a-cancel"), _node("z-complete")))

    completed = result.result_for("z-complete")
    assert result.result_for("a-cancel").status == EngineeringNodeStatus.CANCELLED
    assert completed.status == EngineeringNodeStatus.PASS
    assert completed.output == b"immutable-completed-output"


class SelectiveFailureExecutor(DeterministicExecutor):
    def execute(
        self,
        node,
        *,
        dependency_results,
        scratch_dir,
        cancellation,
    ):
        if node.node_id == "a-failure":
            with self._lock:
                self.calls.append(node.node_id)
            raise RuntimeError("injected engineering tool failure")
        return super().execute(
            node,
            dependency_results=dependency_results,
            scratch_dir=scratch_dir,
            cancellation=cancellation,
        )


def test_failure_suppresses_only_descendants(tmp_path):
    executor = SelectiveFailureExecutor()
    result = EngineeringExecutionGraph(
        tmp_path,
        executor,
        max_workers=2,
    ).run(
        (
            _node("a-failure"),
            _node("descendant", dependencies=("a-failure",)),
            _node("independent"),
        )
    )

    assert set(executor.calls) == {"a-failure", "independent"}
    assert result.status == EngineeringNodeStatus.FAILURE
    assert result.result_for("a-failure").status == EngineeringNodeStatus.FAILURE
    assert result.result_for("descendant").status == EngineeringNodeStatus.SUPPRESSED
    assert result.result_for("independent").status == EngineeringNodeStatus.PASS


class SimulatedProcessLoss(BaseException):
    pass


class CrashOnceExecutor(DeterministicExecutor):
    def __init__(self) -> None:
        super().__init__()
        self.crashed = False

    def execute(
        self,
        node,
        *,
        dependency_results,
        scratch_dir,
        cancellation,
    ):
        if node.node_id == "middle" and not self.crashed:
            self.crashed = True
            with self._lock:
                self.calls.append(node.node_id)
            raise SimulatedProcessLoss("injected worker loss")
        return super().execute(
            node,
            dependency_results=dependency_results,
            scratch_dir=scratch_dir,
            cancellation=cancellation,
        )


def test_checkpoint_resume_reuses_completed_nodes_after_process_loss(tmp_path):
    plan = (
        _node("first"),
        _node("middle", dependencies=("first",)),
        _node("last", dependencies=("middle",)),
    )
    crashing_executor = CrashOnceExecutor()
    graph = EngineeringExecutionGraph(tmp_path / "resumed", crashing_executor, max_workers=1)

    with pytest.raises(SimulatedProcessLoss):
        graph.run(plan)

    checkpoint = json.loads(graph.checkpoint_path.read_text(encoding="utf-8"))
    assert checkpoint["last_run"]["completed_nodes"] == ["first"]
    assert checkpoint["last_run"]["pending_nodes"] == ["last", "middle"]
    assert checkpoint["last_run"]["cancellation_requested"] is False
    assert checkpoint["last_run"]["interrupted"] is True
    assert len(checkpoint["cache"]) == 1

    resumed_executor = DeterministicExecutor()
    resumed = EngineeringExecutionGraph(
        tmp_path / "resumed",
        resumed_executor,
        max_workers=1,
    ).run(plan)
    clean = EngineeringExecutionGraph(
        tmp_path / "clean",
        DeterministicExecutor(),
        max_workers=1,
    ).run(tuple(reversed(plan)))

    assert resumed.reused_nodes == ("first",)
    assert resumed_executor.calls == ["middle", "last"]
    assert resumed.root_hash == clean.root_hash
    final_checkpoint = json.loads(resumed.checkpoint_path.read_text(encoding="utf-8"))
    assert final_checkpoint["last_run"]["root_hash"] == resumed.root_hash
    assert final_checkpoint["last_run"]["pending_nodes"] == []
    assert final_checkpoint["last_run"]["interrupted"] is False


def test_injected_checkpoint_store_resumes_after_process_loss(tmp_path):
    plan = (
        _node("first"),
        _node("middle", dependencies=("first",)),
        _node("last", dependencies=("middle",)),
    )
    store = MemoryCheckpointStore()
    root = tmp_path / "governed"
    crashing_executor = CrashOnceExecutor()
    graph = EngineeringExecutionGraph(
        root,
        crashing_executor,
        max_workers=1,
        checkpoint_store=store,
    )

    with pytest.raises(SimulatedProcessLoss):
        graph.run(plan)

    interrupted = store.document()
    assert interrupted["last_run"]["completed_nodes"] == ["first"]
    assert interrupted["last_run"]["pending_nodes"] == ["last", "middle"]
    assert interrupted["last_run"]["interrupted"] is True
    assert len(interrupted["cache"]) == 1
    assert not graph.checkpoint_path.exists()

    resumed_executor = DeterministicExecutor()
    resumed = EngineeringExecutionGraph(
        root,
        resumed_executor,
        max_workers=1,
        checkpoint_store=store,
    ).run(plan)

    assert resumed.reused_nodes == ("first",)
    assert resumed_executor.calls == ["middle", "last"]
    assert store.document()["last_run"]["root_hash"] == resumed.root_hash
    assert store.loaded_paths == [graph.checkpoint_path, graph.checkpoint_path]
    assert set(store.saved_paths) == {graph.checkpoint_path}


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (
            json.dumps(
                {
                    "schema_version": 0,
                    "cache": {},
                    "last_run": {},
                }
            ).encode("utf-8"),
            "unsupported execution checkpoint schema",
        ),
        (b"{corrupt", "execution checkpoint is unreadable"),
    ],
)
def test_injected_checkpoint_store_rejects_stale_or_corrupt_payloads(
    tmp_path,
    payload,
    message,
):
    root = tmp_path / "rejected"
    store = MemoryCheckpointStore(payload)
    executor = DeterministicExecutor()

    with pytest.raises(ExecutionGraphError, match=message):
        EngineeringExecutionGraph(
            root,
            executor,
            checkpoint_store=store,
        ).run((_node("part"),))

    assert executor.calls == []
    assert not root.exists()


@pytest.mark.parametrize("target", ["checkpoint-parent", "scratch-root"])
def test_default_filesystem_paths_reject_outside_symlink_redirection(
    tmp_path,
    target,
):
    root = tmp_path / "graph"
    root.mkdir(mode=0o700)
    outside = tmp_path / "outside"
    outside.mkdir()
    canary = outside / "canary.txt"
    canary.write_text("outside", encoding="utf-8")
    redirected = (
        root / "checkpoints"
        if target == "checkpoint-parent"
        else root / "scratch"
    )
    redirected.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ExecutionGraphError):
        EngineeringExecutionGraph(
            root,
            DeterministicExecutor(),
        ).run((_node("part"),))

    assert canary.read_text(encoding="utf-8") == "outside"
    assert sorted(path.name for path in outside.iterdir()) == ["canary.txt"]


def test_default_checkpoint_leaf_symlink_is_never_consumed_or_replaced(
    tmp_path,
):
    root = tmp_path / "graph"
    root.mkdir(mode=0o700)
    checkpoints = root / "checkpoints"
    checkpoints.mkdir(mode=0o700)
    outside = tmp_path / "outside-checkpoint.json"
    outside.write_text('{"outside":true}', encoding="utf-8")
    (checkpoints / "execution-graph.json").symlink_to(outside)

    with pytest.raises(ExecutionGraphError):
        EngineeringExecutionGraph(
            root,
            DeterministicExecutor(),
        ).run((_node("part"),))

    assert outside.read_text(encoding="utf-8") == '{"outside":true}'


def test_checkpoint_install_rejects_temporary_name_substitution(
    tmp_path,
    monkeypatch,
):
    real_replace = os.replace

    def substitute_after_replace(
        source,
        destination,
        *,
        src_dir_fd=None,
        dst_dir_fd=None,
    ):
        real_replace(
            source,
            destination,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
        )
        attacker_name = ".attacker-checkpoint"
        descriptor = os.open(
            attacker_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            dir_fd=dst_dir_fd,
        )
        try:
            os.write(descriptor, b'{"forged":true}')
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        real_replace(
            attacker_name,
            destination,
            src_dir_fd=dst_dir_fd,
            dst_dir_fd=dst_dir_fd,
        )

    monkeypatch.setattr(
        "generation_loop.execution_graph.os.replace",
        substitute_after_replace,
    )
    executor = DeterministicExecutor()

    with pytest.raises(
        ExecutionGraphError,
        match="changed identity",
    ):
        EngineeringExecutionGraph(
            tmp_path / "graph",
            executor,
        ).run((_node("part"),))

    assert executor.calls == []


class NonCooperativeExecutor:
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def execute(self, node, **_kwargs):
        self.entered.set()
        self.release.wait(timeout=2)
        self.finished.set()
        return node.node_id.encode()


def test_external_cancellation_quiesces_noncooperative_node_before_returning(
    tmp_path,
):
    executor = NonCooperativeExecutor()
    cancellation = CancellationToken()
    outcome: dict[str, object] = {}

    def run() -> None:
        outcome["result"] = EngineeringExecutionGraph(
            tmp_path,
            executor,
            max_workers=1,
        ).run((_node("blocked"),), cancellation=cancellation)

    thread = threading.Thread(target=run)
    thread.start()
    assert executor.entered.wait(timeout=1)
    cancellation.cancel()
    thread.join(timeout=0.2)

    assert thread.is_alive()
    assert executor.finished.is_set() is False

    executor.release.set()
    assert executor.finished.wait(timeout=1)
    thread.join(timeout=1)

    assert not thread.is_alive()
    result = outcome["result"]
    assert result.result_for("blocked").status is EngineeringNodeStatus.CANCELLED
    completed_runs = [
        path
        for path in (tmp_path / "scratch").iterdir()
        if (path / ".complete").is_file()
    ]
    assert len(completed_runs) == 1


def test_injected_checkpoint_store_persists_cancellation_terminal_state(tmp_path):
    store = MemoryCheckpointStore()
    cancellation = CancellationToken()
    result = EngineeringExecutionGraph(
        tmp_path,
        CancellingExecutor(),
        max_workers=1,
        checkpoint_store=store,
    ).run(
        (
            _node("a-cancel"),
            _node("descendant", dependencies=("a-cancel",)),
        ),
        cancellation=cancellation,
    )

    checkpoint = store.document()
    assert result.status is EngineeringNodeStatus.CANCELLED
    assert checkpoint["last_run"]["pending_nodes"] == []
    assert checkpoint["last_run"]["cancellation_requested"] is True
    assert checkpoint["last_run"]["results"]["a-cancel"]["status"] == "cancelled"
    assert checkpoint["last_run"]["results"]["descendant"]["status"] == "suppressed"
    assert not result.checkpoint_path.exists()


class OversizedExecutor:
    def execute(self, _node, **_kwargs):
        return b"x" * 9


def test_oversized_output_fails_without_entering_checkpoint_cache(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(EngineeringExecutionGraph, "MAX_NODE_OUTPUT_BYTES", 8)

    result = EngineeringExecutionGraph(tmp_path, OversizedExecutor()).run(
        (_node("oversized"),)
    )
    checkpoint = json.loads(result.checkpoint_path.read_text())

    assert result.result_for("oversized").status is EngineeringNodeStatus.FAILURE
    assert checkpoint["cache"] == {}


def test_cache_and_completed_scratch_history_are_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(EngineeringExecutionGraph, "MAX_CACHE_ENTRIES", 2)
    monkeypatch.setattr(
        EngineeringExecutionGraph,
        "MAX_RETAINED_SCRATCH_RUNS",
        3,
    )
    graph = EngineeringExecutionGraph(tmp_path, DeterministicExecutor())

    graph.run((_node("changing", prompt_hash=_hash("prompt-initial")),))
    scratch_root = tmp_path / "scratch"
    abandoned_names = []
    for index in range(4):
        abandoned = scratch_root / f"run-l1-abandoned-{index}"
        abandoned.mkdir(mode=0o700)
        (abandoned / "partial").mkdir(mode=0o700)
        abandoned_names.append(abandoned.name)

    for index in range(6):
        graph.run((_node("changing", prompt_hash=_hash(f"prompt-{index}")),))

    checkpoint = json.loads(graph.checkpoint_path.read_text())
    retained_runs = [
        path
        for path in scratch_root.iterdir()
        if path.name.startswith("run-")
    ]
    assert len(checkpoint["cache"]) <= 2
    assert len(retained_runs) <= 3
    assert not set(abandoned_names) & {path.name for path in retained_runs}


class StartupPruneExecutor:
    def __init__(self, abandoned_names: set[str]) -> None:
        self.abandoned_names = abandoned_names

    def execute(self, node, *, scratch_dir, **_kwargs):
        live_names = {
            path.name
            for path in scratch_dir.parent.parent.iterdir()
            if path.name.startswith("run-")
        }
        if self.abandoned_names & live_names:
            raise AssertionError("abandoned scratch survived startup pruning")
        return node.node_id.encode()


def test_crash_abandoned_leased_runs_are_pruned_before_execution(tmp_path):
    scratch_root = tmp_path / "scratch"
    scratch_root.mkdir(mode=0o700)
    abandoned_names = {
        "run-l1-abandoned-before-start-a",
        "run-l1-abandoned-before-start-b",
    }
    for name in abandoned_names:
        abandoned = scratch_root / name
        abandoned.mkdir(mode=0o700)
        (abandoned / "partial").mkdir(mode=0o700)

    result = EngineeringExecutionGraph(
        tmp_path,
        StartupPruneExecutor(abandoned_names),
    ).run((_node("part"),))

    assert result.status is EngineeringNodeStatus.PASS
    assert not abandoned_names & {
        path.name for path in scratch_root.iterdir()
    }


class ScratchSubstitutionExecutor:
    def execute(
        self,
        node,
        *,
        dependency_results,
        scratch_dir,
        cancellation,
    ):
        del dependency_results, cancellation
        os.chmod(scratch_dir.parent, 0o700)
        scratch_dir.rename(scratch_dir.with_name(f"{node.node_id}.original"))
        scratch_dir.mkdir(mode=0o700)
        return b"forged-output"


def test_node_scratch_substitution_is_rejected_before_cache_admission(
    tmp_path,
):
    result = EngineeringExecutionGraph(
        tmp_path,
        ScratchSubstitutionExecutor(),
    ).run((_node("part"),))
    checkpoint = json.loads(result.checkpoint_path.read_text())

    assert result.result_for("part").status is EngineeringNodeStatus.FAILURE
    assert result.result_for("part").error_type == "ExecutionGraphError"
    assert checkpoint["cache"] == {}


class LeaseHoldingExecutor:
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.scratch_dir: Path | None = None

    def execute(self, node, *, scratch_dir, **_kwargs):
        self.scratch_dir = scratch_dir
        self.entered.set()
        self.release.wait(timeout=10)
        return node.node_id.encode()


def test_live_leased_scratch_run_is_never_pruned(tmp_path, monkeypatch):
    monkeypatch.setattr(
        EngineeringExecutionGraph,
        "MAX_RETAINED_SCRATCH_RUNS",
        2,
    )
    holding = LeaseHoldingExecutor()
    outcome: dict[str, object] = {}

    def run_holding_graph() -> None:
        outcome["result"] = EngineeringExecutionGraph(
            tmp_path,
            holding,
            checkpoint_store=MemoryCheckpointStore(),
        ).run((_node("held"),))

    thread = threading.Thread(target=run_holding_graph)
    thread.start()
    assert holding.entered.wait(timeout=2)
    assert holding.scratch_dir is not None
    live_run = holding.scratch_dir.parent

    for index in range(5):
        EngineeringExecutionGraph(
            tmp_path,
            DeterministicExecutor(),
            checkpoint_store=MemoryCheckpointStore(),
        ).run((_node(f"other-{index}"),))
        assert live_run.is_dir()

    holding.release.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert outcome["result"].status is EngineeringNodeStatus.PASS
    retained_runs = [
        path
        for path in (tmp_path / "scratch").iterdir()
        if path.name.startswith("run-")
    ]
    assert len(retained_runs) <= 2


def test_missing_dependencies_and_cycles_are_rejected_before_workspace_writes(tmp_path):
    missing_root = tmp_path / "missing"
    missing = EngineeringExecutionGraph(
        missing_root,
        DeterministicExecutor(),
    )
    with pytest.raises(ExecutionGraphError, match="missing dependencies"):
        missing.run((_node("dependent", dependencies=("absent",)),))
    assert not missing_root.exists()

    cycle_root = tmp_path / "cycle"
    cycle = EngineeringExecutionGraph(
        cycle_root,
        DeterministicExecutor(),
    )
    with pytest.raises(ExecutionGraphError, match="contains a cycle"):
        cycle.run(
            (
                _node("first", dependencies=("second",)),
                _node("second", dependencies=("first",)),
            )
        )
    assert not cycle_root.exists()
