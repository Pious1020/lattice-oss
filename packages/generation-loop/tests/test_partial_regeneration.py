from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from generation_loop import (
    ExecutionStatus,
    NodeExecutionResult,
    NodeSpec,
    PartialRegenerationEngine,
    ProducedArtifact,
)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class FakeExecutor:
    def __init__(self):
        self.calls: list[str] = []
        self.crash_once: set[str] = set()
        self.stale_once: set[str] = set()
        self.cancel_on: set[str] = set()
        self.engine: PartialRegenerationEngine | None = None

    def execute(
        self,
        node,
        *,
        upstream_artifacts,
        attempt_dir,
        lease,
        cancellation,
    ):
        del upstream_artifacts, cancellation
        self.calls.append(node.node_id)
        if node.node_id in self.crash_once:
            self.crash_once.remove(node.node_id)
            raise KeyboardInterrupt("simulated process loss")
        output = attempt_dir / f"{node.node_id}.bin"
        output.write_bytes(
            f"{node.node_id}:{node.executor_version}:{len(self.calls)}".encode()
        )
        if node.node_id in self.cancel_on:
            assert self.engine is not None
            self.engine.request_cancel(lease.generation)
        token = lease.worker_token
        if node.node_id in self.stale_once:
            self.stale_once.remove(node.node_id)
            token = "stale-worker-token"
        return NodeExecutionResult(
            status=ExecutionStatus.PASS,
            artifacts=(
                ProducedArtifact(
                    artifact_id=f"art-{node.node_id.removeprefix('node-')}",
                    artifact_type=node.expected_artifact_types[0],
                    path=output,
                ),
            ),
            evidence_hashes={"facts": _hash(node.node_id)},
            lease_epoch=lease.epoch,
            worker_token=token,
        )


def _node(
    node_id: str,
    *,
    dependencies: tuple[str, ...] = (),
    dependency_id: str | None = None,
    dependency_kind: str = "feature",
    dependency_digest: str | None = None,
    executor_version: str = "1.0.0",
    verifier_version: str = "1.0.0",
    policy_version: str = "policy-1",
    max_attempts: int = 1,
) -> NodeSpec:
    inputs = {}
    if dependency_id:
        inputs = {
            dependency_kind: {
                dependency_id: dependency_digest or _hash(dependency_id),
            }
        }
    return NodeSpec(
        node_id=node_id,
        executor_id=f"executor.{node_id}",
        executor_version=executor_version,
        verifier_id="verifier.artifact",
        verifier_version=verifier_version,
        validation_policy_version=policy_version,
        dependencies=dependencies,
        dependency_inputs=inputs,
        expected_artifact_types=("binary",),
        max_attempts=max_attempts,
    )


def _mixed_plan() -> tuple[NodeSpec, ...]:
    return (
        _node("node-part-a", dependency_id="feat-a"),
        _node("node-part-b", dependency_id="feat-b"),
        _node(
            "node-assembly-solve",
            dependencies=("node-part-a", "node-part-b"),
            dependency_id="asm-root",
            dependency_kind="assembly",
        ),
        _node("node-interference", dependencies=("node-assembly-solve",)),
        _node("node-cross-validation", dependencies=("node-assembly-solve",)),
        _node("node-bom", dependencies=("node-assembly-solve",)),
        _node("node-scene", dependencies=("node-assembly-solve",)),
        _node(
            "node-package",
            dependencies=(
                "node-interference",
                "node-cross-validation",
                "node-bom",
                "node-scene",
            ),
        ),
    )


def _artifact_path(result, node_id: str) -> Path:
    record = result.records[node_id]
    return result.manifest_path.parent / record.artifacts[0].relative_path


def test_clean_generation_reuses_verified_bytes_without_hardlinks(tmp_path):
    executor = FakeExecutor()
    engine = PartialRegenerationEngine(tmp_path, executor)
    plan = (_node("node-part-a", dependency_id="feat-a"),)
    parent = engine.run(plan, generation="gen-parent")
    child = engine.run(plan, generation="gen-child", parent_generation="gen-parent")

    assert parent.reran_nodes == ("node-part-a",)
    assert child.reran_nodes == ()
    assert child.reused_nodes == ("node-part-a",)
    source = _artifact_path(parent, "node-part-a")
    copied = _artifact_path(child, "node-part-a")
    assert source.read_bytes() == copied.read_bytes()
    assert source.stat().st_ino != copied.stat().st_ino
    assert executor.calls == ["node-part-a"]


def test_feature_change_reruns_dirty_closure_and_reuses_clean_part(tmp_path):
    executor = FakeExecutor()
    engine = PartialRegenerationEngine(tmp_path, executor)
    plan = _mixed_plan()
    engine.run(plan, generation="gen-parent")
    executor.calls.clear()

    child = engine.run(
        plan,
        generation="gen-child",
        parent_generation="gen-parent",
        changed_dependencies={"feat-a"},
    )

    assert child.reused_nodes == ("node-part-b",)
    assert set(child.reran_nodes) == {
        "node-part-a",
        "node-assembly-solve",
        "node-interference",
        "node-cross-validation",
        "node-bom",
        "node-scene",
        "node-package",
    }
    assert "node-part-b" not in executor.calls


@pytest.mark.parametrize(
    "replacement",
    [
        _node(
            "node-part-a",
            dependency_id="ifc-a",
            dependency_kind="interface",
            dependency_digest=_hash("changed-reference"),
        ),
        _node("node-part-a", dependency_id="feat-a", verifier_version="2.0.0"),
        _node("node-part-a", dependency_id="feat-a", executor_version="2.0.0"),
        _node("node-part-a", dependency_id="feat-a", policy_version="policy-2"),
    ],
)
def test_changed_reference_tool_verifier_or_policy_invalidates(replacement, tmp_path):
    executor = FakeExecutor()
    engine = PartialRegenerationEngine(tmp_path, executor)
    original = (_node("node-part-a", dependency_id="feat-a"),)
    engine.run(original, generation="gen-parent")
    executor.calls.clear()

    child = engine.run(
        (replacement,),
        generation="gen-child",
        parent_generation="gen-parent",
    )
    assert child.reran_nodes == ("node-part-a",)
    assert child.reused_nodes == ()
    assert executor.calls == ["node-part-a"]


def test_parent_artifact_tampering_falls_back_to_regeneration(tmp_path):
    executor = FakeExecutor()
    engine = PartialRegenerationEngine(tmp_path, executor)
    plan = (_node("node-part-a", dependency_id="feat-a"),)
    parent = engine.run(plan, generation="gen-parent")
    _artifact_path(parent, "node-part-a").write_bytes(b"tampered")
    executor.calls.clear()

    child = engine.run(plan, generation="gen-child", parent_generation="gen-parent")
    assert child.reran_nodes == ("node-part-a",)
    assert child.reused_nodes == ()


def test_published_generation_tampering_is_never_reported_idempotent(tmp_path):
    executor = FakeExecutor()
    engine = PartialRegenerationEngine(tmp_path, executor)
    plan = (_node("node-part-a", dependency_id="feat-a"),)
    result = engine.run(plan, generation="gen-one")
    _artifact_path(result, "node-part-a").write_bytes(b"tampered")

    with pytest.raises(ValueError, match="artifact verification failed"):
        engine.run(plan, generation="gen-one")


def test_crash_resume_skips_verified_completed_nodes(tmp_path):
    executor = FakeExecutor()
    executor.crash_once.add("node-second")
    engine = PartialRegenerationEngine(tmp_path, executor)
    plan = (
        _node("node-first", dependency_id="feat-first"),
        _node("node-second", dependencies=("node-first",)),
    )

    with pytest.raises(KeyboardInterrupt, match="simulated process loss"):
        engine.run(plan, generation="gen-crash")
    assert (tmp_path / "generations" / ".gen-crash.partial" / "MANIFEST.json").exists()

    result = engine.run(plan, generation="gen-crash")
    assert result.status == "completed"
    assert executor.calls.count("node-first") == 1
    assert executor.calls.count("node-second") == 2


def test_cancellation_discards_inflight_worker_bytes(tmp_path):
    executor = FakeExecutor()
    executor.cancel_on.add("node-part-a")
    engine = PartialRegenerationEngine(tmp_path, executor)
    executor.engine = engine
    plan = (_node("node-part-a", dependency_id="feat-a"),)

    result = engine.run(plan, generation="gen-canceled")
    assert result.status == "canceled"
    assert result.records == {}
    assert not list(result.manifest_path.parent.glob("artifacts/**/*"))


def test_stale_worker_completion_is_rejected_then_retried(tmp_path):
    executor = FakeExecutor()
    executor.stale_once.add("node-part-a")
    engine = PartialRegenerationEngine(tmp_path, executor)
    plan = (_node("node-part-a", dependency_id="feat-a", max_attempts=2),)

    result = engine.run(plan, generation="gen-stale")
    record = result.records["node-part-a"]
    assert record.attempts == 2
    assert record.lease_epoch == 2
    assert executor.calls == ["node-part-a", "node-part-a"]


def test_plan_order_and_duplicate_ids_are_rejected(tmp_path):
    engine = PartialRegenerationEngine(tmp_path, FakeExecutor())
    first = _node("node-first")
    second = _node("node-second", dependencies=("node-first",))
    with pytest.raises(ValueError, match="topological order"):
        engine.run((second, first), generation="gen-order")
    with pytest.raises(ValueError, match="duplicate node ids"):
        engine.run((first, first), generation="gen-duplicate")
