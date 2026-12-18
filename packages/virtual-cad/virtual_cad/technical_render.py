"""Dependency-free, deterministic CPU rasterizer for engineering previews."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .png_codec import RgbaImage, encode_rgba_png
from .render_contracts import ComponentSpec, DecalSpec, RenderRequest, Transform
from .stl_scene import StlMesh, Triangle, Vector3


MAX_SCENE_TRIANGLES = 250_000


class TechnicalRenderError(ValueError):
    """A technical scene cannot be framed or rendered within fixed bounds."""


@dataclass(frozen=True)
class SceneComponent:
    spec: ComponentSpec
    mesh: StlMesh


@dataclass(frozen=True)
class SceneDecal:
    spec: DecalSpec
    image: RgbaImage


@dataclass(frozen=True)
class TechnicalScene:
    request: RenderRequest
    components: tuple[SceneComponent, ...]
    decals: tuple[SceneDecal, ...]


@dataclass(frozen=True)
class RenderedPng:
    png: bytes
    nonempty_pixel_count: int
    framing_ndc: tuple[float, float, float, float]
    triangle_count: int

    def metrics(self) -> dict[str, Any]:
        return {
            "width": _png_width(self.png),
            "height": _png_height(self.png),
            "nonempty_pixel_count": self.nonempty_pixel_count,
            "framing_ndc": list(self.framing_ndc),
            "triangle_count": self.triangle_count,
        }


@dataclass(frozen=True)
class _Projected:
    x: float
    y: float
    depth: float


@dataclass(frozen=True)
class _RasterTriangle:
    projected: tuple[_Projected, _Projected, _Projected]
    color: tuple[int, int, int]
    opacity: float
    order: tuple[int, int]


@dataclass(frozen=True)
class _CameraBasis:
    right: Vector3
    up: Vector3
    forward: Vector3


def render_technical(
    scene: TechnicalScene,
    *,
    checkpoint: Callable[[], None] = lambda: None,
) -> RenderedPng:
    checkpoint()
    request = scene.request
    if request.quality != "technical":
        raise TechnicalRenderError("photoreal backend capability is unavailable")
    if len(scene.components) != len(request.components):
        raise TechnicalRenderError("resolved scene component count does not match request")
    triangle_count = sum(len(component.mesh.triangles) for component in scene.components)
    if not 1 <= triangle_count <= MAX_SCENE_TRIANGLES:
        raise TechnicalRenderError("scene triangle count violates its bound")
    basis = _camera_basis(request)
    world_components: list[tuple[ComponentSpec, tuple[Triangle, ...]]] = []
    all_projected: list[_Projected] = []
    for component in scene.components:
        checkpoint()
        triangles = tuple(_transform_triangle(item, component.spec.transform) for item in component.mesh.triangles)
        world_components.append((component.spec, triangles))
        for triangle in triangles:
            all_projected.extend(_project(vertex, request, basis) for vertex in triangle.vertices)
    framing = _validate_framing(all_projected)

    background = tuple(_byte(item) for item in request.background_color_rgb)
    if request.transparent_background:
        pixels = bytearray(request.width * request.height * 4)
    else:
        pixels = bytearray(bytes((*background, 255)) * (request.width * request.height))
    initial = bytes(pixels)
    opaque_depth = [math.inf] * (request.width * request.height)
    opaque: list[_RasterTriangle] = []
    transparent: list[_RasterTriangle] = []
    for component_index, (spec, triangles) in enumerate(world_components):
        for triangle_index, triangle in enumerate(triangles):
            if triangle_index % 256 == 0:
                checkpoint()
            projected = tuple(_project(vertex, request, basis) for vertex in triangle.vertices)
            color = _shade(triangle, spec, request)
            record = _RasterTriangle(
                projected=(projected[0], projected[1], projected[2]),
                color=color,
                opacity=spec.material.opacity,
                order=(component_index, triangle_index),
            )
            (opaque if record.opacity >= 0.999999 else transparent).append(record)
    for index, triangle in enumerate(opaque):
        if index % 256 == 0:
            checkpoint()
        _raster_flat(
            triangle,
            pixels,
            opaque_depth,
            request.width,
            request.height,
            write_depth=True,
            checkpoint=checkpoint,
        )
    transparent.sort(
        key=lambda item: (
            -sum(vertex.depth for vertex in item.projected) / 3.0,
            item.order,
        )
    )
    for index, triangle in enumerate(transparent):
        if index % 256 == 0:
            checkpoint()
        _raster_flat(
            triangle,
            pixels,
            opaque_depth,
            request.width,
            request.height,
            write_depth=False,
            checkpoint=checkpoint,
        )
    for decal_index, decal in enumerate(scene.decals):
        checkpoint()
        _raster_decal(
            decal,
            request,
            basis,
            world_components[decal.spec.component_index][0].transform,
            pixels,
            opaque_depth,
            order=decal_index,
            checkpoint=checkpoint,
        )

    if request.transparent_background:
        nonempty = sum(1 for index in range(3, len(pixels), 4) if pixels[index] != 0)
    else:
        nonempty = sum(
            1
            for index in range(0, len(pixels), 4)
            if pixels[index : index + 4] != initial[index : index + 4]
        )
    if nonempty <= 0:
        raise TechnicalRenderError("render produced no nonempty geometry pixels")
    checkpoint()
    png = encode_rgba_png(request.width, request.height, bytes(pixels))
    return RenderedPng(
        png=png,
        nonempty_pixel_count=nonempty,
        framing_ndc=framing,
        triangle_count=triangle_count,
    )


def _camera_basis(request: RenderRequest) -> _CameraBasis:
    camera = request.camera
    forward = _normalize(_sub(camera.target_mm, camera.position_mm), "camera direction")
    right = _normalize(_cross(forward, camera.up), "camera right vector")
    up = _normalize(_cross(right, forward), "camera up vector")
    return _CameraBasis(right=right, up=up, forward=forward)


def _project(point: Vector3, request: RenderRequest, basis: _CameraBasis) -> _Projected:
    camera = request.camera
    relative = _sub(point, camera.position_mm)
    depth = _dot(relative, basis.forward)
    if depth <= camera.near_mm:
        raise TechnicalRenderError("geometry intersects or falls behind the camera near plane")
    x_camera = _dot(relative, basis.right)
    y_camera = _dot(relative, basis.up)
    aspect = request.width / request.height
    if camera.projection == "perspective":
        assert camera.sensor_width_mm is not None and camera.focal_length_mm is not None
        half_width_at_depth = depth * camera.sensor_width_mm / (2.0 * camera.focal_length_mm)
        half_height_at_depth = half_width_at_depth / aspect
    else:
        assert camera.orthographic_width_mm is not None
        half_width_at_depth = camera.orthographic_width_mm / 2.0
        half_height_at_depth = half_width_at_depth / aspect
    return _Projected(x=x_camera / half_width_at_depth, y=y_camera / half_height_at_depth, depth=depth)


def _validate_framing(vertices: list[_Projected]) -> tuple[float, float, float, float]:
    minimum_x = min(vertex.x for vertex in vertices)
    maximum_x = max(vertex.x for vertex in vertices)
    minimum_y = min(vertex.y for vertex in vertices)
    maximum_y = max(vertex.y for vertex in vertices)
    if min(minimum_x, minimum_y) < -0.985 or max(maximum_x, maximum_y) > 0.985:
        raise TechnicalRenderError("camera does not frame the complete scene with a safety margin")
    if maximum_x - minimum_x < 0.01 or maximum_y - minimum_y < 0.01:
        raise TechnicalRenderError("camera framing makes the scene too small to validate")
    return minimum_x, minimum_y, maximum_x, maximum_y


def _transform_triangle(triangle: Triangle, transform: Transform) -> Triangle:
    return Triangle(tuple(_transform_point(vertex, transform) for vertex in triangle.vertices))


def _transform_point(point: Vector3, transform: Transform) -> Vector3:
    x, y, z = (item * transform.scale for item in point)
    rx, ry, rz = (math.radians(item % 360.0) for item in transform.rotation_degrees_xyz)
    x, y, z = x, y * math.cos(rx) - z * math.sin(rx), y * math.sin(rx) + z * math.cos(rx)
    x, y, z = x * math.cos(ry) + z * math.sin(ry), y, -x * math.sin(ry) + z * math.cos(ry)
    x, y, z = x * math.cos(rz) - y * math.sin(rz), x * math.sin(rz) + y * math.cos(rz), z
    return (
        x + transform.translation_mm[0],
        y + transform.translation_mm[1],
        z + transform.translation_mm[2],
    )


def _shade(triangle: Triangle, spec: ComponentSpec, request: RenderRequest) -> tuple[int, int, int]:
    a, b, c = triangle.vertices
    normal = _normalize(_cross(_sub(b, a), _sub(c, a)), "triangle normal")
    centroid = tuple((a[index] + b[index] + c[index]) / 3.0 for index in range(3))
    view = _normalize(_sub(request.camera.position_mm, centroid), "view vector")
    if _dot(normal, view) < 0.0:
        normal = (-normal[0], -normal[1], -normal[2])
    material = spec.material
    base = material.base_color_rgb
    ambient_scale = 0.06 + 0.34 * request.environment_illuminance_lux / (
        request.environment_illuminance_lux + 1000.0
    )
    color = [
        base[index] * request.environment_color_rgb[index] * ambient_scale
        for index in range(3)
    ]
    for light in request.lights:
        direction = _normalize(light.direction_to_light, "light direction")
        diffuse = max(0.0, _dot(normal, direction))
        energy = light.illuminance_lux / (light.illuminance_lux + 1000.0)
        half_vector = _normalize(
            (direction[0] + view[0], direction[1] + view[1], direction[2] + view[2]),
            "light half-vector",
            fallback=normal,
        )
        exponent = 4.0 + (1.0 - material.roughness) ** 2 * 124.0
        specular = max(0.0, _dot(normal, half_vector)) ** exponent
        for index in range(3):
            specular_color = base[index] * material.metallic + (1.0 - material.metallic) * 0.7
            color[index] += light.color_rgb[index] * energy * (
                base[index] * diffuse * 0.8 + specular_color * specular * 0.35
            )
    return tuple(_byte(_linear_to_srgb(min(1.0, max(0.0, item)))) for item in color)


def _raster_flat(
    triangle: _RasterTriangle,
    pixels: bytearray,
    depth_buffer: list[float],
    width: int,
    height: int,
    *,
    write_depth: bool,
    checkpoint: Callable[[], None],
) -> None:
    screen = tuple(_screen(vertex, width, height) for vertex in triangle.projected)
    for pixel_index, (x, y, barycentric) in enumerate(_covered_pixels(screen, width, height)):
        if pixel_index % 4096 == 0:
            checkpoint()
        depth = sum(barycentric[index] * triangle.projected[index].depth for index in range(3))
        offset = y * width + x
        if depth >= depth_buffer[offset]:
            continue
        _blend(pixels, offset * 4, (*triangle.color, _byte(triangle.opacity)))
        if write_depth:
            depth_buffer[offset] = depth


def _raster_decal(
    decal: SceneDecal,
    request: RenderRequest,
    basis: _CameraBasis,
    transform: Transform,
    pixels: bytearray,
    depth_buffer: list[float],
    *,
    order: int,
    checkpoint: Callable[[], None],
) -> None:
    del order
    spec = decal.spec
    local = (
        spec.origin_mm,
        _add(spec.origin_mm, spec.u_axis_mm),
        _add(_add(spec.origin_mm, spec.u_axis_mm), spec.v_axis_mm),
        _add(spec.origin_mm, spec.v_axis_mm),
    )
    world = tuple(_transform_point(point, transform) for point in local)
    projected = tuple(_project(point, request, basis) for point in world)
    for indices, uvs in (
        ((0, 1, 2), ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0))),
        ((0, 2, 3), ((0.0, 0.0), (1.0, 1.0), (0.0, 1.0))),
    ):
        triangle = tuple(projected[index] for index in indices)
        screen = tuple(_screen(vertex, request.width, request.height) for vertex in triangle)
        for pixel_index, (x, y, barycentric) in enumerate(
            _covered_pixels(screen, request.width, request.height)
        ):
            if pixel_index % 4096 == 0:
                checkpoint()
            depth = sum(barycentric[index] * triangle[index].depth for index in range(3))
            depth -= max(1e-7, depth * 1e-7)
            offset = y * request.width + x
            if depth >= depth_buffer[offset] + max(1e-5, depth * 1e-5):
                continue
            u = sum(barycentric[index] * uvs[index][0] for index in range(3))
            v = sum(barycentric[index] * uvs[index][1] for index in range(3))
            tex_x = min(decal.image.width - 1, max(0, int(u * decal.image.width)))
            tex_y = min(decal.image.height - 1, max(0, int(v * decal.image.height)))
            source = (tex_y * decal.image.width + tex_x) * 4
            rgba = list(decal.image.pixels[source : source + 4])
            rgba[3] = round(rgba[3] * spec.opacity)
            _blend(pixels, offset * 4, (rgba[0], rgba[1], rgba[2], rgba[3]))


def _screen(vertex: _Projected, width: int, height: int) -> tuple[float, float, float]:
    return (
        (vertex.x + 1.0) * 0.5 * (width - 1),
        (1.0 - vertex.y) * 0.5 * (height - 1),
        vertex.depth,
    )


def _covered_pixels(
    vertices: tuple[tuple[float, float, float], ...], width: int, height: int
):
    a, b, c = vertices
    area = _edge(a, b, c[0], c[1])
    if abs(area) <= 1e-12:
        return
    minimum_x = max(0, math.floor(min(item[0] for item in vertices)))
    maximum_x = min(width - 1, math.ceil(max(item[0] for item in vertices)))
    minimum_y = max(0, math.floor(min(item[1] for item in vertices)))
    maximum_y = min(height - 1, math.ceil(max(item[1] for item in vertices)))
    for y in range(minimum_y, maximum_y + 1):
        for x in range(minimum_x, maximum_x + 1):
            px, py = x + 0.5, y + 0.5
            first = _edge(b, c, px, py) / area
            second = _edge(c, a, px, py) / area
            third = 1.0 - first - second
            epsilon = -1e-10
            if first >= epsilon and second >= epsilon and third >= epsilon:
                yield x, y, (first, second, third)


def _edge(a: tuple[float, ...], b: tuple[float, ...], x: float, y: float) -> float:
    return (b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0])


def _blend(pixels: bytearray, offset: int, source: tuple[int, int, int, int]) -> None:
    source_alpha = source[3] / 255.0
    destination_alpha = pixels[offset + 3] / 255.0
    output_alpha = source_alpha + destination_alpha * (1.0 - source_alpha)
    if output_alpha <= 0.0:
        pixels[offset : offset + 4] = b"\x00\x00\x00\x00"
        return
    for channel in range(3):
        value = (
            source[channel] * source_alpha
            + pixels[offset + channel] * destination_alpha * (1.0 - source_alpha)
        ) / output_alpha
        pixels[offset + channel] = max(0, min(255, round(value)))
    pixels[offset + 3] = max(0, min(255, round(output_alpha * 255.0)))


def _sub(a: Vector3, b: Vector3) -> Vector3:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _add(a: Vector3, b: Vector3) -> Vector3:
    return a[0] + b[0], a[1] + b[1], a[2] + b[2]


def _cross(a: Vector3, b: Vector3) -> Vector3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a: Vector3, b: Vector3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _normalize(value: Vector3, label: str, *, fallback: Vector3 | None = None) -> Vector3:
    magnitude = math.sqrt(_dot(value, value))
    if magnitude <= 1e-15:
        if fallback is not None:
            return fallback
        raise TechnicalRenderError(f"{label} is degenerate")
    return value[0] / magnitude, value[1] / magnitude, value[2] / magnitude


def _linear_to_srgb(value: float) -> float:
    if value <= 0.0031308:
        return 12.92 * value
    return 1.055 * value ** (1.0 / 2.4) - 0.055


def _byte(value: float) -> int:
    return max(0, min(255, round(value * 255.0)))


def _png_width(png: bytes) -> int:
    return int.from_bytes(png[16:20], "big")


def _png_height(png: bytes) -> int:
    return int.from_bytes(png[20:24], "big")
