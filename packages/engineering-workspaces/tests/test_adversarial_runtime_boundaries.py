from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from assembly_graph import (
    AABB,
    CollisionShape,
    Pose,
    detect_contact,
    solve_assembly,
)
from cad_runner.source_policy import SourcePolicyError, validate_source
from design_state import Interface, Mate, MateSide
from engineering_workspaces.adversarial import (
    CompositionGrammar,
    CompositionSpec,
    FaultBoundary,
    ProviderFreeFaultCase,
)
from engineering_workspaces.authoring_protocol import (
    AuthoringProtocolError,
    PatchBundle,
    content_hash,
    file_map_hash,
)
from engineering_workspaces.contained_executor import CadRunnerContainedExecutor
from engineering_workspaces.tool_plugins import (
    ToolPluginError,
    ToolPluginManifest,
    ToolPluginRegistry,
    ToolPluginState,
)
from generation_loop import (
    EngineeringExecutionGraph,
    EngineeringNodeSpec,
    EngineeringNodeStatus,
    ExecutionGraphError,
)


REPOSITORY = Path(__file__).resolve().parents[3]
GRAMMAR = CompositionGrammar("provider-free-runtime-boundaries-v1")
FAULT_CASES = GRAMMAR.fault_corpus()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _tracked_status() -> bytes:
    return subprocess.run(
        (
            "git",
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            "--",
            ".",
            ":(exclude).venv",
        ),
        cwd=REPOSITORY,
        check=True,
        stdout=subprocess.PIPE,
    ).stdout


@pytest.fixture(scope="module", autouse=True)
def _repository_stays_immutable() -> Any:
    before = _tracked_status()
    yield
    assert _tracked_status() == before


def _cases(*boundaries: FaultBoundary) -> tuple[ProviderFreeFaultCase, ...]:
    selected = tuple(case for case in FAULT_CASES if case.boundary in boundaries)
    assert selected
    return selected


def _node(
    node_id: str,
    *,
    dependencies: tuple[str, ...] = (),
    plugin_hash: str = "",
) -> EngineeringNodeSpec:
    return EngineeringNodeSpec(
        node_id=node_id,
        dependencies=dependencies,
        inputs={"fixture": "provider-free-adversarial-runtime"},
        tool_hash=_digest("tool-v1"),
        policy_hash=_digest("policy-v1"),
        prompt_hash=_digest("prompt-v1"),
        plugin_hash=plugin_hash or _digest("no-plugin"),
    )


def _graph_nodes(
    composition: CompositionSpec,
    *,
    plugin_hash: str = "",
) -> tuple[EngineeringNodeSpec, ...]:
    build_ids = tuple(f"build-{body_id}" for body_id in composition.body_ids)
    return (
        *(_node(node_id) for node_id in build_ids),
        _node(
            "validate",
            dependencies=build_ids,
            plugin_hash=plugin_hash,
        ),
        _node(
            "publish",
            dependencies=("validate",),
            plugin_hash=plugin_hash,
        ),
    )


def _interface(body_id: str) -> Interface:
    return Interface(
        id=f"ifc-{body_id}",
        component=body_id,
        kind="hole_pattern",
        frame=f"frame-{body_id}",
        spec={
            "origin_in_frame": [0.0, 0.0, 0.0],
            "normal": [0.0, 0.0, 1.0],
        },
        stable_key=f"{body_id}/interface",
    )


@dataclass
class _BoundaryExecutor:
    case: ProviderFreeFaultCase | None
    composition: CompositionSpec
    publication_marker: Path

    def __post_init__(self) -> None:
        self.calls: list[str] = []
        self.failure_messages: list[str] = []
        self.containment_options: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def execute(
        self,
        node: EngineeringNodeSpec,
        *,
        dependency_results: Mapping[str, Any],
        scratch_dir: Path,
        cancellation: Any,
    ) -> bytes:
        cancellation.raise_if_requested()
        with self._lock:
            self.calls.append(node.node_id)
        if node.node_id.startswith("build-"):
            body_id = node.node_id.removeprefix("build-")
            if self.case is not None and self.case.payload == "empty":
                return b""
            if (
                self.case is not None
                and self.case.payload == "body-count"
                and body_id == self.composition.body_ids[-1]
            ):
                body_id = self.composition.body_ids[0]
            return json.dumps({"body_id": body_id}, sort_keys=True).encode("utf-8")
        if node.node_id == "validate":
            try:
                return self._validate(dependency_results, scratch_dir)
            except RuntimeError as exc:
                self.failure_messages.append(str(exc))
                raise
        if node.node_id == "publish":
            self.publication_marker.write_bytes(b"published\n")
            return b"published"
        raise AssertionError(f"unexpected engineering node {node.node_id}")

    def _validate(
        self,
        dependency_results: Mapping[str, Any],
        scratch_dir: Path,
    ) -> bytes:
        case = self.case
        if case is None:
            return b"verified"
        if case.boundary is FaultBoundary.CONTAINED_EXECUTION:
            return self._validate_contained(case, scratch_dir)
        if case.boundary is FaultBoundary.GEOMETRY_VALIDATION:
            outputs = tuple(result.output for result in dependency_results.values())
            if case.payload == "empty" and any(output == b"" for output in outputs):
                raise RuntimeError(case.expected_failure)
            body_ids = {
                json.loads(output.decode("utf-8"))["body_id"]
                for output in outputs
                if output
            }
            if len(body_ids) != len(self.composition.body_ids):
                raise RuntimeError(case.expected_failure)
            return b"geometry-verified"
        if case.boundary is FaultBoundary.ASSEMBLY_VALIDATION:
            if case.payload == "missing-mate":
                interfaces = {
                    body_id: _interface(body_id)
                    for body_id in self.composition.body_ids
                }
                mates = [
                    Mate(
                        id=f"mate-{index}",
                        kind="plane_on_plane",
                        a=MateSide(
                            component=(
                                self.composition.body_ids[index - 1]
                                if index < len(self.composition.body_ids) - 1
                                else "body-unplaced-anchor"
                            ),
                            interface=f"ifc-{self.composition.body_ids[index - 1]}",
                        ),
                        b=MateSide(
                            component=self.composition.body_ids[index],
                            interface=f"ifc-{self.composition.body_ids[index]}",
                        ),
                    )
                    for index in range(1, len(self.composition.body_ids))
                ]
                try:
                    solve_assembly(
                        mates,
                        {
                            interface.id: interface
                            for interface in interfaces.values()
                        },
                        self.composition.body_ids[0],
                    )
                except ValueError as exc:
                    raise RuntimeError(case.expected_failure) from exc
                raise AssertionError("missing-mate fixture unexpectedly solved")
            left = CollisionShape(
                self.composition.body_ids[0],
                AABB((-0.5, -0.5, -0.5), (0.5, 0.5, 0.5)),
            )
            right = CollisionShape(
                self.composition.body_ids[1],
                AABB((-0.5, -0.5, -0.5), (0.5, 0.5, 0.5)),
            )
            observation = detect_contact(
                left,
                right,
                {
                    self.composition.body_ids[0]: Pose(),
                    self.composition.body_ids[1]: Pose(t=(1.01, 0.0, 0.0)),
                },
            )
            required = max(
                constraint.clearance_mm
                for constraint in self.composition.interface_constraints
            )
            if observation.clearance_mm < required:
                raise RuntimeError(case.expected_failure)
            return b"assembly-verified"
        if case.boundary is FaultBoundary.CACHE_BINDING:
            raise RuntimeError(case.expected_failure)
        raise AssertionError(f"unhandled runtime boundary {case.boundary}")

    def _validate_contained(
        self,
        case: ProviderFreeFaultCase,
        scratch_dir: Path,
    ) -> bytes:
        def runner(command: tuple[str, ...], **options: Any) -> Any:
            del command
            self.containment_options.append(options)
            if case.payload == "timeout":
                return SimpleNamespace(
                    returncode=-9,
                    stdout="",
                    stderr="deadline exceeded",
                    timed_out=True,
                    backend="fixture-strong-containment",
                    output_truncated=False,
                )
            if case.payload == "memory":
                return SimpleNamespace(
                    returncode=137,
                    stdout="",
                    stderr="memory limit exceeded",
                    timed_out=False,
                    backend="fixture-strong-containment",
                    output_truncated=False,
                )
            return SimpleNamespace(
                returncode=0,
                stdout="bounded prefix",
                stderr="",
                timed_out=False,
                backend="fixture-strong-containment",
                output_truncated=True,
            )

        capabilities = SimpleNamespace(
            backend="fixture-strong-containment",
            resource_limits=True,
            network_enforced=True,
            filesystem_write_enforced=True,
        )
        result = CadRunnerContainedExecutor(
            capability_detector=lambda: capabilities,
            runner=runner,
        ).run(
            (sys.executable, "-c", "pass"),
            cwd=scratch_dir,
            timeout_s=0.5,
            max_output_bytes=256,
        )
        if result.timed_out:
            raise RuntimeError(case.expected_failure)
        if result.output_truncated:
            raise RuntimeError(case.expected_failure)
        if result.returncode != 0 and "memory" in result.stderr.casefold():
            raise RuntimeError(case.expected_failure)
        return result.stdout.encode("utf-8")


@pytest.mark.parametrize(
    "case",
    _cases(
        FaultBoundary.AUTHORING_SCHEMA,
        FaultBoundary.PATCH_APPLICATION,
        FaultBoundary.SOURCE_POLICY,
    ),
    ids=lambda case: case.case_id,
)
def test_authoring_faults_are_rejected_without_mutating_inputs_or_publishing(
    case: ProviderFreeFaultCase,
    tmp_path: Path,
) -> None:
    publication_marker = tmp_path / "publication.json"
    original = {"source/parts/body.py": b"VALUE = 1\n"}
    before = dict(original)

    if case.boundary is FaultBoundary.AUTHORING_SCHEMA:
        with pytest.raises(AuthoringProtocolError, match=case.expected_failure):
            PatchBundle.from_json(case.payload)
    elif case.boundary is FaultBoundary.PATCH_APPLICATION:
        replacement = b"VALUE = 2\n"
        mapping = {
            "protocol_version": "1.0.0",
            "base_revision_hash": content_hash(b"stale revision"),
            "intent": "patch",
            "allowed_edit_scope": ["source/parts/**"],
            "operations": [
                {
                    "op": "patch",
                    "path": case.payload,
                    "expected_base_hash": content_hash(original[case.payload]),
                    "content_hash": content_hash(replacement),
                    "content": replacement.decode("utf-8"),
                }
            ],
            "preserve_requirements": ["requirement-geometry"],
            "target_diagnostics": ["diagnostic-dimension"],
            "declared_tests": ["test-dimension"],
            "expected_artifacts": ["artifact-solid"],
        }
        assert mapping["base_revision_hash"] != file_map_hash(original)
        with pytest.raises(AuthoringProtocolError, match=case.expected_failure):
            PatchBundle.from_mapping(mapping).apply(
                original,
                allowed_paths=(case.payload,),
            )
    else:
        with pytest.raises(SourcePolicyError) as caught:
            validate_source(case.payload, policy="untrusted_recipe")
        assert caught.value.code == case.expected_failure

    assert original == before
    assert case.publication_forbidden
    assert not publication_marker.exists()


@pytest.mark.parametrize(
    "case",
    _cases(
        FaultBoundary.CONTAINED_EXECUTION,
        FaultBoundary.GEOMETRY_VALIDATION,
        FaultBoundary.ASSEMBLY_VALIDATION,
    ),
    ids=lambda case: case.case_id,
)
def test_real_execution_graph_suppresses_publication_for_runtime_faults(
    case: ProviderFreeFaultCase,
    tmp_path: Path,
) -> None:
    composition = GRAMMAR.generate(12)
    publication_marker = tmp_path / "publication.json"
    executor = _BoundaryExecutor(case, composition, publication_marker)
    result = EngineeringExecutionGraph(
        tmp_path / "graph",
        executor,
        max_workers=3,
    ).run(_graph_nodes(composition))

    assert result.status is EngineeringNodeStatus.FAILURE
    assert result.result_for("validate").status is EngineeringNodeStatus.FAILURE
    assert result.result_for("publish").status is EngineeringNodeStatus.SUPPRESSED
    assert executor.failure_messages == [case.expected_failure]
    assert "publish" not in executor.calls
    assert not publication_marker.exists()
    if case.boundary is FaultBoundary.CONTAINED_EXECUTION:
        options = executor.containment_options[0]
        assert options["capabilities"].network_enforced is True
        assert options["limits"].address_space_bytes > 0
        assert options["limits"].output_bytes == 256


class _MemoryCheckpointStore:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.save_calls = 0

    def load_checkpoint(self, *, checkpoint_path: Path) -> bytes:
        del checkpoint_path
        return self.payload

    def save_checkpoint(self, *, checkpoint_path: Path, payload: bytes) -> None:
        del checkpoint_path, payload
        self.save_calls += 1


def test_corrupted_real_execution_checkpoint_fails_before_workspace_or_publication(
    tmp_path: Path,
) -> None:
    case = _cases(FaultBoundary.EXECUTION_CHECKPOINT)[0]
    composition = GRAMMAR.generate(14)
    executor = _BoundaryExecutor(case, composition, tmp_path / "publication.json")
    store = _MemoryCheckpointStore(case.payload.encode("utf-8"))
    graph_root = tmp_path / "graph"

    with pytest.raises(ExecutionGraphError, match=case.expected_failure):
        EngineeringExecutionGraph(
            graph_root,
            executor,
            checkpoint_store=store,
        ).run(_graph_nodes(composition))

    assert executor.calls == []
    assert store.save_calls == 0
    assert not graph_root.exists()
    assert not executor.publication_marker.exists()


def test_changed_plugin_hash_cannot_reuse_stale_validation_or_publish_cache(
    tmp_path: Path,
) -> None:
    case = _cases(FaultBoundary.CACHE_BINDING)[0]
    composition = GRAMMAR.generate(0)
    root = tmp_path / "graph"
    baseline_marker = tmp_path / "baseline-publication.json"
    baseline_executor = _BoundaryExecutor(None, composition, baseline_marker)
    original_hash = composition.plugin_content_sha256
    assert original_hash is not None
    original = EngineeringExecutionGraph(root, baseline_executor, max_workers=2).run(
        _graph_nodes(composition, plugin_hash=original_hash)
    )
    assert original.status is EngineeringNodeStatus.PASS
    assert baseline_marker.is_file()

    changed_hash = _digest(case.payload)
    failure_marker = tmp_path / "fault-publication.json"
    failure_executor = _BoundaryExecutor(case, composition, failure_marker)
    failed = EngineeringExecutionGraph(root, failure_executor, max_workers=2).run(
        _graph_nodes(composition, plugin_hash=changed_hash)
    )

    assert failed.result_for("validate").status is EngineeringNodeStatus.FAILURE
    assert not failed.result_for("validate").reused
    assert failed.result_for("publish").status is EngineeringNodeStatus.SUPPRESSED
    assert all(
        failed.result_for(f"build-{body_id}").reused
        for body_id in composition.body_ids
    )
    assert failure_executor.calls == ["validate"]
    assert not failure_marker.exists()


def _plugin_manifest(source: bytes) -> ToolPluginManifest:
    source_hash = f"sha256:{hashlib.sha256(source).hexdigest()}"
    mapping: dict[str, object] = {
        "manifest_version": "1.0.0",
        "plugin_id": "project.runtime-boundary",
        "version": "1.0.0",
        "content_hash": "sha256:" + "0" * 64,
        "sdk_version": "1.0.0",
        "entry_points": {
            "inspect": "source/plugins/runtime_boundary.py:inspect",
        },
        "input_schemas": {
            "inspect": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            }
        },
        "output_schemas": {
            "inspect": {
                "type": "object",
                "properties": {"ok": {"type": "boolean"}},
                "required": ["ok"],
                "additionalProperties": False,
            }
        },
        "capabilities": ["inspection.runtime_boundary"],
        "permissions": ["workspace:read", "artifacts:write", "logs:write"],
        "resources": {
            "wall_time_seconds": 5,
            "cpu_time_seconds": 2,
            "memory_bytes": 32 * 1024 * 1024,
            "max_output_bytes": 1024,
            "max_files": 4,
            "max_processes": 1,
        },
        "filesystem": {
            "read": ["source/plugins/**"],
            "write": ["artifacts/plugin-results/**", "logs/plugins/**"],
        },
        "network": {
            "required": True,
            "endpoints": ["https://example.invalid"],
        },
        "executables": [],
        "risks": ["The fixture requests a forbidden capability."],
        "determinism": {"deterministic": True, "seed_inputs": []},
        "artifact_types": ["inspection_report"],
        "tests": ["plugin.runtime_boundary.adversarial"],
        "limitations": ["Provider-free rejection fixture only."],
        "provenance": {
            "origin": "generated_project_local",
            "authoring_prompt": "prompt.initial.valid",
            "source": "model-proposed and host-verified",
        },
        "source_hashes": {
            "source/plugins/runtime_boundary.py": source_hash,
        },
    }
    mapping["content_hash"] = ToolPluginManifest.compute_content_hash(mapping)
    return ToolPluginManifest.from_mapping(mapping)


def test_governed_plugin_policy_retains_rejected_candidate_without_registration(
    tmp_path: Path,
) -> None:
    case = _cases(FaultBoundary.PLUGIN_POLICY)[0]
    source = b"def inspect(payload):\n    return {'ok': True}\n"
    manifest = _plugin_manifest(source)
    registry = ToolPluginRegistry(
        tmp_path / "plugins",
        "workspace-runtime-boundary",
        "run-runtime-boundary",
    )

    rejected = registry.propose(
        manifest,
        {"source/plugins/runtime_boundary.py": source},
    )

    assert rejected.state is ToolPluginState.POLICY_REJECTED
    assert case.expected_failure in rejected.reason
    assert list((tmp_path / "plugins").rglob("record.json"))
    assert list((tmp_path / "plugins").rglob("runtime_boundary.py"))
    with pytest.raises(ToolPluginError, match="not accepted"):
        registry.resolve(manifest.plugin_id, manifest.content_hash)
    assert not (tmp_path / "publication.json").exists()


def test_fault_catalog_is_deterministic_bounded_and_exercised() -> None:
    repeated = CompositionGrammar(
        "provider-free-runtime-boundaries-v1"
    ).fault_corpus()

    assert repeated == FAULT_CASES
    assert len({case.case_id for case in FAULT_CASES}) == len(FAULT_CASES)
    assert {case.boundary for case in FAULT_CASES} == set(FaultBoundary)
    assert all(case.publication_forbidden for case in FAULT_CASES)
