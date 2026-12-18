"""Tool 38: offline deterministic technical rendering from opaque artifacts."""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tool_runtime.contracts import NAMESPACE, ToolDescriptor
from tool_runtime.registry import RegisteredTool
from virtual_cad.png_codec import decode_png
from virtual_cad.render_contracts import RenderRequest
from virtual_cad.stl_scene import parse_stl
from virtual_cad.technical_render import (
    SceneComponent,
    SceneDecal,
    TechnicalScene,
    render_technical,
)

from .static_stress.artifacts import (
    ArtifactPublisher,
    ArtifactResolver,
    EngineeringBoundaryError,
    invocation_checkpoint,
    invocation_generation,
    publish_file,
    read_resolved_bytes,
)


class RenderToolError(EngineeringBoundaryError):
    """A scene or backend could not produce a validated local render."""


@dataclass(frozen=True)
class RenderCapabilities:
    technical: bool = True
    photoreal: bool = False

    def as_mapping(self) -> dict[str, bool]:
        return {"technical": self.technical, "photoreal": self.photoreal}


class RenderService:
    def __init__(self, *, resolver: ArtifactResolver, publisher: ArtifactPublisher) -> None:
        self.resolver = resolver
        self.publisher = publisher

    def handle(self, invocation: Mapping[str, Any]) -> dict[str, Any]:
        invocation_checkpoint(invocation)
        generation = invocation_generation(invocation)
        request = RenderRequest.from_mapping(invocation)
        if request.quality == "photoreal":
            raise RenderToolError("photoreal render capability is unavailable")

        components = []
        source_evidence = []
        for spec in request.components:
            artifact = self.resolver.resolve(
                spec.artifact_id,
                expected_sha256=spec.artifact_sha256,
                generation=generation,
            )
            artifact_ref, artifact_bytes = read_resolved_bytes(
                self.resolver,
                artifact,
                expected_id=spec.artifact_id,
                expected_sha256=spec.artifact_sha256,
                generation=generation,
            )
            if artifact_ref.kind.casefold() not in {"stl", "mesh-stl", "geometry-stl"} and artifact_ref.media_type.casefold() not in {
                "model/stl",
                "application/sla",
                "application/vnd.ms-pki.stl",
            }:
                raise RenderToolError("technical renderer accepts only STL component artifacts")
            mesh = parse_stl(artifact_bytes)
            components.append(SceneComponent(spec=spec, mesh=mesh))
            source_evidence.append(_source_record(artifact_ref))
            invocation_checkpoint(invocation)

        decals = []
        for spec in request.decals:
            artifact = self.resolver.resolve(
                spec.artifact_id,
                expected_sha256=spec.artifact_sha256,
                generation=generation,
            )
            artifact_ref, artifact_bytes = read_resolved_bytes(
                self.resolver,
                artifact,
                expected_id=spec.artifact_id,
                expected_sha256=spec.artifact_sha256,
                generation=generation,
                max_bytes=16 * 1024 * 1024,
            )
            if artifact_ref.media_type.casefold() != "image/png" and artifact_ref.kind.casefold() not in {
                "png",
                "decal-png",
            }:
                raise RenderToolError("decal artifact must be a bounded local PNG")
            image = decode_png(artifact_bytes)
            decals.append(SceneDecal(spec=spec, image=image))
            source_evidence.append(_source_record(artifact_ref))
            invocation_checkpoint(invocation)

        rendered = render_technical(
            TechnicalScene(
                request=request,
                components=tuple(components),
                decals=tuple(decals),
            ),
            checkpoint=lambda: invocation_checkpoint(invocation),
        )
        with tempfile.TemporaryDirectory(prefix="lattice-technical-render-") as temporary:
            workspace = Path(temporary)
            png_path = workspace / "technical-render.png"
            png_path.write_bytes(rendered.png)
            verified = decode_png(rendered.png)
            if verified.width != request.width or verified.height != request.height:
                raise RenderToolError("PNG dimensions do not match the render request")
            provenance_path = workspace / "scene-provenance.json"
            provenance = {
                "schema_version": 1,
                "renderer": {
                    "backend": "cpu-technical",
                    "version": "1.0.0",
                    "deterministic": True,
                    "network_assets": False,
                },
                "request_sha256": _digest_json(dict(invocation)),
                "scene": dict(invocation),
                "inputs": source_evidence,
                "output": {
                    "sha256": hashlib.sha256(rendered.png).hexdigest(),
                    **rendered.metrics(),
                    "transparent_background": request.transparent_background,
                },
            }
            _write_json(provenance_path, provenance)
            invocation_checkpoint(invocation)
            png_ref = _publish_checked(
                self.publisher,
                png_path,
                kind="technical-render-png",
                media_type="image/png",
                generation=generation,
            )
            invocation_checkpoint(invocation)
            invocation_checkpoint(invocation)
            provenance_ref = _publish_checked(
                self.publisher,
                provenance_path,
                kind="render-scene-provenance",
                media_type="application/json",
                generation=generation,
            )
            invocation_checkpoint(invocation)
            return {
                "output": {
                    "status": "completed",
                    "backend": "cpu-technical",
                    "width": request.width,
                    "height": request.height,
                    "nonempty_pixel_count": rendered.nonempty_pixel_count,
                    "transparent_background": request.transparent_background,
                    "png_artifact_id": png_ref["id"],
                    "provenance_artifact_id": provenance_ref["id"],
                    "png_sha256": png_ref["sha256"],
                },
                "artifacts": [png_ref, provenance_ref],
                "events": [{"kind": "render-provenance", "sha256": provenance_ref["sha256"]}],
            }


def render_descriptor() -> ToolDescriptor:
    vector = {
        "type": "array",
        "items": {"type": "number"},
        "minItems": 3,
        "maxItems": 3,
    }
    color = {
        "type": "array",
        "items": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "minItems": 3,
        "maxItems": 3,
    }
    material = {
        "type": "object",
        "properties": {
            "base_color_rgb": color,
            "roughness": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "metallic": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "opacity": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        },
        "required": ["base_color_rgb"],
        "additionalProperties": False,
    }
    transform = {
        "type": "object",
        "properties": {
            "translation_mm": vector,
            "rotation_degrees_xyz": vector,
            "scale": {"type": "number", "minimum": 0.000000001, "maximum": 1000000000.0},
        },
        "additionalProperties": False,
    }
    parameters = {
        "type": "object",
        "properties": {
            "components": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "artifact_id": {"type": "string", "minLength": 1, "maxLength": 256},
                        "artifact_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                        "material": material,
                        "transform": transform,
                    },
                    "required": ["artifact_id", "artifact_sha256", "material"],
                    "additionalProperties": False,
                },
                "minItems": 1,
                "maxItems": 64,
            },
            "lights": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "direction_to_light": vector,
                        "color_rgb": color,
                        "illuminance_lux": {"type": "number", "minimum": 0.0, "maximum": 1000000.0},
                    },
                    "required": ["direction_to_light", "color_rgb", "illuminance_lux"],
                    "additionalProperties": False,
                },
                "minItems": 1,
                "maxItems": 8,
            },
            "camera": {
                "type": "object",
                "properties": {
                    "projection": {"type": "string", "enum": ["perspective", "orthographic"]},
                    "position_mm": vector,
                    "target_mm": vector,
                    "up": vector,
                    "focal_length_mm": {"type": "number", "minimum": 1.0, "maximum": 1000.0},
                    "sensor_width_mm": {"type": "number", "minimum": 1.0, "maximum": 1000.0},
                    "orthographic_width_mm": {"type": "number", "minimum": 0.000000001},
                    "near_mm": {"type": "number", "minimum": 0.000000001},
                },
                "required": ["projection", "position_mm", "target_mm"],
                "additionalProperties": False,
            },
            "width": {"type": "integer", "minimum": 32, "maximum": 2048},
            "height": {"type": "integer", "minimum": 32, "maximum": 2048},
            "environment_illuminance_lux": {"type": "number", "minimum": 0.0, "maximum": 1000000.0},
            "environment_color_rgb": color,
            "transparent_background": {"type": "boolean"},
            "background_color_rgb": color,
            "decals": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "artifact_id": {"type": "string", "minLength": 1, "maxLength": 256},
                        "artifact_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                        "component_index": {"type": "integer", "minimum": 0, "maximum": 63},
                        "origin_mm": vector,
                        "u_axis_mm": vector,
                        "v_axis_mm": vector,
                        "opacity": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    },
                    "required": [
                        "artifact_id",
                        "artifact_sha256",
                        "component_index",
                        "origin_mm",
                        "u_axis_mm",
                        "v_axis_mm",
                    ],
                    "additionalProperties": False,
                },
                "maxItems": 16,
            },
            "quality": {"type": "string", "enum": ["technical", "photoreal"]},
        },
        "required": ["components", "lights", "camera", "width", "height"],
        "additionalProperties": False,
    }
    result = {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["completed"]},
            "backend": {"type": "string", "enum": ["cpu-technical"]},
            "width": {"type": "integer", "minimum": 32, "maximum": 2048},
            "height": {"type": "integer", "minimum": 32, "maximum": 2048},
            "nonempty_pixel_count": {"type": "integer", "minimum": 1},
            "transparent_background": {"type": "boolean"},
            "png_artifact_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "provenance_artifact_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "png_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
        },
        "required": [
            "status",
            "backend",
            "width",
            "height",
            "nonempty_pixel_count",
            "transparent_background",
            "png_artifact_id",
            "provenance_artifact_id",
            "png_sha256",
        ],
        "additionalProperties": False,
    }
    return ToolDescriptor(
        namespace=NAMESPACE,
        tool_number=38,
        tool_id="render.scene",
        version="1.0.0",
        description=(
            "Render opaque STL components and bounded local PNG decals using deterministic "
            "offline CPU rasterization with explicit materials, lights, environment, and camera."
        ),
        parameters=parameters,
        result=result,
        capabilities=("render.technical",),
        risk="analysis",
        containment="none",
        timeout_s=120.0,
        max_retries=0,
    )


def build_render_tool(service: RenderService) -> RegisteredTool:
    return RegisteredTool(render_descriptor(), service.handle)


def _source_record(artifact: Any) -> dict[str, Any]:
    return {
        "artifact_id": artifact.id,
        "kind": artifact.kind,
        "media_type": artifact.media_type,
        "sha256": artifact.sha256,
        "size_bytes": artifact.size_bytes,
    }


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise RenderToolError("render scene is not strict JSON") from exc


def _digest_json(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _write_json(path: Path, value: Any) -> None:
    path.write_text(f"{_canonical_json(value)}\n", encoding="utf-8")


def _publish_checked(
    publisher: ArtifactPublisher,
    path: Path,
    *,
    kind: str,
    media_type: str,
    generation: str,
) -> dict[str, Any]:
    return publish_file(
        publisher,
        path,
        kind=kind,
        media_type=media_type,
        generation=generation,
    )
