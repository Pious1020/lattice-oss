"""Explicit host composition for engineering tools 37 through 45."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from tool_runtime.contracts import ToolDescriptor
from tool_runtime.registry import RegisteredTool

from .cam import CamToolService, build_cam_tools, cam_descriptors
from .render_tool import RenderService, build_render_tool, render_descriptor
from .static_stress import (
    StaticStressService,
    build_static_stress_tool,
    static_stress_descriptor,
)


class EngineeringCapabilityUnavailable(RuntimeError):
    """A descriptor was selected despite its host capability being unavailable."""


def engineering_descriptors() -> tuple[ToolDescriptor, ...]:
    """Return one stable descriptor for every engineering tool 37 through 45."""

    descriptors = (
        static_stress_descriptor(),
        render_descriptor(),
        *cam_descriptors(),
    )
    numbers = tuple(item.tool_number for item in descriptors)
    if numbers != tuple(range(37, 46)):
        raise RuntimeError("engineering tool descriptor sequence is incomplete")
    return descriptors


def _unavailable_static_stress(_invocation: Mapping[str, Any]) -> dict[str, Any]:
    raise EngineeringCapabilityUnavailable(
        "static stress requires detected Gmsh, CalculiX, and strong containment capabilities"
    )


def build_engineering_tools(
    *,
    render_service: RenderService,
    cam_service: CamToolService,
    static_stress_service: StaticStressService | None = None,
) -> tuple[RegisteredTool, ...]:
    """Compose injected services without implicit package or entry-point loading.

    Tool 37 remains registered with its capability requirement when the real
    solver service is unavailable. Normal discovery hides it unless the host
    truthfully advertises ``fea.gmsh_calculix``; the rejecting handler is a
    final defense if a caller supplies a false capability set.
    """

    stress = (
        build_static_stress_tool(static_stress_service)
        if static_stress_service is not None
        else RegisteredTool(static_stress_descriptor(), _unavailable_static_stress)
    )
    records = (stress, build_render_tool(render_service), *build_cam_tools(cam_service))
    if tuple(item.descriptor.tool_number for item in records) != tuple(range(37, 46)):
        raise RuntimeError("engineering tool provider sequence is incomplete")
    return records
