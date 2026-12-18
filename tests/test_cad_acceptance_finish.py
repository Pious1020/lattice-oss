from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_orchestrator.cad_verification import (
    ARTIFACT_INTEGRITY_CHECK_ID,
    CANONICAL_VIEW_IDS,
    CheckRequirement,
    ZAIMultiviewInspector,
    _evaluate_check,
    truthful_completion_report,
)
from agent_orchestrator.coordinator import AssistantCoordinator
from agent_orchestrator.full_plan import (
    CONTRACT_HELPER_IDS,
    FullPlanAuthorer,
    FullPlanExecutor,
)
from agent_orchestrator.production import build_production_tool_stack
from agent_orchestrator.verification_adapters import (
    KernelMeasurementRunner,
    TechnicalViewportCapture,
    declared_output_structure_for_build_plan,
    scope_artifact_integrity_check,
)
from api.assistant import (
    ASSISTANT_PROTOCOL_VERSION,
    AssistantEventType,
    AssistantTurnRequest,
    CoordinatorTurn,
)
from api.goal3_services import Goal2AssistantAdapter
from cad_ir import BuildPlan, CONTRACT_III_TOOL_IDS
from model_router.router import Ledger, ProviderToolCall, ProviderToolTurn, Router
from virtual_cad.stl_scene import parse_stl


PLATE_BRIEF = "Create a 120×90×5 mm rectangular mounting plate with four corner M4 holes"
BRACKET_BRIEF = (
    "Design a wall-mount shelf bracket in millimeters: a 100 mm wide by 60 mm tall "
    "by 6 mm thick rectangular back plate with four 6.5 mm through-holes, each hole "
    "center 10 mm from its nearest two edges. Add a centered horizontal shelf 80 mm "
    "wide by 30 mm deep by 6 mm thick projecting from the front, plus two triangular "
    "gussets between shelf and back plate. Produce verified STEP and STL geometry."
)
CLAMSHELL_BRIEF = """Design a two-part clamshell enclosure for a Raspberry Pi 4 Model B with active
cooling. Overall external footprint: 100mm × 75mm × 35mm, wall thickness 2.5mm,
PC/ABS blend. Base and lid mate via 4 self-tapping screw bosses at the PCB
mounting-hole positions (Pi 4 standard: 3.5mm holes, 58mm × 49mm spacing), boss
ID 2.2mm, OD 5mm, with a 0.15mm radial clearance pocket around each boss. Lid has
a 40mm × 40mm fan cutout with 4 M3 clearance holes on 32mm bolt spacing, plus a
hex ventilation pattern covering the remaining lid area with minimum 30% open
area. Base has 6 port cutouts for USB-C, micro-HDMI, USB-A, Ethernet, and GPIO.
Base and lid join via a 0.5mm-deep tongue-and-groove perimeter lip. Include 4
corner standoffs on the base floor, 3mm tall. Run the interference check between
lid, base, and a stand-in PCB volume (85mm × 56mm × 1.6mm)."""


@dataclass(frozen=True)
class Case:
    name: str
    brief: str
    expected_holes: int


CASES = (
    Case("plate", PLATE_BRIEF, 4),
    Case("bracket", BRACKET_BRIEF, 4),
    Case("clamshell", CLAMSHELL_BRIEF, 4),
)

BASE_BODY_ID = "base-body"
LID_BODY_ID = "lid-body"
TURN_TIMEOUT_SECONDS = 600
CANCEL_WAIT_SECONDS = 10


def _node(
    node_id: str,
    kind: str,
    parameters: dict[str, Any],
    *,
    operation: str = "default",
    dependencies: tuple[str, ...] = (),
    roles: tuple[str, ...] = (),
    body_id: str | None = None,
) -> dict[str, Any]:
    node = {
        "id": node_id,
        "kind": kind,
        "operation": operation,
        "parameters": parameters,
        "dependencies": list(dependencies),
        "provenance": {
            "source": "recorded-cad-finish-acceptance-plan",
            "requirement_ids": [],
            "author": "gpt-oss-120b-fixture",
        },
        "_roles": list(roles),
    }
    if body_id is not None:
        node["body_id"] = body_id
    return node


def _plate_nodes() -> list[dict[str, Any]]:
    return [
        _node(
            "plate-body",
            "solid.extrude",
            {
                "profile": {"type": "rectangle", "width_mm": 120, "height_mm": 90},
                "distance_mm": 5,
            },
            operation="new",
            roles=("body", "solid", "plate"),
        ),
        _node(
            "plate-holes",
            "solid.hole",
            {
                "axis": [0, 0, -1],
                "centers_mm": [[-50, -35], [50, -35], [-50, 35], [50, 35]],
                "diameter_mm": 4.5,
                "fastener_standard": "M4",
                "hole_type": "clearance",
                "termination": "through",
            },
            dependencies=("plate-body",),
            roles=("hole", "mounting"),
        ),
    ]


def _bracket_nodes() -> list[dict[str, Any]]:
    return [
        _node(
            "bracket-back",
            "solid.extrude",
            {
                "direction": [0, 1, 0],
                "distance_mm": 6,
                "origin_mm": [0, -15, 0],
                "profile": {
                    "type": "rectangle",
                    "width_mm": 100,
                    "height_mm": 60,
                    "center_mm": [0, -30],
                },
            },
            operation="new",
            roles=("body", "back", "plate", "solid"),
        ),
        _node(
            "bracket-shelf",
            "solid.extrude",
            {
                "distance_mm": 6,
                "profile": {
                    "type": "rectangle",
                    "width_mm": 80,
                    "height_mm": 30,
                },
            },
            operation="add",
            dependencies=("bracket-back",),
            roles=("body", "shelf", "solid"),
        ),
        _node(
            "bracket-gusset-left",
            "solid.extrude",
            {
                "direction": [1, 0, 0],
                "distance_mm": 6,
                "origin_mm": [-33, -15, 6],
                "profile": {
                    "type": "polygon",
                    "points_mm": [[0, 0], [30, 0], [0, 30]],
                    "closed": True,
                },
            },
            operation="add",
            dependencies=("bracket-shelf",),
            roles=("gusset", "reinforcement"),
        ),
        _node(
            "bracket-gusset-right",
            "solid.extrude",
            {
                "direction": [1, 0, 0],
                "distance_mm": 6,
                "origin_mm": [27, -15, 6],
                "profile": {
                    "type": "polygon",
                    "points_mm": [[0, 0], [30, 0], [0, 30]],
                    "closed": True,
                },
            },
            operation="add",
            dependencies=("bracket-gusset-left",),
            roles=("gusset", "reinforcement"),
        ),
        _node(
            "bracket-holes",
            "solid.hole",
            {
                "axis": [0, -1, 0],
                "centers_mm": [
                    [-40, -9, 10],
                    [40, -9, 10],
                    [-40, -9, 50],
                    [40, -9, 50],
                ],
                "diameter_mm": 6.5,
                "hole_type": "drilled",
                "termination": "through",
            },
            dependencies=("bracket-gusset-right",),
            roles=("hole", "mounting"),
        ),
    ]


def _clamshell_nodes() -> list[dict[str, Any]]:
    bosses = (
        ("boss-sw", [-29.0, -24.5, 2.5]),
        ("boss-se", [29.0, -24.5, 2.5]),
        ("boss-nw", [-29.0, 24.5, 2.5]),
        ("boss-ne", [29.0, 24.5, 2.5]),
    )
    ports = (
        ("port-usb-c", [-35.0, -37.5, 10.0], 12.0, 6.0, "-y"),
        ("port-micro-hdmi-1", [-17.0, -37.5, 10.0], 8.0, 4.0, "-y"),
        ("port-micro-hdmi-2", [-6.0, -37.5, 10.0], 8.0, 4.0, "-y"),
        ("port-usb-a", [11.0, -37.5, 13.0], 14.0, 12.0, "-y"),
        ("port-ethernet", [31.0, -37.5, 13.0], 16.0, 14.0, "-y"),
        ("port-gpio", [0.0, 37.5, 18.0], 50.0, 8.0, "+y"),
    )
    standoffs = (
        ("standoff-sw", [-42.0, -30.0, 2.5]),
        ("standoff-se", [42.0, -30.0, 2.5]),
        ("standoff-nw", [-42.0, 30.0, 2.5]),
        ("standoff-ne", [42.0, 30.0, 2.5]),
    )
    nodes = [
        _node(
            "base-blank",
            "solid.extrude",
            {
                "profile": {"type": "rectangle", "width_mm": 100, "height_mm": 75},
                "distance_mm": 29.85,
            },
            operation="new",
            roles=("base", "body", "solid"),
            body_id=BASE_BODY_ID,
        ),
        _node(
            "base-shell",
            "solid.shell",
            {"thickness_mm": 2.5, "direction": "inward"},
            dependencies=("base-blank",),
            roles=("base", "shell"),
            body_id=BASE_BODY_ID,
        ),
        _node(
            "lid-blank",
            "solid.extrude",
            {
                "profile": {"type": "rectangle", "width_mm": 100, "height_mm": 75},
                "distance_mm": 5,
                "origin_mm": [0, 0, 30],
            },
            operation="new",
            dependencies=("base-shell",),
            roles=("lid", "body", "solid"),
            body_id=LID_BODY_ID,
        ),
        _node(
            "lid-shell",
            "solid.shell",
            {
                "thickness_mm": 2.5,
                "direction": "inward",
                "remove_faces": [
                    {
                        "id": "lid-shell-top-face",
                        "target_kind": "face",
                        "predicates": [
                            {
                                "kind": "normal",
                                "direction": [0, 0, 1],
                                "tol_deg": 0.1,
                            }
                        ],
                        "cardinality": "exactly_one",
                    },
                    {
                        "id": "lid-shell-bottom-face",
                        "target_kind": "face",
                        "predicates": [
                            {
                                "kind": "normal",
                                "direction": [0, 0, -1],
                                "tol_deg": 0.1,
                            }
                        ],
                        "cardinality": "exactly_one",
                    },
                ],
            },
            dependencies=("lid-blank",),
            roles=("lid", "shell"),
            body_id=LID_BODY_ID,
        ),
        *[
            _node(
                node_id,
                "boss",
                {
                    "center_mm": center,
                    "outer_diameter_mm": 5.0,
                    "height_mm": 3.0,
                    "fastener_diameter_mm": 2.2,
                    "radial_clearance_mm": 0.15,
                    "pocket_depth_mm": "through",
                },
                operation="add",
                dependencies=("base-shell",),
                roles=("boss", "pocket"),
                body_id=BASE_BODY_ID,
            )
            for node_id, center in bosses
        ],
        _node(
            "hex-vent",
            "hex_panel",
            {
                "center_mm": [0.0, 0.0, 32.5],
                "width_mm": 97.0,
                "height_mm": 72.0,
                "thickness_mm": 2.5,
                "hex_flat_mm": 6.0,
                "web_mm": 1.0,
                "border_mm": 2.0,
                "minimum_open_area_ratio": 0.30,
            },
            operation="add",
            dependencies=("lid-shell",),
            roles=("hex", "vent"),
            body_id=LID_BODY_ID,
        ),
        _node(
            "fan-mounting-land",
            "solid.extrude",
            {
                "profile": {
                    "type": "rectangle",
                    "width_mm": 44.0,
                    "height_mm": 44.0,
                },
                "distance_mm": 2.5,
                "origin_mm": [0.0, 0.0, 32.5],
            },
            operation="add",
            dependencies=("hex-vent",),
            roles=("fan", "mounting", "land"),
            body_id=LID_BODY_ID,
        ),
        _node(
            "fan-cutout",
            "port_cutout",
            {
                "center_mm": [0.0, 0.0, 33.75],
                "width_mm": 40.0,
                "height_mm": 40.0,
                "depth_mm": 7.0,
                "axis": "+z",
                "corner_radius_mm": 19.0,
            },
            operation="subtract",
            dependencies=("fan-mounting-land",),
            roles=("fan", "cutout"),
            body_id=LID_BODY_ID,
        ),
        _node(
            "m3-holes",
            "solid.hole",
            {
                "axis": [0, 0, -1],
                "centers_mm": [
                    [-16, -16, 35.0],
                    [16, -16, 35.0],
                    [-16, 16, 35.0],
                    [16, 16, 35.0],
                ],
                "diameter_mm": 3.4,
                "hole_type": "clearance",
                "fastener_standard": "M3",
                "termination": "through",
            },
            dependencies=("fan-cutout",),
            roles=("hole", "m3"),
            body_id=LID_BODY_ID,
        ),
        *[
            _node(
                node_id,
                "port_cutout",
                {
                    "center_mm": center,
                    "width_mm": width,
                    "height_mm": height,
                    "depth_mm": 7.0,
                    "axis": axis,
                    "corner_radius_mm": 0.0,
                },
                operation="subtract",
                dependencies=("base-shell",),
                roles=("port", "cutout"),
                body_id=BASE_BODY_ID,
            )
            for node_id, center, width, height, axis in ports
        ],
        _node(
            "base-groove-support",
            "tongue_groove_lip",
            {
                "center_mm": [0.0, 0.0, 28.85],
                "outer_width_mm": 95.4,
                "outer_depth_mm": 70.4,
                "lip_width_mm": 2.2,
                "height_mm": 1.0,
                "role": "tongue",
                "radial_clearance_mm": 0.15,
            },
            operation="add",
            dependencies=("base-shell",),
            roles=("groove", "support"),
            body_id=BASE_BODY_ID,
        ),
        _node(
            "base-groove",
            "tongue_groove_lip",
            {
                "center_mm": [0.0, 0.0, 29.35],
                "outer_width_mm": 94.7,
                "outer_depth_mm": 69.7,
                "lip_width_mm": 1.0,
                "height_mm": 0.5,
                "role": "groove",
                "radial_clearance_mm": 0.15,
            },
            operation="subtract",
            dependencies=("base-groove-support",),
            roles=("groove", "lip"),
            body_id=BASE_BODY_ID,
        ),
        _node(
            "lid-tongue-support",
            "tongue_groove_lip",
            {
                "center_mm": [0.0, 0.0, 29.9],
                "outer_width_mm": 95.4,
                "outer_depth_mm": 70.4,
                "lip_width_mm": 2.2,
                "height_mm": 0.6,
                "role": "tongue",
                "radial_clearance_mm": 0.15,
            },
            operation="add",
            dependencies=("lid-shell", "m3-holes", "base-groove"),
            roles=("tongue", "support"),
            body_id=LID_BODY_ID,
        ),
        _node(
            "lid-tongue",
            "tongue_groove_lip",
            {
                "center_mm": [0.0, 0.0, 29.5],
                "outer_width_mm": 94.7,
                "outer_depth_mm": 69.7,
                "lip_width_mm": 1.0,
                "height_mm": 0.5,
                "role": "tongue",
                "radial_clearance_mm": 0.15,
            },
            operation="add",
            dependencies=("lid-tongue-support",),
            roles=("tongue", "lip"),
            body_id=LID_BODY_ID,
        ),
        *[
            _node(
                node_id,
                "standoff",
                {
                    "center_mm": center,
                    "outer_diameter_mm": 6.0,
                    "height_mm": 3.0,
                    "bore_diameter_mm": 3.0,
                },
                operation="add",
                dependencies=("base-shell",),
                roles=("standoff",),
                body_id=BASE_BODY_ID,
            )
            for node_id, center in standoffs
        ],
    ]
    base_check_ids = [
        "base-shell",
        *(node_id for node_id, _center in bosses),
        *(node_id for node_id, _center in standoffs),
    ]
    lid_check_ids = ["lid-shell", "hex-vent", "lid-tongue"]
    nodes.append(
        _node(
            "interference-check",
            "interference_check",
            {
                "base_feature_ids": base_check_ids,
                "lid_feature_ids": lid_check_ids,
                "pcb": {
                    "id": "pcb-stand-in",
                    "center_mm": [0.0, 0.0, 6.4],
                    "size_mm": [85.0, 56.0, 1.6],
                },
                "tolerance_mm3": 1.0e-9,
            },
            operation="inspect",
            dependencies=tuple([*base_check_ids, *lid_check_ids]),
            roles=("interference",),
        )
    )
    return nodes


def _lexical_terms(value: str) -> set[str]:
    words = {
        part
        for part in value.casefold().replace("-", " ").split()
        if part
    }
    normalized = set(words)
    for word in words:
        if word.endswith("sses") and len(word) > 4:
            normalized.add(word[:-2])
        elif word.endswith("s") and not word.endswith("ss") and len(word) > 3:
            normalized.add(word[:-1])
    return normalized


def _role_match_score(feature: dict[str, Any], node: dict[str, Any]) -> int:
    feature_id = str(feature.get("id", "")).casefold()
    description = str(feature.get("description", "")).casefold()
    words = _lexical_terms(f"{feature_id} {description}")
    roles = _lexical_terms(" ".join(str(item) for item in node.get("_roles", ())))
    return len(words & roles)


def _recorded_plan(
    request: str,
    required_features: list[dict[str, Any]],
    *,
    sabotage: bool,
) -> tuple[dict[str, Any], str | None]:
    lowered = request.casefold()
    if "clamshell" in lowered:
        nodes = _clamshell_nodes()
        object_type = "enclosure"
    elif "bracket" in lowered:
        nodes = _bracket_nodes()
        object_type = "bracket"
    else:
        nodes = _plate_nodes()
        object_type = "plate"

    for feature in required_features:
        feature_id = str(feature["id"])
        acceptable = set(feature.get("acceptable_kinds", ()))
        eligible = [
            node
            for node in nodes
            if node["kind"] in acceptable
            or node["kind"].removeprefix("solid.") in acceptable
        ]
        exact = [node for node in eligible if node["id"] == feature_id]
        scored = [(_role_match_score(feature, node), node) for node in eligible]
        best_score = max((score for score, _node in scored), default=0)
        candidates = exact or (
            [node for score, node in scored if score == best_score]
            if best_score > 0
            else eligible
        )
        for node in candidates:
            node["provenance"]["requirement_ids"].append(feature_id)

    sabotaged_feature = None
    if sabotage:
        sabotaged_feature = next(
            (
                str(item["id"])
                for item in required_features
                if "hole" in str(item.get("id", "")).casefold()
                or "hole" in str(item.get("description", "")).casefold()
            ),
            None,
        )
        if sabotaged_feature is not None:
            nodes = [
                node
                for node in nodes
                if sabotaged_feature not in node["provenance"]["requirement_ids"]
            ]

    for node in nodes:
        node.pop("_roles", None)
    return (
        {
            "id": f"recorded-{object_type}-finish-plan",
            "object_type": object_type,
            "nodes": nodes,
            "unmet_requirements": [],
            "referenced_objects": (
                [
                    {
                        "id": "pcb-stand-in",
                        "role": "interference_reference",
                        "parameters": {"size_mm": [85, 56, 1.6]},
                    }
                ]
                if object_type == "enclosure"
                else []
            ),
            "metadata": {"fixture": "cad-finish-acceptance"},
        },
        sabotaged_feature,
    )


class RecordedCADModel:
    model_id = "gpt-oss-120b"

    def __init__(self, *, sabotage: bool = False) -> None:
        self.sabotage = sabotage
        self.sabotaged_feature: str | None = None

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        marker = "The request payload follows:\n"
        if marker not in prompt:
            raise AssertionError("authoring prompt omitted its structured request payload")
        payload = json.loads(prompt.rsplit(marker, 1)[1])
        plan, self.sabotaged_feature = _recorded_plan(
            str(payload["request"]),
            list(payload["required_features"]),
            sabotage=self.sabotage,
        )
        output = json.dumps(plan, sort_keys=True)
        return output, min(2_000, len(prompt.encode("utf-8"))), min(max_tokens, 500)

    def complete_turn(
        self,
        _messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        _max_tokens: int,
    ) -> ProviderToolTurn:
        tool_ids = {str(item["id"]) for item in tools}
        if "solid.extrude" not in tool_ids:
            return ProviderToolTurn("", (), input_tokens=50, output_tokens=1)
        return ProviderToolTurn(
            "",
            (
                ProviderToolCall(
                    call_id="legacy-box-regression",
                    tool_id="solid.extrude",
                    arguments={
                        "operation": "new",
                        "profile": {"type": "rectangle", "width_mm": 120, "height_mm": 90},
                        "distance_mm": 5,
                    },
                    idempotency_key="legacy-box-regression",
                ),
            ),
            input_tokens=50,
            output_tokens=20,
        )


class RecordedVisionModel:
    model_id = "glm-5v-turbo"

    def __init__(self, *, fail_holes: bool) -> None:
        self.fail_holes = fail_holes

    def complete_multimodal(
        self,
        prompt: str,
        _images: list[tuple[str, str, bytes]],
        *,
        max_tokens: int,
    ) -> tuple[str, int, int]:
        required = json.loads(prompt.split("Required features: ", 1)[1])
        inspections = []
        for feature_id in required:
            failed = self.fail_holes and "hole" in feature_id.casefold()
            inspections.append(
                {
                    "feature_id": feature_id,
                    "status": "fail" if failed else "pass",
                    "note": "missing from the authored plan" if failed else "visible in canonical views",
                }
            )
        output = json.dumps({"feature_inspections": inspections})
        return output, min(120, len(prompt.encode("utf-8"))), min(max_tokens, 40)


@dataclass
class AcceptanceRun:
    case: Case
    public_events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    raw_events: tuple[dict[str, Any], ...] = ()
    plan: BuildPlan | None = None
    stl: bytes | None = None
    report: dict[str, Any] | None = None
    sabotaged_feature: str | None = None
    setup_error: str | None = None

    @property
    def terminal(self) -> tuple[str, dict[str, Any]] | None:
        return next(
            (
                item
                for item in reversed(self.public_events)
                if item[0] in {"completed", "failed", "canceled"}
            ),
            None,
        )


def _request(case: Case) -> AssistantTurnRequest:
    return AssistantTurnRequest.model_validate(
        {
            "protocol_version": ASSISTANT_PROTOCOL_VERSION,
            "idempotency_key": f"cad-finish-{case.name}-acceptance",
            "workspace_id": "cad-finish-workspace",
            "project_id": "cad-finish-project",
            "conversation_id": f"cad-finish-{case.name}",
            "message": case.brief,
            "mode": "autopilot",
            "attachments": [],
            "allow_web_search": False,
            "engineering_settings": {"units": "mm"},
            "parent_generation": None,
            "parent_version": None,
        }
    )


def _run_case(root: Path, case: Case, *, sabotage: bool = False) -> AcceptanceRun:
    run = AcceptanceRun(case)
    try:
        model = RecordedCADModel(sabotage=sabotage)
        ledger = Ledger(cap_usd=5.0, path=root / "model-ledger.json")
        router = Router(
            ledger=ledger,
            models={"authoring": model, "cheap": model, "mid": model, "strong": model},
        )
        stack = build_production_tool_stack(root / "tools", verify_entry_points=False)
        coordinator = AssistantCoordinator(
            root / "coordinator",
            registry=stack.capability_registry,
            runtime=stack.runtime,
            router=router,
            artifact_reader=stack.artifact_store,
            build_plan_authorer=FullPlanAuthorer(router),
            build_plan_executor=FullPlanExecutor(
                root / "full-plan-work",
                artifact_store=stack.artifact_store,
            ),
            host_capabilities=stack.host_capabilities,
            max_repair_attempts=0,
            verification_capture=TechnicalViewportCapture(workspace_root=root),
            verification_inspector=ZAIMultiviewInspector(
                RecordedVisionModel(fail_holes=sabotage)
            ),
            verification_measurements=KernelMeasurementRunner(),
            verification_max_iterations=1,
        )
        adapter = Goal2AssistantAdapter(
            coordinator,
            cancel_wait_seconds=CANCEL_WAIT_SECONDS,
        )
        terminal = threading.Event()

        def emit(event_type: object, data: object = None) -> dict[str, Any]:
            name = AssistantEventType(event_type).value
            payload = dict(data) if isinstance(data, dict) else {}
            run.public_events.append((name, payload))
            if name in {"completed", "failed", "canceled"}:
                terminal.set()
            return {"type": name}

        api_turn_id = f"api-{case.name}-{'sabotaged' if sabotage else 'good'}"
        adapter.launch_turn(CoordinatorTurn(api_turn_id, _request(case), ()), emit)
        if not terminal.wait(TURN_TIMEOUT_SECONDS):
            try:
                adapter.cancel_turn(api_turn_id)
            except Exception as exc:
                raise AssertionError(
                    "acceptance turn timed out and cancellation could not prove quiescence"
                ) from exc
            if not terminal.is_set():
                raise AssertionError(
                    "acceptance turn timed out; cancellation quiesced without a terminal event"
                )
            raise AssertionError(
                "acceptance turn did not reach a terminal public event within "
                f"{TURN_TIMEOUT_SECONDS}s; it was canceled and quiesced"
            )
        coordinator_turn_id = adapter.coordinator_turn_id(api_turn_id)
        if coordinator_turn_id is not None:
            run.raw_events = tuple(coordinator.replay_events(coordinator_turn_id))
            stored = coordinator.store.load(coordinator_turn_id)
            orchestration = stored.orchestration
            if isinstance(orchestration.get("build_plan"), dict):
                run.plan = BuildPlan.model_validate(orchestration["build_plan"])
            if isinstance(orchestration.get("verification_report"), dict):
                run.report = dict(orchestration["verification_report"])
        for name, payload in run.public_events:
            candidate = payload.get("verification_report")
            if isinstance(candidate, dict):
                run.report = dict(candidate)
        for reference in adapter.artifact_references(api_turn_id):
            if reference["kind"] != "stl":
                continue
            run.stl = adapter.read_artifact(
                api_turn_id,
                reference["artifact_id"],
                reference["sha256"],
            ).content
            break
        run.sabotaged_feature = model.sabotaged_feature
    except Exception as exc:  # Preserve one observation object per acceptance clause.
        run.setup_error = f"{type(exc).__name__}: {exc}"
    return run


@pytest.fixture(scope="module")
def acceptance_runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, AcceptanceRun]:
    root = tmp_path_factory.mktemp("cad-finish-acceptance")
    return {
        case.name: _run_case(root / case.name, case)
        for case in CASES
    }


@pytest.fixture(scope="module")
def sabotaged_run(tmp_path_factory: pytest.TempPathFactory) -> AcceptanceRun:
    root = tmp_path_factory.mktemp("cad-finish-sabotage")
    bracket = next(case for case in CASES if case.name == "bracket")
    return _run_case(root, bracket, sabotage=True)


def _require_run(run: AcceptanceRun) -> None:
    assert run.setup_error is None, run.setup_error


def _node_quantity(node: Any) -> int:
    count = node.parameters.get("count")
    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
        return count
    for key in ("positions", "positions_mm", "centers", "centers_mm", "ports"):
        value = node.parameters.get(key)
        if isinstance(value, list) and value:
            return len(value)
    return 1


def _requested_feature(plan: BuildPlan, *terms: str) -> Any:
    normalized = tuple(term.casefold() for term in terms)
    return next(
        (
            item
            for item in plan.requested_features
            if all(
                term in f"{item.id} {item.description}".casefold()
                for term in normalized
            )
        ),
        None,
    )


def _integrity_result_for_declared_structure(
    declared_output_structure: dict[str, int],
    *,
    actual_solid_count: int,
) -> Any:
    scoped = scope_artifact_integrity_check(
        {
            "check_id": ARTIFACT_INTEGRITY_CHECK_ID,
            "kind": ARTIFACT_INTEGRITY_CHECK_ID,
            "expected": {
                "minimum_solid_count": 1,
                "maximum_solid_count": 1,
                "minimum_volume_mm3": 0.0,
                "require_valid": True,
                "require_watertight": True,
            },
        },
        declared_output_structure,
    )
    requirement = CheckRequirement(
        check_id=ARTIFACT_INTEGRITY_CHECK_ID,
        expected=dict(scoped["expected"]),
        kind=ARTIFACT_INTEGRITY_CHECK_ID,
    )
    return _evaluate_check(
        requirement,
        {
            "implementation_status": "implemented",
            "tool_id": ARTIFACT_INTEGRITY_CHECK_ID,
            "actual": {
                "is_valid": True,
                "solid_count": actual_solid_count,
                "volume_mm3": 1.0,
                "watertight": True,
            },
            "method": "opencascade_brep_solid_integrity",
        },
    )


def test_finish_single_part_declaration_rejects_two_solids(
    acceptance_runs: dict[str, AcceptanceRun],
) -> None:
    run = acceptance_runs["plate"]
    _require_run(run)
    assert run.plan is not None
    declaration = declared_output_structure_for_build_plan(run.plan)

    assert declaration == {"expected_solid_count": 1}
    assert (
        _integrity_result_for_declared_structure(
            declaration,
            actual_solid_count=2,
        ).status
        == "fail"
    )


def test_finish_two_part_declaration_accepts_exactly_two_solids(
    acceptance_runs: dict[str, AcceptanceRun],
) -> None:
    run = acceptance_runs["clamshell"]
    _require_run(run)
    assert run.plan is not None
    declaration = declared_output_structure_for_build_plan(run.plan)

    assert declaration == {"expected_solid_count": 2}
    assert (
        _integrity_result_for_declared_structure(
            declaration,
            actual_solid_count=2,
        ).status
        == "pass"
    )


def test_finish_twelve_body_declaration_rejects_eleven_solids() -> None:
    declaration = {"expected_solid_count": 12}

    assert (
        _integrity_result_for_declared_structure(
            declaration,
            actual_solid_count=11,
        ).status
        == "fail"
    )


def test_finish_clamshell_helper_kinds_match_kernel_contract() -> None:
    fixture_helpers = {
        node["kind"]
        for node in _clamshell_nodes()
        if not node["kind"].startswith("solid.")
    }
    assert fixture_helpers == CONTRACT_HELPER_IDS == frozenset(CONTRACT_III_TOOL_IDS)


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_brief_emits_build_plan_authored(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    assert any(item.get("kind") == "build_plan_authored" for item in run.raw_events)


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_requested_feature_floor_covers_the_full_brief(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    assert run.plan is not None
    plan = run.plan
    if case_name == "plate":
        holes = _requested_feature(plan, "hole")
        assert holes is not None and holes.minimum_count >= 4
        assert _requested_feature(plan, "solid") or _requested_feature(plan, "body")
    elif case_name == "bracket":
        holes = _requested_feature(plan, "hole")
        reinforcement = _requested_feature(plan, "reinforcement") or _requested_feature(
            plan, "gusset"
        )
        assert holes is not None and holes.minimum_count >= 4
        assert reinforcement is not None and reinforcement.minimum_count >= 2
        assert _requested_feature(plan, "body") is not None
    else:
        required = {
            "base-shell": 1,
            "lid-shell": 1,
            "boss-pockets": 4,
            "fan-cutout": 1,
            "m3-holes": 4,
            "hex-vent-pattern": 1,
            "port-cutouts": 6,
            "tongue-groove-lip": 1,
            "standoffs": 4,
            "interference-check": 1,
        }
        by_id = {item.id: item for item in plan.requested_features}
        assert set(required) <= set(by_id)
        assert all(by_id[feature_id].minimum_count >= count for feature_id, count in required.items())


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_plan_matches_every_requested_feature(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    assert run.plan is not None
    assert not run.plan.unmet_requirements
    for feature in run.plan.requested_features:
        matches = [
            node
            for node in run.plan.nodes
            if feature.id in node.provenance.requirement_ids
            and (not feature.acceptable_kinds or node.kind in feature.acceptable_kinds)
        ]
        assert sum(_node_quantity(node) for node in matches) >= feature.minimum_count, feature.id


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_geometry_has_kernel_measured_hole_count(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    assert run.report is not None
    observed: list[int] = []
    for check in run.report.get("measured_checks", []):
        actual = check.get("actual", {})
        if not isinstance(actual, dict):
            continue
        for key in ("hole_count", "count"):
            value = actual.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                observed.append(value)
        assert check.get("method") != "metadata"
    assert run.case.expected_holes in observed


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_report_passes_truthful_completion_gate(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    accepted = truthful_completion_report(run.report)
    assert accepted.success


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_report_contains_seven_canonical_views(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    assert run.report is not None
    views = run.report.get("rendered_views", [])
    assert [item["view_id"] for item in views] == list(CANONICAL_VIEW_IDS)
    assert len({item["sha256"] for item in views}) == len(CANONICAL_VIEW_IDS)


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_report_contains_executed_measured_check(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    assert run.report is not None
    checks = run.report.get("measured_checks", [])
    assert any(
        item.get("status") == "pass"
        and isinstance(item.get("actual"), dict)
        and item["actual"]
        and isinstance(item.get("method"), str)
        and item["method"]
        and isinstance(item.get("tool_id"), str)
        and item["tool_id"]
        for item in checks
    )


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_completed_stl_is_nontrivial(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    assert run.stl is not None
    mesh = parse_stl(run.stl)
    triangles = getattr(mesh, "triangles", getattr(mesh, "facets", ()))
    assert len(run.stl) > 684
    assert len(triangles) > 12


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_turn_has_determinate_in_progress_status(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    terminal_index = next(
        index
        for index, item in enumerate(run.public_events)
        if item[0] in {"completed", "failed", "canceled"}
    )
    assert any(
        index < terminal_index
        and name == "turn_status"
        and isinstance(data.get("total_steps"), int)
        and data["total_steps"] > 0
        and 0 <= data.get("completed_steps", -1) < data["total_steps"]
        for index, (name, data) in enumerate(run.public_events)
    )


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_final_status_has_truthful_total_cost(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    statuses = [data for name, data in run.public_events if name == "turn_status"]
    assert statuses
    final = statuses[-1]
    usage = final["model_usage"]
    assert final["cost_usd"] > 0
    assert final["cost_usd"] == pytest.approx(sum(item["usd"] for item in usage), abs=1e-6)
    assert {item["purpose"] for item in usage} >= {"cad_authoring", "vision_inspection"}


@pytest.mark.parametrize("case_name", [case.name for case in CASES])
def test_finish_good_turn_completes_only_after_passing_verification(
    acceptance_runs: dict[str, AcceptanceRun], case_name: str
) -> None:
    run = acceptance_runs[case_name]
    _require_run(run)
    assert run.terminal is not None
    assert run.terminal[0] == "completed"
    assert truthful_completion_report(run.terminal[1]["verification_report"]).success


def test_finish_sabotaged_plan_fails_with_missing_feature_named(
    sabotaged_run: AcceptanceRun,
) -> None:
    _require_run(sabotaged_run)
    assert sabotaged_run.sabotaged_feature is not None
    assert sabotaged_run.terminal is not None
    name, payload = sabotaged_run.terminal
    assert name == "failed"
    assert not any(event_name == "completed" for event_name, _ in sabotaged_run.public_events)
    assert payload.get("code") == "verification_failed"
    assert sabotaged_run.sabotaged_feature in payload.get("missing_or_failed", [])
