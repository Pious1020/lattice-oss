from __future__ import annotations

import base64
import hashlib
import json
import threading

import pytest

from agent_orchestrator.generated_project import (
    AssemblyVerificationStatus,
    GeneratedExecutionIdentity,
)
from agent_orchestrator.generated_project_runtime import (
    GeneratedModuleBuild,
    GeneratedProjectRuntime,
    GeneratedProjectRuntimeError,
    generated_module_sha256,
)
from generation_loop import CancellationToken, EngineeringNodeStatus


def _hash(value: str | bytes) -> str:
    payload = value.encode() if isinstance(value, str) else value
    return hashlib.sha256(payload).hexdigest()


def _identity() -> GeneratedExecutionIdentity:
    return GeneratedExecutionIdentity(
        tool_hash=_hash("live-module-builder-v1"),
        policy_hash=_hash("generated-source-policy-v1"),
        prompt_hash=_hash("live-project-prompt-v1"),
        plugin_hash=_hash("host-plugin-set-v1"),
    )


def _sources(*, left_suffix: str = "") -> dict[str, str]:
    return {
        "source/parts/left.py": (
            "import cadquery as cq\n"
            f"SIZE = 2{left_suffix}\n"
            "def build():\n"
            "    return cq.Workplane('XY').box(SIZE, 2, 2)\n"
        ),
        "source/parts/right.py": (
            "import cadquery as cq\n"
            "def build():\n"
            "    return cq.Workplane('XY').cylinder(2, 1)\n"
        ),
    }


class _FakeBuilder:
    def __init__(self, *, overlap: bool = False) -> None:
        self.calls: list[str] = []
        self.validation_calls: list[str] = []
        self.rejected: set[str] = set()
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()
        self._barrier = threading.Barrier(2, timeout=5) if overlap else None

    @staticmethod
    def receipt(module) -> GeneratedModuleBuild:
        step = f"STEP-CAS:{module.module_id}:{module.source_sha256}".encode()
        stl = f"STL-CAS:{module.module_id}:{module.source_sha256}".encode()
        return GeneratedModuleBuild(
            module_id=module.module_id,
            module_sha256=generated_module_sha256(module),
            source_sha256=module.source_sha256,
            step_digest=_hash(step),
            step_size=len(step),
            step_logical_key=f"generated/{module.module_id}/{_hash(step)}.step",
            stl_digest=_hash(stl),
            stl_size=len(stl),
            stl_logical_key=f"generated/{module.module_id}/{_hash(stl)}.stl",
            portable_facts={
                "solid_count": 1,
                "volume_mm3": len(module.source),
                "bounds_mm": [1.0, 2.0, 3.0],
            },
            containment_backend="fixture-strong-containment",
        )

    def build_module(self, module, *, scratch_dir, cancellation):
        assert scratch_dir.name == f"part.{module.module_id}"
        with self._lock:
            self.calls.append(module.module_id)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self._barrier is not None:
                self._barrier.wait()
            cancellation.raise_if_requested()
            return self.receipt(module)
        finally:
            with self._lock:
                self.active -= 1

    def validate_cached_build(self, module, *, build, cancellation):
        cancellation.raise_if_requested()
        self.validation_calls.append(module.module_id)
        assert build == self.receipt(module)
        return module.module_id not in self.rejected


def test_runs_modules_concurrently_and_returns_portable_provenance(tmp_path):
    builder = _FakeBuilder(overlap=True)
    result = GeneratedProjectRuntime(
        tmp_path,
        builder,
        max_workers=2,
    ).execute(_sources(), "live_fixture", _identity())

    assert result.status is EngineeringNodeStatus.PASS
    assert builder.max_active == 2
    assert set(builder.calls) == {"left", "right"}
    assert {module.module_id for module in result.modules} == {"left", "right"}
    assert all(module.build.receipt_sha256 == module.receipt_sha256 for module in result.modules)
    assert all(not hasattr(module.build, "step_bytes") for module in result.modules)
    assert all(not hasattr(module.build, "stl_bytes") for module in result.modules)
    assert {
        obligation.kind.value for obligation in result.obligations
    } == {"mate", "interference"}
    assert all(
        obligation.verification_status is AssemblyVerificationStatus.UNVERIFIED
        for obligation in result.obligations
    )
    serialized_graph = b"".join(
        node.output or b"" for node in result.graph.node_results
    )
    assert str(tmp_path).encode() not in serialized_graph
    assert b"STEP-CAS:" not in serialized_graph
    assert b"STL-CAS:" not in serialized_graph


def test_exact_cached_builds_are_revalidated_and_reused(tmp_path):
    builder = _FakeBuilder()
    runtime = GeneratedProjectRuntime(tmp_path, builder, max_workers=2)
    identity = _identity()
    first = runtime.execute(_sources(), "cache_fixture", identity)
    builder.calls.clear()

    reused = runtime.execute(_sources(), "cache_fixture", identity)

    assert builder.calls == []
    assert builder.validation_calls == ["left", "right"]
    assert reused.reused_modules == ("left", "right")
    assert reused.graph.graph_hash == first.graph.graph_hash
    assert reused.graph.root_hash == first.graph.root_hash
    assert [module.build for module in reused.modules] == [
        module.build for module in first.modules
    ]


def test_one_source_change_rebuilds_only_that_module(tmp_path):
    builder = _FakeBuilder()
    runtime = GeneratedProjectRuntime(tmp_path, builder, max_workers=2)
    runtime.execute(_sources(), "invalidation_fixture", _identity())
    builder.calls.clear()
    builder.validation_calls.clear()

    changed = runtime.execute(
        _sources(left_suffix=" + 1"),
        "invalidation_fixture",
        _identity(),
    )

    assert builder.calls == ["left"]
    assert builder.validation_calls == ["right"]
    assert changed.executed_modules == ("left",)
    assert changed.reused_modules == ("right",)
    assert changed.graph.result_for("assembly.obligations").reused is False


def _tamper_cached_build(checkpoint_path) -> None:
    checkpoint = json.loads(checkpoint_path.read_text())
    entry = next(
        value
        for value in checkpoint["cache"].values()
        if value["node_id"] == "part.left"
    )
    envelope = json.loads(base64.b64decode(entry["output_base64"]))
    receipt = json.loads(base64.b64decode(envelope["artifact_base64"]))
    receipt["source_sha256"] = "0" * 64
    receipt_bytes = json.dumps(
        receipt,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode()
    envelope["artifact_sha256"] = _hash(receipt_bytes)
    envelope["artifact_base64"] = base64.b64encode(receipt_bytes).decode()
    envelope_bytes = json.dumps(
        envelope,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode()
    entry["output_hash"] = _hash(envelope_bytes)
    entry["output_base64"] = base64.b64encode(envelope_bytes).decode()
    checkpoint_path.write_text(
        json.dumps(
            checkpoint,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    )


def test_tampered_cached_receipt_is_rejected_before_builder_reuse(tmp_path):
    builder = _FakeBuilder()
    runtime = GeneratedProjectRuntime(tmp_path, builder, max_workers=2)
    first = runtime.execute(_sources(), "tamper_fixture", _identity())
    builder.calls.clear()
    _tamper_cached_build(first.graph.checkpoint_path)

    with pytest.raises(GeneratedProjectRuntimeError, match="omitted module builds"):
        runtime.execute(_sources(), "tamper_fixture", _identity())

    assert builder.calls == []
    assert builder.validation_calls == ["right"]


class _MalformedBuilder(_FakeBuilder):
    def __init__(self, failure: str) -> None:
        super().__init__()
        self.failure = failure

    def build_module(self, module, *, scratch_dir, cancellation):
        if module.module_id != "right":
            return super().build_module(
                module,
                scratch_dir=scratch_dir,
                cancellation=cancellation,
            )
        if self.failure == "missing":
            return None
        valid = self.receipt(module)
        if self.failure == "duplicate":
            return GeneratedModuleBuild(
                module_id="left",
                module_sha256=valid.module_sha256,
                source_sha256=valid.source_sha256,
                step_digest=valid.step_digest,
                step_size=valid.step_size,
                step_logical_key=valid.step_logical_key,
                stl_digest=valid.stl_digest,
                stl_size=valid.stl_size,
                stl_logical_key=valid.stl_logical_key,
                portable_facts=valid.portable_facts,
                containment_backend=valid.containment_backend,
            )
        return GeneratedModuleBuild(
            module_id=valid.module_id,
            module_sha256="f" * 64,
            source_sha256=valid.source_sha256,
            step_digest=valid.step_digest,
            step_size=valid.step_size,
            step_logical_key=valid.step_logical_key,
            stl_digest=valid.stl_digest,
            stl_size=valid.stl_size,
            stl_logical_key=valid.stl_logical_key,
            portable_facts=valid.portable_facts,
            containment_backend=valid.containment_backend,
        )


@pytest.mark.parametrize("failure", ["missing", "duplicate", "tampered"])
def test_rejects_missing_duplicate_or_tampered_live_builds(tmp_path, failure):
    runtime = GeneratedProjectRuntime(
        tmp_path,
        _MalformedBuilder(failure),
        max_workers=2,
    )

    with pytest.raises(GeneratedProjectRuntimeError, match="omitted module builds"):
        runtime.execute(_sources(), f"{failure}_fixture", _identity())


class _CancellingBuilder(_FakeBuilder):
    def build_module(self, module, *, scratch_dir, cancellation):
        del scratch_dir
        self.calls.append(module.module_id)
        cancellation.cancel()
        cancellation.raise_if_requested()


def test_cancellation_suppresses_descendants_and_keeps_obligations_unverified(
    tmp_path,
):
    builder = _CancellingBuilder()
    result = GeneratedProjectRuntime(
        tmp_path,
        builder,
        max_workers=1,
    ).execute(
        _sources(),
        "cancel_fixture",
        _identity(),
        CancellationToken(),
    )

    assert builder.calls == ["left"]
    assert result.status is EngineeringNodeStatus.CANCELLED
    assert result.modules == ()
    assert result.graph.result_for("assembly.obligations").status is (
        EngineeringNodeStatus.SUPPRESSED
    )
    assert all(
        obligation.verification_status is AssemblyVerificationStatus.UNVERIFIED
        for obligation in result.obligations
    )
    assert all(obligation.blocked_by == ("left", "right") for obligation in result.obligations)
