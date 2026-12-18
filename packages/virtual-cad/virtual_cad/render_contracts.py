"""Strict scene contracts for the offline technical PNG renderer."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


class RenderInputError(ValueError):
    """A render scene is ambiguous, non-finite, or outside deterministic bounds."""


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise RenderInputError(f"{label} must be an object")
    return value


def _only(value: Mapping[str, Any], fields: set[str], label: str) -> None:
    extra = set(value) - fields
    if extra:
        raise RenderInputError(f"{label} has unsupported fields: {sorted(extra)!r}")


def _number(
    value: Any,
    label: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RenderInputError(f"{label} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise RenderInputError(f"{label} must be finite")
    if minimum is not None and result < minimum:
        raise RenderInputError(f"{label} is below its minimum")
    if maximum is not None and result > maximum:
        raise RenderInputError(f"{label} exceeds its maximum")
    return result


def _integer(value: Any, label: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise RenderInputError(f"{label} must be an integer in {minimum}..{maximum}")
    return value


def _vector3(value: Any, label: str, *, maximum_abs: float = 1e9) -> tuple[float, float, float]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 3:
        raise RenderInputError(f"{label} must have three components")
    result = tuple(_number(item, f"{label}[{index}]") for index, item in enumerate(value))
    if any(abs(item) > maximum_abs for item in result):
        raise RenderInputError(f"{label} exceeds its coordinate bound")
    return result[0], result[1], result[2]


def _color(value: Any, label: str) -> tuple[float, float, float]:
    result = _vector3(value, label, maximum_abs=1.0)
    if any(item < 0.0 for item in result):
        raise RenderInputError(f"{label} components must be within 0..1")
    return result


@dataclass(frozen=True)
class Material:
    base_color_rgb: tuple[float, float, float]
    roughness: float
    metallic: float
    opacity: float

    @classmethod
    def from_mapping(cls, value: Any, label: str) -> Material:
        raw = _mapping(value, label)
        _only(raw, {"base_color_rgb", "roughness", "metallic", "opacity"}, label)
        return cls(
            base_color_rgb=_color(raw.get("base_color_rgb"), f"{label}.base_color_rgb"),
            roughness=_number(raw.get("roughness", 0.65), f"{label}.roughness", minimum=0.0, maximum=1.0),
            metallic=_number(raw.get("metallic", 0.0), f"{label}.metallic", minimum=0.0, maximum=1.0),
            opacity=_number(raw.get("opacity", 1.0), f"{label}.opacity", minimum=0.0, maximum=1.0),
        )


@dataclass(frozen=True)
class Transform:
    translation_mm: tuple[float, float, float]
    rotation_degrees_xyz: tuple[float, float, float]
    scale: float

    @classmethod
    def from_mapping(cls, value: Any, label: str) -> Transform:
        raw = _mapping(value or {}, label)
        _only(raw, {"translation_mm", "rotation_degrees_xyz", "scale"}, label)
        return cls(
            translation_mm=_vector3(raw.get("translation_mm", [0.0, 0.0, 0.0]), f"{label}.translation_mm"),
            rotation_degrees_xyz=_vector3(
                raw.get("rotation_degrees_xyz", [0.0, 0.0, 0.0]),
                f"{label}.rotation_degrees_xyz",
                maximum_abs=360000.0,
            ),
            scale=_number(raw.get("scale", 1.0), f"{label}.scale", minimum=1e-9, maximum=1e9),
        )


@dataclass(frozen=True)
class ComponentSpec:
    artifact_id: str
    artifact_sha256: str
    material: Material
    transform: Transform

    @classmethod
    def from_mapping(cls, value: Any, index: int) -> ComponentSpec:
        label = f"components[{index}]"
        raw = _mapping(value, label)
        _only(raw, {"artifact_id", "artifact_sha256", "material", "transform"}, label)
        artifact_id = raw.get("artifact_id")
        if not isinstance(artifact_id, str) or not artifact_id or len(artifact_id) > 256:
            raise RenderInputError(f"{label}.artifact_id must be bounded opaque text")
        if ".." in artifact_id or "/" in artifact_id or "\\" in artifact_id or "://" in artifact_id:
            raise RenderInputError(f"{label}.artifact_id must not be a path or URL")
        artifact_sha256 = raw.get("artifact_sha256")
        if (
            not isinstance(artifact_sha256, str)
            or len(artifact_sha256) != 64
            or any(item not in "0123456789abcdef" for item in artifact_sha256)
        ):
            raise RenderInputError(f"{label}.artifact_sha256 must be a full lowercase SHA-256")
        return cls(
            artifact_id=artifact_id,
            artifact_sha256=artifact_sha256,
            material=Material.from_mapping(raw.get("material"), f"{label}.material"),
            transform=Transform.from_mapping(raw.get("transform", {}), f"{label}.transform"),
        )


@dataclass(frozen=True)
class DirectionalLight:
    direction_to_light: tuple[float, float, float]
    color_rgb: tuple[float, float, float]
    illuminance_lux: float

    @classmethod
    def from_mapping(cls, value: Any, index: int) -> DirectionalLight:
        label = f"lights[{index}]"
        raw = _mapping(value, label)
        _only(raw, {"direction_to_light", "color_rgb", "illuminance_lux"}, label)
        direction = _vector3(raw.get("direction_to_light"), f"{label}.direction_to_light")
        if sum(item * item for item in direction) <= 1e-24:
            raise RenderInputError(f"{label}.direction_to_light must be nonzero")
        return cls(
            direction_to_light=direction,
            color_rgb=_color(raw.get("color_rgb"), f"{label}.color_rgb"),
            illuminance_lux=_number(
                raw.get("illuminance_lux"),
                f"{label}.illuminance_lux",
                minimum=0.0,
                maximum=1_000_000.0,
            ),
        )


@dataclass(frozen=True)
class Camera:
    projection: str
    position_mm: tuple[float, float, float]
    target_mm: tuple[float, float, float]
    up: tuple[float, float, float]
    focal_length_mm: float | None
    sensor_width_mm: float | None
    orthographic_width_mm: float | None
    near_mm: float

    @classmethod
    def from_mapping(cls, value: Any) -> Camera:
        raw = _mapping(value, "camera")
        _only(
            raw,
            {
                "projection",
                "position_mm",
                "target_mm",
                "up",
                "focal_length_mm",
                "sensor_width_mm",
                "orthographic_width_mm",
                "near_mm",
            },
            "camera",
        )
        projection = raw.get("projection")
        if projection not in {"perspective", "orthographic"}:
            raise RenderInputError("camera.projection must be perspective or orthographic")
        position = _vector3(raw.get("position_mm"), "camera.position_mm")
        target = _vector3(raw.get("target_mm"), "camera.target_mm")
        up = _vector3(raw.get("up", [0.0, 0.0, 1.0]), "camera.up")
        if _distance_squared(position, target) <= 1e-24 or sum(item * item for item in up) <= 1e-24:
            raise RenderInputError("camera direction and up vectors must be nonzero")
        if projection == "perspective":
            if "orthographic_width_mm" in raw:
                raise RenderInputError("perspective camera cannot have orthographic width")
            focal = _number(raw.get("focal_length_mm", 50.0), "camera.focal_length_mm", minimum=1.0, maximum=1000.0)
            sensor = _number(raw.get("sensor_width_mm", 36.0), "camera.sensor_width_mm", minimum=1.0, maximum=1000.0)
            ortho = None
        else:
            if "focal_length_mm" in raw or "sensor_width_mm" in raw:
                raise RenderInputError("orthographic camera cannot have lens fields")
            focal = sensor = None
            ortho = _number(
                raw.get("orthographic_width_mm"),
                "camera.orthographic_width_mm",
                minimum=1e-9,
                maximum=1e12,
            )
        return cls(
            projection=projection,
            position_mm=position,
            target_mm=target,
            up=up,
            focal_length_mm=focal,
            sensor_width_mm=sensor,
            orthographic_width_mm=ortho,
            near_mm=_number(raw.get("near_mm", 0.01), "camera.near_mm", minimum=1e-9, maximum=1e9),
        )


@dataclass(frozen=True)
class DecalSpec:
    artifact_id: str
    artifact_sha256: str
    component_index: int
    origin_mm: tuple[float, float, float]
    u_axis_mm: tuple[float, float, float]
    v_axis_mm: tuple[float, float, float]
    opacity: float

    @classmethod
    def from_mapping(cls, value: Any, index: int, component_count: int) -> DecalSpec:
        label = f"decals[{index}]"
        raw = _mapping(value, label)
        _only(
            raw,
            {
                "artifact_id",
                "artifact_sha256",
                "component_index",
                "origin_mm",
                "u_axis_mm",
                "v_axis_mm",
                "opacity",
            },
            label,
        )
        artifact_id = raw.get("artifact_id")
        if not isinstance(artifact_id, str) or not artifact_id or len(artifact_id) > 256:
            raise RenderInputError(f"{label}.artifact_id must be bounded opaque text")
        if ".." in artifact_id or "/" in artifact_id or "\\" in artifact_id or "://" in artifact_id:
            raise RenderInputError(f"{label}.artifact_id must not be a path or URL")
        artifact_sha256 = raw.get("artifact_sha256")
        if (
            not isinstance(artifact_sha256, str)
            or len(artifact_sha256) != 64
            or any(item not in "0123456789abcdef" for item in artifact_sha256)
        ):
            raise RenderInputError(f"{label}.artifact_sha256 must be a full lowercase SHA-256")
        component_index = _integer(
            raw.get("component_index"),
            f"{label}.component_index",
            minimum=0,
            maximum=component_count - 1,
        )
        u_axis = _vector3(raw.get("u_axis_mm"), f"{label}.u_axis_mm")
        v_axis = _vector3(raw.get("v_axis_mm"), f"{label}.v_axis_mm")
        cross = (
            u_axis[1] * v_axis[2] - u_axis[2] * v_axis[1],
            u_axis[2] * v_axis[0] - u_axis[0] * v_axis[2],
            u_axis[0] * v_axis[1] - u_axis[1] * v_axis[0],
        )
        if sum(item * item for item in cross) <= 1e-24:
            raise RenderInputError(f"{label} decal axes must span a nonzero area")
        return cls(
            artifact_id=artifact_id,
            artifact_sha256=artifact_sha256,
            component_index=component_index,
            origin_mm=_vector3(raw.get("origin_mm"), f"{label}.origin_mm"),
            u_axis_mm=u_axis,
            v_axis_mm=v_axis,
            opacity=_number(raw.get("opacity", 1.0), f"{label}.opacity", minimum=0.0, maximum=1.0),
        )


@dataclass(frozen=True)
class RenderRequest:
    components: tuple[ComponentSpec, ...]
    lights: tuple[DirectionalLight, ...]
    camera: Camera
    width: int
    height: int
    environment_illuminance_lux: float
    environment_color_rgb: tuple[float, float, float]
    transparent_background: bool
    background_color_rgb: tuple[float, float, float]
    decals: tuple[DecalSpec, ...]
    quality: str

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> RenderRequest:
        raw = _mapping(value, "render request")
        _only(
            raw,
            {
                "components",
                "lights",
                "camera",
                "width",
                "height",
                "environment_illuminance_lux",
                "environment_color_rgb",
                "transparent_background",
                "background_color_rgb",
                "decals",
                "quality",
            },
            "render request",
        )
        components = raw.get("components")
        lights = raw.get("lights")
        decals = raw.get("decals", [])
        if not isinstance(components, list) or not 1 <= len(components) <= 64:
            raise RenderInputError("components must contain 1..64 entries")
        if not isinstance(lights, list) or not 1 <= len(lights) <= 8:
            raise RenderInputError("lights must contain 1..8 entries")
        if not isinstance(decals, list) or len(decals) > 16:
            raise RenderInputError("decals must contain at most 16 entries")
        transparent = raw.get("transparent_background", False)
        if not isinstance(transparent, bool):
            raise RenderInputError("transparent_background must be boolean")
        quality = raw.get("quality", "technical")
        if quality not in {"technical", "photoreal"}:
            raise RenderInputError("quality must be technical or photoreal")
        parsed_components = tuple(
            ComponentSpec.from_mapping(item, index) for index, item in enumerate(components)
        )
        return cls(
            components=parsed_components,
            lights=tuple(DirectionalLight.from_mapping(item, index) for index, item in enumerate(lights)),
            camera=Camera.from_mapping(raw.get("camera")),
            width=_integer(raw.get("width"), "width", minimum=32, maximum=2048),
            height=_integer(raw.get("height"), "height", minimum=32, maximum=2048),
            environment_illuminance_lux=_number(
                raw.get("environment_illuminance_lux", 300.0),
                "environment_illuminance_lux",
                minimum=0.0,
                maximum=1_000_000.0,
            ),
            environment_color_rgb=_color(
                raw.get("environment_color_rgb", [1.0, 1.0, 1.0]),
                "environment_color_rgb",
            ),
            transparent_background=transparent,
            background_color_rgb=_color(
                raw.get("background_color_rgb", [0.94, 0.95, 0.97]),
                "background_color_rgb",
            ),
            decals=tuple(
                DecalSpec.from_mapping(item, index, len(parsed_components))
                for index, item in enumerate(decals)
            ),
            quality=quality,
        )


def _distance_squared(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return sum((a[index] - b[index]) ** 2 for index in range(3))
