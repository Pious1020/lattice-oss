from __future__ import annotations

import hashlib
import threading

import pytest

from agent_orchestrator.generated_project import (
    AssemblyObligationKind,
    AssemblyObligationSpec,
    AssemblyVerificationStatus,
    GeneratedExecutionIdentity,
    GeneratedModuleSpec,
    GeneratedProjectError,
    GeneratedProjectExecutor,
    GeneratedProjectManifest,
)
from generation_loop import (
    CancellationToken,
    EngineeringNodeStatus,
)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _identity() -> GeneratedExecutionIdentity:
    return GeneratedExecutionIdentity(
        tool_hash=_hash("governed-cad-runner-v1"),
        policy_hash=_hash("generated-source-policy-v1"),
        prompt_hash=_hash("generated-project-prompt-v1"),
        plugin_hash=_hash("no-plugins"),
    )


def _module(module_id: str, source_suffix: str = "") -> GeneratedModuleSpec:
    return GeneratedModuleSpec(
        module_id=module_id,
        path=f"source/parts/{module_id}.py",
        source=(
            "import cadquery as cq\n"
            f"VALUE = {len(module_id)}{source_suffix}\n"
            "def build(params):\n"
            "    return cq.Workplane('XY').box(VALUE, 2, 3)\n"
        ),
        parameters={"length_mm": len(module_id)},
    )


def _manifest(
    *,
    left: GeneratedModuleSpec | None = None,
    right: GeneratedModuleSpec | None = None,
) -> GeneratedProjectManifest:
    return GeneratedProjectManifest(
        project_id="two_part_fixture",
        modules=(left or _module("left"), right or _module("right")),
        obligations=(
            AssemblyObligationSpec(
                obligation_id="mate.left-right",
                kind=AssemblyObligationKind.MATE,
                module_ids=("left", "right"),
                details={"type": "planar", "offset_mm": 0},
            ),
            AssemblyObligationSpec(
                obligation_id="interference.left-right",
                kind=AssemblyObligationKind.INTERFERENCE,
                module_ids=("left", "right"),
                details={"clearance_mm": 0.25},
            ),
        ),
    )


class _RecordingRunner:
    def __init__(self, *, overlap: bool = False) -> None:
        self.calls: list[str] = []
        self.scratch_dirs = {}
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()
        self._barrier = threading.Barrier(2, timeout=5) if overlap else None

    def run_module(self, module, *, scratch_dir, cancellation):
        with self._lock:
            self.calls.append(module.module_id)
            self.scratch_dirs[module.module_id] = scratch_dir
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self._barrier is not None:
                self._barrier.wait()
            cancellation.raise_if_requested()
            return f"step:{module.module_id}:{module.source_sha256}".encode()
        finally:
            with self._lock:
                self.active -= 1


class _ReceiptValidator:
    def __init__(self) -> None:
        self.rejected: set[str] = set()
        self.calls: list[str] = []

    def validate_cached_module(
        self,
        module,
        *,
        content,
        cancellation,
    ):
        cancellation.raise_if_requested()
        self.calls.append(module.module_id)
        assert content.startswith(f"step:{module.module_id}:".encode())
        return module.module_id not in self.rejected


def test_executes_parts_concurrently_and_returns_only_unverified_obligations(tmp_path):
    runner = _RecordingRunner(overlap=True)
    result = GeneratedProjectExecutor(
        tmp_path,
        runner,
        _identity(),
        max_workers=2,
    ).execute(_manifest())

    assert result.status is EngineeringNodeStatus.PASS
    assert runner.max_active == 2
    assert set(runner.calls) == {"left", "right"}
    assert runner.scratch_dirs["left"] != runner.scratch_dirs["right"]
    assert {artifact.module_id for artifact in result.modules} == {"left", "right"}
    for artifact in result.modules:
        assert hashlib.sha256(artifact.content).hexdigest() == artifact.artifact_sha256
        assert len(artifact.binding_sha256) == 64
    assert {obligation.kind for obligation in result.obligations} == {
        AssemblyObligationKind.MATE,
        AssemblyObligationKind.INTERFERENCE,
    }
    assert all(
        obligation.verification_status is AssemblyVerificationStatus.UNVERIFIED
        for obligation in result.obligations
    )
    assert all(len(obligation.module_bindings) == 2 for obligation in result.obligations)
    assert result.graph.result_for("assembly.obligations").status is (
        EngineeringNodeStatus.PASS
    )


def test_live_module_receipts_are_revalidated_before_graph_cache_reuse(tmp_path):
    runner = _RecordingRunner()
    validator = _ReceiptValidator()
    executor = GeneratedProjectExecutor(
        tmp_path,
        runner,
        _identity(),
        max_workers=2,
        cache_validator=validator,
    )
    executor.execute(_manifest())
    runner.calls.clear()

    reused = executor.execute(_manifest())

    assert runner.calls == []
    assert validator.calls == ["left", "right"]
    assert reused.reused_modules == ("left", "right")

    validator.calls.clear()
    validator.rejected = {"left"}
    repaired = executor.execute(_manifest())

    assert runner.calls == ["left"]
    assert validator.calls == ["left", "right"]
    assert repaired.executed_modules == ("left",)
    assert repaired.reused_modules == ("right",)


def test_one_part_change_reuses_peer_and_invalidates_assembly_descendant(tmp_path):
    runner = _RecordingRunner()
    executor = GeneratedProjectExecutor(tmp_path, runner, _identity(), max_workers=2)
    first = executor.execute(_manifest())
    runner.calls.clear()

    changed_left = _module("left", source_suffix=" + 1")
    second = executor.execute(_manifest(left=changed_left))

    assert first.manifest_sha256 != second.manifest_sha256
    assert runner.calls == ["left"]
    assert second.reused_modules == ("right",)
    assert second.executed_modules == ("left",)
    assert second.graph.result_for("assembly.obligations").reused is False
    assert (
        first.graph.result_for("assembly.obligations").output_hash
        != second.graph.result_for("assembly.obligations").output_hash
    )


class _CancellingRunner:
    def __init__(self) -> None:
        self.calls = []

    def run_module(self, module, *, scratch_dir, cancellation):
        del scratch_dir
        self.calls.append(module.module_id)
        cancellation.cancel()
        cancellation.raise_if_requested()


def test_cancellation_suppresses_assembly_descendant(tmp_path):
    runner = _CancellingRunner()
    manifest = GeneratedProjectManifest(
        project_id="cancel_fixture",
        modules=(_module("a_cancel"), _module("z_other")),
        obligations=(
            AssemblyObligationSpec(
                obligation_id="mate.cancelled",
                kind=AssemblyObligationKind.MATE,
                module_ids=("a_cancel", "z_other"),
            ),
        ),
    )

    result = GeneratedProjectExecutor(
        tmp_path,
        runner,
        _identity(),
        max_workers=1,
    ).execute(manifest, cancellation=CancellationToken())

    assert runner.calls == ["a_cancel"]
    assert result.status is EngineeringNodeStatus.CANCELLED
    assert result.graph.result_for("part.a_cancel").status is (
        EngineeringNodeStatus.CANCELLED
    )
    assert result.graph.result_for("part.z_other").status is (
        EngineeringNodeStatus.CANCELLED
    )
    assert result.graph.result_for("assembly.obligations").status is (
        EngineeringNodeStatus.SUPPRESSED
    )
    assert result.modules == ()
    assert result.obligations[0].verification_status is (
        AssemblyVerificationStatus.UNVERIFIED
    )
    assert result.obligations[0].blocked_by == ("a_cancel", "z_other")


@pytest.mark.parametrize(
    ("factory", "message"),
    [
        (
            lambda: GeneratedProjectManifest(
                project_id="one_part",
                modules=(_module("only"),),
            ),
            "require 2 to 32 modules",
        ),
        (
            lambda: GeneratedModuleSpec(
                module_id="escape",
                path="source/parts/../escape.py",
                source="VALUE = 1\n",
            ),
            "path must be exactly",
        ),
        (
            lambda: GeneratedProjectManifest(
                project_id="duplicate",
                modules=(_module("same"), _module("same")),
            ),
            "module ids must be unique",
        ),
        (
            lambda: GeneratedProjectManifest(
                project_id="local_import",
                modules=(
                    GeneratedModuleSpec(
                        module_id="left",
                        path="source/parts/left.py",
                        source="from .right import build\n",
                    ),
                    _module("right"),
                ),
            ),
            "cannot use relative imports",
        ),
        (
            lambda: GeneratedProjectManifest(
                project_id="dynamic_import",
                modules=(
                    GeneratedModuleSpec(
                        module_id="left",
                        path="source/parts/left.py",
                        source="import importlib\nimportlib.import_module('right')\n",
                    ),
                    _module("right"),
                ),
            ),
            "cannot use dynamic imports",
        ),
        (
            lambda: GeneratedProjectManifest(
                project_id="unknown_reference",
                modules=(_module("left"), _module("right")),
                obligations=(
                    AssemblyObligationSpec(
                        obligation_id="mate.unknown",
                        kind=AssemblyObligationKind.MATE,
                        module_ids=("left", "missing"),
                    ),
                ),
            ),
            "references unknown modules",
        ),
    ],
)
def test_rejects_malformed_or_unsafe_manifests(factory, message):
    with pytest.raises(GeneratedProjectError, match=message):
        factory()


def test_repeat_is_deterministic_and_reuses_hash_bound_module_outputs(tmp_path):
    runner = _RecordingRunner()
    executor = GeneratedProjectExecutor(tmp_path, runner, _identity(), max_workers=2)
    manifest = _manifest()

    first = executor.execute(manifest)
    runner.calls.clear()
    second = executor.execute(manifest)

    assert runner.calls == []
    assert second.reused_modules == ("left", "right")
    assert first.manifest_sha256 == second.manifest_sha256
    assert first.graph.graph_hash == second.graph.graph_hash
    assert first.graph.root_hash == second.graph.root_hash
    assert [
        (artifact.module_id, artifact.artifact_sha256, artifact.binding_sha256)
        for artifact in first.modules
    ] == [
        (artifact.module_id, artifact.artifact_sha256, artifact.binding_sha256)
        for artifact in second.modules
    ]
    assert first.obligations == second.obligations
