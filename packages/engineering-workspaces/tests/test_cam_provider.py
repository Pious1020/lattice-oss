from __future__ import annotations

from dataclasses import replace

import pytest

from model_router.router import ProviderToolCall
from tool_runtime.audit import ToolAudit
from tool_runtime.registry import ToolRegistry
from tool_runtime.runtime import ToolRuntime

from engineering_workspaces.artifacts import ContentAddressedArtifactStore
from engineering_workspaces.cam import (
    CamToolService,
    CamValidationError,
    build_cam_tools,
    cam_descriptors,
)

from test_cam_models import make_catalog, make_workspace


def _pocket_arguments(workspace):
    return {
        "workspace_id": workspace.id,
        "operation_id": "op.pocket",
        "tool_id": "tool.endmill.2mm",
        "region_id": "region.main",
        "top_z_mm": 4.0,
        "bottom_z_mm": 3.0,
        "spindle_rpm": 10_000.0,
        "cutting_feed_mm_min": 500.0,
        "plunge_feed_mm_min": 100.0,
        "coolant": "flood",
        "pattern": "offset",
        "stepdown_mm": 1.0,
        "stepover_mm": 1.0,
        "finish_pass": True,
    }


def test_exact_tool_39_to_45_descriptors_are_static_unapproved_boundaries() -> None:
    descriptors = cam_descriptors()
    assert [item.tool_number for item in descriptors] == list(range(39, 46))
    assert [item.tool_id for item in descriptors] == [
        "cam.face",
        "cam.adaptive_2d",
        "cam.pocket_2d",
        "cam.contour",
        "cam.bore",
        "cam.drill",
        "cam.simulate",
    ]
    assert all(item.version == "1.0.0" for item in descriptors)
    assert all(item.approval_required is False for item in descriptors)


def test_tool_runtime_executes_plan_then_simulate_with_opaque_generation_bound_artifacts(tmp_path) -> None:
    workspace = make_workspace()
    service = CamToolService(
        ContentAddressedArtifactStore(tmp_path / "artifacts"),
        catalog=make_catalog(workspace),
    )
    service.register_workspace(workspace)
    registry = ToolRegistry()
    for registered in build_cam_tools(service):
        registry.register(registered.descriptor, registered.handler)
    runtime = ToolRuntime(
        registry,
        ToolAudit(tmp_path / "audit.jsonl"),
        generation_supplier=lambda: workspace.generation,
    )
    arguments = _pocket_arguments(workspace)
    planned = runtime.execute(
        ProviderToolCall("call-plan", "cam.pocket_2d", arguments, "idem-plan"),
        generation=workspace.generation,
    )
    assert planned.output["machine_ready"] is False
    assert len(planned.artifacts) == 2
    assert all(set(item) == {"id", "kind", "media_type", "sha256", "size_bytes", "generation"} for item in planned.artifacts)
    simulated = runtime.execute(
        ProviderToolCall(
            "call-sim",
            "cam.simulate",
            {"workspace_id": workspace.id, "plan_sha256": planned.output["plan_sha256"]},
            "idem-sim",
        ),
        generation=workspace.generation,
    )
    assert simulated.output["status"] == "simulated"
    assert simulated.output["machine_ready"] is False
    assert [item["kind"] for item in simulated.artifacts] == [
        "cam_simulation_report",
        "cam_simulation_visual",
    ]


class _WrongDigestPublisher:
    def publish_bytes(self, *, kind, media_type, content, generation, suffix):
        del suffix
        return {
            "id": "artifact-wrong-digest",
            "kind": kind,
            "media_type": media_type,
            "sha256": "0" * 64,
            "size_bytes": len(content),
            "generation": generation,
        }


def test_service_requires_host_catalog_and_rejects_wrong_publisher_reference(tmp_path) -> None:
    workspace = make_workspace()
    store = ContentAddressedArtifactStore(tmp_path / "unused")
    with pytest.raises(TypeError, match="host-owned catalog"):
        CamToolService(store, catalog=None)  # type: ignore[arg-type]
    service = CamToolService(_WrongDigestPublisher(), catalog=make_catalog(workspace))
    service.register_workspace(workspace)
    handler = next(
        item.handler for item in build_cam_tools(service) if item.descriptor.tool_id == "cam.pocket_2d"
    )
    with pytest.raises(CamValidationError, match="does not match published bytes"):
        handler(_pocket_arguments(workspace))


def test_plan_state_is_workspace_generation_scoped_and_checkpoint_write_rolls_back(tmp_path) -> None:
    workspace = make_workspace()
    catalog = make_catalog(workspace)

    class Invocation(dict):
        def __init__(self, values, *, fail_at=None):
            super().__init__(values)
            self.generation = workspace.generation
            self.fail_at = fail_at
            self.checkpoints = 0

        def checkpoint(self):
            self.checkpoints += 1
            if self.checkpoints == self.fail_at:
                raise RuntimeError("cancel at post-write checkpoint")

    successful_service = CamToolService(
        ContentAddressedArtifactStore(tmp_path / "successful"), catalog=catalog
    )
    successful_service.register_workspace(workspace)
    successful_handler = next(
        item.handler
        for item in build_cam_tools(successful_service)
        if item.descriptor.tool_id == "cam.pocket_2d"
    )
    successful_invocation = Invocation(_pocket_arguments(workspace))
    planned = successful_handler(successful_invocation)
    plan_sha256 = planned["output"]["plan_sha256"]
    assert len(plan_sha256) == 64

    other = replace(workspace, id="workspace.other")
    successful_service.register_workspace(other)
    with pytest.raises(CamValidationError, match="workspace generation"):
        successful_service.simulate_handler(
            {"workspace_id": other.id, "plan_sha256": plan_sha256}
        )

    rollback_service = CamToolService(
        ContentAddressedArtifactStore(tmp_path / "rollback"), catalog=catalog
    )
    rollback_service.register_workspace(workspace)
    rollback_handler = next(
        item.handler
        for item in build_cam_tools(rollback_service)
        if item.descriptor.tool_id == "cam.pocket_2d"
    )
    with pytest.raises(RuntimeError, match="post-write"):
        rollback_handler(
            Invocation(
                _pocket_arguments(workspace),
                fail_at=successful_invocation.checkpoints,
            )
        )
    with pytest.raises(CamValidationError, match="workspace generation"):
        rollback_service.plan(
            plan_sha256,
            workspace_id=workspace.id,
            generation=workspace.generation,
        )
