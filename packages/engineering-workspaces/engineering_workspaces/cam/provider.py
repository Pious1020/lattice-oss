"""ToolRuntime-compatible descriptors and host-injected CAM handlers (tools 39-45)."""

from __future__ import annotations

import hashlib
import re
import threading
from collections.abc import Mapping
from typing import Any, Protocol

from tool_runtime.contracts import NAMESPACE, ToolDescriptor
from tool_runtime.registry import RegisteredTool

from .models import (
    Adaptive2DOperation,
    BoreOperation,
    CamCatalog,
    CamValidationError,
    CamWorkspace,
    ContourOperation,
    CuttingParameters,
    DrillOperation,
    FaceOperation,
    HoleLocation,
    Pocket2DOperation,
    Tab,
    ToolpathPlan,
    canonical_json,
)
from .planner import plan_operation
from .postprocess import PostprocessorRegistry, postprocess_plan
from .simulation import simulate_plan


class CamArtifactPublisher(Protocol):
    def publish_bytes(
        self,
        *,
        kind: str,
        media_type: str,
        content: bytes,
        generation: str,
        suffix: str,
    ) -> Any: ...


_ARTIFACT_ID = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_ARTIFACT_KIND = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_MEDIA_TYPE = re.compile(r"^[a-z0-9.+-]+/[a-z0-9.+-]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _string(maximum: int = 128) -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "maxLength": maximum}


def _number(*, minimum: float | None = None, maximum: float | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"type": "number"}
    if minimum is not None:
        result["minimum"] = minimum
    if maximum is not None:
        result["maximum"] = maximum
    return result


def _array(items: dict[str, Any], *, minimum: int = 0, maximum: int = 1_024) -> dict[str, Any]:
    return {
        "type": "array",
        "items": items,
        "minItems": minimum,
        "maxItems": maximum,
    }


_HOLE = _object(
    {
        "id": _string(),
        "center_uv_mm": _array(_number(), minimum=2, maximum=2),
    },
    ["id", "center_uv_mm"],
)
_TAB = _object(
    {
        "fraction": _number(minimum=0.0, maximum=0.999999999),
        "width_mm": _number(minimum=0.000001),
        "height_mm": _number(minimum=0.000001),
    },
    ["fraction", "width_mm", "height_mm"],
)

_COMMON_PROPERTIES: dict[str, Any] = {
    "workspace_id": _string(),
    "operation_id": _string(),
    "tool_id": _string(),
    "region_id": _string(),
    "top_z_mm": _number(),
    "bottom_z_mm": _number(),
    "spindle_rpm": _number(minimum=0.000001),
    "cutting_feed_mm_min": _number(minimum=0.000001),
    "plunge_feed_mm_min": _number(minimum=0.000001),
    "coolant": {"type": "string", "enum": ["off", "flood", "mist", "through"]},
    "prior_plan_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
}
_COMMON_REQUIRED = [
    "workspace_id",
    "operation_id",
    "tool_id",
    "region_id",
    "top_z_mm",
    "bottom_z_mm",
    "spindle_rpm",
    "cutting_feed_mm_min",
    "plunge_feed_mm_min",
]


def _plan_result_schema() -> dict[str, Any]:
    return _object(
        {
            "status": {"type": "string", "enum": ["planned"]},
            "workspace_id": _string(),
            "generation": _string(256),
            "operation_id": _string(),
            "plan_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
            "gcode_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
            "operation_count": {"type": "integer", "minimum": 1, "maximum": 64},
            "motion_count": {"type": "integer", "minimum": 1, "maximum": 100000},
            "approval_state": {"type": "string", "enum": ["unapproved"]},
            "machine_ready": {"type": "boolean", "enum": [False]},
        },
        [
            "status",
            "workspace_id",
            "generation",
            "operation_id",
            "plan_sha256",
            "gcode_sha256",
            "operation_count",
            "motion_count",
            "approval_state",
            "machine_ready",
        ],
    )


def _descriptor(
    number: int,
    tool_id: str,
    description: str,
    extra_properties: dict[str, Any],
    extra_required: list[str],
) -> ToolDescriptor:
    return ToolDescriptor(
        namespace=NAMESPACE,
        tool_number=number,
        tool_id=tool_id,
        version="1.0.0",
        description=description,
        parameters=_object(
            {**_COMMON_PROPERTIES, **extra_properties},
            [*_COMMON_REQUIRED, *extra_required],
        ),
        result=_plan_result_schema(),
        capabilities=("cam.neutral_planning",),
        risk="manufacturing",
        approval_required=False,
        containment="none",
        timeout_s=120.0,
        max_retries=0,
    )


def cam_descriptors() -> tuple[ToolDescriptor, ...]:
    """Return exactly one stable descriptor for universal tools 39 through 45."""

    planning = (
        _descriptor(
            39,
            "cam.face",
            "Plan an unapproved deterministic 2.5D facing operation from explicit CAM facts.",
            {
                "strategy": {"type": "string", "enum": ["parallel", "zigzag"]},
                "stepover_mm": _number(minimum=0.000001),
                "stock_allowance_mm": _number(minimum=0.0),
                "lead_in_mm": _number(minimum=0.000001),
                "lead_out_mm": _number(minimum=0.000001),
            },
            ["stepover_mm"],
        ),
        _descriptor(
            40,
            "cam.adaptive_2d",
            "Plan an unapproved bounded adaptive-style 2D clearing path with explicit engagement controls.",
            {
                "optimal_load_mm": _number(minimum=0.000001),
                "maximum_engagement_degrees": _number(minimum=0.000001, maximum=180.0),
                "stepdown_mm": _number(minimum=0.000001),
                "entry_strategy": {"type": "string", "enum": ["helix", "ramp"]},
                "rest_from_operation_ids": _array(_string(), maximum=64),
            },
            ["optimal_load_mm", "stepdown_mm"],
        ),
        _descriptor(
            41,
            "cam.pocket_2d",
            "Plan an unapproved deterministic rectangular 2D pocket path.",
            {
                "pattern": {"type": "string", "enum": ["offset", "spiral"]},
                "stepdown_mm": _number(minimum=0.000001),
                "stepover_mm": _number(minimum=0.000001),
                "finish_allowance_mm": _number(minimum=0.0),
                "finish_pass": {"type": "boolean"},
            },
            ["stepdown_mm", "stepover_mm"],
        ),
        _descriptor(
            42,
            "cam.contour",
            "Plan an unapproved deterministic compensated rectangular contour path.",
            {
                "side": {"type": "string", "enum": ["inside", "outside"]},
                "compensation": {"type": "string", "enum": ["computer", "controller"]},
                "stepdown_mm": _number(minimum=0.000001),
                "finish_allowance_mm": _number(minimum=0.0),
                "finish_pass": {"type": "boolean"},
                "lead_in_mm": _number(minimum=0.000001),
                "lead_out_mm": _number(minimum=0.000001),
                "tabs": _array(_TAB, maximum=128),
            },
            ["side", "stepdown_mm"],
        ),
        _descriptor(
            43,
            "cam.bore",
            "Plan unapproved deterministic circular or helical interpolation for explicit bore locations.",
            {
                "holes": _array(_HOLE, minimum=1, maximum=1024),
                "final_diameter_mm": _number(minimum=0.000001),
                "interpolation": {"type": "string", "enum": ["helical", "circular"]},
                "pitch_mm": _number(minimum=0.000001),
                "finish_allowance_mm": _number(minimum=0.0),
                "finish_pass": {"type": "boolean"},
            },
            ["holes", "final_diameter_mm", "pitch_mm"],
        ),
        _descriptor(
            44,
            "cam.drill",
            "Plan an unapproved deterministic drilling, spotting, pecking, tapping, or reaming cycle.",
            {
                "holes": _array(_HOLE, minimum=1, maximum=1024),
                "cycle": {"type": "string", "enum": ["spot", "drill", "peck", "tap", "ream"]},
                "ordering": {"type": "string", "enum": ["input", "lexicographic", "nearest"]},
                "peck_depth_mm": _number(minimum=0.000001),
                "full_retract_each_peck": {"type": "boolean"},
            },
            ["holes", "cycle"],
        ),
    )
    simulate = ToolDescriptor(
        namespace=NAMESPACE,
        tool_number=45,
        tool_id="cam.simulate",
        version="1.0.0",
        description=(
            "Replay an unapproved neutral CAM plan in a bounded voxel model and report "
            "collision, gouge, remaining-stock, envelope, retract, and path-time evidence."
        ),
        parameters=_object(
            {
                "workspace_id": _string(),
                "plan_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                "resolution_mm": _number(minimum=0.000001),
            },
            ["workspace_id", "plan_sha256"],
        ),
        result=_object(
            {
                "status": {"type": "string", "enum": ["simulated"]},
                "workspace_id": _string(),
                "generation": _string(256),
                "plan_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                "simulation_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                "safe": {"type": "boolean"},
                "issue_count": {"type": "integer", "minimum": 0, "maximum": 256},
                "removed_voxels": {"type": "integer", "minimum": 0, "maximum": 2000000},
                "target_evaluation": {"type": "string", "enum": ["evaluated", "not_evaluated"]},
                "approval_state": {"type": "string", "enum": ["unapproved"]},
                "machine_ready": {"type": "boolean", "enum": [False]},
            },
            [
                "status",
                "workspace_id",
                "generation",
                "plan_sha256",
                "simulation_sha256",
                "safe",
                "issue_count",
                "removed_voxels",
                "target_evaluation",
                "approval_state",
                "machine_ready",
            ],
        ),
        capabilities=("cam.voxel_simulation",),
        risk="analysis",
        approval_required=False,
        containment="none",
        timeout_s=300.0,
        max_retries=0,
    )
    return (*planning, simulate)


def _parameters(arguments: Mapping[str, Any]) -> CuttingParameters:
    return CuttingParameters(
        spindle_rpm=arguments["spindle_rpm"],
        cutting_feed_mm_min=arguments["cutting_feed_mm_min"],
        plunge_feed_mm_min=arguments["plunge_feed_mm_min"],
        coolant=arguments.get("coolant", "off"),
    )


def _base(arguments: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "operation_id": arguments["operation_id"],
        "tool_id": arguments["tool_id"],
        "region_id": arguments["region_id"],
        "top_z_mm": arguments["top_z_mm"],
        "bottom_z_mm": arguments["bottom_z_mm"],
        "parameters": _parameters(arguments),
    }


def _holes(arguments: Mapping[str, Any]) -> tuple[HoleLocation, ...]:
    return tuple(
        HoleLocation(item["id"], tuple(item["center_uv_mm"]))
        for item in arguments["holes"]
    )


def _operation(tool_id: str, arguments: Mapping[str, Any]) -> Any:
    base = _base(arguments)
    if tool_id == "cam.face":
        return FaceOperation(
            **base,
            strategy=arguments.get("strategy", "zigzag"),
            stepover_mm=arguments["stepover_mm"],
            stock_allowance_mm=arguments.get("stock_allowance_mm", 0.0),
            lead_in_mm=arguments.get("lead_in_mm", 1.0),
            lead_out_mm=arguments.get("lead_out_mm", 1.0),
        )
    if tool_id == "cam.adaptive_2d":
        return Adaptive2DOperation(
            **base,
            optimal_load_mm=arguments["optimal_load_mm"],
            maximum_engagement_degrees=arguments.get("maximum_engagement_degrees", 90.0),
            stepdown_mm=arguments["stepdown_mm"],
            entry_strategy=arguments.get("entry_strategy", "ramp"),
            rest_from_operation_ids=tuple(arguments.get("rest_from_operation_ids", ())),
        )
    if tool_id == "cam.pocket_2d":
        return Pocket2DOperation(
            **base,
            pattern=arguments.get("pattern", "offset"),
            stepdown_mm=arguments["stepdown_mm"],
            stepover_mm=arguments["stepover_mm"],
            finish_allowance_mm=arguments.get("finish_allowance_mm", 0.0),
            finish_pass=arguments.get("finish_pass", True),
        )
    if tool_id == "cam.contour":
        return ContourOperation(
            **base,
            side=arguments["side"],
            compensation=arguments.get("compensation", "computer"),
            stepdown_mm=arguments["stepdown_mm"],
            finish_allowance_mm=arguments.get("finish_allowance_mm", 0.0),
            finish_pass=arguments.get("finish_pass", True),
            lead_in_mm=arguments.get("lead_in_mm", 1.0),
            lead_out_mm=arguments.get("lead_out_mm", 1.0),
            tabs=tuple(Tab(**item) for item in arguments.get("tabs", ())),
        )
    if tool_id == "cam.bore":
        return BoreOperation(
            **base,
            holes=_holes(arguments),
            final_diameter_mm=arguments["final_diameter_mm"],
            interpolation=arguments.get("interpolation", "helical"),
            pitch_mm=arguments["pitch_mm"],
            finish_allowance_mm=arguments.get("finish_allowance_mm", 0.0),
            finish_pass=arguments.get("finish_pass", True),
        )
    if tool_id == "cam.drill":
        return DrillOperation(
            **base,
            holes=_holes(arguments),
            cycle=arguments["cycle"],
            ordering=arguments.get("ordering", "lexicographic"),
            peck_depth_mm=arguments.get("peck_depth_mm"),
            full_retract_each_peck=arguments.get("full_retract_each_peck", True),
        )
    raise CamValidationError("unknown CAM planning tool")


def _artifact_mapping(
    reference: Any,
    *,
    expected_kind: str,
    expected_media_type: str,
    expected_generation: str,
    expected_content: bytes,
) -> dict[str, Any]:
    for name in ("to_mapping", "as_mapping"):
        method = getattr(reference, name, None)
        if callable(method):
            value = method()
            if isinstance(value, dict):
                reference = value
                break
    if isinstance(reference, dict):
        value = dict(reference)
    else:
        raise TypeError("CAM artifact publisher returned an unsupported reference")
    exact = {"id", "kind", "media_type", "sha256", "size_bytes", "generation"}
    if set(value) != exact:
        raise CamValidationError("CAM publisher returned a non-opaque artifact reference")
    if not isinstance(value["id"], str) or not _ARTIFACT_ID.fullmatch(value["id"]):
        raise CamValidationError("CAM publisher returned an invalid artifact id")
    if (
        not isinstance(value["kind"], str)
        or not _ARTIFACT_KIND.fullmatch(value["kind"])
        or value["kind"] != expected_kind
    ):
        raise CamValidationError("CAM publisher returned an unexpected artifact kind")
    if (
        not isinstance(value["media_type"], str)
        or not _MEDIA_TYPE.fullmatch(value["media_type"])
        or value["media_type"] != expected_media_type
    ):
        raise CamValidationError("CAM publisher returned an unexpected artifact media type")
    if value["generation"] != expected_generation:
        raise CamValidationError("CAM publisher returned a stale artifact generation")
    digest = hashlib.sha256(expected_content).hexdigest()
    if not isinstance(value["sha256"], str) or not _SHA256.fullmatch(value["sha256"]):
        raise CamValidationError("CAM publisher returned an invalid artifact digest")
    if value["sha256"] != digest:
        raise CamValidationError("CAM publisher artifact digest does not match published bytes")
    if (
        isinstance(value["size_bytes"], bool)
        or not isinstance(value["size_bytes"], int)
        or value["size_bytes"] != len(expected_content)
    ):
        raise CamValidationError("CAM publisher artifact size does not match published bytes")
    return value


class CamToolService:
    """Trusted host state for immutable workspaces, plans, reports, and artifacts."""

    def __init__(self, publisher: CamArtifactPublisher, *, catalog: CamCatalog) -> None:
        if not isinstance(catalog, CamCatalog):
            raise TypeError("CAM service requires an immutable host-owned catalog")
        self.publisher = publisher
        self.catalog = catalog
        self._workspaces: dict[str, CamWorkspace] = {}
        self._plans: dict[tuple[str, str, str], ToolpathPlan] = {}
        self._lock = threading.RLock()

    def register_workspace(self, workspace: CamWorkspace) -> None:
        with self._lock:
            self.catalog.resolve_machine(
                workspace.machine.id,
                workspace.machine.version,
                workspace.machine.digest,
            )
            self.catalog.resolve_material(
                workspace.material.id,
                workspace.material.version,
                workspace.material.digest,
            )
            self.catalog.resolve_postprocessor(
                workspace.postprocessor.id,
                workspace.postprocessor.version,
                workspace.postprocessor.digest,
            )
            static_post = PostprocessorRegistry().resolve(
                workspace.postprocessor.id,
                workspace.postprocessor.version,
            )
            if static_post.digest != workspace.postprocessor.digest:
                raise CamValidationError("workspace postprocessor digest is not statically registered")
            for tool in workspace.tools:
                self.catalog.resolve_tool(tool.id, tool.version, tool.digest)
            existing = self._workspaces.get(workspace.id)
            if existing is not None and existing.digest != workspace.digest:
                raise CamValidationError("workspace id cannot be rebound to different CAM facts")
            self._workspaces[workspace.id] = workspace

    def workspace(self, identifier: str) -> CamWorkspace:
        with self._lock:
            try:
                return self._workspaces[identifier]
            except KeyError as exc:
                raise CamValidationError("unknown registered CAM workspace") from exc

    def plan(self, sha256: str, *, workspace_id: str, generation: str) -> ToolpathPlan:
        with self._lock:
            try:
                return self._plans[(generation, workspace_id, sha256)]
            except KeyError as exc:
                raise CamValidationError(
                    "unknown CAM plan digest for this workspace generation"
                ) from exc

    def _publish_plan(
        self,
        plan: ToolpathPlan,
        workspace: CamWorkspace,
        checkpoint: Any,
    ) -> tuple[dict[str, Any], ...]:
        plan_content = (canonical_json(plan.to_dict()) + "\n").encode()
        gcode_content = postprocess_plan(plan, workspace.postprocessor)
        checkpoint()
        plan_ref = self.publisher.publish_bytes(
            kind="cam_toolpath_plan",
            media_type="application/json",
            content=plan_content,
            generation=workspace.generation,
            suffix=".json",
        )
        checkpoint()
        plan_mapping = _artifact_mapping(
            plan_ref,
            expected_kind="cam_toolpath_plan",
            expected_media_type="application/json",
            expected_generation=workspace.generation,
            expected_content=plan_content,
        )
        checkpoint()
        gcode_ref = self.publisher.publish_bytes(
            kind="cam_neutral_gcode",
            media_type="text/plain",
            content=gcode_content,
            generation=workspace.generation,
            suffix=".nc",
        )
        checkpoint()
        gcode_mapping = _artifact_mapping(
            gcode_ref,
            expected_kind="cam_neutral_gcode",
            expected_media_type="text/plain",
            expected_generation=workspace.generation,
            expected_content=gcode_content,
        )
        return plan_mapping, gcode_mapping

    def planning_handler(self, tool_id: str):
        def handle(invocation: Any) -> dict[str, Any]:
            checkpoint = getattr(invocation, "checkpoint", lambda: None)
            checkpoint()
            workspace = self.workspace(invocation["workspace_id"])
            generation = getattr(invocation, "generation", workspace.generation)
            if generation != workspace.generation:
                raise CamValidationError("CAM workspace generation is stale")
            prior_sha = invocation.get("prior_plan_sha256")
            prior = (
                None
                if prior_sha is None
                else self.plan(
                    prior_sha,
                    workspace_id=workspace.id,
                    generation=workspace.generation,
                )
            )
            operation = _operation(tool_id, invocation)
            plan = plan_operation(workspace, operation, prior, checkpoint=checkpoint)
            checkpoint()
            artifacts = self._publish_plan(plan, workspace, checkpoint)
            checkpoint()
            key = (workspace.generation, workspace.id, plan.sha256)
            with self._lock:
                previous = self._plans.get(key)
                if previous is not None and previous != plan:
                    raise CamValidationError("CAM plan digest collision")
                self._plans[key] = plan
            try:
                checkpoint()
            except BaseException:
                with self._lock:
                    if self._plans.get(key) is plan:
                        if previous is None:
                            self._plans.pop(key, None)
                        else:
                            self._plans[key] = previous
                raise
            return {
                "output": {
                    "status": "planned",
                    "workspace_id": workspace.id,
                    "generation": workspace.generation,
                    "operation_id": operation.operation_id,
                    "plan_sha256": plan.sha256,
                    "gcode_sha256": artifacts[1]["sha256"],
                    "operation_count": len(plan.operations),
                    "motion_count": len(plan.motions),
                    "approval_state": "unapproved",
                    "machine_ready": False,
                },
                "artifacts": list(artifacts),
            }

        return handle

    def simulate_handler(self, invocation: Any) -> dict[str, Any]:
        checkpoint = getattr(invocation, "checkpoint", lambda: None)
        checkpoint()
        workspace = self.workspace(invocation["workspace_id"])
        generation = getattr(invocation, "generation", workspace.generation)
        if generation != workspace.generation:
            raise CamValidationError("CAM workspace generation is stale")
        plan = self.plan(
            invocation["plan_sha256"],
            workspace_id=workspace.id,
            generation=workspace.generation,
        )
        report = simulate_plan(
            workspace,
            plan,
            resolution_mm=invocation.get("resolution_mm"),
            checkpoint=checkpoint,
        )
        content = (canonical_json(report.to_dict()) + "\n").encode()
        checkpoint()
        reference = self.publisher.publish_bytes(
            kind="cam_simulation_report",
            media_type="application/json",
            content=content,
            generation=workspace.generation,
            suffix=".json",
        )
        checkpoint()
        report_mapping = _artifact_mapping(
            reference,
            expected_kind="cam_simulation_report",
            expected_media_type="application/json",
            expected_generation=workspace.generation,
            expected_content=content,
        )
        from virtual_cad.cam import build_cam_scene, render_cam_svg

        scene = build_cam_scene(workspace, plan, report)
        visual_content = render_cam_svg(scene).encode("utf-8")
        checkpoint()
        visual_reference = self.publisher.publish_bytes(
            kind="cam_simulation_visual",
            media_type="image/svg+xml",
            content=visual_content,
            generation=workspace.generation,
            suffix=".svg",
        )
        checkpoint()
        visual_mapping = _artifact_mapping(
            visual_reference,
            expected_kind="cam_simulation_visual",
            expected_media_type="image/svg+xml",
            expected_generation=workspace.generation,
            expected_content=visual_content,
        )
        return {
            "output": {
                "status": "simulated",
                "workspace_id": workspace.id,
                "generation": workspace.generation,
                "plan_sha256": plan.sha256,
                "simulation_sha256": report.sha256,
                "safe": report.safe,
                "issue_count": len(report.issues),
                "removed_voxels": report.removed_voxels,
                "target_evaluation": "evaluated"
                if workspace.target is not None
                else "not_evaluated",
                "approval_state": "unapproved",
                "machine_ready": False,
            },
            "artifacts": [
                report_mapping,
                visual_mapping,
            ],
        }


def build_cam_tools(service: CamToolService) -> tuple[RegisteredTool, ...]:
    descriptors = cam_descriptors()
    return tuple(
        RegisteredTool(
            descriptor,
            service.simulate_handler
            if descriptor.tool_id == "cam.simulate"
            else service.planning_handler(descriptor.tool_id),
        )
        for descriptor in descriptors
    )
