from __future__ import annotations

from pathlib import Path

import pytest

from virtual_cad.png_codec import decode_png, encode_rgba_png
from virtual_cad.render_contracts import RenderInputError, RenderRequest
from virtual_cad.stl_scene import StlSceneError, parse_stl
from virtual_cad.technical_render import (
    SceneComponent,
    SceneDecal,
    TechnicalRenderError,
    TechnicalScene,
    render_technical,
)


FIXTURES = Path(__file__).parent / "fixtures" / "render"
SHA = "0" * 64


def _request(**changes):
    value = {
        "components": [
            {
                "artifact_id": "artifact-tetra",
                "artifact_sha256": SHA,
                "material": {
                    "base_color_rgb": [0.12, 0.42, 0.82],
                    "roughness": 0.55,
                    "metallic": 0.15,
                    "opacity": 1.0,
                },
            }
        ],
        "lights": [
            {
                "direction_to_light": [1.0, -1.0, 2.0],
                "color_rgb": [1.0, 0.96, 0.9],
                "illuminance_lux": 1800.0,
            },
            {
                "direction_to_light": [-1.0, 0.4, 0.2],
                "color_rgb": [0.7, 0.82, 1.0],
                "illuminance_lux": 600.0,
            },
        ],
        "camera": {
            "projection": "perspective",
            "position_mm": [3.2, -4.0, 2.8],
            "target_mm": [0.4, 0.4, 0.4],
            "up": [0.0, 0.0, 1.0],
            "focal_length_mm": 50.0,
            "sensor_width_mm": 36.0,
        },
        "width": 128,
        "height": 96,
        "environment_illuminance_lux": 250.0,
        "environment_color_rgb": [0.95, 0.98, 1.0],
        "background_color_rgb": [0.93, 0.94, 0.96],
        "transparent_background": False,
        "quality": "technical",
    }
    value.update(changes)
    return value


def _scene(request: RenderRequest, *, decal: bool = False) -> TechnicalScene:
    component = SceneComponent(
        spec=request.components[0],
        mesh=parse_stl((FIXTURES / "tetra.stl").read_bytes()),
    )
    decals = ()
    if decal:
        image = decode_png(
            encode_rgba_png(
                2,
                2,
                bytes(
                    (
                        255,
                        32,
                        32,
                        255,
                        32,
                        255,
                        32,
                        255,
                        32,
                        32,
                        255,
                        255,
                        255,
                        255,
                        32,
                        255,
                    )
                ),
            )
        )
        decals = (SceneDecal(spec=request.decals[0], image=image),)
    return TechnicalScene(request=request, components=(component,), decals=decals)


def test_technical_png_is_byte_identical_and_has_valid_nonempty_dimensions() -> None:
    request = RenderRequest.from_mapping(_request())

    first = render_technical(_scene(request))
    second = render_technical(_scene(request))
    decoded = decode_png(first.png)

    assert first.png == second.png
    assert decoded.width == 128
    assert decoded.height == 96
    assert first.nonempty_pixel_count > 100
    assert first.framing_ndc[0] > -0.985
    assert first.framing_ndc[2] < 0.985


def test_material_light_and_transparency_controls_change_real_pixels() -> None:
    baseline_request = RenderRequest.from_mapping(_request())
    baseline = render_technical(_scene(baseline_request))
    dim_request = _request(
        lights=[
            {
                "direction_to_light": [1.0, -1.0, 2.0],
                "color_rgb": [1.0, 1.0, 1.0],
                "illuminance_lux": 0.0,
            }
        ],
        environment_illuminance_lux=0.0,
        transparent_background=True,
    )
    dim_request["components"][0]["material"]["base_color_rgb"] = [0.9, 0.1, 0.1]
    dim = render_technical(_scene(RenderRequest.from_mapping(dim_request)))

    assert baseline.png != dim.png
    dim_image = decode_png(dim.png)
    assert any(dim_image.pixels[index] == 0 for index in range(3, len(dim_image.pixels), 4))
    assert any(dim_image.pixels[index] == 255 for index in range(3, len(dim_image.pixels), 4))


def test_component_local_png_decal_is_bounded_local_and_changes_output() -> None:
    decal = {
        "artifact_id": "artifact-decal",
        "artifact_sha256": "1" * 64,
        "component_index": 0,
        "origin_mm": [0.05, 0.05, 0.0],
        "u_axis_mm": [0.7, 0.0, 0.0],
        "v_axis_mm": [0.0, 0.7, 0.0],
        "opacity": 0.8,
    }
    request = RenderRequest.from_mapping(_request(decals=[decal]))

    without = render_technical(
        TechnicalScene(request=request, components=_scene(request).components, decals=())
    )
    with_decal = render_technical(_scene(request, decal=True))

    assert with_decal.png != without.png


def test_camera_framing_and_remote_assets_fail_closed() -> None:
    bad_camera = _request()
    bad_camera["camera"]["focal_length_mm"] = 900.0
    request = RenderRequest.from_mapping(bad_camera)
    with pytest.raises(TechnicalRenderError, match="frame the complete scene"):
        render_technical(_scene(request))

    remote = _request()
    remote["components"][0]["artifact_id"] = "https://example.com/model.stl"
    with pytest.raises(RenderInputError, match="path or URL"):
        RenderRequest.from_mapping(remote)


def test_stl_and_png_parsers_reject_degenerate_or_corrupt_inputs() -> None:
    with pytest.raises(StlSceneError, match="degenerate"):
        parse_stl(
            b"solid x\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\n"
            b"vertex 0 0 0\nvertex 0 0 0\nendloop\nendfacet\nendsolid x\n"
        )
    png = bytearray(encode_rgba_png(1, 1, b"\xff\x00\x00\xff"))
    png[-5] ^= 1
    with pytest.raises(ValueError, match="CRC"):
        decode_png(bytes(png))


def test_photoreal_never_silently_falls_back_to_technical() -> None:
    request = RenderRequest.from_mapping(_request(quality="photoreal"))
    with pytest.raises(TechnicalRenderError, match="unavailable"):
        render_technical(_scene(request))
