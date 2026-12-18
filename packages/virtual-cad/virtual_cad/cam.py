"""Deterministic local-only CAM evidence scene and SVG renderer."""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
from typing import Any, Mapping

CAM_SCENE_VERSION = 1
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    method = getattr(value, "to_dict", None)
    if callable(method):
        result = method()
        if isinstance(result, dict):
            return result
    raise TypeError("CAM scene inputs must be mappings or expose to_dict()")


def _strict_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def build_cam_scene(workspace: Any, plan: Any, simulation: Any | None = None) -> dict[str, Any]:
    """Build a small, path-free scene from immutable CAM evidence mappings."""

    workspace_data = _mapping(workspace)
    plan_data = _mapping(plan)
    simulation_data = None if simulation is None else _mapping(simulation)
    if plan_data.get("workspace_id") != workspace_data.get("id"):
        raise ValueError("CAM scene plan belongs to another workspace")
    if plan_data.get("workspace_digest") not in {None, workspace_data.get("digest")}:
        # Serialized workspace mappings do not necessarily contain their computed digest.
        digest = hashlib.sha256(_strict_json(workspace_data).encode()).hexdigest()
        if plan_data.get("workspace_digest") != digest:
            raise ValueError("CAM scene plan is stale")
    plan_digest = hashlib.sha256(_strict_json(plan_data).encode()).hexdigest()
    if simulation_data is not None:
        if simulation_data.get("plan_sha256") != plan_digest:
            raise ValueError("CAM scene simulation belongs to another plan")
        if simulation_data.get("workspace_id") not in {None, workspace_data.get("id")}:
            raise ValueError("CAM scene simulation belongs to another workspace")
        if simulation_data.get("generation") not in {None, workspace_data.get("generation")}:
            raise ValueError("CAM scene simulation generation is stale")
    stock = workspace_data["stock"]["bounds_wcs_mm"]
    source = workspace_data["source_geometry"]
    paths: list[dict[str, Any]] = []
    palette = ("#67e8f9", "#a78bfa", "#fbbf24", "#34d399", "#fb7185", "#60a5fa")
    for motion in plan_data.get("motions", []):
        paths.append(
            {
                "sequence": motion["sequence"],
                "kind": motion["kind"],
                "operation_id": motion["operation_id"],
                "tool_id": motion["tool_id"],
                "start_mm": list(motion["start_mm"]),
                "end_mm": list(motion["end_mm"]),
                "center_mm": motion.get("center_mm"),
                "clockwise": motion.get("clockwise"),
                "phase": motion.get("phase", "rough"),
                "color": palette[
                    int(hashlib.sha256(motion["operation_id"].encode()).hexdigest()[:8], 16)
                    % len(palette)
                ],
            }
        )
    issues = [] if simulation_data is None else simulation_data.get("issues", [])
    return {
        "schema_version": CAM_SCENE_VERSION,
        "coordinate_convention": "right-handed-z-up",
        "units": "mm",
        "workspace": {
            "id": workspace_data["id"],
            "generation": workspace_data["generation"],
            "source_artifact": {
                "id": source["id"],
                "sha256": source["sha256"],
                "kind": source["kind"],
            },
        },
        "stock": stock,
        "fixtures": [item["bounds_wcs_mm"] for item in workspace_data.get("fixtures", [])],
        "target": workspace_data.get("target"),
        "operations": [
            {
                "id": operation["id"],
                "kind": operation["kind"],
                "tool_id": operation["tool_id"],
                "order": operation["order"],
            }
            for operation in plan_data.get("operations", [])
        ],
        "paths": paths,
        "simulation": None
        if simulation_data is None
        else {
            "plan_sha256": simulation_data["plan_sha256"],
            "resolution_mm": simulation_data["resolution_mm"],
            "safe": simulation_data["safe"],
            "removed_voxels": simulation_data["removed_voxels"],
            "remaining_stock_voxels": simulation_data.get("remaining_stock_voxels"),
            "gouged_target_voxels": simulation_data.get("gouged_target_voxels"),
            "issues": issues,
        },
        "disposition": {
            "approval_state": "unapproved",
            "machine_ready": False,
            "human_manufacturing_approval_required": True,
        },
    }


def _finite_triplet(value: Any) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError("CAM scene coordinate must have three values")
    result = tuple(float(item) for item in value)
    if not all(math.isfinite(item) for item in result):
        raise ValueError("CAM scene coordinate must be finite")
    return result  # type: ignore[return-value]


def render_cam_svg(scene: Mapping[str, Any], *, width: int = 960, height: int = 640) -> str:
    """Render a standalone top-view SVG with no scripts or remote dependencies."""

    if not 320 <= width <= 4_096 or not 240 <= height <= 4_096:
        raise ValueError("CAM SVG dimensions are outside the bound")
    if scene.get("schema_version") != CAM_SCENE_VERSION or scene.get("units") != "mm":
        raise ValueError("unsupported CAM scene contract")
    stock = scene["stock"]
    low = _finite_triplet(stock["minimum_mm"])
    high = _finite_triplet(stock["maximum_mm"])
    if high[0] <= low[0] or high[1] <= low[1]:
        raise ValueError("CAM stock bounds are invalid")
    margin = 44.0
    panel = 250.0
    plot_width = width - panel - margin * 2.0
    plot_height = height - margin * 2.0
    scale = min(plot_width / (high[0] - low[0]), plot_height / (high[1] - low[1]))

    def project(point: Any) -> tuple[float, float]:
        x, y, _ = _finite_triplet(point)
        return (
            margin + (x - low[0]) * scale,
            height - margin - (y - low[1]) * scale,
        )

    def rect(bounds: Mapping[str, Any], css_class: str) -> str:
        minimum = _finite_triplet(bounds["minimum_mm"])
        maximum = _finite_triplet(bounds["maximum_mm"])
        x1, y1 = project(minimum)
        x2, y2 = project(maximum)
        return (
            f'<rect class="{css_class}" x="{min(x1, x2):.3f}" y="{min(y1, y2):.3f}" '
            f'width="{abs(x2 - x1):.3f}" height="{abs(y2 - y1):.3f}"/>'
        )

    elements = [rect(stock, "stock")]
    target = scene.get("target")
    if isinstance(target, Mapping):
        elements.extend(rect(item, "target") for item in target.get("occupied_boxes_wcs_mm", []))
        elements.extend(rect(item, "void") for item in target.get("void_boxes_wcs_mm", []))
    elements.extend(rect(item, "fixture") for item in scene.get("fixtures", []))
    for path in scene.get("paths", []):
        start_x, start_y = project(path["start_mm"])
        end_x, end_y = project(path["end_mm"])
        raw_color = str(path.get("color", "#67e8f9"))
        if not _COLOR.fullmatch(raw_color):
            raise ValueError("CAM path color must be a local six-digit hex color")
        color = html.escape(raw_color, quote=True)
        dash = ' stroke-dasharray="5 5"' if path["kind"] == "rapid" else ""
        elements.append(
            f'<line class="toolpath" x1="{start_x:.3f}" y1="{start_y:.3f}" '
            f'x2="{end_x:.3f}" y2="{end_y:.3f}" stroke="{color}"{dash}/>'
        )
    simulation = scene.get("simulation")
    if isinstance(simulation, Mapping):
        for issue in simulation.get("issues", []):
            position = issue.get("position_mm")
            if position is None:
                continue
            x, y = project(position)
            raw_severity = str(issue.get("severity", "unknown"))
            if raw_severity not in {"hard", "warning", "unknown"}:
                raise ValueError("CAM issue severity is unsupported")
            severity = html.escape(raw_severity, quote=True)
            elements.append(
                f'<circle class="issue {severity}" cx="{x:.3f}" cy="{y:.3f}" r="5"/>'
            )
    workspace = scene["workspace"]
    title = html.escape(str(workspace["id"]))
    generation = html.escape(str(workspace["generation"]))
    operation_count = len(scene.get("operations", []))
    motion_count = len(scene.get("paths", []))
    safety = "NOT EVALUATED" if simulation is None else ("NO HARD/UNKNOWN ISSUES" if simulation["safe"] else "ISSUES FOUND")
    safety = html.escape(safety)
    scene_digest = hashlib.sha256(_strict_json(dict(scene)).encode()).hexdigest()
    body = "".join(elements)
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">
<title id="title">CAM evidence for {title}</title><desc id="desc">Unapproved deterministic top view of neutral toolpaths.</desc>
<style>.bg{{fill:#08111f}}.stock{{fill:#1f2937;stroke:#64748b;stroke-width:2}}.target{{fill:#12352f;stroke:#34d399;stroke-width:1;opacity:.7}}.void{{fill:#08111f;stroke:#34d399;stroke-dasharray:3 3}}.fixture{{fill:#7f1d1d;stroke:#fb7185;stroke-width:2;opacity:.7}}.toolpath{{fill:none;stroke-width:1.6;stroke-linecap:round;opacity:.88}}.issue{{fill:#fbbf24;stroke:#fff;stroke-width:1.5}}.issue.hard{{fill:#ef4444}}text{{fill:#e2e8f0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace}}.muted{{fill:#94a3b8}}.danger{{fill:#fb7185;font-weight:700}}</style>
<rect class="bg" width="100%" height="100%"/>{body}
<g transform="translate({width - panel + 18},48)"><text font-size="19">{title}</text><text class="muted" y="25" font-size="11">generation {generation}</text><text y="64" font-size="12">operations  {operation_count}</text><text y="84" font-size="12">motions     {motion_count}</text><text y="116" font-size="12">simulation</text><text class="muted" y="136" font-size="10">{safety}</text><text class="danger" y="184" font-size="11">UNAPPROVED</text><text class="danger" y="202" font-size="11">MACHINE_READY=FALSE</text><text class="muted" y="244" font-size="9">scene {scene_digest[:16]}</text><text class="muted" y="260" font-size="9">Z-up / mm / top view</text></g>
</svg>'''
