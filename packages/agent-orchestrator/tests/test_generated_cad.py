from __future__ import annotations

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any

import cadquery as cq
import pytest

from model_router.clients.zai_client import ZAIModel, ZAIResponseContentError
from cad_runner import CadResult
from design_planner import UniversalPlanner
from engineering_workspaces.authoring_protocol import PromptRegistry
from engineering_workspaces.artifacts import ContentAddressedArtifactStore
from engineering_workspaces.generated_workspace import (
    CandidateDisposition,
    GeneratedEngineeringWorkspace,
)
from engineering_workspaces.publication import CheckStatus
from engineering_workspaces.repair import RepairStateMachine
from engineering_workspaces.tool_plugins import ToolPluginError, ToolPluginState
from design_state import UniversalProjectState
from generation_loop import (
    CancellationToken,
    PartResult,
    Verdict,
    construction_source_without_witnesses,
)

from agent_orchestrator.cad_verification import (
    ACKNOWLEDGED_GAP_CHECK_ID,
    CANONICAL_VIEW_IDS,
    FeatureInspection,
    MeasuredCheck,
    ModelUsage,
    VerificationReport,
    VerificationContractError,
    VisionInspection,
    truthful_completion_report,
)
from agent_orchestrator.construction_replay import CONSTRUCTION_RECORD_CONTRACT_VERSION
from agent_orchestrator.coordinator import AssistantCoordinator, TurnSettings
from agent_orchestrator.generated_cad import (
    DEFAULT_GENERATED_CAD_DETERMINISTIC_REPAIR_ATTEMPTS,
    GENERATED_CAD_OPT_IN_PREFIX,
    GeneratedCadExecutionError,
    GeneratedCadExecutor,
    GeneratedCadRequest,
    GeneratedCadRequestError,
    _CapturedAuthoringModel,
    _GeneratedCadProjectModuleBuilder,
    _generated_requirement_verification,
    _is_conservatively_inspectable_geometry,
    _record_failed_vision_response,
    _verification_coverage_gap_details,
    is_generated_cad_opt_in,
)
from agent_orchestrator.generated_artifact_freeze import (
    FrozenGeneratedArtifacts,
    OwnerPrivateArtifactStore,
)
from agent_orchestrator.generated_project import (
    GeneratedExecutionIdentity,
    GeneratedModuleSpec,
)
from agent_orchestrator.full_plan import FullPlanAuthorer
from agent_orchestrator.tool_discovery import CapabilityRegistry, ProviderDescriptor
from agent_orchestrator.witness_incidence import (
    IncidenceChecker,
    SweptCenterlineWitness,
    TriangleBoundaryOracle,
    WitnessContractError,
    validate_witness_manifest,
)


REQUEST = (
    "Experimental generated CAD: make a twisted three-lobed sculptural solid with "
    "overall envelope 101.6 x 76.2 x 50.8 mm"
)
SOURCE = """import cadquery as cq

def build(params):
    return cq.Workplane("XY").box(
        params["overall_x_mm"],
        params["overall_y_mm"],
        params["overall_z_mm"],
)
"""
SOURCE_WITH_RUNNER_WITNESS = '''"""LATTICE_CONSTRUCTION_WITNESSES_V1
{"witnesses":[{"id":"runner-01","kind":"swept_centerline","curve":{"family":"polyline","points_mm":[[0,0,0],[10,0,0]]},"merge_point_mm":[10,0,0],"premerge_end_fraction":0.9}]}
"""
import cadquery as cq


def build(params):
    return cq.Workplane("YZ").circle(3.0).circle(2.0).extrude(10.0)
'''
PROJECT_PEER_SOURCE = """import cadquery as cq

def build(params):
    return cq.Workplane("XY").box(12, 8, 4)
"""
PROJECT_PATCHED_PEER_SOURCE = """import cadquery as cq

def build(params):
    return cq.Workplane("XY").box(14, 8, 4)
"""


def _assert_no_published_artifacts(root: Path) -> None:
    """Ignore store infrastructure while rejecting visible payloads/refs."""

    assert list(root.glob("artifact-*")) == []
    metadata_root = root / ".artifact-references-v1"
    assert not metadata_root.exists() or list(metadata_root.iterdir()) == []


class _RecordingBatchStore(ContentAddressedArtifactStore):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.batches: list[tuple[Any, ...]] = []

    def publish_batch(self, items, *, cancelled=None):
        self.batches.append(items)
        return super().publish_batch(items, cancelled=cancelled)


class _CancelAfterCommittedBatchStore(ContentAddressedArtifactStore):
    def __init__(self, root: Path, cancellation: Event) -> None:
        super().__init__(root)
        self.cancellation = cancellation

    def publish_batch(self, items, *, cancelled=None):
        references = super().publish_batch(items, cancelled=cancelled)
        self.cancellation.set()
        return references


class _Router:
    bounded_call_version = 1

    def __init__(self) -> None:
        self.models = {
            "authoring": SimpleNamespace(model_id="gpt-oss-120b"),
        }
        self.calls: list[dict[str, Any]] = []
        self.full_plan_calls: list[dict[str, Any]] = []
        self.ledger = SimpleNamespace(calls=[])

    def call(
        self,
        task: str,
        prompt: str,
        *,
        attempt: int,
        max_tokens: int,
    ) -> str:
        self.full_plan_calls.append(
            {
                "attempt": attempt,
                "max_tokens": max_tokens,
                "prompt": prompt,
                "task": task,
            }
        )
        self.ledger.calls.append(
            {
                "task": "cad_authoring",
                "tier": "mid",
                "in": 90,
                "out": 30,
                "usd": 0.0,
            }
        )
        return (
            '{"id":"build-plan-native-gap","object_type":"generic",'
            '"nodes":[],"unmet_requirements":[],"referenced_objects":[],'
            '"metadata":{"fixture":"provider-free"}}'
        )

    def call_with_usage_bounded(
        self,
        task: str,
        prompt: str,
        *,
        attempt: int,
        max_tokens: int,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int]:
        self.calls.append(
            {
                "attempt": attempt,
                "cancel": cancel,
                "deadline": deadline,
                "max_tokens": max_tokens,
                "prompt": prompt,
                "task": task,
            }
        )
        host_input = json.loads(prompt.split("\nLATTICE_HOST_INPUT_JSON\n", 1)[1])
        existing = host_input["existing_source"]
        source_path = host_input["required_entry_module"]
        prior = existing.get(source_path)
        contract = host_input["patch_contract"]
        bundle = {
            "protocol_version": "1.0.0",
            "base_revision_hash": host_input["base_revision_hash"],
            "intent": contract["expected_intent"],
            "allowed_edit_scope": contract["allowed_edit_scope"],
            "operations": [
                {
                    "op": "patch" if prior is not None else "create",
                    "path": source_path,
                    "expected_base_hash": (
                        host_input["base_file_hashes"][source_path]
                        if prior is not None
                        else host_input["absent_content_hash"]
                    ),
                    "content_hash": "host-compute",
                    "content": SOURCE,
                }
            ],
            "preserve_requirements": contract["preserve_requirements"],
            "target_diagnostics": contract["target_diagnostics"],
            "declared_tests": contract["declared_tests"],
            "expected_artifacts": contract["expected_artifacts"],
        }
        return json.dumps(bundle, sort_keys=True), 120, 40

    def call_tool_turn(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("explicit generated-CAD turns bypass capability planning")


class _WitnessRouter(_Router):
    def call_with_usage_bounded(self, *args: Any, **kwargs: Any) -> tuple[str, int, int]:
        response, input_tokens, output_tokens = super().call_with_usage_bounded(*args, **kwargs)
        bundle = json.loads(response)
        bundle["operations"][0]["content"] = SOURCE_WITH_RUNNER_WITNESS
        return json.dumps(bundle, sort_keys=True), input_tokens, output_tokens


class _ProjectRouter(_Router):
    def __init__(self, desired_source_maps: list[dict[str, str]]) -> None:
        super().__init__()
        if not desired_source_maps:
            raise ValueError("project router requires at least one response")
        self.desired_source_maps = desired_source_maps

    def call_with_usage_bounded(
        self,
        task: str,
        prompt: str,
        *,
        attempt: int,
        max_tokens: int,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int]:
        self.calls.append(
            {
                "attempt": attempt,
                "cancel": cancel,
                "deadline": deadline,
                "max_tokens": max_tokens,
                "prompt": prompt,
                "task": task,
            }
        )
        host_input = json.loads(prompt.split("\nLATTICE_HOST_INPUT_JSON\n", 1)[1])
        existing = host_input["existing_source"]
        desired = self.desired_source_maps[
            min(len(self.calls) - 1, len(self.desired_source_maps) - 1)
        ]
        operations: list[dict[str, object]] = []
        for path in sorted(set(existing) | set(desired)):
            prior = existing.get(path)
            replacement = desired.get(path)
            if prior == replacement:
                continue
            if replacement is None:
                operations.append(
                    {
                        "op": "delete",
                        "path": path,
                        "expected_base_hash": host_input["base_file_hashes"][path],
                        "content_hash": host_input["absent_content_hash"],
                        "content": None,
                    }
                )
            else:
                operations.append(
                    {
                        "op": "patch" if prior is not None else "create",
                        "path": path,
                        "expected_base_hash": (
                            host_input["base_file_hashes"][path]
                            if prior is not None
                            else host_input["absent_content_hash"]
                        ),
                        "content_hash": "host-compute",
                        "content": replacement,
                    }
                )
        contract = host_input["patch_contract"]
        bundle = {
            "protocol_version": "1.0.0",
            "base_revision_hash": host_input["base_revision_hash"],
            "intent": contract["expected_intent"],
            "allowed_edit_scope": contract["allowed_edit_scope"],
            "operations": operations,
            "preserve_requirements": contract["preserve_requirements"],
            "target_diagnostics": contract["target_diagnostics"],
            "declared_tests": contract["declared_tests"],
            "expected_artifacts": contract["expected_artifacts"],
        }
        return json.dumps(bundle, sort_keys=True), 120, 40


class _FakeLoop:
    def __init__(
        self,
        *,
        model: Any,
        runner: Any,
        trust_mode: str,
        admit_survivors: bool,
        verdict: Verdict = Verdict.PASS,
        run_number: int = 1,
    ) -> None:
        self.model = model
        self.runner = runner
        self.trust_mode = trust_mode
        self.admit_survivors = admit_survivors
        self.verdict = verdict
        self.run_number = run_number
        self.prior_failures: list[str] = []

    def generate_part(self, brief: Any, *, prior_failure: str = "") -> PartResult:
        self.prior_failures.append(prior_failure)
        source, _input_tokens, _output_tokens = self.model.complete("fixture prompt", 4_096)
        run_dir = brief.output_root / brief.brief_id / f"fixture-run-{self.run_number}"
        artifact_dir = run_dir / "artifacts"
        artifact_dir.mkdir(parents=True)
        step_path = artifact_dir / "part.step"
        stl_path = artifact_dir / "part.stl"
        step_path.write_bytes(b"fixture-step")
        stl_path.write_bytes(b"fixture-stl")
        # An envelope-less brief carries no overall_* parameters, so the fixture
        # only reports bbox facts when the brief actually stated an envelope.
        measured_facts: dict[str, Any] = {
            "is_valid": True,
            "solid_count": 1,
            "volume_mm3": 1.0,
        }
        if brief.parameters:
            measured_facts.update(
                bbox_size_x_mm=brief.parameters["overall_x_mm"],
                bbox_size_y_mm=brief.parameters["overall_y_mm"],
                bbox_size_z_mm=brief.parameters["overall_z_mm"],
            )
        source_sha256 = hashlib.sha256(source.encode()).hexdigest()
        evidence = {
            "attempts": [
                {
                    "attempt": 1,
                    "policy_passed": True,
                    "source_sha256": source_sha256,
                }
            ],
            "containment_backend": "fixture-generated-containment",
            "step_sha256": hashlib.sha256(step_path.read_bytes()).hexdigest(),
            "stl_sha256": hashlib.sha256(stl_path.read_bytes()).hexdigest(),
        }
        return PartResult(
            brief_id=brief.brief_id,
            brief_hash=brief.brief_hash,
            model_id="gpt-oss-120b",
            source=source,
            stl_path=stl_path,
            step_path=step_path,
            measured_facts=measured_facts,
            verdict=self.verdict,
            evidence=evidence,
            attempt_count=1,
            failure_reasons=("fixture dimensions failed",)
            if self.verdict is not Verdict.PASS
            else (),
            run_dir=run_dir,
        )


class _LoopFactory:
    def __init__(self, *, verdict: Verdict = Verdict.PASS) -> None:
        self.verdict = verdict
        self.instances: list[_FakeLoop] = []

    def __call__(self, **kwargs: Any) -> _FakeLoop:
        loop = _FakeLoop(
            **kwargs,
            verdict=self.verdict,
            run_number=len(self.instances) + 1,
        )
        self.instances.append(loop)
        return loop

    def generated_cad_cache_identity(self) -> dict[str, object]:
        return {
            "factory": "fixture-generation-loop",
            "verdict": self.verdict.value,
        }


def _artifact_verifier(
    _step_path: str | Path,
    *,
    canonical_stl_path: str | Path,
    expected_sha256: str,
    expected_size_bytes: int,
    **_kwargs: Any,
) -> CadResult:
    output = Path(canonical_stl_path)
    payload = b"fixture-canonical-stl:" + expected_sha256.encode("ascii")
    output.write_bytes(payload)
    return CadResult(
        status="ok",
        containment_backend="fixture-generated-containment",
        facts={
            "kind": "verified_generated_step_artifact",
            "source_sha256": expected_sha256,
            "source_size_bytes": expected_size_bytes,
            "canonical_stl_sha256": hashlib.sha256(payload).hexdigest(),
            "canonical_stl_size_bytes": len(payload),
            "solid_count": 1,
            "is_valid": True,
            "bounding_box_mm": {},
            "center_of_mass_mm": [0.0, 0.0, 0.0],
            "volume_mm3": 1.0,
            "stl_mesh": {},
            "tessellation": {},
            "exports": {"stl": str(output)},
        },
    )


def _reproducibility_runner(
    _source: str,
    _params: dict[str, Any],
    out_dir: str | Path,
    **_kwargs: Any,
) -> CadResult:
    root = Path(out_dir)
    step_path = root / "part.step"
    stl_path = root / "part.stl"
    step_path.write_bytes(b"fixture-step")
    stl_path.write_bytes(b"fixture-stl")
    return CadResult(
        status="ok",
        containment_backend="fixture-generated-containment",
        facts={
            "exports": {
                "step": str(step_path),
                "stl": str(stl_path),
            },
        },
    )


def _strong_generated_capabilities() -> SimpleNamespace:
    return SimpleNamespace(
        backend="fixture-generated-containment",
        filesystem_write_enforced=True,
        network_enforced=True,
        resource_limits=True,
        strong_generated_cad=True,
    )


def _project_authoring_model(router: _ProjectRouter) -> _CapturedAuthoringModel:
    return _CapturedAuthoringModel(
        router,
        cancelled=SimpleNamespace(is_set=lambda: False),
        deadline=time.monotonic() + 60,
        max_tokens=4_096,
        prompt_registry=PromptRegistry.load_default(),
        requirement_ids=("requirement-project-fixture",),
        project_mode=True,
    )


def test_project_authoring_applies_atomic_two_module_create_and_patch() -> None:
    initial_files = {
        "source/parts/bracket.py": PROJECT_PEER_SOURCE,
        "source/parts/generated_part.py": SOURCE,
    }
    patched_files = {
        **initial_files,
        "source/parts/bracket.py": PROJECT_PATCHED_PEER_SOURCE,
    }
    router = _ProjectRouter([initial_files, patched_files])
    model = _project_authoring_model(router)

    created_source, _, _ = model.complete("create two independent parts")

    assert created_source == SOURCE
    assert model.source_files == {path: source.encode() for path, source in initial_files.items()}
    assert len(model.bundles) == 1
    assert {operation.path for operation in model.bundles[0].operations} == set(initial_files)
    first_host = json.loads(router.calls[0]["prompt"].split("\nLATTICE_HOST_INPUT_JSON\n", 1)[1])
    assert first_host["allowed_edit_scope"] == ["source/parts/**"]
    assert first_host["patch_contract"]["allowed_edit_scope"] == ["source/parts/**"]
    assert first_host["project_mode"] is True
    assert first_host["independent_module_contract"] == {
        "local_imports_allowed": False,
        "max_modules": 32,
        "min_modules": 2,
        "module_path_pattern": "source/parts/<lowercase_safe_id>.py",
        "required_entry_module": "source/parts/generated_part.py",
    }

    patched_source, _, _ = model.complete("patch only the bracket")

    assert patched_source == SOURCE
    assert model.source_files == {path: source.encode() for path, source in patched_files.items()}
    assert len(model.bundles) == 2
    assert [operation.path for operation in model.bundles[1].operations] == [
        "source/parts/bracket.py"
    ]
    second_host = json.loads(router.calls[1]["prompt"].split("\nLATTICE_HOST_INPUT_JSON\n", 1)[1])
    assert second_host["existing_source"] == initial_files
    assert second_host["patch_contract"]["expected_intent"] == "patch"


@pytest.mark.parametrize(
    ("desired_files", "message"),
    [
        (
            {"source/parts/generated_part.py": SOURCE},
            "requires 2 to 32 modules",
        ),
        (
            {
                "source/parts/generated_part.py": SOURCE,
                "source/other/bracket.py": PROJECT_PEER_SOURCE,
            },
            "outside allowed_edit_scope",
        ),
        (
            {
                "source/parts/generated_part.py": SOURCE,
                "source/parts/nested/bracket.py": PROJECT_PEER_SOURCE,
            },
            "must use exact paths",
        ),
        (
            {
                "source/parts/generated_part.py": SOURCE,
                "source/parts/bracket.txt": PROJECT_PEER_SOURCE,
            },
            "must use exact paths",
        ),
        (
            {
                "source/parts/generated_part.py": SOURCE,
                "source/parts/Bracket.py": PROJECT_PEER_SOURCE,
            },
            "must use exact paths",
        ),
        (
            {
                "source/parts/generated_part.py": SOURCE,
                "source/parts/bracket.py": PROJECT_PEER_SOURCE,
                "source/parts/Bracket.py": PROJECT_PEER_SOURCE,
            },
            "case-colliding",
        ),
    ],
    ids=(
        "one-module",
        "out-of-scope",
        "nested",
        "non-python",
        "non-lowercase-id",
        "case-collision",
    ),
)
def test_project_authoring_rejects_invalid_module_maps_atomically(
    desired_files: dict[str, str],
    message: str,
) -> None:
    router = _ProjectRouter([desired_files])
    model = _project_authoring_model(router)

    with pytest.raises(RuntimeError, match=message):
        model.complete("author an invalid project")

    assert model.source_files == {}
    assert model.bundles == ()
    assert len(router.calls) == 2


def test_project_authoring_rejects_project_local_imports_atomically() -> None:
    importing_entry = SOURCE.replace(
        "import cadquery as cq\n",
        "import cadquery as cq\nfrom bracket import build as build_bracket\n",
    )
    router = _ProjectRouter(
        [
            {
                "source/parts/generated_part.py": importing_entry,
                "source/parts/bracket.py": PROJECT_PEER_SOURCE,
            }
        ]
    )
    model = _project_authoring_model(router)

    with pytest.raises(RuntimeError, match="cannot import another generated module"):
        model.complete("author coupled project modules")

    assert model.source_files == {}
    assert model.bundles == ()


def test_project_authoring_and_plugin_modes_are_mutually_exclusive() -> None:
    with pytest.raises(ValueError, match="mutually exclusive"):
        _CapturedAuthoringModel(
            _ProjectRouter([{"source/parts/generated_part.py": SOURCE}]),
            cancelled=SimpleNamespace(is_set=lambda: False),
            deadline=time.monotonic() + 60,
            max_tokens=4_096,
            prompt_registry=PromptRegistry.load_default(),
            requirement_ids=("requirement-project-fixture",),
            source_path="source/plugins/generated_part.py",
            target_intent="plugin",
            project_mode=True,
        )


def test_live_assembly_retains_the_complete_project_source_map(
    tmp_path: Path,
) -> None:
    brief = (
        "Create an assembly with two independently regenerable parts and retain "
        "explicit mate and interference obligations."
    )
    desired_files = {
        "source/parts/bracket.py": PROJECT_PEER_SOURCE,
        "source/parts/generated_part.py": SOURCE,
    }
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    factory = _LoopFactory()
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_ProjectRouter([desired_files]),
        generation_loop_factory=factory,
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(brief),
    )

    with pytest.raises(
        GeneratedCadExecutionError,
        match="truthful capability limit",
    ) as captured:
        executor.execute(
            GeneratedCadRequest.from_text(brief).to_payload(),
            generation="gen-project",
            execution_id="plan-project",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    assert captured.value.capability_limit is not None
    assert (
        "DIAG-publication-assembly-unsupported"
        in captured.value.capability_limit["blocking_diagnostics"]
    )
    workspace_root = next((executor.root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    revision = workspace.source_revisions[-1]
    assert workspace.source_files(revision.revision_id) == {
        path: source.encode() for path, source in desired_files.items()
    }
    assert revision.disposition is CandidateDisposition.FAILED
    assert revision.failure_classification == "evidence_pending"
    assert workspace.accepted_source_revision is None
    module_artifacts = [
        artifact
        for artifact in workspace.artifacts
        if artifact.metadata.get("module_id") is not None
    ]
    assert {
        (artifact.metadata["module_id"], artifact.artifact_type) for artifact in module_artifacts
    } == {
        ("bracket", "step"),
        ("bracket", "stl"),
        ("generated_part", "step"),
        ("generated_part", "stl"),
    }
    runtime_artifacts = [
        artifact
        for artifact in workspace.artifacts
        if artifact.artifact_type == "execution-provenance"
    ]
    assert len(runtime_artifacts) == 1
    runtime_bytes = workspace.artifact_bytes(runtime_artifacts[0].artifact_id)
    assert str(tmp_path).encode() not in runtime_bytes
    runtime = json.loads(runtime_bytes)
    assert [module["module_id"] for module in runtime["modules"]] == [
        "bracket",
        "generated_part",
    ]
    assert runtime["executed_modules"] == ["bracket", "generated_part"]
    for module in runtime["modules"]:
        portable_facts = module["build"]["portable_facts"]
        assert len(portable_facts["host_binding_hmac"]) == 64
        assert len(portable_facts["verification_sha256"]) == 64
        assert portable_facts["verification"]["is_valid"] is True
    assert {
        (obligation["kind"], obligation["verification_status"])
        for obligation in runtime["obligations"]
    } == {
        ("interference", "unverified"),
        ("mate", "unverified"),
    }
    assert set(revision.artifact_hashes) >= {
        artifact.artifact_id for artifact in module_artifacts + runtime_artifacts
    }
    prepared = next(
        checkpoint
        for checkpoint in workspace.checkpoints
        if checkpoint.cache_state["generated_cad_repair"]["phase"] == "candidate-prepared"
    )
    assert "execute-generated-project" in prepared.completed_nodes
    assert len(factory.instances) == 2
    assert workspace.verify()
    _assert_no_published_artifacts(artifact_root)


def test_explicit_request_parses_and_round_trips_objective_envelope() -> None:
    request = GeneratedCadRequest.from_text(REQUEST)

    assert is_generated_cad_opt_in(REQUEST) is True
    assert request.overall_size_mm == pytest.approx((101.6, 76.2, 50.8))
    assert request.tolerance_mm == 0.1
    assert GeneratedCadRequest.from_payload(request.to_payload()) == request
    assert request.to_part_brief(output_root=Path("runs")).parameters == {
        "overall_x_mm": pytest.approx(101.6),
        "overall_y_mm": pytest.approx(76.2),
        "overall_z_mm": pytest.approx(50.8),
    }


def test_explicit_request_accepts_artifact_verifiers_external_footprint_wording() -> None:
    request = GeneratedCadRequest.from_text(
        f"{GENERATED_CAD_OPT_IN_PREFIX} sculpt a shell with an external footprint "
        "of 40 x 30 x 20 mm"
    )

    assert request.overall_size_mm == (40.0, 30.0, 20.0)


def test_standard_request_parses_without_the_legacy_opt_in_prefix() -> None:
    request = GeneratedCadRequest.from_text("make a vase overall 10 x 10 x 20 mm")

    assert request.brief == "make a vase overall 10 x 10 x 20 mm"
    assert request.overall_size_mm == (10.0, 10.0, 20.0)


@pytest.mark.parametrize(
    "brief",
    [
        "make a sculptural vase",
        "24 tooth 5mm pitch pulley with a hex bore",
        "rectangular mounting bracket with two circular holes",
        "create a circular ring",
    ],
)
def test_geometry_classifier_accepts_labels_only_with_static_witnesses(
    brief: str,
) -> None:
    assert _is_conservatively_inspectable_geometry(brief)


@pytest.mark.parametrize(
    "brief",
    [
        "create a circular ring 泵",
        "create a solid pump",
        "create a circular actuator",
        "create geometric clutch",
        "create a circular ring pump",
        "create a decorative pump",
        "create a rectangular actuator",
        "create a 5mm pump",
        "create a ring for pumping",
        "chemically inert circular bracket having a hex bore",
        "electrically conductive circular bracket having a hex bore",
        "sterile circular bracket having a hex bore",
        "watertight circular bracket having a hex bore",
        "rigid circular bracket having a hex bore",
        "transparent circular bracket having a hex bore",
        "low friction circular bracket having a hex bore",
    ],
)
def test_geometry_classifier_rejects_unwitnessed_or_unsupported_labels(
    brief: str,
) -> None:
    assert not _is_conservatively_inspectable_geometry(brief)


def test_planner_clauses_preserve_static_bracket_witnesses() -> None:
    """A shape clause binds to a witness; a COUNTED clause raises an obligation.

    This test previously asserted BOTH clauses were supported. That was only true
    because "two circular holes" put an adjective between the quantity and its noun,
    which the count patterns did not tolerate, so the clause raised no coverage class
    at all and was waved through as having nothing to settle.

    Measured 2026-08-02, that was a false green: the host would have published a claim
    of "two circular holes" as verified without ever counting the holes. The count
    patterns now tolerate describing words, so the clause raises `worded-quantity` and
    stays unsupported until a measurement targets it -- which is the correct state, not
    a regression. `hole_count` exists in the catalogue, so this obligation is
    settleable; nothing has nominated it for this clause yet.

    The shape clause still binds, which is what "preserve static witnesses" means and
    is the half of this test that was always doing work.
    """

    state = UniversalPlanner().plan(
        "rectangular mounting bracket with two circular holes",
        use_model=False,
    )

    bindings = {
        requirement.original_wording: _generated_requirement_verification(requirement)
        for requirement in state.spec.requirements
    }

    assert len(bindings) == 2
    assert bindings["rectangular mounting bracket"].supported

    counted = bindings["two circular holes"]
    assert not counted.supported, (
        "a stated count with no requirement-targeted measurement must not be reported "
        "as supported; that is the false green this file's count patterns exist to stop"
    )
    assert counted.limitation is not None


@pytest.mark.parametrize(
    "brief",
    [
        "chemically inert circular bracket having a hex bore",
        "electrically conductive circular bracket having a hex bore",
        "sterile circular bracket having a hex bore",
        "watertight circular bracket having a hex bore",
        "rigid circular bracket having a hex bore",
        "transparent circular bracket having a hex bore",
        "low friction circular bracket having a hex bore",
    ],
)
def test_planner_clauses_reject_unverified_property_modifiers(
    brief: str,
) -> None:
    state = UniversalPlanner().plan(brief, use_model=False)
    bindings = tuple(
        _generated_requirement_verification(requirement) for requirement in state.spec.requirements
    )

    assert any(not binding.supported for binding in bindings)


def test_pulley_clauses_fail_only_for_missing_targeted_measurements() -> None:
    state = UniversalPlanner().plan(
        "24 tooth 5mm pitch pulley with a hex bore",
        use_model=False,
    )
    bindings = tuple(
        _generated_requirement_verification(requirement) for requirement in state.spec.requirements
    )

    assert any(not binding.supported for binding in bindings)
    assert all("unclassified" not in (binding.limitation or "") for binding in bindings)
    assert any(
        binding.verification_method == "requirement-targeted dimensional inspection"
        for binding in bindings
    )


def test_execution_identity_hashes_the_actual_injected_tool_implementations(
    tmp_path: Path,
) -> None:
    def alternate_verifier(*args: Any, **kwargs: Any) -> CadResult:
        return _artifact_verifier(*args, **kwargs)

    first = GeneratedCadExecutor(
        tmp_path / "generated-first",
        artifact_store=ContentAddressedArtifactStore(tmp_path / "artifacts-first"),
        router=_Router(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
    )
    second = GeneratedCadExecutor(
        tmp_path / "generated-second",
        artifact_store=ContentAddressedArtifactStore(tmp_path / "artifacts-second"),
        router=_Router(),
        artifact_verifier=alternate_verifier,
        reproducibility_runner=_reproducibility_runner,
    )
    verified = GeneratedCadExecutor(
        tmp_path / "generated-verified",
        artifact_store=ContentAddressedArtifactStore(tmp_path / "artifacts-verified"),
        router=_Router(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )
    verified_bounded = GeneratedCadExecutor(
        tmp_path / "generated-verified-bounded",
        artifact_store=ContentAddressedArtifactStore(tmp_path / "artifacts-verified-bounded"),
        router=_Router(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        verification_max_iterations=2,
        **_verification_kwargs(),
    )

    first_hash = first._execution_tool_hash(containment_backend="fixture-generated-containment")
    second_hash = second._execution_tool_hash(containment_backend="fixture-generated-containment")
    verified_hash = verified._execution_tool_hash(
        containment_backend="fixture-generated-containment"
    )
    bounded_hash = verified_bounded._execution_tool_hash(
        containment_backend="fixture-generated-containment"
    )

    assert len(first_hash) == 64
    assert len(second_hash) == 64
    assert first_hash != second_hash
    assert verified_hash != first_hash
    assert bounded_hash != verified_hash
    assert len(first._source_policy_hash()) == 64


def test_execution_identity_binds_partial_config_and_rejects_opaque_closures(
    tmp_path: Path,
) -> None:
    def configured_verifier(
        *args: Any,
        mode: str,
        **kwargs: Any,
    ) -> CadResult:
        del mode
        return _artifact_verifier(*args, **kwargs)

    first = GeneratedCadExecutor(
        tmp_path / "partial-first",
        artifact_store=ContentAddressedArtifactStore(tmp_path / "partial-artifacts-first"),
        router=_Router(),
        artifact_verifier=partial(configured_verifier, mode="first"),
        reproducibility_runner=_reproducibility_runner,
    )
    second = GeneratedCadExecutor(
        tmp_path / "partial-second",
        artifact_store=ContentAddressedArtifactStore(tmp_path / "partial-artifacts-second"),
        router=_Router(),
        artifact_verifier=partial(configured_verifier, mode="second"),
        reproducibility_runner=_reproducibility_runner,
    )

    assert first._execution_tool_hash(
        containment_backend="fixture-generated-containment"
    ) != second._execution_tool_hash(containment_backend="fixture-generated-containment")

    def closure_factory(enabled: bool):
        def opaque_verifier(*args: Any, **kwargs: Any) -> CadResult:
            if not enabled:
                raise AssertionError("configuration changed behavior")
            return _artifact_verifier(*args, **kwargs)

        return opaque_verifier

    opaque = GeneratedCadExecutor(
        tmp_path / "opaque",
        artifact_store=ContentAddressedArtifactStore(tmp_path / "opaque-artifacts"),
        router=_Router(),
        artifact_verifier=closure_factory(True),
        reproducibility_runner=_reproducibility_runner,
    )
    with pytest.raises(
        GeneratedCadRequestError,
        match="closure execution tools must declare",
    ):
        opaque._execution_tool_hash(containment_backend="fixture-generated-containment")


def test_generated_project_cache_requires_host_authenticated_build_binding(
    tmp_path: Path,
) -> None:
    host = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(tmp_path / "artifacts"),
        router=_Router(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
    )
    store = OwnerPrivateArtifactStore(tmp_path / "private-cas")
    module = GeneratedModuleSpec(
        module_id="fixture",
        path="source/parts/fixture.py",
        source=SOURCE,
    )
    source_ref = store.freeze_bytes(
        module.source.encode("utf-8"),
        expected_sha256=module.source_sha256,
    )
    step_ref = store.freeze_bytes(b"authenticated-step")
    stl_ref = store.freeze_bytes(b"authenticated-stl")
    frozen = FrozenGeneratedArtifacts(
        source=source_ref,
        step=step_ref,
        stl=stl_ref,
        bundle_sha256="a" * 64,
        graph_hash="b" * 64,
        root_hash="c" * 64,
        executed_nodes=(),
        reused_nodes=(),
    )
    measured_facts = {
        "canonical_stl_sha256": stl_ref.sha256,
        "canonical_stl_size_bytes": stl_ref.size_bytes,
        "is_valid": True,
        "reproducibility": {
            "clean_execution_count": 2,
            "source_sha256": module.source_sha256,
            "step_sha256": step_ref.sha256,
            "step_size_bytes": step_ref.size_bytes,
            "stl_sha256": stl_ref.sha256,
            "stl_size_bytes": stl_ref.size_bytes,
        },
        "volume_mm3": 1.0,
    }
    candidate = SimpleNamespace(
        containment_backend="fixture-generated-containment",
        frozen_artifacts=frozen,
        measured_facts=measured_facts,
        source_bytes=module.source.encode("utf-8"),
    )
    identity = GeneratedExecutionIdentity(
        tool_hash="d" * 64,
        policy_hash="e" * 64,
        prompt_hash="f" * 64,
        plugin_hash="1" * 64,
    )
    builder = _GeneratedCadProjectModuleBuilder(
        host,
        request=GeneratedCadRequest.from_text("make a sculptural vase"),
        contained_runner=None,
        store=store,
        identity=identity,
        prebuilt=candidate,
        cancelled=None,
        deadline=time.monotonic() + 60,
    )
    build = builder._freeze_candidate(
        module,
        candidate,
        CancellationToken(),
    )

    assert builder.validate_cached_build(
        module,
        build=build,
        cancellation=CancellationToken(),
    )

    tampered_facts = json.loads(json.dumps(build.to_mapping()["portable_facts"]))
    tampered_facts["verification"]["volume_mm3"] = 999.0
    tampered_facts["verification_sha256"] = hashlib.sha256(
        json.dumps(
            tampered_facts["verification"],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    tampered = replace(build, portable_facts=tampered_facts)

    assert (
        builder.validate_cached_build(
            module,
            build=tampered,
            cancellation=CancellationToken(),
        )
        is False
    )


def test_unknown_declared_requirement_verification_method_fails_closed() -> None:
    state = UniversalPlanner().plan(
        "make a sculptural vase",
        use_model=False,
    )
    requirement = state.spec.requirements[0].model_copy(
        update={"verification_method": "quantum certification"}
    )

    binding = _generated_requirement_verification(requirement)

    assert binding.supported is False
    assert binding.evidence_type is None
    assert "not provided" in (binding.limitation or "")


@pytest.mark.parametrize(
    "brief",
    [
        "a 24 tooth 5mm pitch pulley with a hex bore",
        "make a sculptural vase",
        # An ambiguous envelope is no longer parsed as an envelope; the brief is
        # accepted and verified structurally only rather than rejected.
        "overall 10 x 10 x 20 mm, but overall envelope 11 x 10 x 20 mm",
    ],
)
def test_free_form_brief_without_envelope_parses_without_raising(brief: str) -> None:
    request = GeneratedCadRequest.from_text(f"{GENERATED_CAD_OPT_IN_PREFIX} {brief}")

    assert request.overall_size_mm is None
    assert request.tolerance_mm is None
    part_brief = request.to_part_brief(output_root=Path("runs"))
    assert part_brief.assertions == ()
    assert part_brief.allow_no_assertions is True
    assert part_brief.parameters == {}
    assert GeneratedCadRequest.from_payload(request.to_payload()) == request


def test_with_envelope_request_locks_its_backward_compatible_hash() -> None:
    request = GeneratedCadRequest.from_text(REQUEST)

    # Locking a concrete digest guards the byte-for-byte serialization that the
    # coordinator and persisted plans depend on.
    assert (
        request.request_sha256 == "f8ceeb37a9229f50106de29d60a9c1cb80812f8a4ae098924163edce850adac9"
    )
    assert request.overall_size_mm == pytest.approx((101.6, 76.2, 50.8))
    assert request.tolerance_mm == 0.1
    assert GeneratedCadRequest.from_payload(request.to_payload()) == request


def test_failed_vision_response_is_retained_with_diagnostic_metadata(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )
    workspace = executor._workspace_for(
        GeneratedCadRequest.from_text(REQUEST),
        generation="gen-vision-failure-log",
    )
    raw_response = 'Inspection result:\n{"feature_inspections": []}'
    diagnostic = (
        "vision inspection returned invalid JSON: model output starts with a non-JSON prefix"
    )

    response_relative, metadata_relative = _record_failed_vision_response(
        workspace,
        execution_id="exec-vision-failure-log",
        model_id="glm-5v-turbo",
        raw_response=raw_response,
        diagnostic=diagnostic,
    )

    assert (workspace.root / response_relative).read_text() == raw_response
    metadata = json.loads((workspace.root / metadata_relative).read_text())
    assert metadata == {
        "byte_count": len(raw_response.encode()),
        "diagnostic": diagnostic,
        "execution_id": "exec-vision-failure-log",
        "model_id": "glm-5v-turbo",
        "response_path": response_relative,
        "response_sha256": hashlib.sha256(raw_response.encode()).hexdigest(),
        "schema": "lattice.vision-response-failure/v1",
        "status": "not_attempted",
    }

    # The failure files participate in the workspace root hash. A retry can
    # therefore reopen and verify this same retained workspace instead of
    # crashing on an unindexed logs/vision path.
    root_hash = workspace.verify()
    assert GeneratedEngineeringWorkspace.open(workspace.root).verify() == root_hash
    retry_workspace = executor._workspace_for(
        GeneratedCadRequest.from_text(REQUEST),
        generation="gen-vision-failure-log",
    )
    assert retry_workspace.verify() == root_hash


def test_zai_multimodal_never_promotes_reasoning_to_contract_content() -> None:
    model = object.__new__(ZAIModel)
    model.model_id = "fixture-vision"
    response = {
        "choices": [
            {
                "message": {
                    "content": "",
                    "reasoning_content": '{"feature_inspections": []}',
                }
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20},
    }

    with pytest.raises(
        ZAIResponseContentError,
        match="reasoning_content was populated; reasoning is not accepted",
    ):
        model._multimodal_result(response, image_count=1)


def test_canonical_workspace_is_planned_once_and_reused_on_reopen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )
    request = GeneratedCadRequest.from_text(REQUEST)
    original_plan = UniversalPlanner.plan
    calls = 0

    def counted_plan(self, *args: Any, **kwargs: Any):
        nonlocal calls
        calls += 1
        return original_plan(self, *args, **kwargs)

    monkeypatch.setattr(UniversalPlanner, "plan", counted_plan)
    first = executor._workspace_for(request, generation="gen-canonical-reopen")
    second = executor._workspace_for(request, generation="gen-canonical-reopen")

    assert calls == 1
    assert first.root == second.root
    state = UniversalProjectState.model_validate(
        second.manifest.design_state["universal_project_state"]
    )
    envelope = {
        parameter.symbol: parameter
        for parameter in state.spec.parameters
        if parameter.symbol.startswith("overall_")
    }
    assert set(envelope) == {
        "overall_x_mm",
        "overall_y_mm",
        "overall_z_mm",
    }
    assert [envelope[key].canonical_value for key in sorted(envelope)] == pytest.approx(
        [0.1016, 0.0762, 0.0508]
    )


def test_request_mismatched_canonical_state_fails_closed() -> None:
    first = GeneratedCadRequest.from_text(REQUEST)
    second = GeneratedCadRequest.from_text(
        "Create a different solid with an overall envelope of 10 x 20 x 30 mm."
    )
    second_state = GeneratedCadExecutor._canonical_state_for_request(second)
    mismatched = GeneratedCadExecutor._design_state_for(second, second_state)

    with pytest.raises(GeneratedCadExecutionError, match="incompatible"):
        GeneratedCadExecutor._validated_canonical_state(first, mismatched)


def test_request_payload_hash_rejects_dimension_tampering() -> None:
    payload = GeneratedCadRequest.from_text(REQUEST).to_payload()
    payload["overall_size_mm"][0] = 999.0

    with pytest.raises(GeneratedCadRequestError, match="hash is stale"):
        GeneratedCadRequest.from_payload(payload)


def test_request_and_verification_bind_the_labelled_envelope_not_an_earlier_feature() -> None:
    request = GeneratedCadRequest.from_text(
        f"{GENERATED_CAD_OPT_IN_PREFIX} make a base 20 x 30 x 5 mm with an "
        "overall envelope of 100 x 60 x 20 mm"
    )

    assert request.overall_size_mm == (100.0, 60.0, 20.0)


def test_executor_forces_generated_mode_skips_admission_and_publishes_bound_refs(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    store = _RecordingBatchStore(artifact_root)
    router = _Router()
    factory = _LoopFactory()
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=store,
        router=router,
        generation_loop_factory=factory,
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )
    request = GeneratedCadRequest.from_text(REQUEST)

    cancellation = SimpleNamespace(is_set=lambda: False)
    result = executor.execute(
        request.to_payload(),
        generation="gen-fixture",
        execution_id="plan-fixture",
        prior_failure="first source missed the helical twist",
        cancelled=cancellation,
    )

    assert router.calls[0]["task"] == "cad_authoring"
    assert router.calls[0]["cancel"] is cancellation
    assert router.calls[0]["deadline"] > time.monotonic()
    loop = factory.instances[0]
    assert loop.trust_mode == "generated_cad"
    assert loop.admit_survivors is False
    assert loop.prior_failures == ["first source missed the helical twist"]
    assert [item["kind"] for item in result["artifacts"]] == [
        "part_ir",
        "script",
        "construction_record",
        "step",
        "stl",
    ]
    assert len(store.batches) == 1
    assert [item.kind for item in store.batches[0]] == [
        "part_ir",
        "script",
        "construction_record",
        "step",
        "stl",
    ]
    published_manifest = json.loads(store.batches[0][0].content)
    construction_record_bytes = store.batches[0][2].content
    construction_record = json.loads(construction_record_bytes)
    assert construction_record["contract_version"] == CONSTRUCTION_RECORD_CONTRACT_VERSION
    assert (
        construction_record["artifact"]["sha256"]
        == hashlib.sha256(store.batches[0][3].content).hexdigest()
    )
    assert construction_record["recipe"]["source"] == store.batches[0][1].content.decode()
    assert published_manifest["construction_record"] == {
        "contract_version": CONSTRUCTION_RECORD_CONTRACT_VERSION,
        "sha256": hashlib.sha256(construction_record_bytes).hexdigest(),
        "size_bytes": len(construction_record_bytes),
        "step_sha256": construction_record["artifact"]["sha256"],
    }
    freeze_graph = published_manifest["measured_facts"]["artifact_freeze_execution_graph"]
    assert set(freeze_graph["executed_nodes"]) == {
        "freeze.bundle",
        "freeze.source",
        "freeze.step",
        "freeze.stl",
    }
    assert freeze_graph["reused_nodes"] == []
    assert len(freeze_graph["graph_hash"]) == 64
    assert len(freeze_graph["root_hash"]) == 64
    for kind in ("source", "step", "stl"):
        frozen = freeze_graph[kind]
        assert frozen["logical_id"] == f"sha256-{frozen['sha256']}"
    provenance = result["output"]["execution_provenance"]
    assert provenance["request_sha256"] == request.request_sha256
    assert provenance["containment_backend"] == "fixture-generated-containment"
    assert provenance["model_usage"][0]["purpose"] == "generated_cad_authoring"
    workspace_roots = list((executor.root / "workspaces").iterdir())
    assert len(workspace_roots) == 1
    workspace = GeneratedEngineeringWorkspace.open(workspace_roots[0])
    canonical_state = UniversalProjectState.model_validate(
        workspace.manifest.design_state["universal_project_state"]
    )
    canonical_requirement_ids = frozenset(
        requirement.id for requirement in canonical_state.spec.requirements if requirement.mandatory
    )
    assert workspace.manifest.project_id == canonical_state.spec.project_id
    assert workspace.manifest.design_state["design_graph"] == canonical_state.graph.model_dump(
        mode="json"
    )
    assert provenance["canonical_state_sha256"] == canonical_state.state_hash
    assert provenance["canonical_graph_sha256"] == canonical_state.graph.canonical_hash()
    assert provenance["canonical_state_revision_id"] == canonical_state.spec.revision_id
    assert workspace.manifest.publication_status == "verified_for_stated_requirements"
    assert published_manifest["publication_limitations"] == []
    assert published_manifest["coverage_classes"] == []
    assert workspace.manifest.reproducibility_status == "reproducible"
    assert workspace.accepted_source_revision == provenance["workspace_revision_id"]
    assert workspace.verify() == provenance["workspace_root_sha256"]
    accepted_source = workspace.accepted_source_record
    assert accepted_source is not None
    assert len(accepted_source.accepted_evidence_ids) == len(canonical_requirement_ids)
    persisted_candidate = json.loads(
        (workspace.root / "exports" / "publication.json").read_text(encoding="utf-8")
    )["candidate"]
    persisted_evidence = persisted_candidate["evidence"]
    assert {tuple(record["requirement_ids"]) for record in persisted_evidence} == {
        (requirement_id,) for requirement_id in canonical_requirement_ids
    }
    evidence_types = {record["evidence_type"] for record in persisted_evidence}
    assert evidence_types <= {
        "contained-dimensional-geometry-inspection",
        "contained-geometry-inspection",
    }
    assert "contained-dimensional-geometry-inspection" in evidence_types
    evidence_by_requirement = {
        record["requirement_ids"][0]: record for record in persisted_evidence
    }
    for rule in persisted_candidate["requirements"]:
        evidence = evidence_by_requirement[rule["requirement_id"]]
        assert evidence["method"] in rule["accepted_methods"]
        assert set(rule["required_input_hashes"]) <= set(evidence["input_hashes"])
        assert set(rule["required_criterion_ids"]) <= set(evidence["criterion_ids"])
    assert len(workspace.manifest.prompt_versions["entries"]) == 7
    assert workspace.source_files() == {"source/parts/generated_part.py": SOURCE.encode()}
    checkpoint_phases = [
        checkpoint.cache_state["generated_cad_repair"]["phase"]
        for checkpoint in workspace.checkpoints
    ]
    assert {
        "provider-call-reserved",
        "provider-call-settled",
        "candidate-prepared",
        "publication-approved",
    }.issubset(checkpoint_phases)
    final_repair_state = RepairStateMachine.from_checkpoint_payload(
        max(
            workspace.checkpoints,
            key=lambda checkpoint: checkpoint.timestamp or "",
        ).cache_state["generated_cad_repair"]["repair_state"]
    )
    assert final_repair_state.passing_requirement_ids == canonical_requirement_ids
    assert final_repair_state.budget.model_calls_used == 1
    for ref in result["artifacts"]:
        resolved = store.resolve(
            ref["id"],
            expected_sha256=ref["sha256"],
            generation="gen-fixture",
        )
        assert resolved.path.is_file()
        assert str(tmp_path) not in resolved.path.read_text(
            encoding="utf-8",
            errors="ignore",
        )


def test_emitted_witness_is_published_bound_and_drives_incidence(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    store = _RecordingBatchStore(artifact_root)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=store,
        router=_WitnessRouter(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )

    result = executor.execute(
        GeneratedCadRequest.from_text(REQUEST).to_payload(),
        generation="gen-witness",
        execution_id="plan-witness",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    assert [item["kind"] for item in result["artifacts"]] == [
        "part_ir",
        "script",
        "construction_record",
        "construction_witness",
        "step",
        "stl",
    ]
    published = {item.kind: item for item in store.batches[0]}
    witness_raw = json.loads(published["construction_witness"].content)
    step_sha256 = hashlib.sha256(published["step"].content).hexdigest()
    construction_record_sha256 = hashlib.sha256(
        published["construction_record"].content
    ).hexdigest()
    construction_record = json.loads(published["construction_record"].content)
    executed_source = published["script"].content.decode()
    assert "LATTICE_CONSTRUCTION_WITNESSES_V1" in executed_source
    assert construction_record["recipe"]["source"] == (
        construction_source_without_witnesses(executed_source)
    )
    witness_manifest = validate_witness_manifest(
        witness_raw,
        expected_artifact_sha256=step_sha256,
        expected_construction_record_sha256=construction_record_sha256,
    )
    witness = witness_manifest.witnesses[0]
    assert isinstance(witness, SweptCenterlineWitness)
    assert witness_raw["artifact_sha256"] == step_sha256
    assert witness_raw["construction_record_sha256"] == construction_record_sha256
    part_manifest = json.loads(published["part_ir"].content)
    assert part_manifest["construction_witness"] == {
        "construction_record_sha256": construction_record_sha256,
        "contract_version": "lattice.construction-witness/1",
        "sha256": hashlib.sha256(published["construction_witness"].content).hexdigest(),
        "size_bytes": len(published["construction_witness"].content),
        "step_sha256": step_sha256,
    }

    matching_tube = cq.Workplane("YZ").circle(3.0).circle(2.0).extrude(10.0)
    matching_boundary = TriangleBoundaryOracle.from_cadquery_shape(matching_tube)
    correct = IncidenceChecker(
        matching_boundary,
        replay_admissible=True,
    ).verify_swept_centerline(witness, expected_bore_diameter_mm=4.0)
    assert correct.status == "verified_correct"

    wrong_tube = cq.Workplane("YZ").circle(3.0).circle(1.5).extrude(10.0)
    wrong_boundary = TriangleBoundaryOracle.from_cadquery_shape(wrong_tube)
    liar = IncidenceChecker(
        wrong_boundary,
        replay_admissible=True,
    ).verify_swept_centerline(witness, expected_bore_diameter_mm=4.0)
    assert liar.status == "verified_wrong"

    corrupted = json.loads(published["construction_witness"].content)
    corrupted["construction_record_sha256"] = "0" * 64
    with pytest.raises(WitnessContractError, match="construction record"):
        validate_witness_manifest(
            corrupted,
            expected_artifact_sha256=step_sha256,
            expected_construction_record_sha256=construction_record_sha256,
        )


def test_capability_gap_registers_evidenced_plugin_and_restores_exact_hash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_orchestrator.generated_cad.detect_capabilities",
        _strong_generated_capabilities,
    )
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    store = _RecordingBatchStore(artifact_root)
    router = _Router()
    rebuild_calls: list[str] = []

    def counted_rebuild(
        source: str,
        params: dict[str, Any],
        out_dir: str | Path,
        **kwargs: Any,
    ) -> CadResult:
        rebuild_calls.append(source)
        return _reproducibility_runner(source, params, out_dir, **kwargs)

    counted_rebuild.generated_cad_cache_identity = {  # type: ignore[attr-defined]
        "runner": "fixture-counted-rebuild",
        "version": 1,
    }

    generated_root = tmp_path / "generated"
    request = GeneratedCadRequest.from_text(REQUEST)
    executor = GeneratedCadExecutor(
        generated_root,
        artifact_store=store,
        router=router,
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=counted_rebuild,
        **_verification_kwargs(),
    )
    result = executor.execute(
        request.to_payload(),
        generation="gen-plugin-live",
        execution_id="plan-plugin-live",
        prior_failure=(
            "unsupported capability: the native operation catalog cannot express "
            "the required composition"
        ),
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    host_input = json.loads(router.calls[0]["prompt"].split("\nLATTICE_HOST_INPUT_JSON\n", 1)[1])
    contract = host_input["patch_contract"]
    assert contract["allowed_edit_scope"] == ["source/plugins/generated_part.py"]
    assert contract["declared_tests"] == [
        "test-contained-execution",
        "test-source-policy",
        "test-artifact-verification",
    ]
    assert contract["expected_artifacts"] == ["artifact-step", "artifact-stl"]
    assert contract["expected_intent"] == "plugin"
    assert contract["preserve_requirements"]
    assert contract["target_diagnostics"] == ["DIAG-capability-limit-reached"]
    assert rebuild_calls == [SOURCE, SOURCE]
    assert len(store.batches) == 1
    published_manifest = json.loads(store.batches[0][0].content)
    assert published_manifest["plugin_hashes"]
    plugin_hash = published_manifest["plugin_hashes"][0]
    assert published_manifest["measured_facts"]["tool_plugin"] == {
        "plugin_hash": plugin_hash,
        "plugin_id": "project.generated_part_builder",
        "run_id": "run-"
        + hashlib.sha256(b"generated-part-builder:plan-plugin-live").hexdigest()[:24],
        "scope": "workspace",
    }
    assert (
        published_manifest["measured_facts"]["reproducibility"]["source_sha256"]
        == hashlib.sha256(SOURCE.encode()).hexdigest()
    )
    assert (
        published_manifest["measured_facts"]["plugin_post_registration_rebuild"]["step_sha256"]
        == hashlib.sha256(b"fixture-step").hexdigest()
    )

    workspace_root = next((generated_root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    assert workspace.source_files() == {"source/plugins/generated_part.py": SOURCE.encode()}
    registration_checkpoints = [
        checkpoint for checkpoint in workspace.checkpoints if checkpoint.plugin_registrations
    ]
    assert registration_checkpoints
    registration = registration_checkpoints[-1].plugin_registrations[0]
    assert registration == {
        "content_hash": plugin_hash.removeprefix("sha256:"),
        "plugin_id": "project.generated_part_builder",
        "scope": "workspace",
        "sdk_version": "1.0.0",
        "version": "1.0.0",
    }
    assert registration["content_hash"] in (registration_checkpoints[-1].artifact_hashes.values())

    restored = GeneratedCadExecutor(
        generated_root,
        artifact_store=store,
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=counted_rebuild,
        **_verification_kwargs(),
    )
    restored_binding = restored._restore_part_builder_plugin_binding(
        workspace,
        execution_id="plan-plugin-live",
    )
    assert restored_binding is not None
    assert restored_binding.plugin_hash == plugin_hash
    registry, writer = restored._tool_plugin_registry(
        workspace,
        execution_id="plan-plugin-live",
    )
    accepted = registry.resolve("project.generated_part_builder", plugin_hash)
    assert accepted.state is ToolPluginState.ACCEPTED_PROJECT
    assert accepted.actual_source_hashes == {
        "source/plugins/generated_part.py": (
            "sha256:" + hashlib.sha256(SOURCE.encode()).hexdigest()
        )
    }
    evidence_stages = (
        "source_policy",
        "compile",
        "adversarial_tests",
        "acceptance_tests",
    )
    assert set(accepted.evidence) == set(evidence_stages)
    for stage in evidence_stages:
        evidence_id = accepted.evidence[stage]
        report = registry.evidence_report(evidence_id)
        assert report.passed is True
        assert report.checks_run == writer.expected_checks(accepted, stage)
        if stage != "source_policy":
            assert report.containment_backend == "fixture-generated-containment"
            assert report.strong_untrusted is True

    assert result["output"]["status"] == "success"


def test_revoked_restored_plugin_cannot_publish_another_artifact_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_orchestrator.generated_cad.detect_capabilities",
        _strong_generated_capabilities,
    )
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    store = _RecordingBatchStore(artifact_root)
    generated_root = tmp_path / "generated"
    request = GeneratedCadRequest.from_text(REQUEST)
    factory = _LoopFactory()

    first = GeneratedCadExecutor(
        generated_root,
        artifact_store=store,
        router=_Router(),
        generation_loop_factory=factory,
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )
    first.execute(
        request.to_payload(),
        generation="gen-plugin-revoked",
        execution_id="plan-plugin-revoked",
        prior_failure="capability limit reached by the native operation catalog",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )
    assert len(store.batches) == 1
    plugin_hash = json.loads(store.batches[0][0].content)["plugin_hashes"][0]
    workspace_root = next((generated_root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    registry, _writer = first._tool_plugin_registry(
        workspace,
        execution_id="plan-plugin-revoked",
    )
    revoked = registry.revoke(plugin_hash, "fixture operator revocation")
    assert revoked.state is ToolPluginState.REVOKED
    with pytest.raises(ToolPluginError, match="not accepted"):
        registry.resolve("project.generated_part_builder", plugin_hash)

    restored = GeneratedCadExecutor(
        generated_root,
        artifact_store=store,
        router=_Router(),
        generation_loop_factory=factory,
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )
    with pytest.raises(
        GeneratedCadExecutionError,
        match="checkpoint cannot be restored",
    ):
        restored.execute(
            request.to_payload(),
            generation="gen-plugin-revoked",
            execution_id="plan-plugin-revoked",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    assert len(store.batches) == 1


def test_plugin_acceptance_rejects_weak_or_mismatched_live_containment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_orchestrator.generated_cad.detect_capabilities",
        lambda: SimpleNamespace(
            backend="another-backend",
            filesystem_write_enforced=True,
            network_enforced=True,
            resource_limits=True,
            strong_generated_cad=True,
        ),
    )
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    store = _RecordingBatchStore(artifact_root)
    generated_root = tmp_path / "generated"
    executor = GeneratedCadExecutor(
        generated_root,
        artifact_store=store,
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )

    with pytest.raises(
        GeneratedCadExecutionError,
        match="matching live strong generated-CAD containment probe",
    ):
        executor.execute(
            GeneratedCadRequest.from_text(REQUEST).to_payload(),
            generation="gen-plugin-weak-containment",
            execution_id="plan-plugin-weak-containment",
            prior_failure="unsupported capability in native feature planning",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    assert store.batches == []
    _assert_no_published_artifacts(artifact_root)
    workspace_root = next((generated_root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    assert any(
        revision.full_file_hashes
        == {"source/plugins/generated_part.py": hashlib.sha256(SOURCE.encode()).hexdigest()}
        for revision in workspace.source_revisions
    )


def test_cancellation_after_atomic_commit_returns_the_complete_artifact_set(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    cancellation = Event()
    store = _CancelAfterCommittedBatchStore(artifact_root, cancellation)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=store,
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )

    result = executor.execute(
        GeneratedCadRequest.from_text(REQUEST).to_payload(),
        generation="gen-cancel-after-commit",
        execution_id="plan-cancel-after-commit",
        cancelled=cancellation,
    )

    assert cancellation.is_set()
    assert [item["kind"] for item in result["artifacts"]] == [
        "part_ir",
        "script",
        "construction_record",
        "step",
        "stl",
    ]
    for reference in result["artifacts"]:
        store.resolve(
            reference["id"],
            expected_sha256=reference["sha256"],
            generation="gen-cancel-after-commit",
        )


def test_restart_with_outstanding_provider_reservation_fails_closed(
    tmp_path: Path,
) -> None:
    class ProcessLossRouter(_Router):
        def call_with_usage_bounded(self, *args: Any, **kwargs: Any):
            self.calls.append({"interrupted": True})
            raise KeyboardInterrupt("fixture process loss inside provider call")

    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    request = GeneratedCadRequest.from_text(REQUEST)
    generated_root = tmp_path / "generated"
    first_router = ProcessLossRouter()
    first = GeneratedCadExecutor(
        generated_root,
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=first_router,
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )

    with pytest.raises(KeyboardInterrupt, match="inside provider call"):
        first.execute(
            request.to_payload(),
            generation="gen-provider-interruption",
            execution_id="plan-provider-interruption",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )
    assert len(first_router.calls) == 1

    resumed_router = _Router()
    resumed = GeneratedCadExecutor(
        generated_root,
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=resumed_router,
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )
    with pytest.raises(
        GeneratedCadExecutionError,
        match="interrupted provider call",
    ) as failure:
        resumed.execute(
            request.to_payload(),
            generation="gen-provider-interruption",
            execution_id="plan-provider-interruption",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    assert failure.value.model_usage_tainted is True
    assert resumed_router.calls == []
    workspace_root = next((generated_root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    latest = max(
        workspace.checkpoints,
        key=lambda checkpoint: checkpoint.timestamp or "",
    )
    assert latest.cache_state["generated_cad_repair"]["phase"] == "interrupted-provider-call"


def test_executor_repairs_one_strict_output_schema_failure_with_exact_usage(
    tmp_path: Path,
) -> None:
    class MalformedFirstRouter(_Router):
        def call_with_usage_bounded(
            self,
            task: str,
            prompt: str,
            *,
            attempt: int,
            max_tokens: int,
            cancel: Any,
            deadline: float,
        ) -> tuple[str, int, int]:
            if attempt == 0:
                self.calls.append(
                    {
                        "attempt": attempt,
                        "cancel": cancel,
                        "deadline": deadline,
                        "max_tokens": max_tokens,
                        "prompt": prompt,
                        "task": task,
                    }
                )
                return "not a PatchBundle", 11, 7
            return super().call_with_usage_bounded(
                task,
                prompt,
                attempt=attempt,
                max_tokens=max_tokens,
                cancel=cancel,
                deadline=deadline,
            )

    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    router = MalformedFirstRouter()
    result = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=router,
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    ).execute(
        GeneratedCadRequest.from_text(REQUEST).to_payload(),
        generation="gen-schema-repair",
        execution_id="plan-schema-repair",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    usage = result["output"]["execution_provenance"]["model_usage"]
    assert [(item["input_tokens"], item["output_tokens"]) for item in usage] == [
        (11, 7),
        (120, 40),
        (50, 10),
    ]
    assert [item["attempt"] for item in router.calls] == [0, 1]
    repaired_host = json.loads(router.calls[1]["prompt"].split("\nLATTICE_HOST_INPUT_JSON\n", 1)[1])
    assert repaired_host["protocol_failure"].startswith("DIAG-output-schema-violation")
    assert repaired_host["prompt"]["kind"] == "compiler_source_policy"


def test_executor_accepts_one_whole_response_json_fence(tmp_path: Path) -> None:
    class FencedRouter(_Router):
        def call_with_usage_bounded(self, *args: Any, **kwargs: Any):
            payload, input_tokens, output_tokens = super().call_with_usage_bounded(
                *args, **kwargs
            )
            return f"```json\n{payload}\n```", input_tokens, output_tokens

    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    result = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=FencedRouter(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    ).execute(
        GeneratedCadRequest.from_text(REQUEST).to_payload(),
        generation="gen-fenced-json",
        execution_id="plan-fenced-json",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    assert result["output"]["execution_provenance"]["workspace_revision_id"]


def test_executor_fails_closed_on_nonpassing_generation(tmp_path: Path) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(verdict=Verdict.REPAIRABLE),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )

    with pytest.raises(
        GeneratedCadExecutionError, match="deterministic repair attempts exhausted"
    ) as captured:
        executor.execute(
            GeneratedCadRequest.from_text(REQUEST).to_payload(),
            generation="gen-fixture",
            execution_id="plan-fixture",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    # A REPAIRABLE verdict now routes to reauthoring instead of terminating, so the
    # executor makes the initial attempt plus the configured reauthor attempts before
    # giving up.  The point of this test is unchanged: it must still FAIL CLOSED, and
    # no non-PASS candidate may reach publication.
    assert len(captured.value.model_usage) == 3
    # A score measures convergence for the machine. It is not a reason a person can act
    # on. The exact deterministic failure already exists in the retained feedback record;
    # dropping it here produced the unseen-standoff refusal
    # `latest score=(1, 0.125641262882)` while the useful fact -- which dimension failed,
    # what it measured, and what was expected -- was written elsewhere and hidden.
    assert "latest failure: fixture dimensions failed" in str(captured.value)


def test_executor_resumes_from_retained_failed_source_on_retry(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    router = _Router()
    factory = _LoopFactory(verdict=Verdict.REPAIRABLE)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=router,
        generation_loop_factory=factory,
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )
    payload = GeneratedCadRequest.from_text(REQUEST).to_payload()

    with pytest.raises(GeneratedCadExecutionError, match="did not pass"):
        executor.execute(
            payload,
            generation="gen-resume",
            execution_id="plan-resume",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )
    factory.verdict = Verdict.PASS
    result = executor.execute(
        payload,
        generation="gen-resume",
        execution_id="plan-resume",
        prior_failure="dimension verification failed",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    resumed_host = json.loads(router.calls[-1]["prompt"].split("\nLATTICE_HOST_INPUT_JSON\n", 1)[1])
    assert resumed_host["existing_source"] == {"source/parts/generated_part.py": SOURCE}
    assert resumed_host["prompt"]["kind"] == "dimensional"
    workspace_root = next((executor.root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    assert workspace.source_revisions[0].disposition is CandidateDisposition.FAILED
    assert (
        workspace.accepted_source_revision
        == (result["output"]["execution_provenance"]["workspace_revision_id"])
    )


def test_publication_gate_blocks_multi_solid_without_assembly_evidence(
    tmp_path: Path,
) -> None:
    def multi_solid_verifier(*args: Any, **kwargs: Any) -> CadResult:
        verified = _artifact_verifier(*args, **kwargs)
        verified.facts["solid_count"] = 2
        return verified

    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=multi_solid_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )

    with pytest.raises(
        GeneratedCadExecutionError,
        match="truthful capability limit",
    ) as captured:
        executor.execute(
            GeneratedCadRequest.from_text(REQUEST).to_payload(),
            generation="gen-multi-solid",
            execution_id="plan-multi-solid",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    assert captured.value.capability_limit is not None
    assert (
        "DIAG-publication-assembly-unsupported"
        in captured.value.capability_limit["blocking_diagnostics"]
    )
    _assert_no_published_artifacts(artifact_root)
    workspace_root = next((executor.root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    assert workspace.accepted_source_revision is None
    assert workspace.source_revisions[-1].disposition is CandidateDisposition.FAILED
    assert workspace.source_revisions[-1].failure_classification == "evidence_pending"


def test_publication_gate_never_treats_geometry_as_analysis_or_compliance_evidence(
    tmp_path: Path,
) -> None:
    brief = (
        "Create a sealed shape with an overall envelope of 101.6 x 76.2 x 50.8 mm; "
        "it must withstand a static load and comply with ASME Section VIII."
    )
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(brief),
    )

    with pytest.raises(
        GeneratedCadExecutionError,
        match="truthful capability limit",
    ) as captured:
        executor.execute(
            GeneratedCadRequest.from_text(brief).to_payload(),
            generation="gen-analysis-claim",
            execution_id="plan-analysis-claim",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    assert captured.value.capability_limit is not None
    assert (
        "DIAG-publication-analyses-unsupported"
        in captured.value.capability_limit["blocking_diagnostics"]
    )
    _assert_no_published_artifacts(artifact_root)
    workspace_root = next((executor.root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    assert workspace.manifest.publication_status == "draft"
    assert workspace.accepted_source_revision is None
    proof_obligations = [
        projected["proof_obligations"]
        for projected in workspace.manifest.design_state["requirements"]
    ]
    assert any(item["analyses_required"] is True for item in proof_obligations)
    assert any(item["standards_review_required"] is True for item in proof_obligations)


@pytest.mark.parametrize(
    "brief",
    [
        "Create a self-locking latch",
        "Create a failsafe widget",
        "Create a moving ring",
        "Create a locking ring",
        "Create a sealing ring",
        "Create a mobile ring",
        "Create an active ring",
        "Create a dynamic ring",
        "Create a sprung ring",
        "Create a pump",
        "Create a valve",
        "Create a motor",
        "Create a brake",
        "Create a clutch",
        "Create a circular actuator",
        "Create a solid pump",
        "Create a solid valve",
        "Create a circular solid actuator",
        "Create geometric clutch",
    ],
)
def test_publication_gate_blocks_behavioral_or_unclassified_claims(
    tmp_path: Path,
    brief: str,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(brief),
    )

    with pytest.raises(
        GeneratedCadExecutionError,
        match="truthful capability limit",
    ) as captured:
        executor.execute(
            GeneratedCadRequest.from_text(brief).to_payload(),
            generation="gen-functional-claim",
            execution_id="plan-functional-claim",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    assert captured.value.capability_limit is not None
    assert (
        "DIAG-publication-requirement-evidence-unsupported"
        in captured.value.capability_limit["blocking_diagnostics"]
    )
    assert captured.value.capability_limit["requirements_unverified"]
    _assert_no_published_artifacts(artifact_root)
    workspace_root = next((executor.root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    projected = workspace.manifest.design_state["requirements"][0]
    assert projected["evidence_rule"]["accepted_evidence_types"] == []
    assert projected["verification"]["supported"] is False
    assert workspace.accepted_source_revision is None
    assert workspace.export_manifest()["accepted_evidence_ids"] == []


def test_failed_internal_vision_never_accepts_or_publishes_a_candidate(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        verification_capture=_Capture(),
        verification_inspector=_Inspector((False,)),
        verification_measurements=_Measurements((101.6, 76.2, 50.8)),
        verification_max_iterations=1,
    )

    with pytest.raises(
        GeneratedCadExecutionError,
        match="did not pass visual verification",
    ):
        executor.execute(
            GeneratedCadRequest.from_text(REQUEST).to_payload(),
            generation="gen-vision-fail",
            execution_id="plan-vision-fail",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    _assert_no_published_artifacts(artifact_root)
    workspace_root = next((executor.root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    assert workspace.manifest.publication_status == "draft"
    assert workspace.accepted_source_revision is None


def test_nondeterministic_clean_rebuild_is_retained_but_never_published(
    tmp_path: Path,
) -> None:
    def nondeterministic_runner(
        _source: str,
        _params: dict[str, Any],
        out_dir: str | Path,
        **_kwargs: Any,
    ) -> CadResult:
        root = Path(out_dir)
        step_path = root / "part.step"
        stl_path = root / "part.stl"
        step_path.write_bytes(b"different-step")
        stl_path.write_bytes(b"fixture-stl")
        return CadResult(
            status="ok",
            containment_backend="fixture-generated-containment",
            facts={
                "exports": {
                    "step": str(step_path),
                    "stl": str(stl_path),
                }
            },
        )

    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=nondeterministic_runner,
        **_verification_kwargs(),
    )

    with pytest.raises(GeneratedCadExecutionError, match="nondeterministic"):
        executor.execute(
            GeneratedCadRequest.from_text(REQUEST).to_payload(),
            generation="gen-nondeterministic",
            execution_id="plan-nondeterministic",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    _assert_no_published_artifacts(artifact_root)
    workspace_root = next((executor.root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    assert workspace.accepted_source_revision is None
    assert workspace.source_revisions[-1].failure_classification == ("nondeterministic_result")


def test_failed_generation_exposes_only_exact_settled_authoring_usage(
    tmp_path: Path,
) -> None:
    coordinator, factory, _capture, _measurements = _coordinator(tmp_path)
    factory.verdict = Verdict.REPAIRABLE

    outcome = coordinator.start_turn(
        REQUEST,
        settings={"mode": "advanced", "max_repair_attempts": 0},
    )

    assert outcome.status == "failed"
    assert len(outcome.model_usage) == 1
    assert outcome.model_usage[0].purpose == "generated_cad_authoring"
    assert outcome.model_usage[0].input_tokens == 120
    assert outcome.model_usage[0].output_tokens == 40
    assert outcome.verification_report is None


def test_executor_cancellation_before_authoring_spends_no_model_call(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    router = _Router()
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=router,
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )

    with pytest.raises(GeneratedCadExecutionError, match="was canceled"):
        executor.execute(
            GeneratedCadRequest.from_text(REQUEST).to_payload(),
            generation="gen-fixture",
            execution_id="plan-fixture",
            cancelled=SimpleNamespace(is_set=lambda: True),
        )

    assert router.calls == []


def test_executor_cancellation_quiesces_an_active_bounded_authoring_call(
    tmp_path: Path,
) -> None:
    class BlockingRouter(_Router):
        def __init__(self) -> None:
            super().__init__()
            self.entered = Event()

        def call_with_usage_bounded(
            self,
            task: str,
            prompt: str,
            *,
            attempt: int,
            max_tokens: int,
            cancel: Any,
            deadline: float,
        ) -> tuple[str, int, int]:
            self.entered.set()
            while not cancel.is_set() and time.monotonic() < deadline:
                time.sleep(0.005)
            raise TimeoutError("fixture bounded authoring stopped")

    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    router = BlockingRouter()
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=router,
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )
    cancellation = Event()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            executor.execute,
            GeneratedCadRequest.from_text(REQUEST).to_payload(),
            generation="gen-fixture",
            execution_id="plan-fixture",
            cancelled=cancellation,
            deadline=time.monotonic() + 5.0,
        )
        assert router.entered.wait(1)
        started = time.monotonic()
        cancellation.set()
        with pytest.raises(GeneratedCadExecutionError) as captured:
            future.result(timeout=1)

    assert time.monotonic() - started < 1.0
    assert captured.value.model_usage_tainted is True


class _Runtime:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("generated-CAD turns execute through their dedicated executor")


class _NativePlanExecutor:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a complete native capability gap must promote before execution")


class _Capture:
    def __init__(self) -> None:
        self.views: list[str] = []

    def generated_cad_cache_identity(self) -> dict[str, object]:
        return {"adapter": "fixture-capture", "version": 1}

    def capture(self, model: object, view_id: str) -> bytes:
        assert isinstance(model, dict)
        assert model["contract_version"] == "lattice.generated-cad-artifact/2"
        assert Path(model["construction_record_path"]).is_file()
        assert Path(model["step_path"]).is_file()
        assert Path(model["stl_path"]).is_file()
        assert view_id in CANONICAL_VIEW_IDS
        self.views.append(view_id)
        return b"\x89PNG\r\n\x1a\n" + view_id.encode()


class _Inspector:
    def __init__(self, passes: tuple[bool, ...] = (True,)) -> None:
        self.passes = passes
        self.calls = 0

    def generated_cad_cache_identity(self) -> dict[str, object]:
        return {
            "adapter": "fixture-inspector",
            "passes": list(self.passes),
        }

    def inspect(self, _brief: str, required_feature_ids, views) -> VisionInspection:
        assert [item.view_id for item in views] == list(CANONICAL_VIEW_IDS)
        passed = self.passes[min(self.calls, len(self.passes) - 1)]
        self.calls += 1
        return VisionInspection(
            features=tuple(
                FeatureInspection(
                    feature_id=feature_id,
                    status="pass" if passed else "fail",
                    note="seven-view fixture inspection",
                )
                for feature_id in required_feature_ids
            ),
            usage=ModelUsage(
                provider="z.ai",
                model_id="glm-5.2",
                purpose="vision_inspection",
                input_tokens=50,
                output_tokens=10,
                input_usd_per_mtok=1.2,
                output_usd_per_mtok=4.1,
            ),
        )


class _Measurements:
    def __init__(self, size_mm: tuple[float, float, float]) -> None:
        self.size_mm = size_mm
        self.calls: list[str] = []

    def generated_cad_cache_identity(self) -> dict[str, object]:
        return {
            "adapter": "fixture-measurements",
            "size_mm": list(self.size_mm),
        }

    def run(self, model: object, check_id: str) -> dict[str, Any]:
        assert isinstance(model, dict)
        self.calls.append(check_id)
        if check_id == "artifact_integrity":
            return {
                "implementation_status": "implemented",
                "tool_id": check_id,
                "actual": {
                    "is_valid": True,
                    "solid_count": 1,
                    "volume_mm3": 1.0,
                    "watertight": True,
                },
                "method": "independent_step_and_canonical_stl_fixture",
            }
        return {
            "implementation_status": "implemented",
            "tool_id": check_id,
            "actual": {"size_mm": list(self.size_mm)},
            "method": "independent_step_brep_bounding_box",
        }


class _RadialMeasurements:
    def __init__(
        self,
        *,
        blade_count: int = 12,
        sweep_deg: float = 25.0,
        implementation_status: str = "implemented",
    ) -> None:
        self.blade_count = blade_count
        self.sweep_deg = sweep_deg
        self.implementation_status = implementation_status
        self.calls: list[str] = []

    def generated_cad_cache_identity(self) -> dict[str, object]:
        return {
            "adapter": "fixture-radial-blade-measurements",
            "blade_count": self.blade_count,
            "implementation_status": self.implementation_status,
            "sweep_deg": self.sweep_deg,
        }

    def run(self, model: object, check_id: str) -> dict[str, Any]:
        assert isinstance(model, dict)
        self.calls.append(check_id)
        if check_id == "artifact_integrity":
            return {
                "implementation_status": "implemented",
                "tool_id": check_id,
                "actual": {
                    "is_valid": True,
                    "solid_count": 1,
                    "volume_mm3": 1.0,
                    "watertight": True,
                },
                "method": "independent_step_and_canonical_stl_fixture",
            }
        assert check_id == "radial_blade_pattern"
        if self.implementation_status != "implemented":
            return {
                "implementation_status": self.implementation_status,
                "message": "fixture produced no radial blade evidence",
            }
        return {
            "implementation_status": "implemented",
            "tool_id": check_id,
            "actual": {
                "blade_count": self.blade_count,
                "median_sweep_deg": self.sweep_deg,
                "per_blade_sweep_deg": [self.sweep_deg] * self.blade_count,
            },
            "method": "opencascade_radial_section_tracking",
        }


class _StructuralMeasurements:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def generated_cad_cache_identity(self) -> dict[str, object]:
        return {"adapter": "fixture-structural-measurements", "version": 1}

    def run(self, model: object, check_id: str) -> dict[str, Any]:
        assert isinstance(model, dict)
        self.calls.append(check_id)
        return {
            "implementation_status": "implemented",
            "tool_id": check_id,
            "actual": {
                "is_valid": True,
                "solid_count": 1,
                "volume_mm3": 1.0,
                "watertight": True,
            },
            "method": "independent_step_and_canonical_stl_fixture",
        }


def _verification_kwargs(
    request_text: str = REQUEST,
) -> dict[str, Any]:
    request = GeneratedCadRequest.from_text(request_text)
    measurements: Any = (
        _Measurements(request.overall_size_mm)
        if request.overall_size_mm is not None
        else _StructuralMeasurements()
    )
    return {
        "verification_capture": _Capture(),
        "verification_inspector": _Inspector(),
        "verification_measurements": measurements,
    }


def _registry() -> CapabilityRegistry:
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    return CapabilityRegistry(
        [
            ProviderDescriptor(
                protocol_version=1,
                provider_id="fixture.provider",
                tool_id="fixture.read",
                version="1.0.0",
                description="Fixture registry descriptor.",
                input_schema=schema,
                output_schema=schema,
                category="inspection",
                risk_class="low",
                required_containment="none",
                required_capabilities=(),
                produced_artifact_types=(),
                required_evidence=(),
                timeout_seconds=1,
                cancellation_behavior="cooperative",
            )
        ]
    )


def _coordinator(
    tmp_path: Path,
    *,
    configured: bool = True,
    containment: bool = True,
    inspector: _Inspector | None = None,
    router: _Router | None = None,
    native_executor: Any | None = None,
) -> tuple[AssistantCoordinator, _LoopFactory, _Capture, _Measurements]:
    artifact_root = tmp_path / "coordinator-artifacts"
    artifact_root.mkdir(mode=0o700)
    store = ContentAddressedArtifactStore(artifact_root)
    factory = _LoopFactory()
    router = router or _Router()
    capture = _Capture()
    measurements = _Measurements((101.6, 76.2, 50.8))
    vision = inspector or _Inspector()
    executor = (
        GeneratedCadExecutor(
            tmp_path / "coordinator-generated",
            artifact_store=store,
            router=router,
            generation_loop_factory=factory,
            artifact_verifier=_artifact_verifier,
            reproducibility_runner=_reproducibility_runner,
            verification_capture=capture,
            verification_inspector=vision,
            verification_measurements=measurements,
            verification_max_iterations=2,
        )
        if configured and containment
        else None
    )
    coordinator = AssistantCoordinator(
        tmp_path / "coordinator-state",
        registry=_registry(),
        runtime=_Runtime(),
        router=router,
        artifact_reader=store,
        generated_cad_executor=executor,
        generated_cad_capture=capture if executor is not None else None,
        generated_cad_measurements=measurements if executor is not None else None,
        generated_cad_configured=configured,
        generated_cad_containment_available=containment,
        build_plan_authorer=FullPlanAuthorer(router),
        build_plan_executor=native_executor or _NativePlanExecutor(),
        # Existing verification adapters remain an all-or-none constructor
        # contract; the generated route deliberately uses its separate pair.
        verification_capture=capture,
        verification_inspector=vision,
        verification_measurements=measurements,
        verification_max_iterations=2,
        id_factory=iter(f"fixture-{index}" for index in range(1, 500)).__next__,
    )
    return coordinator, factory, capture, measurements


def test_hard_part_workspace_derives_contract_from_complete_brief(
    tmp_path: Path,
) -> None:
    brief = (
        "Create a turbocharger compressor wheel with a contoured hub, a 54 mm "
        "exducer outside diameter, and a 9 mm diameter axial through-bore. Add "
        "exactly 11 full-length main blades and 11 shorter splitter blades in "
        "strict alternation around the hub, for 22 blades total. Space all adjacent "
        "blades evenly at the exducer. Give each blade tip 30 degrees of backsweep "
        "measured from the local radial direction in the plane normal to the wheel axis."
    )
    coordinator, _factory, _capture, _measurements = _coordinator(tmp_path)
    executor = coordinator.generated_cad_executor
    assert isinstance(executor, GeneratedCadExecutor)
    request = GeneratedCadRequest.from_text(brief)

    workspace = executor._workspace_for(request, generation="generation-hard-part")

    state = UniversalProjectState.model_validate(
        workspace.manifest.design_state["universal_project_state"]
    )
    assert state.spec.original_user_request == brief
    assert any(
        record.original_wording == "Create a turbocharger compressor wheel"
        for record in state.spec.requirements
    )


def test_pre_provider_verification_contract_failure_is_untainted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = GeneratedCadRequest.from_text(
        "Experimental generated CAD: create a malformed hard-part fixture"
    )
    executor = object.__new__(GeneratedCadExecutor)
    # This fixture bypasses __init__, so every attribute `_execute_locked`
    # reads before the failure point must be supplied by hand.
    executor.deterministic_repair_max_attempts = (
        DEFAULT_GENERATED_CAD_DETERMINISTIC_REPAIR_ATTEMPTS
    )

    def fail_workspace(*_args: Any, **_kwargs: Any) -> None:
        raise VerificationContractError("required dimension is missing")

    monkeypatch.setattr(executor, "_workspace_for", fail_workspace)

    with pytest.raises(
        GeneratedCadExecutionError,
        match="verification contract derivation failed: required dimension is missing",
    ) as captured:
        executor._execute_locked(
            request.to_payload(),
            generation="generation-contract-failure",
            execution_id="execution-contract-failure",
            deadline=time.monotonic() + 60.0,
        )

    assert captured.value.model_usage == ()
    assert captured.value.model_usage_tainted is False


def test_generated_contract_failure_surfaces_actual_error_not_usage_provenance(
    tmp_path: Path,
) -> None:
    coordinator, _factory, _capture, _measurements = _coordinator(tmp_path)

    class ContractFailingExecutor:
        def execute(self, *_args: Any, **_kwargs: Any) -> None:
            raise VerificationContractError("required dimension is missing")

    coordinator.generated_cad_executor = ContractFailingExecutor()
    outcome = coordinator.start_turn(
        "Experimental generated CAD: create a malformed hard-part fixture",
        settings={"mode": "advanced", "max_repair_attempts": 0},
    )

    assert outcome.status == "failed"
    assert "VerificationContractError: required dimension is missing" in outcome.message
    assert "model usage provenance was invalid" not in outcome.message


def test_native_runtime_capability_failure_promotes_to_generated_workbench(
    tmp_path: Path,
) -> None:
    class NativePlanRouter(_Router):
        def call(
            self,
            task: str,
            prompt: str,
            *,
            attempt: int,
            max_tokens: int,
        ) -> str:
            super().call(
                task,
                prompt,
                attempt=attempt,
                max_tokens=max_tokens,
            )
            return json.dumps(
                {
                    "id": "build-plan-runtime-gap",
                    "object_type": "generic",
                    "nodes": [
                        {
                            "id": "native-base",
                            "kind": "extrude",
                            "operation": "new",
                            "parameters": {
                                "distance": 50.8,
                                "profile": {
                                    "height_mm": 76.2,
                                    "type": "rectangle",
                                    "width_mm": 101.6,
                                },
                            },
                            "dependencies": [],
                            "provenance": {
                                "author": "gpt-oss-120b",
                                "requirement_ids": ["whole-part-solid"],
                                "source": "provider-free-runtime-gap-fixture",
                            },
                        }
                    ],
                    "unmet_requirements": [],
                    "referenced_objects": [],
                    "metadata": {"fixture": "runtime-capability-gap"},
                },
                sort_keys=True,
            )

    class UnavailableNativeExecutor:
        def __init__(self) -> None:
            self.calls = 0

        def execute(self, *_args: Any, **_kwargs: Any) -> None:
            self.calls += 1
            raise RuntimeError("native kernel operation is unavailable")

    router = NativePlanRouter()
    native = UnavailableNativeExecutor()
    coordinator, factory, capture, measurements = _coordinator(
        tmp_path,
        router=router,
        native_executor=native,
    )

    outcome = coordinator.start_turn(
        "Create a sculpted solid with an overall envelope of 101.6 x 76.2 x 50.8 mm.",
        settings={"mode": "advanced", "max_repair_attempts": 0},
    )

    assert outcome.status == "completed", outcome.message
    assert native.calls == 1
    assert len(factory.instances) == 1
    assert capture.views == list(CANONICAL_VIEW_IDS)
    assert measurements.calls == ["overall_envelope", "artifact_integrity"]
    turn = coordinator.store.load(outcome.turn_id)
    assert turn.orchestration["generated_workbench_promoted"] is True
    runtime_gap = turn.orchestration["generated_workbench_native_gaps"]
    assert len(runtime_gap) == 1
    assert runtime_gap[0]["code"] == "native_execution_capability_failure"
    assert "RuntimeError" in runtime_gap[0]["diagnostic"]


def test_plain_unseen_composition_promotes_native_gap_to_generated_workbench(
    tmp_path: Path,
) -> None:
    coordinator, factory, capture, measurements = _coordinator(tmp_path)
    brief = (
        "Create an unfamiliar sculpted torsion-profile continuous solid with "
        "an overall envelope of 101.6 x 76.2 x 50.8 mm."
    )

    outcome = coordinator.start_turn(
        brief,
        settings={"mode": "advanced", "max_repair_attempts": 0},
    )

    assert is_generated_cad_opt_in(brief) is False
    assert outcome.status == "completed", outcome.message
    assert outcome.unmet_requirements == ()
    report = truthful_completion_report(outcome.verification_report)
    assert [item.purpose for item in report.model_usage] == [
        "cad_authoring",
        "generated_cad_authoring",
        "vision_inspection",
    ]
    turn = coordinator.store.load(outcome.turn_id)
    assert turn.orchestration["generated_workbench_promoted"] is True
    assert turn.orchestration["native_fast_path_plan_ids"]
    assert turn.orchestration["generated_workbench_native_gaps"]
    assert factory.instances
    assert capture.views == list(CANONICAL_VIEW_IDS)
    assert measurements.calls == ["overall_envelope", "artifact_integrity"]


def test_unattributed_native_attempt_blocks_later_generated_promotion(
    tmp_path: Path,
) -> None:
    class MissingFirstUsageRouter(_Router):
        def call(
            self,
            task: str,
            prompt: str,
            *,
            attempt: int,
            max_tokens: int,
        ) -> str:
            if not self.full_plan_calls:
                self.full_plan_calls.append(
                    {
                        "attempt": attempt,
                        "max_tokens": max_tokens,
                        "prompt": prompt,
                        "task": task,
                    }
                )
                return "malformed provider response after an unattributed call"
            return super().call(
                task,
                prompt,
                attempt=attempt,
                max_tokens=max_tokens,
            )

    router = MissingFirstUsageRouter()
    coordinator, factory, _capture, _measurements = _coordinator(
        tmp_path,
        router=router,
    )
    outcome = coordinator.start_turn(
        "Create an unfamiliar multi-body linkage with a 20 x 10 x 5 mm envelope",
        settings={"mode": "advanced", "max_repair_attempts": 1},
    )

    assert outcome.status == "failed"
    assert "without attributable model usage" in outcome.message
    assert len(router.full_plan_calls) == 2
    assert factory.instances == []


def test_coordinator_completes_explicit_generated_part_with_bound_verification(
    tmp_path: Path,
) -> None:
    coordinator, factory, capture, measurements = _coordinator(tmp_path)

    outcome = coordinator.start_turn(
        REQUEST,
        settings={"mode": "advanced", "max_repair_attempts": 0},
    )

    assert outcome.status == "completed"
    report = truthful_completion_report(outcome.verification_report)
    assert report.success is True
    assert report.required_feature_ids == ("whole_artifact",)
    assert report.required_check_ids == ("overall_envelope",)
    assert [item.purpose for item in report.model_usage] == [
        "generated_cad_authoring",
        "vision_inspection",
    ]
    assert capture.views == list(CANONICAL_VIEW_IDS)
    assert measurements.calls == ["overall_envelope", "artifact_integrity"]
    assert factory.instances[0].admit_survivors is False
    assert {item["kind"] for item in coordinator.artifact_references(outcome.turn_id)} == {
        "step",
        "stl",
    }


def test_coordinator_generated_route_fails_closed_before_spend_when_disabled(
    tmp_path: Path,
) -> None:
    coordinator, factory, _capture, _measurements = _coordinator(
        tmp_path,
        configured=False,
        containment=False,
    )

    outcome = coordinator.start_turn(REQUEST)

    assert outcome.status == "unsupported"
    assert "generated_engineering_workbench_disabled" in outcome.message
    assert factory.instances == []
    assert coordinator.generated_cad_capability() == {
        "available": False,
        "configured": False,
        "containment_available": False,
        "experimental": False,
        "opt_in_prefix": None,
        "reason_code": "generated_engineering_workbench_disabled",
        "scope": "project_local_generated_engineering_code",
        "standard_fallback": True,
    }


def test_coordinator_generated_route_fails_closed_when_containment_is_unavailable(
    tmp_path: Path,
) -> None:
    coordinator, factory, _capture, _measurements = _coordinator(
        tmp_path,
        configured=True,
        containment=False,
    )

    outcome = coordinator.start_turn(REQUEST)

    assert outcome.status == "unsupported"
    assert "generated_cad_containment_unavailable" in outcome.message
    assert factory.instances == []


def test_coordinator_generated_route_accepts_brief_without_inventing_an_envelope(
    tmp_path: Path,
) -> None:
    coordinator, factory, _capture, _measurements = _coordinator(tmp_path)

    outcome = coordinator.start_turn(f"{GENERATED_CAD_OPT_IN_PREFIX} make a sculptural solid")

    assert outcome.status == "completed", outcome.message
    assert factory.instances
    report = truthful_completion_report(outcome.verification_report)
    assert report.required_check_ids == ("artifact_integrity",)


def test_failed_visual_verification_reauthors_source_and_sums_exact_usage(
    tmp_path: Path,
) -> None:
    inspector = _Inspector((False, True))
    coordinator, factory, capture, measurements = _coordinator(
        tmp_path,
        inspector=inspector,
    )

    outcome = coordinator.start_turn(
        REQUEST,
        settings={"mode": "advanced", "max_repair_attempts": 0},
    )

    report = truthful_completion_report(outcome.verification_report)
    assert outcome.status == "completed"
    assert report.iteration == 2
    assert [item.purpose for item in report.model_usage] == [
        "generated_cad_authoring",
        "vision_inspection",
        "generated_cad_authoring",
        "vision_inspection",
    ]
    assert len(factory.instances) == 2
    assert (
        factory.instances[1]
        .prior_failures[0]
        .startswith("Independent CAD verification gaps:\nfeature whole_artifact:")
    )
    assert capture.views == list(CANONICAL_VIEW_IDS) * 2
    assert measurements.calls == [
        "overall_envelope",
        "artifact_integrity",
        "overall_envelope",
        "artifact_integrity",
    ]


def test_visual_reauthor_failure_preserves_structured_verification_diagnosis(
    tmp_path: Path,
) -> None:
    class FailingRepairLoop(_FakeLoop):
        def generate_part(self, brief: Any, *, prior_failure: str = "") -> PartResult:
            result = super().generate_part(brief, prior_failure=prior_failure)
            if self.run_number == 2:
                return replace(
                    result,
                    source=None,
                    failure_reasons=("fixture repair authoring failed",),
                )
            return result

    class FailingRepairLoopFactory(_LoopFactory):
        def __call__(self, **kwargs: Any) -> FailingRepairLoop:
            loop = FailingRepairLoop(
                **kwargs,
                verdict=self.verdict,
                run_number=len(self.instances) + 1,
            )
            self.instances.append(loop)
            return loop

    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=FailingRepairLoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        verification_capture=_Capture(),
        verification_inspector=_Inspector((False,)),
        verification_measurements=_Measurements((101.6, 76.2, 50.8)),
        verification_max_iterations=2,
    )

    with pytest.raises(GeneratedCadExecutionError, match="visual repair failed") as captured:
        executor.execute(
            GeneratedCadRequest.from_text(REQUEST).to_payload(),
            generation="gen-visual-reauthor-failure",
            execution_id="visual-reauthor-failure",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    report = truthful_completion_report(captured.value.verification_report)
    assert report.iteration == 1
    assert report.success is False
    assert report.feature_inspections[0].status == "fail"


def test_publication_gate_accepts_verified_radial_blade_claims(
    tmp_path: Path,
) -> None:
    brief = "Create a circular solid with 12 radial blades with a sweep angle of 25 degrees."
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    store = _RecordingBatchStore(artifact_root)
    measurements = _RadialMeasurements()
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=store,
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        verification_capture=_Capture(),
        verification_inspector=_Inspector(),
        verification_measurements=measurements,
    )

    result = executor.execute(
        GeneratedCadRequest.from_text(brief).to_payload(),
        generation="gen-radial-correct",
        execution_id="radial-correct",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    report = truthful_completion_report(result["output"]["verification_report"])
    radial_check = report.measured_checks[0]
    assert radial_check.status == "verified_correct"
    assert radial_check.actual["assertions"]["blade_count"]["status"] == ("verified_correct")
    assert radial_check.actual["assertions"]["sweep_magnitude"]["status"] == ("verified_correct")
    assert measurements.calls == ["radial_blade_pattern", "artifact_integrity"]
    assert len(store.batches) == 1
    assert len(result["artifacts"]) == 5


def test_wrong_radial_sweep_blocks_with_named_assertion(tmp_path: Path) -> None:
    brief = "Create a circular solid with 12 radial blades with a sweep angle of 25 degrees."
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        verification_capture=_Capture(),
        verification_inspector=_Inspector(),
        verification_measurements=_RadialMeasurements(sweep_deg=0.0),
        verification_max_iterations=1,
    )

    with pytest.raises(
        GeneratedCadExecutionError,
        match="assertion:sweep_magnitude:verified_wrong",
    ) as captured:
        executor.execute(
            GeneratedCadRequest.from_text(brief).to_payload(),
            generation="gen-radial-wrong",
            execution_id="radial-wrong",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    assert "unverified quantity" not in str(captured.value)
    report = truthful_completion_report(captured.value.verification_report)
    assert (
        report.measured_checks[0].actual["assertions"]["blade_count"]["status"]
        == "verified_correct"
    )
    assert (
        report.measured_checks[0].actual["assertions"]["sweep_magnitude"]["status"]
        == "verified_wrong"
    )
    _assert_no_published_artifacts(artifact_root)


def test_radial_claim_without_report_assertion_remains_unsupported() -> None:
    brief = "Create a circular solid with 12 radial blades with a sweep angle of 25 degrees."
    request = GeneratedCadRequest.from_text(brief)
    canonical_state = GeneratedCadExecutor._canonical_state_for_request(request)
    (
        checks,
        limitations,
        requirement_verifications,
        coverage_incomplete,
        _coverage_classes,
        _proven,
    ) = GeneratedCadExecutor._publication_checks(
        request,
        SimpleNamespace(measured_facts={"solid_count": 1}),
        canonical_state=canonical_state,
        verification_report={
            "contract_version": "lattice.cad-verification/2",
            "measured_checks": [],
        },
    )

    # A radial claim with NO report assertion is a genuine blocking failure --
    # the verifier was meant to produce an assertion and did not. That still
    # blocks, and must: §155 only relaxed the case where no measurement EXISTS.
    assert checks["measurements"] is CheckStatus.UNSUPPORTED
    assert coverage_incomplete is True
    assert any(not item.supported for item in requirement_verifications)
    assert any("did not measure every stated" in item for item in limitations)


def test_radial_assertions_do_not_cover_unmeasured_dimensions() -> None:
    brief = (
        "Create a circular solid with 12 radial blades swept 25 degrees, "
        "an 80 mm outer diameter, and a 10 mm bore."
    )
    request = GeneratedCadRequest.from_text(brief)
    canonical_state = GeneratedCadExecutor._canonical_state_for_request(request)
    (
        checks,
        limitations,
        _requirement_verifications,
        coverage_incomplete,
        _coverage_classes,
        _proven,
    ) = GeneratedCadExecutor._publication_checks(
        request,
        SimpleNamespace(measured_facts={"solid_count": 1}),
        canonical_state=canonical_state,
        verification_report={
            "contract_version": "lattice.cad-verification/2",
            "measured_checks": [
                {
                    "actual": {
                        "assertions": {
                            "blade_count": {
                                "expected": 12,
                                "measured": 12,
                                "status": "verified_correct",
                            },
                            "sweep_magnitude": {
                                "expected_deg": 25.0,
                                "measured_deg": 25.0,
                                "status": "verified_correct",
                                "tolerance_deg": 2.0,
                            },
                        }
                    },
                    "check_id": "radial_blade_pattern",
                    "expected": {
                        "blade_count": 12,
                        "sweep_deg": 25.0,
                        "sweep_tolerance_deg": 2.0,
                    },
                    "status": "verified_correct",
                    "tool_id": "radial_blade_pattern",
                }
            ],
        },
    )

    # Verified radial assertions do not extend to the diameter and bore nobody
    # measured. Nothing FAILED here -- the blade count and sweep both verified
    # correct -- so this is a pure coverage gap: PASS plus coverage_incomplete,
    # which selects PRELIMINARY rather than refusing to publish. Contrast the
    # test above, where a claim with NO assertion at all is a blocking failure.
    assert coverage_incomplete is True
    assert checks["measurements"] is CheckStatus.PASS
    assert any("did not measure every stated" in item for item in limitations)


def test_not_attempted_radial_claim_still_blocks_publication(tmp_path: Path) -> None:
    brief = "Create a circular solid with 12 radial blades with a sweep angle of 25 degrees."
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        verification_capture=_Capture(),
        verification_inspector=_Inspector(),
        verification_measurements=_RadialMeasurements(implementation_status="not_attempted"),
        verification_max_iterations=1,
    )

    with pytest.raises(
        GeneratedCadExecutionError,
        match="check:radial_blade_pattern:not_attempted",
    ) as captured:
        executor.execute(
            GeneratedCadRequest.from_text(brief).to_payload(),
            generation="gen-radial-not-attempted",
            execution_id="radial-not-attempted",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    report = truthful_completion_report(captured.value.verification_report)
    assert report.measured_checks[0].status == "not_attempted"
    assert captured.value.repairable is False
    _assert_no_published_artifacts(artifact_root)


def test_not_verifiable_radial_assertion_still_blocks_publication(
    tmp_path: Path,
) -> None:
    brief = "Create a circular solid with 12 radial blades swept back 25 degrees."
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        verification_capture=_Capture(),
        verification_inspector=_Inspector(),
        verification_measurements=_RadialMeasurements(),
        verification_max_iterations=1,
    )

    with pytest.raises(
        GeneratedCadExecutionError,
        match="assertion:rotation_sense:not_verifiable",
    ) as captured:
        executor.execute(
            GeneratedCadRequest.from_text(brief).to_payload(),
            generation="gen-radial-not-verifiable",
            execution_id="radial-not-verifiable",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    report = truthful_completion_report(captured.value.verification_report)
    assert report.measured_checks[0].status == "not_verifiable"
    _assert_no_published_artifacts(artifact_root)


def test_executor_reauthors_visuals_and_publishes_unmeasured_claims_as_preliminary(
    tmp_path: Path,
) -> None:
    # §155/§156: a quantitative claim with NO targeted measurement is a coverage
    # gap, not a defect. Refusing here meant no unfamiliar part could ever
    # publish. It now publishes as PRELIMINARY -- which asserts nothing about
    # verification -- with the claim visible and uncredited, per the §64 ruling.
    # Measurements that RAN and returned not_attempted or not_verifiable still
    # block; see the two radial tests that still expect a capability limit.
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    factory = _LoopFactory()
    capture = _Capture()
    inspector = _Inspector((False, True))
    measurements = _StructuralMeasurements()
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=factory,
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        verification_capture=capture,
        verification_inspector=inspector,
        verification_measurements=measurements,
        verification_max_iterations=2,
    )
    request = GeneratedCadRequest.from_text(
        "Experimental generated CAD: generate a sculpted pulley with twenty four teeth "
        "and a hex bore and include deep weight reduction pockets on the pulley face with "
        "visibly clear teeth roots"
    )

    result = executor.execute(
        request.to_payload(),
        generation="gen-fixture",
        execution_id="visual-fixture",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    # It published, and it did NOT claim verification it had not earned.
    workspace_roots = list((executor.root / "workspaces").iterdir())
    assert len(workspace_roots) == 1
    workspace = GeneratedEngineeringWorkspace.open(workspace_roots[0])
    assert workspace.manifest.publication_status == "preliminary"
    assert workspace.manifest.publication_status != "verified_for_stated_requirements"

    report = truthful_completion_report(result["output"]["verification_report"])
    assert report.success is True
    assert report.iteration == 2
    assert report.required_feature_ids[0] == "whole_artifact"
    # Each visible-geometry term is its OWN feature id now, so a failure names the
    # feature that is missing instead of failing a joined slug anonymously. The
    # contract under test is unchanged: quantitative wording never reaches vision,
    # and every visible term does.
    # The phrase carrying the COUNT ("twenty four teeth") stays wholly in typed
    # metrology and yields no visual feature at all. Note "teeth" does still appear,
    # from "visibly clear teeth roots" -- a different phrase with no quantity in it,
    # and a legitimate thing to ask vision to confirm. Asserting on the bare word
    # would ban that, which is why this pins the PHRASE.
    assert not any(
        item.startswith("requested-02-") for item in report.required_feature_ids
    )
    assert not any("twenty" in item or "four" in item for item in report.required_feature_ids)
    # `hex` and `pockets` are shape claims only a render can settle, so vision keeps
    # them. `bore` is COUNTABLE -- `hole_count` and `cylindrical_face_count` settle it
    # -- so it goes to metrology instead. Measured 2026-07-31: vision refused a part
    # for `hole:fail` whose produced geometry measures `hole_count = 1`; the hole was
    # there and the render could not show it.
    assert any(item.endswith("-hex") for item in report.required_feature_ids)
    assert any(item.endswith("-pockets") for item in report.required_feature_ids)
    assert not any(item.endswith("-bore") for item in report.required_feature_ids)
    assert [item.purpose for item in report.model_usage] == [
        "generated_cad_authoring",
        "vision_inspection",
        "generated_cad_authoring",
        "vision_inspection",
    ]
    assert len(factory.instances) == 2
    assert "seven-view fixture inspection" in factory.instances[1].prior_failures[0]
    assert capture.views == list(CANONICAL_VIEW_IDS) * 2
    assert measurements.calls == ["artifact_integrity", "artifact_integrity"]
    # Artifacts ARE published now. The unmeasured claim is carried by the
    # preliminary status above, not by withholding the part.
    assert any(artifact_root.iterdir())


def test_unattempted_material_claim_publishes_preliminary(tmp_path: Path) -> None:
    class MaterialCoverageMeasurements(_Measurements):
        def run(self, model: object, check_id: str) -> dict[str, Any]:
            if check_id == ACKNOWLEDGED_GAP_CHECK_ID:
                self.calls.append(check_id)
                return {
                    "implementation_status": "implemented",
                    "tool_id": check_id,
                    "actual": {"one_piece_construction": True},
                    "method": "verifier_owned_acknowledged_requirement_ledger",
                }
            return super().run(model, check_id)

    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    measurements = MaterialCoverageMeasurements((140.0, 140.0, 6.0))
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        verification_capture=_Capture(),
        verification_inspector=_Inspector(),
        verification_measurements=measurements,
        verification_max_iterations=1,
    )
    request = GeneratedCadRequest.from_text(
        "a rectangular mounting plate made from aluminium, overall 140 x 140 x 6 mm"
    )

    result = executor.execute(
        request.to_payload(),
        generation="gen-material-coverage-gap",
        execution_id="material-coverage-gap",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    workspace_root = next((executor.root / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    report = truthful_completion_report(result["output"]["verification_report"])
    assert workspace.manifest.publication_status == "preliminary"
    assert report.success is False
    assert _verification_coverage_gap_details(report) == (
        "check:acknowledged_requirement_gaps:assertion:material:aluminium:not_attempted",
    )
    assert measurements.calls == [
        "overall_envelope",
        ACKNOWLEDGED_GAP_CHECK_ID,
        "artifact_integrity",
    ]
    assert any(artifact_root.iterdir())


def test_verified_wrong_material_is_never_a_coverage_gap() -> None:
    report = VerificationReport(
        iteration=1,
        max_iterations=1,
        required_feature_ids=("whole_artifact",),
        required_check_ids=(ACKNOWLEDGED_GAP_CHECK_ID,),
        rendered_views=(),
        feature_inspections=(FeatureInspection("whole_artifact", "pass", "visible"),),
        measured_checks=(
            MeasuredCheck(
                check_id=ACKNOWLEDGED_GAP_CHECK_ID,
                tool_id=ACKNOWLEDGED_GAP_CHECK_ID,
                status="verified_wrong",
                expected={"material:aluminium": True},
                actual={
                    "assertions": {
                        "material:aluminium": {
                            "status": "verified_wrong",
                            "reason": "declared material contradicts controlled evidence",
                        }
                    }
                },
                method="declared_material_and_process_from_brief",
                message="material declaration contradicted",
            ),
        ),
        model_usage=(),
    )

    assert report.authoring_defect_established is True
    assert _verification_coverage_gap_details(report) == ()


def test_planner_conflict_blocks_authoring_and_persists_capability_limit(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    router = _Router()
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=router,
        generation_loop_factory=_LoopFactory(),
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        **_verification_kwargs(),
    )
    request = GeneratedCadRequest.from_text(
        "Experimental generated CAD: create an enclosure at least 120 mm "
        "wide and at most 80 mm wide."
    )

    with pytest.raises(
        GeneratedCadExecutionError,
        match="planning reached a truthful capability limit",
    ) as captured:
        executor.execute(
            request.to_payload(),
            generation="gen-conflict",
            execution_id="plan-conflict",
            cancelled=SimpleNamespace(is_set=lambda: False),
        )

    assert router.calls == []
    assert captured.value.model_usage == ()
    assert captured.value.capability_limit is not None
    assert captured.value.capability_limit["safe_partial_artifacts"] is False
    assert captured.value.capability_limit["requirements_unverified"]
    workspace_root = next((tmp_path / "generated" / "workspaces").iterdir())
    workspace = GeneratedEngineeringWorkspace.open(workspace_root)
    checkpoint = workspace.checkpoints[-1]
    assert checkpoint.blocked_nodes == ("author-generated-source",)
    repair_entry = checkpoint.cache_state["generated_cad_repair"]
    assert repair_entry["phase"] == "planning-capability-limit"
    assert repair_entry["result"] == captured.value.capability_limit
    _assert_no_published_artifacts(artifact_root)


def test_coordinator_persists_generated_capability_limit_on_failed_call(
    tmp_path: Path,
) -> None:
    coordinator, factory, capture, measurements = _coordinator(tmp_path)

    outcome = coordinator.start_turn(
        "Experimental generated CAD: create an enclosure at least 120 mm "
        "wide and at most 80 mm wide.",
        settings={"mode": "advanced", "max_repair_attempts": 0},
    )

    assert outcome.status == "failed"
    calls = coordinator.store.by_type("tool_call_record")
    failure = next(call for call in calls if call.status.value == "execution_error")
    assert failure.error is not None
    capability_limit = failure.error["capability_limit"]
    assert capability_limit["safe_partial_artifacts"] is False
    assert capability_limit["requirements_unverified"]
    assert factory.instances == []
    assert capture.views == []
    assert measurements.calls == []


def test_invalid_first_attempt_usage_taints_later_valid_retry(tmp_path: Path) -> None:
    coordinator, factory, capture, measurements = _coordinator(tmp_path)
    source_executor = coordinator.generated_cad_executor
    assert source_executor is not None

    class TamperFirstUsage:
        def __init__(self) -> None:
            self.calls = 0

        def execute(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            result = source_executor.execute(*args, **kwargs)
            self.calls += 1
            if self.calls == 1:
                result["output"]["execution_provenance"]["model_usage"][0]["usd"] = 999.0
            return result

    coordinator.generated_cad_executor = TamperFirstUsage()

    outcome = coordinator.start_turn(
        REQUEST,
        settings={"mode": "advanced", "max_repair_attempts": 1},
    )

    assert outcome.status == "failed"
    assert "usage provenance was invalid" in outcome.message
    assert len(factory.instances) == 1
    assert capture.views == list(CANONICAL_VIEW_IDS)
    assert measurements.calls == ["overall_envelope", "artifact_integrity"]


def test_provider_exception_taints_later_success_instead_of_hiding_spend(
    tmp_path: Path,
) -> None:
    class FailFirstRouter(_Router):
        def call_with_usage_bounded(self, *args: Any, **kwargs: Any):
            if not self.calls:
                self.calls.append({"failed": True})
                raise RuntimeError("fixture provider outcome was indeterminate")
            return super().call_with_usage_bounded(*args, **kwargs)

    coordinator, factory, capture, measurements = _coordinator(tmp_path)
    router = FailFirstRouter()
    assert coordinator.generated_cad_executor is not None
    coordinator.generated_cad_executor.router = router

    outcome = coordinator.start_turn(
        REQUEST,
        settings={"mode": "advanced", "max_repair_attempts": 1},
    )

    assert outcome.status == "failed"
    assert "usage provenance was invalid" in outcome.message
    assert len(factory.instances) == 1
    assert capture.views == []
    assert measurements.calls == []
    assert outcome.model_usage == ()


def test_generated_usage_validator_normalizes_malformed_rates_to_value_error() -> None:
    malformed = ModelUsage(
        provider="cerebras",
        model_id="gpt-oss-120b",
        purpose="generated_cad_authoring",
        input_tokens=1,
        output_tokens=1,
        input_usd_per_mtok=None,  # type: ignore[arg-type]
        output_usd_per_mtok=0.75,
    )

    with pytest.raises(ValueError, match="untrustworthy"):
        AssistantCoordinator._validated_generated_cad_usage((malformed,))


def test_executor_rejects_a_symlinked_private_root(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(target, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        GeneratedCadExecutor(
            linked,
            artifact_store=object(),
            router=_Router(),
        )


def _persist_generated_turn_without_continuing(
    coordinator: AssistantCoordinator,
) -> str:
    captured: list[str] = []

    class IntakeStopped(RuntimeError):
        pass

    def stop_after_intake(turn_id: str) -> None:
        captured.append(turn_id)
        raise IntakeStopped

    with pytest.raises(IntakeStopped):
        coordinator.start_turn(REQUEST, _on_turn_started=stop_after_intake)
    assert len(captured) == 1
    return captured[0]


def test_resume_reuses_completed_generated_plan_and_historical_usage(
    tmp_path: Path,
) -> None:
    coordinator, factory, _capture, _measurements = _coordinator(tmp_path)
    turn_id = _persist_generated_turn_without_continuing(coordinator)
    turn = coordinator._user_turn(turn_id)
    request = GeneratedCadRequest.from_text(REQUEST)
    settings = TurnSettings(max_repair_attempts=0)
    plan = coordinator._request_generated_cad_plan(
        turn,
        request,
        attempt=0,
        prior_failure="",
        cancellation=Event(),
        maximum_plan_count=2,
    )
    execution = coordinator._execute_plan(turn_id, plan, settings, Event())
    assert execution.status == "success"

    outcome = coordinator.resume_turn(turn_id)

    assert outcome.status == "completed"
    report = truthful_completion_report(outcome.verification_report)
    assert [item.purpose for item in report.model_usage] == [
        "generated_cad_authoring",
        "vision_inspection",
    ]
    assert len(factory.instances) == 1


def test_generated_plan_budget_is_persisted_and_cannot_reset_on_resume(
    tmp_path: Path,
) -> None:
    coordinator, _factory, _capture, _measurements = _coordinator(tmp_path)
    turn_id = _persist_generated_turn_without_continuing(coordinator)
    turn = coordinator._user_turn(turn_id)
    request = GeneratedCadRequest.from_text(REQUEST)
    coordinator._request_generated_cad_plan(
        turn,
        request,
        attempt=0,
        prior_failure="",
        cancellation=Event(),
        maximum_plan_count=1,
    )

    with pytest.raises(RuntimeError, match="plan budget was exhausted"):
        coordinator._request_generated_cad_plan(
            coordinator._user_turn(turn_id),
            request,
            attempt=1,
            prior_failure="retry",
            cancellation=Event(),
            maximum_plan_count=1,
        )


# --- Standalone CLI (make_part.py) vision wiring -----------------------------
#
# make_part.py is the standalone generated-CAD entry point. These tests prove
# its ``build_executor`` seam wires the render -> inspect -> re-author loop by
# default and can be driven end-to-end with fixtures (no live model), so the
# CLI finalizes only when the canonical views confirm the part -- the same gate
# the executor enforces in ``test_executor_reauthors_after_visual_failure_
# before_publishing`` above.


def _cli_store_stub() -> SimpleNamespace:
    return SimpleNamespace(
        publish_batch=lambda _items, **_kwargs: (),
    )


def test_make_part_build_executor_wires_vision_adapters_by_default(
    tmp_path: Path,
) -> None:
    import make_part

    capture = _Capture()
    inspector = _Inspector()
    measurements = _StructuralMeasurements()

    def adapter_factory() -> dict[str, Any]:
        return {
            "verification_capture": capture,
            "verification_inspector": inspector,
            "verification_measurements": measurements,
        }

    executor = make_part.build_executor(
        tmp_path / "work",
        artifact_store=_cli_store_stub(),
        router=_Router(),
        vision=True,
        adapter_factory=adapter_factory,
    )

    assert executor.verification_capture is capture
    assert executor.verification_inspector is inspector
    assert executor.verification_measurements is measurements


def test_make_part_build_executor_skips_vision_when_disabled(tmp_path: Path) -> None:
    import make_part

    def adapter_factory() -> dict[str, Any]:
        raise AssertionError("--no-vision must not build the vision adapters")

    executor = make_part.build_executor(
        tmp_path / "work",
        artifact_store=_cli_store_stub(),
        router=_Router(),
        vision=False,
        adapter_factory=adapter_factory,
    )

    assert executor.verification_capture is None
    assert executor.verification_inspector is None
    assert executor.verification_measurements is None


def test_make_part_cli_reauthors_until_views_confirm(tmp_path: Path) -> None:
    import make_part

    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700)
    factory = _LoopFactory()
    capture = _Capture()
    inspector = _Inspector((False, True))
    measurements = _Measurements((101.6, 76.2, 50.8))

    def adapter_factory() -> dict[str, Any]:
        return {
            "verification_capture": capture,
            "verification_inspector": inspector,
            "verification_measurements": measurements,
        }

    executor = make_part.build_executor(
        tmp_path / "work",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=_Router(),
        vision=True,
        adapter_factory=adapter_factory,
        generation_loop_factory=factory,
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
    )
    request = GeneratedCadRequest.from_text(REQUEST)

    result = executor.execute(
        request.to_payload(),
        generation="cli-fixture",
        execution_id="cli-visual-fixture",
        cancelled=SimpleNamespace(is_set=lambda: False),
    )

    report = truthful_completion_report(result["output"]["verification_report"])
    # The first inspection failed, so the loop re-authored and finalized only
    # after the second inspection visibly confirmed the part.
    assert report.success is True
    assert report.iteration == 2
    assert len(factory.instances) == 2
    assert capture.views == list(CANONICAL_VIEW_IDS) * 2
    assert [item.purpose for item in report.model_usage] == [
        "generated_cad_authoring",
        "vision_inspection",
        "generated_cad_authoring",
        "vision_inspection",
    ]

    # The public report renders without raising and reflects the passing gate.
    make_part._print_verification_report(result["output"]["verification_report"])


def test_material_words_do_not_become_visual_requirements() -> None:
    """A material or finish is not visible in an untextured render.

    Treating "aluminum" as a feature the views must confirm made the request
    unsatisfiable: the vision model reported the part was "rendered in a solid
    blue color rather than a metallic aluminum finish" on every iteration.
    """
    from agent_orchestrator.generated_cad import _requested_visual_feature_ids

    features = _requested_visual_feature_ids(
        "build a 40 tooth gear 20 dp, aluminum and pocketed to reduce weight"
    )

    assert not any("aluminum" in feature for feature in features)
    # The counted gear phrase belongs to quantitative coverage, not vision; the
    # independent geometry-only pocket remains a visual requirement.
    assert not any("40-tooth-gear" in feature for feature in features)
    assert any("pocketed" in feature for feature in features)


def test_explicit_language_selects_the_manufacturing_rule_set() -> None:
    """Object and material nouns alone must not guess a manufacturing process."""
    from agent_orchestrator.generated_cad import _implied_process

    assert _implied_process("a CNC machined aluminum piston") == "CNC"
    assert _implied_process("an FDM 3D printed PLA bracket") == "FDM"
    assert _implied_process("an SLA resin-printed housing") == "SLA"
    assert _implied_process("an aluminum piston") == "unknown"
    assert _implied_process("a bracket with two holes") == "unknown"
    assert _implied_process("an FDM or CNC bracket") == "unknown"


def test_the_authoring_channel_actually_reaches_the_model() -> None:
    """The allocated features must arrive in `host_input`, and NOT in the claim source.

    The three E1 tests in test_generated_cad_closure.py all call `_host_design_context`
    directly and assert on its return value. None of them constructs an authoring model
    or inspects the serialized `host_input`, so none of them touches the one line that
    actually puts the channel into the prompt. Measured 2026-08-02: replacing that line's
    condition with `if False` leaves all three green. They pin the helper, not the wiring.

    The second assertion is the E1 invariant itself, and matters more than the first.
    `host_generation_prompt` is the CLAIM SOURCE -- every clause in it becomes a mandatory
    requirement. A feature restated there would raise a second claim, free to drift from
    the measurement identity that already proves it. So the feature must appear on the
    authoring channel and must be absent from the claim source. One direction is not
    enough: a change that copied the context into both would satisfy a presence-only test
    while silently creating the duplicate claim the design exists to prevent.

    WHAT THIS DOES NOT COVER. The context is handed to the constructor here, so the
    other end of the wiring -- the executor calling `_host_design_context` and passing
    the result as `design_context=` -- is not exercised. Deleting that argument leaves
    this test green. Covering it needs a test driven through the executor, which is a
    heavier fixture; recorded here rather than left for someone to assume.
    """

    initial_files = {
        "source/parts/bracket.py": PROJECT_PEER_SOURCE,
        "source/parts/generated_part.py": SOURCE,
    }
    router = _ProjectRouter([initial_files])
    model = _CapturedAuthoringModel(
        router,
        cancelled=SimpleNamespace(is_set=lambda: False),
        deadline=time.monotonic() + 60,
        max_tokens=4_096,
        prompt_registry=PromptRegistry.load_default(),
        requirement_ids=("requirement-channel-fixture",),
        project_mode=True,
        design_context={"internal_dimensions": [{"name": "pinion bore", "value_mm": 30.0}]},
    )

    model.complete("build the part")

    prompt = router.calls[0]["prompt"]
    host_input = json.loads(prompt.split("\nLATTICE_HOST_INPUT_JSON\n", 1)[1])

    assert "host_design_context" in host_input
    assert "pinion bore" in json.dumps(host_input["host_design_context"])
    # Indexed, not `.get(..) or ""`. The key is set unconditionally at the host_input
    # build site, so a missing one is a real change and this must fail loudly rather
    # than pass against an empty default.
    assert "pinion bore" not in host_input["host_generation_prompt"]
