from __future__ import annotations

import json
from pathlib import Path

import pytest
from engineering_workspaces.provider import EngineeringCapabilityUnavailable
from engineering_workspaces.static_stress import StaticStressCapability
from model_router.router import ProviderToolCall
from tool_runtime.registry import RegisteredTool

from agent_orchestrator import production


def _by_id(stack):
    return {item.tool_id: item for item in stack.tool_availability}


def test_production_composition_makes_render_live_and_exposes_each_unavailable_tool(
    tmp_path,
) -> None:
    stack = production.build_production_tool_stack(
        tmp_path,
        activate_production_engineering_tools=True,
        containment_available=False,
        verify_entry_points=False,
    )

    availability = _by_id(stack)
    assert stack.genuinely_live_tool_count == 37
    assert availability["render.scene"].available is True
    assert availability["stress.static"].available is False
    assert "strong containment" in availability["stress.static"].reason
    for tool_id in (
        "cam.face",
        "cam.adaptive_2d",
        "cam.pocket_2d",
        "cam.contour",
        "cam.bore",
        "cam.drill",
        "cam.simulate",
    ):
        assert availability[tool_id].available is False
        assert "host-owned CAM catalog" in availability[tool_id].reason

    discovered = stack.execution_registry.discover(stack.host_capabilities)
    assert [item.tool_number for item in discovered] == [*range(1, 37), 38]
    render_handler = stack.execution_registry.resolve("render.scene").handler
    assert render_handler.__self__.__class__.__name__ == "RenderService"

    manifest = json.loads(stack.availability_manifest_path.read_text())
    assert manifest["registered_tool_count"] == 45
    assert manifest["genuinely_live_tool_count"] == 37
    assert len(manifest["tools"]) == 45

    with pytest.raises(
        EngineeringCapabilityUnavailable,
        match="stress.static unavailable: strong containment",
    ):
        stack.execution_registry.resolve("stress.static").handler({})


def test_live_render_tool_executes_through_the_production_runtime(tmp_path) -> None:
    stack = production.build_production_tool_stack(
        tmp_path / "tools",
        activate_production_engineering_tools=True,
        containment_available=False,
        verify_entry_points=False,
    )
    fixture = (
        Path(__file__).resolve().parents[2]
        / "virtual-cad"
        / "tests"
        / "fixtures"
        / "render"
        / "tetra.stl"
    )
    model = stack.artifact_store.publish_bytes(
        kind="stl",
        media_type="model/stl",
        content=fixture.read_bytes(),
        generation="render-generation",
        suffix=".stl",
    )

    result = stack.runtime.execute(
        ProviderToolCall(
            call_id="render-production-call",
            tool_id="render.scene",
            arguments={
                "components": [
                    {
                        "artifact_id": model.id,
                        "artifact_sha256": model.sha256,
                        "material": {
                            "base_color_rgb": [0.15, 0.45, 0.85],
                            "roughness": 0.6,
                            "metallic": 0.1,
                            "opacity": 1.0,
                        },
                    }
                ],
                "lights": [
                    {
                        "direction_to_light": [1.0, -1.0, 2.0],
                        "color_rgb": [1.0, 0.96, 0.9],
                        "illuminance_lux": 1600.0,
                    }
                ],
                "camera": {
                    "projection": "perspective",
                    "position_mm": [3.2, -4.0, 2.8],
                    "target_mm": [0.4, 0.4, 0.4],
                    "up": [0.0, 0.0, 1.0],
                    "focal_length_mm": 50.0,
                    "sensor_width_mm": 36.0,
                },
                "width": 96,
                "height": 72,
                "transparent_background": True,
                "quality": "technical",
            },
            idempotency_key="render-production-once",
        ),
        generation="render-generation",
    )

    assert result.output["backend"] == "cpu-technical"
    assert result.output["nonempty_pixel_count"] > 0
    assert {item["kind"] for item in result.artifacts} == {
        "render-scene-provenance",
        "technical-render-png",
    }


def test_static_stress_is_visible_only_after_the_real_capability_probe_passes(
    tmp_path,
    monkeypatch,
) -> None:
    capability = StaticStressCapability(
        available=True,
        gmsh_binary=tmp_path / "gmsh",
        calculix_binary=tmp_path / "ccx",
        reason=None,
    )
    monkeypatch.setattr(
        production,
        "detect_static_stress_capability",
        lambda *, containment_available: capability,
    )

    stack = production.build_production_tool_stack(
        tmp_path / "tools",
        activate_production_engineering_tools=True,
        containment_available=True,
        verify_entry_points=False,
    )

    assert stack.genuinely_live_tool_count == 38
    assert _by_id(stack)["stress.static"].available is True
    assert "fea.gmsh_calculix" in stack.host_capabilities
    assert [
        item.tool_number for item in stack.execution_registry.discover(stack.host_capabilities)
    ] == [*range(1, 39)]


def test_real_cam_catalog_seam_calls_the_engineering_provider(
    tmp_path,
    monkeypatch,
) -> None:
    calls = []

    monkeypatch.setattr(
        production,
        "CamToolService",
        lambda publisher, *, catalog: (publisher, catalog),
    )

    def compose(*, render_service, cam_service, static_stress_service):
        calls.append((render_service, cam_service, static_stress_service))
        return tuple(
            RegisteredTool(descriptor, lambda _invocation: {})
            for descriptor in production.engineering_descriptors()
        )

    monkeypatch.setattr(production, "build_engineering_tools", compose)
    catalog = object()
    stack = production.build_production_tool_stack(
        tmp_path,
        activate_production_engineering_tools=True,
        cam_catalog=catalog,  # type: ignore[arg-type]
        containment_available=False,
        verify_entry_points=False,
    )

    assert len(calls) == 1
    assert calls[0][1][1] is catalog
    assert calls[0][2] is None
    assert stack.genuinely_live_tool_count == 44
    assert all(
        _by_id(stack)[tool_id].available
        for tool_id in (
            "render.scene",
            "cam.face",
            "cam.adaptive_2d",
            "cam.pocket_2d",
            "cam.contour",
            "cam.bore",
            "cam.drill",
            "cam.simulate",
        )
    )
    assert _by_id(stack)["stress.static"].available is False


def test_injected_engineering_handlers_require_explicit_availability(tmp_path) -> None:
    records = tuple(
        RegisteredTool(descriptor, lambda _invocation: {})
        for descriptor in production.engineering_descriptors()
    )

    with pytest.raises(ValueError, match="explicit per-tool availability"):
        production.build_production_tool_stack(
            tmp_path,
            engineering_tools=records,
            verify_entry_points=False,
        )
