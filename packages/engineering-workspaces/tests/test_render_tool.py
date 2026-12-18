from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from engineering_workspaces.artifacts import (
    ArtifactError,
    ContentAddressedArtifactStore,
    ResolvedArtifact,
)
from engineering_workspaces.render_tool import (
    RenderService,
    RenderToolError,
    render_descriptor,
)
from tool_runtime.contracts import ToolResult
from virtual_cad.png_codec import decode_png, encode_rgba_png


REPOSITORY = Path(__file__).resolve().parents[3]
STL_FIXTURE = REPOSITORY / "packages" / "virtual-cad" / "tests" / "fixtures" / "render" / "tetra.stl"


class Invocation(dict[str, Any]):
    generation = "generation-1"

    def __init__(self, value: dict[str, Any]) -> None:
        super().__init__(value)
        self.checkpoints = 0

    def checkpoint(self) -> None:
        self.checkpoints += 1


class ResolverWithPoisonedPath:
    def __init__(self, store: ContentAddressedArtifactStore) -> None:
        self.store = store
        self.read_ids: list[str] = []

    def resolve(self, artifact_id: str, *, expected_sha256: str, generation: str):
        resolved = self.store.resolve(
            artifact_id,
            expected_sha256=expected_sha256,
            generation=generation,
        )
        return ResolvedArtifact(resolved.ref, Path("/resolver-path-must-never-be-opened"))

    def read_bytes(self, ref):
        self.read_ids.append(ref.id)
        return self.store.read_bytes(ref)


class CountingPublisher:
    def __init__(self, store: ContentAddressedArtifactStore) -> None:
        self.store = store
        self.count = 0

    def publish_bytes(self, **kwargs):
        reference = self.store.publish_bytes(**kwargs)
        self.count += 1
        return reference


class CancelAfterFirstPublication(Invocation):
    def __init__(self, value: dict[str, Any], publisher: CountingPublisher) -> None:
        super().__init__(value)
        self.publisher = publisher

    def checkpoint(self) -> None:
        super().checkpoint()
        if self.publisher.count >= 1:
            raise RuntimeError("fixture cancellation after first publication")


def _publish_inputs(store: ContentAddressedArtifactStore):
    model = store.publish_bytes(
        kind="stl",
        media_type="model/stl",
        content=STL_FIXTURE.read_bytes(),
        generation="generation-1",
        suffix=".stl",
    )
    decal = store.publish_bytes(
        kind="decal-png",
        media_type="image/png",
        content=encode_rgba_png(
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
        ),
        generation="generation-1",
        suffix=".png",
    )
    return model, decal


def _request(model, decal) -> dict[str, Any]:
    return {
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
        "environment_illuminance_lux": 250.0,
        "environment_color_rgb": [0.95, 0.98, 1.0],
        "transparent_background": True,
        "decals": [
            {
                "artifact_id": decal.id,
                "artifact_sha256": decal.sha256,
                "component_index": 0,
                "origin_mm": [0.05, 0.05, 0.0],
                "u_axis_mm": [0.7, 0.0, 0.0],
                "v_axis_mm": [0.0, 0.7, 0.0],
                "opacity": 0.8,
            }
        ],
        "quality": "technical",
    }


def _read_mapping_artifact(store: ContentAddressedArtifactStore, mapping: dict[str, Any]) -> bytes:
    resolved = store.resolve(
        mapping["id"],
        expected_sha256=mapping["sha256"],
        generation=mapping["generation"],
    )
    return resolved.path.read_bytes()


def test_render_tool_publishes_valid_png_and_path_free_scene_provenance(tmp_path) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    model, decal = _publish_inputs(store)
    invocation = Invocation(_request(model, decal))
    resolver = ResolverWithPoisonedPath(store)

    raw = RenderService(resolver=resolver, publisher=store).handle(invocation)
    result = ToolResult.from_mapping(raw, render_descriptor(), generation="generation-1")

    assert result.output["backend"] == "cpu-technical"
    assert result.output["nonempty_pixel_count"] > 0
    assert invocation.checkpoints >= 4
    assert resolver.read_ids == [model.id, decal.id]
    png = _read_mapping_artifact(store, dict(result.artifacts[0]))
    image = decode_png(png)
    assert (image.width, image.height) == (96, 72)
    provenance_bytes = _read_mapping_artifact(store, dict(result.artifacts[1]))
    provenance = json.loads(provenance_bytes)
    assert provenance["renderer"] == {
        "backend": "cpu-technical",
        "deterministic": True,
        "network_assets": False,
        "version": "1.0.0",
    }
    assert "path" not in provenance_bytes.decode("utf-8").casefold()
    assert "/Users/" not in provenance_bytes.decode("utf-8")


def test_render_output_is_byte_identical_across_artifact_store_directories(tmp_path) -> None:
    pngs = []
    for name in ("one", "two"):
        store = ContentAddressedArtifactStore(tmp_path / name)
        model, decal = _publish_inputs(store)
        raw = RenderService(resolver=store, publisher=store).handle(
            Invocation(_request(model, decal))
        )
        pngs.append(_read_mapping_artifact(store, raw["artifacts"][0]))

    assert pngs[0] == pngs[1]


def test_render_tool_rejects_wrong_hash_before_reading_or_rendering(tmp_path) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    model, decal = _publish_inputs(store)
    request = _request(model, decal)
    request["components"][0]["artifact_sha256"] = "f" * 64

    with pytest.raises(ArtifactError, match="hash"):
        RenderService(resolver=store, publisher=store).handle(Invocation(request))


def test_render_cancellation_stops_before_a_second_publication(tmp_path) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    model, decal = _publish_inputs(store)
    publisher = CountingPublisher(store)
    invocation = CancelAfterFirstPublication(_request(model, decal), publisher)

    with pytest.raises(RuntimeError, match="cancellation after first publication"):
        RenderService(resolver=store, publisher=publisher).handle(invocation)

    assert publisher.count == 1


def test_render_descriptor_and_service_keep_photoreal_truthfully_unavailable(tmp_path) -> None:
    descriptor = render_descriptor()
    assert descriptor.tool_number == 38
    assert descriptor.tool_id == "render.scene"
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    model, decal = _publish_inputs(store)
    request = _request(model, decal)
    request["quality"] = "photoreal"

    with pytest.raises(RenderToolError, match="unavailable"):
        RenderService(resolver=store, publisher=store).handle(Invocation(request))
