from __future__ import annotations

import inspect
import json
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from cad_runner import step_measurements
from cad_ir import BuildPlan

from agent_orchestrator.cad_verification import (
    CANONICAL_VIEW_IDS,
    FeatureInspection,
    ModelUsage,
    VisionInspection,
)
from agent_orchestrator.coordinator import AssistantCoordinator
from agent_orchestrator.full_plan import (
    CONTRACT_HELPER_IDS,
    BuildPlanAuthoringError,
    BuildPlanExecutionError,
    FullPlanAuthorer,
    FullPlanExecutor,
    _WORKED_MULTI_FEATURE_PLAN,
    _WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN,
    _finite_number,
    _kernel_feature,
    _rectangle_extrude_bounds,
    _supported_kinds,
    _worked_plan_for_request,
    extract_requested_features,
)
from agent_orchestrator.production import build_production_tool_stack
from agent_orchestrator.verification_adapters import KernelMeasurementRunner


CLAMSHELL_REQUEST = """Build a 100 x 70 x 30 mm clamshell electronics enclosure with
2 mm walls. Include base and lid shells; 4 bosses with clearance pockets on a
58 x 49 mm pattern; a 40 mm fan cutout; 4 M3 holes; a hex vent pattern with at
least 30 percent open area; 6 port cutouts; a tongue-and-groove lip; and 4 PCB
standoffs. Add an explicit interference check against a stand-in PCB."""
PLATE_REQUEST = "Create a 120×90×5 mm rectangular mounting plate with four corner M4 holes"
BRACKET_REQUEST = (
    "Design a wall-mount shelf bracket in millimeters: a 100 mm wide by 60 mm tall "
    "by 6 mm thick rectangular back plate with four 6.5 mm through-holes, each hole "
    "center 10 mm from its nearest two edges. Add a centered horizontal shelf 80 mm "
    "wide by 30 mm deep by 6 mm thick projecting from the front, plus two triangular "
    "gussets between shelf and back plate. Produce verified STEP and STL geometry."
)
BRACKET_VALIDATION_REQUEST = BRACKET_REQUEST + " Use a matte finish."


class _NoopArtifactStore:
    def publish_bytes(self, *_args, **_kwargs):
        raise AssertionError("lock probe must not publish artifacts")

    def import_file(self, *_args, **_kwargs):
        raise AssertionError("lock probe must not import artifacts")


def _probe_full_plan_process_lock(root, ready, entered, release):
    executor = FullPlanExecutor(root, artifact_store=_NoopArtifactStore())
    ready.set()
    with executor._workspace_publication_lock():
        entered.set()
        if not release.wait(5):
            raise AssertionError("lock probe was not released")


def _node(
    node_id,
    kind,
    parameters,
    *,
    requirement_ids=(),
    dependencies=(),
    operation="default",
    body_id=None,
):
    node = {
        "id": node_id,
        "kind": kind,
        "operation": operation,
        "parameters": parameters,
        "dependencies": list(dependencies),
        "provenance": {
            "source": "real-clamshell-authoring-turn",
            "requirement_ids": list(requirement_ids),
            "author": "gpt-oss-120b",
        },
    }
    if body_id is not None:
        node["body_id"] = body_id
    return node


def _clamshell_model_output():
    nodes = [
        _node(
            "base-blank",
            "solid.extrude",
            {
                "profile": {"type": "rectangle", "width_mm": 100, "height_mm": 70},
                "distance": 20,
            },
            operation="new",
        ),
        _node(
            "base-shell-node",
            "solid.shell",
            {"thickness": 2, "direction": "inward"},
            requirement_ids=("base-shell",),
            dependencies=("base-blank",),
        ),
        _node(
            "lid-blank",
            "solid.extrude",
            {
                "profile": {"type": "rectangle", "width_mm": 100, "height_mm": 70},
                "distance": 8,
                "origin_mm": [0, 0, 24],
            },
            dependencies=("base-shell-node",),
            operation="new",
        ),
        _node(
            "lid-shell-node",
            "solid.shell",
            {"thickness": 2, "direction": "inward"},
            requirement_ids=("lid-shell",),
            dependencies=("lid-blank",),
        ),
        _node(
            "m3-hole-node",
            "solid.hole",
            {
                "hole_type": "clearance",
                "diameter": 3.4,
                "depth": "through",
                "termination": "through",
                "centers_mm": [[-29, -24.5], [29, -24.5], [-29, 24.5], [29, 24.5]],
            },
            requirement_ids=("m3-holes",),
            dependencies=("lid-shell-node",),
        ),
        _node(
            "boss-array",
            "boss",
            {
                "count": 4,
                "positions_mm": [[-29, -24.5], [29, -24.5], [-29, 24.5], [29, 24.5]],
                "clearance_pocket_diameter_mm": 6.5,
            },
            requirement_ids=("boss-pockets",),
            dependencies=("base-shell-node",),
        ),
        _node(
            "fan-opening",
            "port_cutout",
            {"count": 1, "shape": "circle", "diameter_mm": 40},
            requirement_ids=("fan-cutout",),
            dependencies=("base-shell-node",),
        ),
        _node(
            "hex-vent",
            "hex_panel",
            {"count": 1, "minimum_open_area_percent": 30, "target_open_area_percent": 35},
            requirement_ids=("hex-vent-pattern",),
            dependencies=("base-shell-node",),
        ),
        _node(
            "port-openings",
            "port_cutout",
            {"count": 6, "ports": [{"id": f"port-{index}"} for index in range(6)]},
            requirement_ids=("port-cutouts",),
            dependencies=("base-shell-node",),
        ),
        _node(
            "mating-lip",
            "tongue_groove_lip",
            {"count": 1, "tongue_part": "lid", "groove_part": "base"},
            requirement_ids=("tongue-groove-lip",),
            dependencies=("base-shell-node", "lid-shell-node"),
        ),
        _node(
            "pcb-standoffs",
            "standoff",
            {
                "count": 4,
                "positions_mm": [[-29, -24.5], [29, -24.5], [-29, 24.5], [29, 24.5]],
            },
            requirement_ids=("standoffs",),
            dependencies=("base-shell-node",),
        ),
        _node(
            "pcb-interference",
            "interference_check",
            {"component_refs": ["base", "lid", "pcb-stand-in"]},
            requirement_ids=("interference-check",),
            dependencies=("base-shell-node", "lid-shell-node", "pcb-standoffs"),
        ),
    ]
    return {
        "id": "build-plan-real-clamshell",
        "object_type": "enclosure",
        "nodes": nodes,
        "unmet_requirements": [],
        "referenced_objects": [
            {
                "id": "pcb-stand-in",
                "role": "interference_reference",
                "parameters": {"size_mm": [90, 60, 1.6]},
            }
        ],
        "metadata": {"authoring_model": "gpt-oss-120b"},
    }


class CodeAuthoringRouter:
    def __init__(self, output):
        self.output = json.dumps(output)
        self.calls = []
        self.tool_turn_calls = 0

    def call(self, task, prompt, *, attempt, max_tokens):
        self.calls.append((task, prompt, attempt, max_tokens))
        return self.output

    def call_tool_turn(self, *_args, **_kwargs):
        self.tool_turn_calls += 1
        raise AssertionError("whole-part creation must not use the lossy tool planner")


class RepairingCodeAuthoringRouter(CodeAuthoringRouter):
    def __init__(self, outputs):
        super().__init__({})
        self.outputs = list(outputs)
        self.ledger = SimpleNamespace(calls=[])
        self.models = {
            "authoring": SimpleNamespace(model_id="gpt-oss-120b"),
        }

    def call(self, task, prompt, *, attempt, max_tokens):
        self.calls.append((task, prompt, attempt, max_tokens))
        self.ledger.calls.append(
            {
                "task": "cad_authoring",
                "tier": "mid",
                "in": 100 * (attempt + 1),
                "out": 25 * (attempt + 1),
                "usd": 0.0,
            }
        )
        return self.outputs[attempt]


class _PassingVerificationCapture:
    def capture(self, model, view_id):
        assert isinstance(model, dict)
        # Exact set kept deliberately: what reaches the vision capture is bounded.
        # `declared_output_structure` is a member the coordinator computes on purpose,
        # so the capture can be checked against the solid count the plan declared.
        assert set(model) == {
            "stl_path",
            "step_path",
            "build_plan",
            "declared_output_structure",
        }
        assert view_id in CANONICAL_VIEW_IDS
        return b"\x89PNG\r\n\x1a\n" + view_id.encode()


class _PassingVerificationInspector:
    def inspect(self, _brief, required_feature_ids, views):
        assert [view.view_id for view in views] == list(CANONICAL_VIEW_IDS)
        return VisionInspection(
            features=tuple(
                FeatureInspection(
                    feature_id=feature_id,
                    status="pass",
                    note="fixture inspection",
                )
                for feature_id in required_feature_ids
            ),
            usage=ModelUsage(
                provider="z.ai",
                model_id="glm-5v-turbo",
                purpose="vision_inspection",
                input_tokens=40,
                output_tokens=10,
                input_usd_per_mtok=1.2,
                output_usd_per_mtok=4.1,
            ),
        )


class _PassingVerificationMeasurements:
    def run(self, _model, check_id):
        if check_id == "overall_envelope":
            actual = {"dimensions_mm": [20.0, 10.0, 3.0]}
            method = "cadquery_brep_measurement"
        elif check_id == "artifact_integrity":
            actual = {
                "is_valid": True,
                "solid_count": 1,
                "volume_mm3": 600.0,
                "watertight": True,
            }
            method = "opencascade_brep_solid_integrity"
        else:
            raise AssertionError(f"unexpected verification check {check_id!r}")
        return {
            "implementation_status": "implemented",
            "tool_id": check_id,
            "actual": actual,
            "method": method,
        }


class _PassingPlateVerificationMeasurements:
    def run(self, _model, check_id):
        if check_id == "overall_envelope":
            actual = {"dimensions_mm": [120.0, 90.0, 5.0]}
        elif check_id == "hole_diameter":
            actual = {"hole_count": 4}
        elif check_id == "artifact_integrity":
            actual = {
                "is_valid": True,
                "solid_count": 1,
                "volume_mm3": 54_000.0,
                "watertight": True,
            }
        else:
            raise AssertionError(f"unexpected plate verification check {check_id!r}")
        return {
            "implementation_status": "implemented",
            "tool_id": check_id,
            "actual": actual,
            "method": (
                "opencascade_brep_solid_integrity"
                if check_id == "artifact_integrity"
                else "opencascade_brep_measurement"
            ),
        }


class _CountingFullPlanExecutor:
    def __init__(self, delegate):
        self.delegate = delegate
        self.calls = 0

    def execute(self, *args, **kwargs):
        self.calls += 1
        return self.delegate.execute(*args, **kwargs)


def _plate_model_output():
    return {
        "id": "build-plan-plate",
        "object_type": "plate",
        "nodes": [
            _node(
                "plate-body",
                "solid.extrude",
                {
                    "profile": {
                        "type": "rectangle",
                        "width_mm": 20,
                        "height_mm": 10,
                    },
                    "distance_mm": 3,
                },
                requirement_ids=("plate-body",),
                operation="new",
            )
        ],
        "unmet_requirements": [],
        "referenced_objects": [],
        "metadata": {},
    }


def _plate_with_holes_output(
    centers,
    *,
    diameter_mm=4.0,
    axis=(0, 0, -1),
    profile=None,
    origin_mm=None,
    hole_type="clearance",
    extra_hole_parameters=None,
):
    body_parameters = {
        "profile": profile or {"type": "rectangle", "width_mm": 120, "height_mm": 90},
        "distance_mm": 5,
    }
    if origin_mm is not None:
        body_parameters["origin_mm"] = list(origin_mm)
    hole_parameters = {
        "axis": list(axis),
        "centers_mm": [list(center) for center in centers],
        "diameter_mm": diameter_mm,
        "hole_type": hole_type,
        "termination": "through",
        **dict(extra_hole_parameters or {}),
    }
    return {
        "id": "build-plan-plate-holes",
        "object_type": "plate",
        "nodes": [
            _node(
                "plate-body",
                "solid.extrude",
                body_parameters,
                requirement_ids=("plate-body",),
                operation="new",
                body_id="plate",
            ),
            _node(
                "plate-holes",
                "solid.hole",
                hole_parameters,
                requirement_ids=("plate-openings",),
                dependencies=("plate-body",),
                operation="subtract",
                body_id="plate",
            ),
        ],
        "unmet_requirements": [],
        "referenced_objects": [],
        "metadata": {},
    }


def _live_malformed_bracket_output():
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    by_id = {node["id"]: node for node in output["nodes"]}
    back = by_id["bracket-back"]
    back["parameters"] = {
        "profile": {"type": "rectangle", "width_mm": 100, "height_mm": 60},
        "distance_mm": 6,
    }
    holes = by_id["bracket-mounting-holes"]
    holes["parameters"] = {
        "axis": [0, 0, -1],
        "centers_mm": [[10, 10, 3], [90, 10, 3], [10, 50, 3], [90, 50, 3]],
        "diameter_mm": 6.5,
        "hole_type": "clearance",
        "termination": "through",
    }
    holes["dependencies"] = ["bracket-back"]
    by_id["bracket-shelf"]["dependencies"] = ["bracket-back"]
    output["nodes"] = [
        back,
        holes,
        by_id["bracket-shelf"],
        by_id["bracket-gusset-left"],
        by_id["bracket-gusset-right"],
    ]
    return output


def _compatible_bracket_output():
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    by_id = {node["id"]: node for node in output["nodes"]}
    back = by_id["bracket-back"]
    shelf = by_id["bracket-shelf"]
    left = by_id["bracket-gusset-left"]
    right = by_id["bracket-gusset-right"]
    holes = by_id["bracket-mounting-holes"]
    for node in output["nodes"]:
        node["body_id"] = None
    back["parameters"]["origin_mm"] = [0, -15, 0]
    shelf["parameters"].pop("origin_mm")
    shelf["dependencies"] = ["bracket-back"]
    left["parameters"]["origin_mm"] = [-33, -15, 6]
    left["dependencies"] = ["bracket-shelf"]
    right["parameters"]["origin_mm"] = [27, -15, 6]
    right["dependencies"] = ["bracket-gusset-left"]
    holes["id"] = "bracket-holes"
    holes["operation"] = "default"
    holes["parameters"]["centers_mm"] = [
        [-40, -9, 10],
        [40, -9, 10],
        [-40, -9, 50],
        [40, -9, 50],
    ]
    holes["dependencies"] = ["bracket-gusset-right"]
    output["nodes"] = [back, shelf, left, right, holes]
    return output


def _prompt_payload(prompt):
    marker = "The request payload follows:\n"
    return json.loads(prompt.split(marker, 1)[1])


def test_real_clamshell_authors_every_node_and_fails_closed_without_usage(tmp_path):
    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)
    router = CodeAuthoringRouter(_clamshell_model_output())
    authorer = FullPlanAuthorer(
        router,
        supported_kinds=sorted(_supported_kinds() - CONTRACT_HELPER_IDS),
    )
    coordinator = AssistantCoordinator(
        tmp_path / "coordinator",
        registry=stack.capability_registry,
        runtime=stack.runtime,
        router=router,
        build_plan_authorer=authorer,
        build_plan_executor=FullPlanExecutor(
            tmp_path / "full-plan-work",
            artifact_store=stack.artifact_store,
        ),
        host_capabilities=stack.host_capabilities,
        max_repair_attempts=0,
    )

    outcome = coordinator.start_turn(
        CLAMSHELL_REQUEST,
        settings={"mode": "autopilot", "max_repair_attempts": 0, "max_tokens": 8192},
    )

    assert outcome.status == "failed", outcome.message
    assert "without attributable model usage" in outcome.message
    assert router.tool_turn_calls == 0
    assert router.calls[0][0] == "cad_authoring"
    turn = coordinator.store.load(outcome.turn_id)
    plan = BuildPlan.model_validate(turn.orchestration["build_plan"])
    by_kind = {}
    for node in plan.nodes:
        by_kind.setdefault(node.kind, []).append(node)
    assert len(by_kind["solid.shell"]) == 2
    assert by_kind["boss"][0].parameters["count"] == 4
    assert by_kind["solid.hole"][0].parameters["centers_mm"] == [
        [-29, -24.5],
        [29, -24.5],
        [-29, 24.5],
        [29, 24.5],
    ]
    assert by_kind["hex_panel"][0].parameters["minimum_open_area_percent"] >= 30
    assert by_kind["port_cutout"][1].parameters["count"] == 6
    assert by_kind["tongue_groove_lip"]
    assert by_kind["standoff"][0].parameters["count"] == 4
    assert by_kind["interference_check"][0].parameters["component_refs"][-1] == "pcb-stand-in"
    assert {item.id for item in plan.requested_features} == {
        "base-shell",
        "lid-shell",
        "boss-pockets",
        "fan-cutout",
        "m3-holes",
        "hex-vent-pattern",
        "port-cutouts",
        "tongue-groove-lip",
        "standoffs",
        "interference-check",
    }
    assert {item.code for item in plan.unmet_requirements} == {"helper_unimplemented"}
    artifact_types = set(turn.orchestration["artifact_types"].values())
    assert artifact_types == set()
    assert turn.orchestration["artifact_downloads"] == []


def test_supported_boss_nodes_survive_executor_filter_and_publish_step_stl(tmp_path):
    request = "Build a bracket with two mounting holes and two bosses."
    router = CodeAuthoringRouter(
        {
            "id": "build-plan-boss-bracket",
            "object_type": "bracket",
            "nodes": [
                _node(
                    "bracket-body",
                    "solid.extrude",
                    {
                        "profile": {
                            "type": "rectangle",
                            "width_mm": 80,
                            "height_mm": 50,
                        },
                        "distance_mm": 5,
                    },
                    requirement_ids=("bracket-body",),
                    operation="new",
                    body_id="main-body",
                ),
                _node(
                    "boss-left",
                    "boss",
                    {
                        "center_mm": [-30, -15, 5],
                        "outer_diameter_mm": 10,
                        "height_mm": 8,
                        "fastener_diameter_mm": 4,
                        "radial_clearance_mm": 0.2,
                        "pocket_depth_mm": "through",
                    },
                    requirement_ids=("boss-pockets",),
                    dependencies=("bracket-body",),
                    operation="add",
                    body_id="main-body",
                ),
                _node(
                    "boss-right",
                    "boss",
                    {
                        "center_mm": [30, -15, 5],
                        "outer_diameter_mm": 10,
                        "height_mm": 8,
                        "fastener_diameter_mm": 4,
                        "radial_clearance_mm": 0.2,
                        "pocket_depth_mm": "through",
                    },
                    requirement_ids=("boss-pockets",),
                    dependencies=("bracket-body",),
                    operation="add",
                    body_id="main-body",
                ),
                {
                    **_node(
                        "mounting-holes",
                        "solid.hole",
                        {
                            "hole_type": "clearance",
                            "diameter_mm": 4.4,
                            "centers_mm": [[-30, -15], [30, -15]],
                            "axis": [0, 0, -1],
                            "termination": "through",
                        },
                        requirement_ids=("bracket-mounting-holes",),
                        dependencies=("bracket-body", "boss-left", "boss-right"),
                        operation="subtract",
                    ),
                    "body_id": "main-body",
                },
            ],
            "unmet_requirements": [],
            "referenced_objects": [],
            "metadata": {"fixture": "multi-feature-helper"},
        }
    )
    plan = FullPlanAuthorer(router).author(request)

    assert CONTRACT_HELPER_IDS <= _supported_kinds()
    assert plan.unmet_requirements == ()
    assert {"boss-left", "boss-right"} <= set(plan.executable_node_ids)
    boss_left = next(node for node in plan.nodes if node.id == "boss-left")
    assert _kernel_feature(boss_left)["body_id"] == "main-body"

    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)
    result = FullPlanExecutor(
        tmp_path / "full-plan-work",
        artifact_store=stack.artifact_store,
    ).execute(
        plan,
        generation="gen-boss-fixture",
        execution_id="tpl-boss-fixture",
    )

    assert result["output"]["status"] == "success"
    assert {"step", "stl"} <= {item["kind"] for item in result["artifacts"]}


def test_full_plan_executors_serialize_one_shared_artifact_root(tmp_path):
    plan = FullPlanAuthorer(CodeAuthoringRouter(_plate_model_output())).author(
        "Create a 20 x 10 x 3 mm plate."
    )
    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)
    executor_root = tmp_path / "full-plan-work"
    executors = (
        FullPlanExecutor(executor_root, artifact_store=stack.artifact_store),
        FullPlanExecutor(executor_root, artifact_store=stack.artifact_store),
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                executor.execute,
                plan,
                generation="gen-shared-root",
                execution_id=f"tpl-shared-root-{index}",
            )
            for index, executor in enumerate(executors)
        ]
        results = [future.result() for future in futures]

    assert all(result["output"]["status"] == "success" for result in results)
    bundles = sorted(path for path in executor_root.iterdir() if path.is_dir())
    assert len(bundles) == 2
    assert all(bundle.name.startswith("gen-full-plan-") for bundle in bundles)
    assert all(
        item["generation"] == "gen-shared-root"
        for result in results
        for item in result["artifacts"]
    )


def test_full_plan_executor_lock_is_process_shared(tmp_path):
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    entered = context.Event()
    release = context.Event()
    root = tmp_path / "full-plan-work"
    executor = FullPlanExecutor(root, artifact_store=_NoopArtifactStore())
    process = context.Process(
        target=_probe_full_plan_process_lock,
        args=(root, ready, entered, release),
    )

    with executor._workspace_publication_lock():
        process.start()
        assert ready.wait(5)
        assert not entered.wait(0.3)

    assert entered.wait(5)
    release.set()
    process.join(5)
    if process.is_alive():
        process.terminate()
        process.join(5)
    assert process.exitcode == 0


def test_full_plan_executor_lock_wait_is_cancellable(tmp_path):
    plan = FullPlanAuthorer(CodeAuthoringRouter(_plate_model_output())).author(
        "Create a 20 x 10 x 3 mm plate."
    )
    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)
    root = tmp_path / "full-plan-work"
    holder = FullPlanExecutor(root, artifact_store=stack.artifact_store)
    waiter = FullPlanExecutor(root, artifact_store=stack.artifact_store)
    cancellation = Event()
    started = Event()

    def _execute_waiter():
        started.set()
        return waiter.execute(
            plan,
            generation="gen-cancel-lock-wait",
            execution_id="tpl-cancel-lock-wait",
            cancelled=cancellation,
        )

    with holder._workspace_publication_lock():
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_execute_waiter)
            assert started.wait(2)
            assert not cancellation.wait(0.2)
            assert not future.done()
            cancellation.set()
            with pytest.raises(BuildPlanExecutionError, match="was canceled"):
                future.result(timeout=2)


def test_full_plan_executor_reuses_bundle_after_import_failure(tmp_path):
    plan = FullPlanAuthorer(CodeAuthoringRouter(_plate_model_output())).author(
        "Create a 20 x 10 x 3 mm plate."
    )
    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)

    class _FailFirstImport:
        def __init__(self, delegate):
            self.delegate = delegate
            self.failed = False

        def publish_bytes(self, *args, **kwargs):
            return self.delegate.publish_bytes(*args, **kwargs)

        def import_file(self, *args, **kwargs):
            if not self.failed:
                self.failed = True
                raise RuntimeError("injected artifact import failure")
            return self.delegate.import_file(*args, **kwargs)

    executor_root = tmp_path / "full-plan-work"
    executor = FullPlanExecutor(
        executor_root,
        artifact_store=_FailFirstImport(stack.artifact_store),
    )
    with pytest.raises(RuntimeError, match="injected artifact import failure"):
        executor.execute(
            plan,
            generation="gen-import-retry",
            execution_id="tpl-import-retry",
        )

    result = executor.execute(
        plan,
        generation="gen-import-retry",
        execution_id="tpl-import-retry",
    )

    assert result["output"]["status"] == "success"
    assert len([path for path in executor_root.iterdir() if path.is_dir()]) == 1
    assert {"step", "stl"} <= {item["kind"] for item in result["artifacts"]}


def test_full_plan_executor_rejects_tampered_replay_bundle(tmp_path):
    plan = FullPlanAuthorer(CodeAuthoringRouter(_plate_model_output())).author(
        "Create a 20 x 10 x 3 mm plate."
    )
    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)
    executor_root = tmp_path / "full-plan-work"
    executor = FullPlanExecutor(executor_root, artifact_store=stack.artifact_store)
    executor.execute(
        plan,
        generation="gen-tampered-retry",
        execution_id="tpl-tampered-retry",
    )
    bundle = next(path for path in executor_root.iterdir() if path.is_dir())
    canonical = bundle / "canonical_ir.json"
    canonical.chmod(0o644)
    canonical.write_bytes(canonical.read_bytes() + b"\n")
    canonical.chmod(0o444)

    with pytest.raises(
        BuildPlanExecutionError,
        match="artifact_reuse_failed",
    ):
        executor.execute(
            plan,
            generation="gen-tampered-retry",
            execution_id="tpl-tampered-retry",
        )


def test_authoring_prompt_embeds_bounded_kernel_contract_and_worked_plan():
    diagnostic = (
        "invalid_parameter: extrude.distance_mm must be a finite number; "
        "missing_input: hole requires an existing solid body"
    )
    router = CodeAuthoringRouter(_plate_model_output())

    FullPlanAuthorer(router).author(
        "Create a 20 x 10 x 3 mm plate.",
        attempt=1,
        prior_failure=diagnostic,
    )

    prompt = router.calls[0][1]
    payload = _prompt_payload(prompt)
    contract = payload["kernel_parameter_contract"]
    guide = {
        "kernel_parameter_contract": contract,
        "worked_multi_feature_plan": payload["worked_multi_feature_plan"],
    }
    assert len(json.dumps(guide, sort_keys=True).encode("utf-8")) < 8_000
    for kind in (
        "extrude",
        "revolve",
        "sweep",
        "loft",
        "hole",
        "thread",
        "shell",
        "fillet",
        "chamfer",
        "pattern",
        *sorted(CONTRACT_HELPER_IDS),
    ):
        assert f"- {kind}" in contract
    assert "distance_mm>0" in contract
    assert "hole, shell, fillet, chamfer" in contract
    assert "A 2D center lets a default +/-Z hole select its entry face" in contract
    assert "A corner hole is near" in contract
    assert "never centered on the profile vertex" in contract
    assert payload["prior_failure"] == diagnostic
    assert payload["worked_plan_match"] == "illustrative"
    assert "fix ONLY the cited diagnostics" in prompt

    example_nodes = payload["worked_multi_feature_plan"]["nodes"]
    assert example_nodes[0]["parameters"]["distance_mm"] == 5
    assert example_nodes[-1]["body_id"] == "main-body"
    assert len([node for node in example_nodes if node["kind"] == "boss"]) == 2
    assert all(node["body_id"] == "main-body" for node in example_nodes if node["kind"] == "boss")
    assert example_nodes[-1]["dependencies"] == [
        "bracket-body",
        "boss-left",
        "boss-right",
    ]


def test_offset_free_corner_hole_plate_prompt_selects_contained_example():
    router = CodeAuthoringRouter(_plate_model_output())

    FullPlanAuthorer(router).author(PLATE_REQUEST)

    payload = _prompt_payload(router.calls[0][1])
    example = payload["worked_multi_feature_plan"]
    assert payload["request"] == PLATE_REQUEST
    assert example["id"] == "build-plan-plate-corner-hole-example"
    assert example["metadata"] == {
        "example": "contained-corner-holes",
        "hole_inset_source": "authoring-example-not-user-requirement",
    }
    body, holes = example["nodes"]
    assert body["parameters"] == {
        "profile": {"type": "rectangle", "width_mm": 120, "height_mm": 90},
        "distance_mm": 5,
    }
    assert holes["parameters"]["diameter_mm"] == 4.5
    assert holes["parameters"]["centers_mm"] == [
        [-50, -35],
        [50, -35],
        [-50, 35],
        [50, 35],
    ]
    assert min(60 - abs(x) for x, _ in holes["parameters"]["centers_mm"]) == 10
    assert min(45 - abs(y) for _, y in holes["parameters"]["centers_mm"]) == 10


def test_exact_wall_mount_shelf_bracket_prompt_selects_executable_example(tmp_path):
    router = CodeAuthoringRouter(json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN)))

    plan = FullPlanAuthorer(router).author(BRACKET_REQUEST)

    payload = _prompt_payload(router.calls[0][1])
    example = payload["worked_multi_feature_plan"]
    assert payload["worked_plan_match"] == "exact_request"
    assert "preserve its node graph" in router.calls[0][1]
    assert example["id"] == "build-plan-wall-mount-shelf-bracket-example"
    assert plan.unmet_requirements == ()
    assert {item.id: item.minimum_count for item in plan.requested_features} == {
        "bracket-body": 1,
        "bracket-mounting-holes": 4,
        "bracket-reinforcement": 2,
    }

    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)
    result = FullPlanExecutor(
        tmp_path / "full-plan-work",
        artifact_store=stack.artifact_store,
    ).execute(
        plan,
        generation="gen-wall-mount-shelf-bracket-example",
        execution_id="tpl-wall-mount-shelf-bracket-example",
    )

    assert result["output"]["status"] == "success"
    assert {"step", "stl"} <= {item["kind"] for item in result["artifacts"]}
    step = next(item for item in result["artifacts"] if item["kind"] == "step")
    resolved = stack.artifact_store.resolve(
        step["id"],
        expected_sha256=step["sha256"],
        generation=step["generation"],
    )
    measured = step_measurements.measure_step_file(
        resolved.path,
        expected_sha256=step["sha256"],
    )
    assert measured["facts"]["bounding_box_mm"] == pytest.approx(
        {
            "x_min": -50,
            "x_max": 50,
            "x_size": 100,
            "y_min": -6,
            "y_max": 30,
            "y_size": 36,
            "z_min": 0,
            "z_max": 60,
            "z_size": 60,
        }
    )
    assert measured["facts"]["solid_count"] == 1
    holes = [
        item for item in measured["facts"]["holes"] if item["diameter_mm"] == pytest.approx(6.5)
    ]
    assert len(holes) == 4
    assert all(item["feature_kind"] == "through_hole" for item in holes)
    assert all(item["length_mm"] == pytest.approx(6.0) for item in holes)
    assert all(
        item["openness"]["negative_axis_end"] == "open"
        and item["openness"]["positive_axis_end"] == "open"
        for item in holes
    )


def test_exact_bracket_rejects_numeric_mutation_instead_of_canonicalizing_it():
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    shelf = next(node for node in output["nodes"] if node["id"] == "bracket-shelf")
    shelf["parameters"]["profile"]["height_mm"] = 5
    router = CodeAuthoringRouter(output)

    with pytest.raises(
        BuildPlanAuthoringError,
        match="does not match the constrained worked plan",
    ):
        FullPlanAuthorer(router).author(BRACKET_REQUEST)
    assert _prompt_payload(router.calls[0][1])["worked_plan_match"] == "exact_request"


def test_exact_bracket_adopts_only_the_dimension_complete_compatible_graph():
    plan = FullPlanAuthorer(CodeAuthoringRouter(_compatible_bracket_output())).author(
        BRACKET_REQUEST
    )

    assert tuple(node.id for node in plan.nodes) == tuple(
        node["id"] for node in _WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN["nodes"]
    )
    assert plan.unmet_requirements == ()


@pytest.mark.parametrize(
    ("field", "value", "diagnostic"),
    [
        (
            "unmet_requirements",
            [
                {
                    "requirement_id": "bracket-body",
                    "code": "invalid_feature",
                    "message": "The shelf was not authored.",
                    "node_ids": ["bracket-shelf"],
                }
            ],
            "must not contain unmet requirements",
        ),
        (
            "unmet_requirements",
            [{"requirement_id": "unknown-requirement"}],
            "must not contain unmet requirements",
        ),
        (
            "unmet_requirements",
            ["malformed-unmet-record"],
            "must not contain unmet requirements",
        ),
        (
            "referenced_objects",
            [
                {
                    "id": "unexpected-reference",
                    "role": "external_reference",
                    "parameters": {},
                }
            ],
            "must not contain referenced objects",
        ),
    ],
)
def test_exact_bracket_rejects_top_level_worked_plan_drift(
    field,
    value,
    diagnostic,
):
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    output[field] = value

    with pytest.raises(BuildPlanAuthoringError, match=diagnostic):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(BRACKET_REQUEST)


@pytest.mark.parametrize(
    "brief",
    [
        BRACKET_REQUEST.rstrip("."),
        BRACKET_REQUEST.replace("wall-mount", "wall mount").replace(
            "through-holes", "through holes"
        ),
        BRACKET_REQUEST.replace(":", " —").replace(". Add", "; add"),
    ],
)
def test_punctuation_equivalent_bracket_briefs_keep_exact_admission(brief):
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    router = CodeAuthoringRouter(output)

    plan = FullPlanAuthorer(router).author(brief)

    assert _prompt_payload(router.calls[0][1])["worked_plan_match"] == "exact_request"
    authored_shelf = next(node for node in plan.nodes if node.id == "bracket-shelf")
    assert authored_shelf.parameters["profile"]["height_mm"] == 30


@pytest.mark.parametrize(
    "brief",
    [
        BRACKET_REQUEST.replace("80 mm wide", "81 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "-80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", ".80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "-.80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "−.80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", ",80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "-,80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "−,80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "−80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "－80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "–80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "≤80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "<80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "≈80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "~80 mm wide"),
        BRACKET_REQUEST.replace("80 mm wide", "±80 mm wide"),
        BRACKET_REQUEST.replace("Add a centered", "不要 Add a centered"),
        BRACKET_REQUEST.replace("Add a centered", "без Add a centered"),
        BRACKET_REQUEST.replace("Add a centered", "❌ Add a centered"),
        BRACKET_REQUEST + "（不要搁板）",
        BRACKET_REQUEST.replace("30 mm deep", "31 mm deep"),
        BRACKET_REQUEST.replace("6.5 mm through-holes", "6.6 mm through-holes"),
    ],
)
def test_changed_bracket_dimensions_do_not_select_exact_worked_plan(brief):
    assert _worked_plan_for_request(brief, "bracket") is _WORKED_MULTI_FEATURE_PLAN


def test_exact_bracket_missing_shelf_cannot_authorize_canonical_replacement():
    output = _compatible_bracket_output()
    output["nodes"] = [node for node in output["nodes"] if node["id"] != "bracket-shelf"]

    with pytest.raises(
        BuildPlanAuthoringError,
        match="does not match the constrained worked plan",
    ):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(BRACKET_REQUEST)


def test_exact_bracket_unsupported_gussets_remain_explicitly_unmet():
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    for node in output["nodes"]:
        if node["id"].startswith("bracket-gusset"):
            node["kind"] = "gusset"

    plan = FullPlanAuthorer(CodeAuthoringRouter(output)).author(BRACKET_REQUEST)

    assert any(
        item.requirement_id == "bracket-reinforcement" and item.code == "unsupported_feature"
        for item in plan.unmet_requirements
    )


@pytest.mark.parametrize("mutation", ["duplicate", "count", "suppressed"])
def test_exact_bracket_hole_quantity_cannot_be_forged(mutation):
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    holes = next(node for node in output["nodes"] if node["id"] == "bracket-mounting-holes")
    if mutation == "duplicate":
        holes["parameters"]["centers_mm"] = [[-40, 0, 10]] * 4
    elif mutation == "count":
        holes["parameters"]["centers_mm"] = [[-40, 0, 10]]
        holes["parameters"]["count"] = 4
    else:
        holes["suppressed"] = True

    plan = FullPlanAuthorer(CodeAuthoringRouter(output)).author(BRACKET_REQUEST)

    missing = [
        item
        for item in plan.unmet_requirements
        if item.requirement_id == "bracket-mounting-holes" and item.code == "missing_feature_node"
    ]
    assert len(missing) == 1
    represented = 0 if mutation == "suppressed" else 1
    assert f"represents {represented}" in missing[0].message


def test_exact_bracket_disjoint_shapes_prevent_dual_role_count_forgery():
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    output["nodes"] = [
        node for node in output["nodes"] if node["id"] not in {"bracket-back", "bracket-shelf"}
    ]
    for node in output["nodes"]:
        if node["id"].startswith("bracket-gusset"):
            node["provenance"]["requirement_ids"].append("bracket-body")

    with pytest.raises(
        BuildPlanAuthoringError,
        match="does not match the constrained worked plan",
    ):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(BRACKET_REQUEST)


@pytest.mark.parametrize(
    "brief",
    [
        (
            "Create a 120 x 90 x 5 mm plate with four corner M4 holes, each center "
            "10 mm from its nearest two edges."
        ),
        (
            "Create a 120 x 90 x 5 mm rectangular mounting plate with four corner M4 "
            "holes 15 mm from the perimeter."
        ),
        (
            "Create a 120 x 90 x 5 mm rectangular mounting plate with four corner M4 "
            "holes and a 15 mm margin."
        ),
        (
            "Create a 120 x 90 x 5 mm rectangular mounting plate with four corner M4 "
            "holes 15 mm from the boundary."
        ),
        (
            "Create a 120 x 90 x 5 mm rectangular mounting plate with four corner M4 "
            "holes on an 80 x 60 mm pattern."
        ),
        "Create a 120 x 90 x 5 mm plate with four M4 holes.",
        "Create a bracket with four corner M4 holes.",
    ],
)
def test_corner_hole_example_does_not_override_explicit_or_unrelated_requests(brief):
    router = CodeAuthoringRouter(_plate_model_output())

    FullPlanAuthorer(router).author(brief)

    payload = _prompt_payload(router.calls[0][1])
    assert payload["request"] == brief
    assert payload["worked_multi_feature_plan"]["id"] == _WORKED_MULTI_FEATURE_PLAN["id"]


@pytest.mark.parametrize(
    "centers",
    [
        ((-60, -45, 0), (60, -45, 0), (-60, 45, 0), (60, 45, 0)),
        ((-58, -43), (58, -43), (-58, 43), (58, 43)),
    ],
)
def test_boundary_and_radius_tangent_rectangle_holes_are_rejected(centers):
    router = CodeAuthoringRouter(_plate_with_holes_output(centers))

    with pytest.raises(BuildPlanAuthoringError) as raised:
        FullPlanAuthorer(router).author(PLATE_REQUEST)

    message = str(raised.value)
    assert "plate-holes" in message
    assert "complete-profile inset" in message
    assert "outer cutter radius 2 mm plus 1e-06 mm" in message
    assert "bounds are x=[-60, 60], y=[-45, 45]" in message


def test_scaled_axis_and_extrude_direction_use_kernel_normalization():
    output = _plate_with_holes_output(
        ((-60, -45), (60, -45), (-60, 45), (60, 45)),
        axis=(0, 0, -0.0000001),
    )
    output["nodes"][0]["parameters"]["direction"] = [0, 0, 2]

    with pytest.raises(BuildPlanAuthoringError, match="complete-profile inset"):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(PLATE_REQUEST)


def test_bodyless_single_body_boundary_holes_are_rejected():
    output = _plate_with_holes_output(((-60, -45), (60, -45), (-60, 45), (60, 45)))
    output["nodes"][0].pop("body_id")
    output["nodes"][1].pop("body_id")

    with pytest.raises(BuildPlanAuthoringError, match="complete-profile inset"):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(PLATE_REQUEST)


def test_bodyless_hole_infers_sole_explicit_base_body_for_admission():
    output = _plate_with_holes_output(((-60, -45), (60, -45), (-60, 45), (60, 45)))
    output["nodes"][1].pop("body_id")

    with pytest.raises(BuildPlanAuthoringError, match="complete-profile inset"):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(PLATE_REQUEST)


def test_hole_direction_alias_selects_the_kernel_entry_face():
    valid = _plate_with_holes_output(((0, 0, 0), (10, 0, 0), (-10, 0, 0), (0, 10, 0)))
    valid_holes = valid["nodes"][1]["parameters"]
    valid_holes["direction"] = [0, 0, 3]
    valid_holes.pop("axis")
    FullPlanAuthorer(CodeAuthoringRouter(valid)).author(PLATE_REQUEST)

    wrong_entry = _plate_with_holes_output(((0, 0, 5), (10, 0, 0), (-10, 0, 0), (0, 10, 0)))
    wrong_holes = wrong_entry["nodes"][1]["parameters"]
    wrong_holes["direction"] = [0, 0, 3]
    wrong_holes.pop("axis")
    with pytest.raises(
        BuildPlanAuthoringError,
        match=r"center\[0\] entry z=5 mm does not match rectangle 'plate-body' entry face z=0 mm",
    ):
        FullPlanAuthorer(CodeAuthoringRouter(wrong_entry)).author(PLATE_REQUEST)


def test_topologically_intervening_same_body_geometry_skips_rectangle_face_assumption():
    output = json.loads(json.dumps(_WORKED_MULTI_FEATURE_PLAN))
    by_id = {node["id"]: node for node in output["nodes"]}
    by_id["mounting-holes"]["dependencies"] = ["bracket-body"]
    output["nodes"] = [
        by_id["boss-left"],
        by_id["boss-right"],
        by_id["bracket-body"],
        by_id["mounting-holes"],
    ]
    plan = FullPlanAuthorer(CodeAuthoringRouter(output)).author(
        "Create a bracket with two mounting bosses and two clearance holes"
    )

    assert next(node for node in plan.nodes if node.id == "mounting-holes").parameters[
        "centers_mm"
    ] == [[-30, -15, 13], [30, -15, 13]]


def test_dependency_delayed_source_sibling_does_not_hide_boundary_holes():
    output = _plate_with_holes_output(((-60, -45), (60, -45), (-60, 45), (60, 45)))
    body, holes = output["nodes"]
    delayed = _node(
        "delayed-sibling",
        "solid.extrude",
        {
            "profile": {"type": "rectangle", "width_mm": 10, "height_mm": 10},
            "distance_mm": 1,
        },
        dependencies=("plate-holes",),
        operation="add",
        body_id="plate",
    )
    output["nodes"] = [body, delayed, holes]

    with pytest.raises(BuildPlanAuthoringError, match="complete-profile inset"):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(PLATE_REQUEST)


def test_suppressed_dependency_is_pruned_before_hole_admission_and_execution(tmp_path):
    output = _plate_with_holes_output(
        ((-8, -8), (8, -8), (-8, 8), (8, 8)),
        diameter_mm=2,
        profile={"type": "rectangle", "width_mm": 10, "height_mm": 10},
    )
    body, holes = output["nodes"]
    gate = _node(
        "suppressed-gate",
        "solid.extrude",
        {
            "profile": {"type": "rectangle", "width_mm": 1, "height_mm": 1},
            "distance_mm": 1,
        },
        operation="add",
        body_id="plate",
    )
    gate["suppressed"] = True
    grow = _node(
        "plate-growth",
        "solid.extrude",
        {
            "profile": {"type": "rectangle", "width_mm": 20, "height_mm": 20},
            "distance_mm": 5,
        },
        dependencies=("suppressed-gate",),
        operation="add",
        body_id="plate",
    )
    output["nodes"] = [body, grow, holes, gate]

    plan = FullPlanAuthorer(CodeAuthoringRouter(output)).author(PLATE_REQUEST)
    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)
    result = FullPlanExecutor(
        tmp_path / "full-plan-work",
        artifact_store=stack.artifact_store,
    ).execute(
        plan,
        generation="gen-suppressed-dependency-pruning",
        execution_id="tpl-suppressed-dependency-pruning",
    )

    assert result["output"]["status"] == "success"
    step = next(item for item in result["artifacts"] if item["kind"] == "step")
    resolved = stack.artifact_store.resolve(
        step["id"],
        expected_sha256=step["sha256"],
        generation=step["generation"],
    )
    measured = step_measurements.measure_step_file(
        resolved.path,
        expected_sha256=step["sha256"],
    )
    physical_holes = [
        item for item in measured["facts"]["holes"] if item["diameter_mm"] == pytest.approx(2)
    ]
    assert len(physical_holes) == 4


def test_suppressed_base_dependency_cannot_make_later_growth_hide_edge_holes():
    output = _plate_with_holes_output(
        ((-5, -5), (5, -5), (-5, 5), (5, 5)),
        diameter_mm=2,
        profile={"type": "rectangle", "width_mm": 10, "height_mm": 10},
    )
    body, holes = output["nodes"]
    body["dependencies"] = ["suppressed-gate"]
    later_growth = _node(
        "later-growth",
        "solid.extrude",
        {
            "profile": {"type": "rectangle", "width_mm": 20, "height_mm": 20},
            "distance_mm": 5,
        },
        operation="add",
        body_id="plate",
    )
    gate = _node(
        "suppressed-gate",
        "solid.extrude",
        {
            "profile": {"type": "rectangle", "width_mm": 1, "height_mm": 1},
            "distance_mm": 1,
        },
        operation="add",
        body_id="plate",
    )
    gate["suppressed"] = True
    output["nodes"] = [body, holes, later_growth, gate]

    with pytest.raises(BuildPlanAuthoringError, match="complete-profile inset"):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(PLATE_REQUEST)


def test_live_bracket_midplane_holes_fail_before_later_siblings_hide_target():
    output = _live_malformed_bracket_output()

    with pytest.raises(
        BuildPlanAuthoringError,
        match=(
            r"center\[0\] entry z=3 mm does not match rectangle 'bracket-back' "
            r"entry face z=6 mm"
        ),
    ) as raised:
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(BRACKET_VALIDATION_REQUEST)
    message = str(raised.value)
    assert "center[1]=[90, 10, 3] is outside the complete-profile inset" in message
    assert "center[2]=[10, 50, 3] is outside the complete-profile inset" in message
    assert "center[3]=[90, 50, 3] is outside the complete-profile inset" in message


def test_vertical_bracket_midplane_holes_are_rejected_at_authoring():
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    holes = next(node for node in output["nodes"] if node["id"] == "bracket-mounting-holes")
    holes["parameters"]["centers_mm"] = [
        [-40, -3, 10],
        [40, -3, 10],
        [-40, -3, 50],
        [40, -3, 50],
    ]

    with pytest.raises(
        BuildPlanAuthoringError,
        match=(
            r"center\[0\] entry y=-3 mm does not match rectangle 'bracket-back' "
            r"entry face y=0 mm"
        ),
    ):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(BRACKET_VALIDATION_REQUEST)


def test_vertical_bracket_rejects_2d_centers_that_collapse_physical_hole_count():
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    holes = next(node for node in output["nodes"] if node["id"] == "bracket-mounting-holes")
    holes["parameters"]["centers_mm"] = [
        [-40, 10],
        [40, 10],
        [-40, 50],
        [40, 50],
    ]

    with pytest.raises(
        BuildPlanAuthoringError,
        match=r"center\[0\]=\[-40, 10\] must be a 3D cutter-entry point",
    ) as raised:
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(BRACKET_VALIDATION_REQUEST)
    assert str(raised.value).count("must be a 3D cutter-entry point") == 4


def test_vertical_bracket_rejects_points_alias_before_kernel_execution():
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    holes = next(node for node in output["nodes"] if node["id"] == "bracket-mounting-holes")
    holes["parameters"].pop("centers_mm")
    holes["parameters"]["points"] = [
        [-40, 10],
        [40, 10],
        [-40, 50],
        [40, 50],
    ]

    with pytest.raises(
        BuildPlanAuthoringError,
        match="unadmitted 'points' center alias",
    ):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(BRACKET_VALIDATION_REQUEST)


def test_vertical_2d_centers_fail_before_same_body_history_conservatism():
    output = json.loads(json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN))
    by_id = {node["id"]: node for node in output["nodes"]}
    holes = by_id["bracket-mounting-holes"]
    holes["parameters"]["centers_mm"] = [
        [-40, 10],
        [40, 10],
        [-40, 50],
        [40, 50],
    ]
    by_id["bracket-shelf"]["dependencies"] = ["bracket-back"]
    output["nodes"] = [
        by_id["bracket-back"],
        by_id["bracket-shelf"],
        holes,
        by_id["bracket-gusset-left"],
        by_id["bracket-gusset-right"],
    ]

    with pytest.raises(
        BuildPlanAuthoringError,
        match=r"center\[0\]=\[-40, 10\] must be a 3D cutter-entry point",
    ) as raised:
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(BRACKET_VALIDATION_REQUEST)
    assert str(raised.value).count("must be a 3D cutter-entry point") == 4


def test_drafted_rectangle_is_not_treated_as_constant_profile():
    output = _plate_with_holes_output(((0, 0), (10, 0), (-10, 0), (0, 10)))
    output["nodes"][0]["parameters"]["draft_angle"] = 10
    plan = FullPlanAuthorer(CodeAuthoringRouter(output)).author(PLATE_REQUEST)

    body = next(node for node in plan.nodes if node.id == "plate-body")
    assert _rectangle_extrude_bounds(body) is None


def test_huge_json_integer_does_not_escape_finite_number_check():
    assert _finite_number(10**400) is None


def test_clearly_inset_2d_rectangle_holes_are_preserved():
    centers = ((-50, -35), (50, -35), (-50, 35), (50, 35))
    plan = FullPlanAuthorer(
        CodeAuthoringRouter(_plate_with_holes_output(centers, diameter_mm=4.5))
    ).author(PLATE_REQUEST)

    holes = next(node for node in plan.nodes if node.id == "plate-holes")
    assert holes.parameters["centers_mm"] == [list(center) for center in centers]


def test_rectangle_hole_inset_respects_uncentered_profile_and_origin():
    profile = {
        "type": "rectangle",
        "width_mm": 20,
        "height_mm": 10,
        "center_mm": [10, 20],
        "centered": False,
    }
    output = _plate_with_holes_output(
        ((17, 29), (20, 32), (25, 32), (30, 32)),
        profile=profile,
        origin_mm=(5, 7, 2),
    )

    with pytest.raises(BuildPlanAuthoringError, match=r"bounds are x=\[15, 35\], y=\[27, 37\]"):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(PLATE_REQUEST)


@pytest.mark.parametrize(
    ("hole_type", "extra"),
    [
        ("counterbore", {"counterbore_diameter_mm": 6, "counterbore_depth_mm": 1}),
        ("countersink", {"countersink_diameter_mm": 6, "countersink_angle_deg": 90}),
    ],
)
def test_counterbore_and_countersink_use_outer_cutter_radius(hole_type, extra):
    output = _plate_with_holes_output(
        ((7, 0), (0, 0), (-2, 0), (2, 0)),
        diameter_mm=2,
        profile={"type": "rectangle", "width_mm": 20, "height_mm": 20},
        hole_type=hole_type,
        extra_hole_parameters=extra,
    )

    with pytest.raises(BuildPlanAuthoringError, match="outer cutter radius 3 mm"):
        FullPlanAuthorer(CodeAuthoringRouter(output)).author(PLATE_REQUEST)


def test_2d_center_selects_entry_face_but_wrong_3d_entry_is_rejected():
    good = _plate_with_holes_output(((0, 0), (10, 0), (-10, 0), (0, 10)))
    FullPlanAuthorer(CodeAuthoringRouter(good)).author(PLATE_REQUEST)

    wrong_entry = _plate_with_holes_output(((0, 0, 0), (10, 0, 5), (-10, 0, 5), (0, 10, 5)))
    with pytest.raises(
        BuildPlanAuthoringError,
        match=r"center\[0\] entry z=0 mm does not match rectangle 'plate-body' entry face z=5 mm",
    ):
        FullPlanAuthorer(CodeAuthoringRouter(wrong_entry)).author(PLATE_REQUEST)


def test_exact_bracket_retries_malformed_graph_before_execution(tmp_path):
    router = RepairingCodeAuthoringRouter(
        [
            json.dumps(_live_malformed_bracket_output()),
            json.dumps(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN),
        ]
    )
    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)
    executor = _CountingFullPlanExecutor(
        FullPlanExecutor(
            tmp_path / "full-plan-work",
            artifact_store=stack.artifact_store,
        )
    )
    coordinator = AssistantCoordinator(
        tmp_path / "coordinator",
        registry=stack.capability_registry,
        runtime=stack.runtime,
        router=router,
        artifact_reader=stack.artifact_store,
        build_plan_authorer=FullPlanAuthorer(router),
        build_plan_executor=executor,
        verification_capture=_PassingVerificationCapture(),
        verification_inspector=_PassingVerificationInspector(),
        verification_measurements=KernelMeasurementRunner(),
        verification_max_iterations=1,
        host_capabilities=stack.host_capabilities,
        max_repair_attempts=1,
    )

    outcome = coordinator.start_turn(
        BRACKET_REQUEST,
        settings={"mode": "autopilot", "max_repair_attempts": 1, "max_tokens": 8192},
    )

    assert outcome.status == "completed", outcome.message
    assert len(router.calls) == 2
    assert executor.calls == 1
    first_payload = _prompt_payload(router.calls[0][1])
    retry_payload = _prompt_payload(router.calls[1][1])
    assert first_payload["prior_failure"] is None
    assert "does not match the constrained worked plan" in retry_payload["prior_failure"]
    assert (
        retry_payload["worked_multi_feature_plan"]["id"]
        == "build-plan-wall-mount-shelf-bracket-example"
    )


def test_boundary_hole_diagnostic_retries_before_execution(tmp_path):
    invalid = _plate_with_holes_output(((-60, -45, 0), (60, -45, 0), (-60, 45, 0), (60, 45, 0)))
    valid = _plate_with_holes_output(
        ((-50, -35), (50, -35), (-50, 35), (50, 35)),
        diameter_mm=4.5,
    )
    router = RepairingCodeAuthoringRouter([json.dumps(invalid), json.dumps(valid)])
    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)
    executor = _CountingFullPlanExecutor(
        FullPlanExecutor(
            tmp_path / "full-plan-work",
            artifact_store=stack.artifact_store,
        )
    )
    coordinator = AssistantCoordinator(
        tmp_path / "coordinator",
        registry=stack.capability_registry,
        runtime=stack.runtime,
        router=router,
        artifact_reader=stack.artifact_store,
        build_plan_authorer=FullPlanAuthorer(router),
        build_plan_executor=executor,
        verification_capture=_PassingVerificationCapture(),
        verification_inspector=_PassingVerificationInspector(),
        verification_measurements=_PassingPlateVerificationMeasurements(),
        verification_max_iterations=1,
        host_capabilities=stack.host_capabilities,
        max_repair_attempts=1,
    )

    outcome = coordinator.start_turn(
        PLATE_REQUEST,
        settings={"mode": "autopilot", "max_repair_attempts": 1, "max_tokens": 8192},
    )

    assert outcome.status == "completed", outcome.message
    assert len(router.calls) == 2
    assert executor.calls == 1
    retry_payload = _prompt_payload(router.calls[1][1])
    assert retry_payload["prior_failure"].startswith(
        "BuildPlanAuthoringError: hole node 'plate-holes' center[0]=[-60, -45, 0] "
        "is outside the complete-profile inset"
    )
    assert (
        retry_payload["worked_multi_feature_plan"]["id"] == "build-plan-plate-corner-hole-example"
    )


def test_invalid_json_retry_receives_exact_parse_diagnostic(tmp_path):
    router = RepairingCodeAuthoringRouter(
        [
            "```json\n{not json\n```",
            json.dumps(_plate_model_output()),
        ]
    )
    stack = build_production_tool_stack(tmp_path / "tools", verify_entry_points=False)
    verification = {}
    if "verification_capture" in inspect.signature(AssistantCoordinator).parameters:
        verification = {
            "verification_capture": _PassingVerificationCapture(),
            "verification_inspector": _PassingVerificationInspector(),
            "verification_measurements": _PassingVerificationMeasurements(),
            "verification_max_iterations": 1,
        }
    coordinator = AssistantCoordinator(
        tmp_path / "coordinator",
        registry=stack.capability_registry,
        runtime=stack.runtime,
        router=router,
        artifact_reader=stack.artifact_store,
        build_plan_authorer=FullPlanAuthorer(router),
        build_plan_executor=FullPlanExecutor(
            tmp_path / "full-plan-work",
            artifact_store=stack.artifact_store,
        ),
        host_capabilities=stack.host_capabilities,
        max_repair_attempts=1,
        **verification,
    )

    outcome = coordinator.start_turn(
        "Create a 20 x 10 x 3 mm plate.",
        settings={"mode": "autopilot", "max_repair_attempts": 1},
    )

    assert outcome.status == "completed", outcome.message
    assert len(router.calls) == 2
    assert len(router.ledger.calls) == 2
    retry_payload = _prompt_payload(router.calls[1][1])
    assert retry_payload["prior_failure"] == (
        "BuildPlanAuthoringError: code writer did not return strict JSON: "
        "Expecting property name enclosed in double quotes at line 1 column 2"
    )


def test_contradictory_spec_becomes_unmet_instead_of_a_reduced_plan():
    router = CodeAuthoringRouter(
        {
            "id": "build-plan-contradiction",
            "object_type": "enclosure",
            "nodes": [],
            "unmet_requirements": [],
            "referenced_objects": [],
            "metadata": {},
        }
    )
    plan = FullPlanAuthorer(router).author(
        "Build an enclosure whose width is 100 mm and whose width is 80 mm.",
        contradictions={"width": ["100 mm", "80 mm"]},
    )

    assert not plan.nodes
    assert [(item.requirement_id, item.code) for item in plan.unmet_requirements] == [
        ("conflict-width", "contradictory_spec")
    ]
    assert plan.checklist[-1].status == "unmet"


def test_object_specific_checklists_extract_without_adding_unrequested_features():
    bracket_type, bracket = extract_requested_features(
        "Build an L bracket with 4 mounting holes and a gusset."
    )
    gear_type, gear = extract_requested_features("Build a gear with 24 teeth and a shaft bore.")
    lid_type, lid = extract_requested_features("Build a threaded lid with an O-ring seal.")

    assert bracket_type == "bracket"
    assert {item.id for item in bracket} == {
        "bracket-body",
        "bracket-mounting-holes",
        "bracket-reinforcement",
    }
    assert gear_type == "gear"
    assert {item.id for item in gear} == {"gear-body", "gear-teeth", "gear-bore"}
    assert lid_type == "threaded_lid"
    assert {item.id for item in lid} == {"lid-body", "mating-threads", "lid-seal"}
