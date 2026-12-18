from __future__ import annotations

import base64
from dataclasses import FrozenInstanceError
import errno
import json
import math
import os
from pathlib import Path
import struct
import tempfile
import traceback
import unittest
from unittest import mock

from cad_runner import gltf_verifier
from cad_runner.gltf_verifier import (
    GltfMeshMeasurements,
    GltfVerificationError,
    GltfVerificationResult,
    verify_gltf_mesh,
)


_POSITIONS = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNg"
    "YGD4DwABBAEAX+XDSwAAAABJRU5ErkJggg=="
)
_JPEG_1X1_BASELINE = (
    b"\xff\xd8"  # SOI
    b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    b"\xff\xdb\x00\x43\x00"
    + b"\x01" * 64
    + b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    b"\xff\xc4\x00\x26"
    b"\x00\x01"
    + b"\x00" * 15
    + b"\x00"
    b"\x10\x01"
    + b"\x00" * 15
    + b"\x00"
    b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00"
    b"\x3f"  # One zero-difference block followed by one EOB and fill bits.
    b"\xff\xd9"  # EOI
)


def _exception_graph(error: BaseException) -> list[BaseException]:
    pending = [error]
    result: list[BaseException] = []
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        result.append(current)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
    return result


def _clone(value: object) -> object:
    return json.loads(json.dumps(value))


def _pack_positions(positions: tuple[tuple[float, float, float], ...]) -> bytes:
    return struct.pack(
        f"<{len(positions) * 3}f",
        *(component for position in positions for component in position),
    )


def _indexed_fixture(
    *,
    positions: tuple[tuple[float, float, float], ...] = _POSITIONS,
    indices: tuple[int, ...] = (0, 1, 2),
    index_component_type: int = 5123,
    uri: str = "mesh.bin",
    include_mode: bool = True,
) -> tuple[dict[str, object], bytes]:
    position_bytes = _pack_positions(positions)
    index_format = {5121: "B", 5123: "H", 5125: "I"}[index_component_type]
    index_bytes = struct.pack(f"<{len(indices)}{index_format}", *indices)
    padding = b"\0" * (-(len(position_bytes) + len(index_bytes)) % 4)
    blob = position_bytes + index_bytes + padding
    position_minimum = [
        min(position[component] for position in positions) for component in range(3)
    ]
    position_maximum = [
        max(position[component] for position in positions) for component in range(3)
    ]
    primitive: dict[str, object] = {"attributes": {"POSITION": 0}, "indices": 1}
    if include_mode:
        primitive["mode"] = 4
    document: dict[str, object] = {
        "asset": {"version": "2.0"},
        "buffers": [{"uri": uri, "byteLength": len(blob)}],
        "bufferViews": [
            {
                "buffer": 0,
                "byteOffset": 0,
                "byteLength": len(position_bytes),
                "target": 34962,
            },
            {
                "buffer": 0,
                "byteOffset": len(position_bytes),
                "byteLength": len(index_bytes),
                "target": 34963,
            },
        ],
        "accessors": [
            {
                "bufferView": 0,
                "byteOffset": 0,
                "componentType": 5126,
                "count": len(positions),
                "type": "VEC3",
                "min": position_minimum,
                "max": position_maximum,
            },
            {
                "bufferView": 1,
                "byteOffset": 0,
                "componentType": index_component_type,
                "count": len(indices),
                "type": "SCALAR",
            },
        ],
        "meshes": [{"primitives": [primitive]}],
        "nodes": [{"mesh": 0}],
        "scenes": [{"nodes": [0]}],
        "scene": 0,
    }
    return document, blob


def _interleaved_position_normal_fixture() -> tuple[dict[str, object], bytes]:
    vertices = (
        (0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
        (1.0, 0.0, 0.0, 0.0, 0.0, 1.0),
        (0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
    )
    vertex_bytes = struct.pack(
        "<18f", *(component for vertex in vertices for component in vertex)
    )
    index_bytes = struct.pack("<3H", 0, 1, 2)
    blob = vertex_bytes + index_bytes + b"\0\0"
    document: dict[str, object] = {
        "asset": {"version": "2.0", "generator": "CadQuery"},
        "buffers": [{"uri": "mesh.bin", "byteLength": len(blob)}],
        "bufferViews": [
            {
                "buffer": 0,
                "byteOffset": 0,
                "byteLength": len(vertex_bytes),
                "byteStride": 24,
                "target": 34962,
            },
            {
                "buffer": 0,
                "byteOffset": len(vertex_bytes),
                "byteLength": len(index_bytes),
                "target": 34963,
            },
        ],
        "accessors": [
            {
                "bufferView": 0,
                "byteOffset": 0,
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
                "min": [0.0, 0.0, 0.0],
                "max": [1.0, 1.0, 0.0],
            },
            {
                "bufferView": 0,
                "byteOffset": 12,
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
            },
            {
                "bufferView": 1,
                "byteOffset": 0,
                "componentType": 5123,
                "count": 3,
                "type": "SCALAR",
            },
        ],
        "meshes": [
            {
                "name": "CadQuery Mesh",
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "NORMAL": 1},
                        "indices": 2,
                        "mode": 4,
                    }
                ],
            }
        ],
        "nodes": [{"mesh": 0}],
        "scenes": [{"nodes": [0]}],
        "scene": 0,
    }
    return document, blob


def _nonindexed_fixture(
    *,
    positions: tuple[tuple[float, float, float], ...] = _POSITIONS,
) -> tuple[dict[str, object], bytes]:
    document, _ = _indexed_fixture(positions=positions)
    primitive = document["meshes"][0]["primitives"][0]
    del primitive["indices"]
    document["accessors"] = document["accessors"][:1]
    document["bufferViews"] = document["bufferViews"][:1]
    blob = _pack_positions(positions)
    document["buffers"][0]["byteLength"] = len(blob)
    return document, blob


class GltfVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary_directory.cleanup)
        # Valid fixtures use a canonical root so platform-level aliases such as
        # macOS /var do not obscure the verifier's intentional ancestor policy.
        self.root = Path(self._temporary_directory.name).resolve(strict=True)
        self._case_number = 0

    def _write_case(
        self,
        document: object,
        *,
        blob: bytes | None = None,
        raw_json: str | bytes | None = None,
        resources: dict[str, bytes] | None = None,
        write_default_resource: bool = True,
    ) -> Path:
        self._case_number += 1
        case = self.root / f"case-{self._case_number}"
        case.mkdir()
        path = case / "model.gltf"
        if raw_json is None:
            path.write_text(
                json.dumps(document, allow_nan=True, separators=(",", ":")),
                encoding="utf-8",
            )
        elif isinstance(raw_json, bytes):
            path.write_bytes(raw_json)
        else:
            path.write_text(raw_json, encoding="utf-8")
        if blob is not None and write_default_resource:
            (case / "mesh.bin").write_bytes(blob)
        for name, content in (resources or {}).items():
            resource_path = case / name
            resource_path.parent.mkdir(parents=True, exist_ok=True)
            resource_path.write_bytes(content)
        return path

    def _assert_rejected(
        self,
        document: object,
        *,
        blob: bytes | None = None,
        raw_json: str | bytes | None = None,
        write_default_resource: bool = True,
    ) -> None:
        path = self._write_case(
            document,
            blob=blob,
            raw_json=raw_json,
            write_default_resource=write_default_resource,
        )
        with self.assertRaises(GltfVerificationError):
            verify_gltf_mesh(path)

    def _assert_private_path_is_unreachable(
        self,
        error: BaseException,
        private_root: Path,
    ) -> None:
        rendered = "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        forbidden = (str(private_root), private_root.name)
        for value in forbidden:
            self.assertNotIn(value, rendered)
        for exception in _exception_graph(error):
            for value in forbidden:
                self.assertNotIn(value, str(exception))
                self.assertTrue(
                    all(value not in str(argument) for argument in exception.args)
                )
                for attribute in ("filename", "filename2"):
                    self.assertNotIn(
                        value,
                        str(getattr(exception, attribute, None)),
                    )

    def _privatize_case(self, path: Path) -> tuple[Path, Path]:
        private_root = self.root / (
            f".raw_geometry-export-private-token-{self._case_number}"
        )
        path.parent.rename(private_root)
        return private_root / path.name, private_root

    def test_valid_44_byte_sidecar_has_exact_result_and_metadata(self) -> None:
        document, blob = _indexed_fixture()
        self.assertEqual(len(blob), 44)
        self.assertEqual(
            set(gltf_verifier.__all__),
            {
                "GltfMeshMeasurements",
                "GltfVerificationError",
                "GltfVerificationResult",
                "verify_gltf_mesh",
            },
        )

        result = verify_gltf_mesh(self._write_case(document, blob=blob))

        measurements = GltfMeshMeasurements(
            scene_count=1,
            node_count=1,
            reachable_mesh_count=1,
            primitive_count=1,
            triangle_count=1,
        )
        self.assertEqual(
            measurements.as_metadata(),
            {
                "scene_count": 1,
                "node_count": 1,
                "reachable_mesh_count": 1,
                "primitive_count": 1,
                "triangle_count": 1,
            },
        )
        self.assertEqual(
            result,
            GltfVerificationResult(
                local_resources=frozenset({"mesh.bin"}),
                measurements=measurements,
            ),
        )
        self.assertIsInstance(result.local_resources, frozenset)
        self.assertFalse(hasattr(measurements, "__dict__"))
        self.assertFalse(hasattr(result, "__dict__"))
        with self.assertRaises(FrozenInstanceError):
            measurements.scene_count = 2
        with self.assertRaises(FrozenInstanceError):
            result.measurements = measurements

    def test_data_uri_and_omitted_triangle_mode_are_valid(self) -> None:
        _, blob = _indexed_fixture()
        uri = "data:application/octet-stream;base64," + base64.b64encode(blob).decode(
            "ascii"
        )
        document, same_blob = _indexed_fixture(uri=uri, include_mode=False)
        self.assertEqual(same_blob, blob)

        result = verify_gltf_mesh(
            self._write_case(document, write_default_resource=False)
        )

        self.assertEqual(result.local_resources, frozenset())
        self.assertEqual(result.measurements.triangle_count, 1)

    def test_nonindexed_triangle_is_valid(self) -> None:
        document, blob = _nonindexed_fixture()

        result = verify_gltf_mesh(self._write_case(document, blob=blob))

        self.assertEqual(result.measurements.primitive_count, 1)
        self.assertEqual(result.measurements.triangle_count, 1)

    def test_cadquery_style_interleaved_positions_and_normals_are_valid(self) -> None:
        document, blob = _interleaved_position_normal_fixture()

        result = verify_gltf_mesh(self._write_case(document, blob=blob))

        self.assertEqual(result.local_resources, frozenset({"mesh.bin"}))
        self.assertEqual(result.measurements.triangle_count, 1)

    def test_all_unsigned_index_component_widths_are_valid(self) -> None:
        for component_type in (5121, 5123, 5125):
            document, blob = _indexed_fixture(
                index_component_type=component_type
            )
            with self.subTest(component_type=component_type):
                result = verify_gltf_mesh(self._write_case(document, blob=blob))
                self.assertEqual(result.measurements.triangle_count, 1)

    def test_nested_nodes_and_multiple_meshes_are_counted(self) -> None:
        document, blob = _indexed_fixture()
        second_mesh = _clone(document["meshes"][0])
        document["meshes"].append(second_mesh)
        document["nodes"] = [{"children": [1, 2]}, {"mesh": 0}, {"mesh": 1}]
        document["scenes"] = [{"nodes": [0]}]

        result = verify_gltf_mesh(self._write_case(document, blob=blob))

        self.assertEqual(
            result.measurements,
            GltfMeshMeasurements(1, 3, 2, 2, 2),
        )

    def test_absent_default_scene_verifies_all_disjoint_scenes(self) -> None:
        document, blob = _indexed_fixture()
        document["meshes"].append(_clone(document["meshes"][0]))
        document["nodes"] = [{"mesh": 0}, {"mesh": 1}]
        document["scenes"] = [{"nodes": [0]}, {"nodes": [1]}]
        del document["scene"]

        result = verify_gltf_mesh(self._write_case(document, blob=blob))

        self.assertEqual(
            result.measurements,
            GltfMeshMeasurements(2, 2, 2, 2, 2),
        )

    def test_local_image_uri_is_in_resource_closure(self) -> None:
        document, blob = _indexed_fixture()
        document["images"] = [{"uri": "texture.png"}]

        result = verify_gltf_mesh(
            self._write_case(
                document,
                blob=blob,
                resources={"texture.png": _PNG_1X1},
            )
        )

        self.assertEqual(result.local_resources, frozenset({"mesh.bin", "texture.png"}))

    def test_known_valid_baseline_jpeg_is_accepted_locally_and_as_data_uri(
        self,
    ) -> None:
        local_document, local_blob = _indexed_fixture()
        local_document["images"] = [
            {"uri": "texture.jpg", "mimeType": "image/jpeg"}
        ]

        local_result = verify_gltf_mesh(
            self._write_case(
                local_document,
                blob=local_blob,
                resources={"texture.jpg": _JPEG_1X1_BASELINE},
            )
        )

        self.assertEqual(
            local_result.local_resources,
            frozenset({"mesh.bin", "texture.jpg"}),
        )
        data_uri = "data:image/jpeg;base64," + base64.b64encode(
            _JPEG_1X1_BASELINE
        ).decode("ascii")
        embedded_document, embedded_blob = _indexed_fixture()
        embedded_document["images"] = [
            {"uri": data_uri, "mimeType": "image/jpeg"}
        ]

        embedded_result = verify_gltf_mesh(
            self._write_case(embedded_document, blob=embedded_blob)
        )

        self.assertEqual(
            embedded_result.local_resources,
            frozenset({"mesh.bin"}),
        )

    def test_jpeg_marker_work_cap_rejects_a_small_otherwise_valid_image(
        self,
    ) -> None:
        document, blob = _indexed_fixture()
        document["images"] = [
            {"uri": "texture.jpg", "mimeType": "image/jpeg"}
        ]
        path = self._write_case(
            document,
            blob=blob,
            resources={"texture.jpg": _JPEG_1X1_BASELINE},
        )

        with mock.patch.object(gltf_verifier, "_MAX_IMAGE_CHUNKS", 2):
            with self.assertRaises(GltfVerificationError):
                verify_gltf_mesh(path)

    def test_jpeg_entropy_events_share_the_marker_work_cap(self) -> None:
        with mock.patch.object(gltf_verifier, "_MAX_IMAGE_CHUNKS", 7):
            gltf_verifier._verify_jpeg(_JPEG_1X1_BASELINE, role="image")
            for event in (b"\xff\x00", b"\xff\xd0"):
                with self.subTest(event=event):
                    mutated = (
                        _JPEG_1X1_BASELINE[:-2]
                        + event
                        + _JPEG_1X1_BASELINE[-2:]
                    )
                    with self.assertRaisesRegex(
                        GltfVerificationError, "too many markers"
                    ):
                        gltf_verifier._verify_jpeg(mutated, role="image")

    def test_jpeg_marker_fill_has_a_fixed_boundary(self) -> None:
        filled_safely = (
            _JPEG_1X1_BASELINE[:2]
            + b"\xff" * 16
            + _JPEG_1X1_BASELINE[3:]
        )
        gltf_verifier._verify_jpeg(filled_safely, role="image")

        excessive_fill = (
            _JPEG_1X1_BASELINE[:2]
            + b"\xff" * 17
            + _JPEG_1X1_BASELINE[3:]
        )
        with self.assertRaisesRegex(
            GltfVerificationError, "marker fill exceeds"
        ):
            gltf_verifier._verify_jpeg(excessive_fill, role="image")

    def test_valid_embedded_image_requires_a_supported_mime_type(self) -> None:
        document, blob = _indexed_fixture()
        image_offset = len(blob)
        image_blob = blob + _PNG_1X1
        document["buffers"][0]["byteLength"] = len(image_blob)
        document["bufferViews"].append(
            {"buffer": 0, "byteOffset": image_offset, "byteLength": len(_PNG_1X1)}
        )
        document["images"] = [{"bufferView": 2, "mimeType": "image/png"}]
        result = verify_gltf_mesh(self._write_case(document, blob=image_blob))
        self.assertEqual(result.measurements.triangle_count, 1)

        for mime_type in (None, "text/plain", "image/gif"):
            invalid = _clone(document)
            invalid["images"][0].pop("mimeType", None)
            if mime_type is not None:
                invalid["images"][0]["mimeType"] = mime_type
            with self.subTest(mime_type=mime_type):
                self._assert_rejected(invalid, blob=image_blob)

    def test_explicit_null_images_collection_is_rejected(self) -> None:
        document, blob = _indexed_fixture()
        document["images"] = None

        self._assert_rejected(document, blob=blob)

    def test_local_images_require_supported_mime_and_matching_signature(self) -> None:
        cases = (
            ("unsupported-mime", "image/gif", _PNG_1X1),
            ("invalid-signature", "image/png", b"not a PNG payload"),
            ("truncated-png", "image/png", b"\x89PNG\r\n\x1a\n"),
        )
        for name, mime_type, image_payload in cases:
            document, blob = _indexed_fixture()
            document["images"] = [{"uri": "texture.png", "mimeType": mime_type}]
            path = self._write_case(
                document,
                blob=blob,
                resources={"texture.png": image_payload},
            )
            with self.subTest(name=name):
                with self.assertRaises(GltfVerificationError):
                    verify_gltf_mesh(path)

    def test_primary_gltf_file_cannot_alias_a_local_resource(self) -> None:
        document, blob = _indexed_fixture()
        document["images"] = [{"uri": "model.gltf"}]

        path = self._write_case(document, blob=blob)

        with self.assertRaisesRegex(
            GltfVerificationError,
            r"(?i:primary gltf|collid|gltf source|source gltf)",
        ):
            verify_gltf_mesh(path)

    def test_asset_only_empty_and_unreachable_geometry_are_rejected(self) -> None:
        self._assert_rejected({"asset": {"version": "2.0"}})

        document, blob = _indexed_fixture()
        document["meshes"][0]["primitives"] = []
        self._assert_rejected(document, blob=blob)

        document, blob = _indexed_fixture()
        document["scenes"] = [{"nodes": []}]
        self._assert_rejected(document, blob=blob)

    def test_bad_collections_and_indices_are_rejected(self) -> None:
        mutations = (
            ("nodes-not-array", lambda doc: doc.__setitem__("nodes", {})),
            ("accessors-not-array", lambda doc: doc.__setitem__("accessors", {})),
            ("scene-index", lambda doc: doc.__setitem__("scene", 1)),
            (
                "scene-node-index",
                lambda doc: doc["scenes"][0].__setitem__("nodes", [2]),
            ),
            ("mesh-index", lambda doc: doc["nodes"][0].__setitem__("mesh", 4)),
            (
                "accessor-index",
                lambda doc: doc["meshes"][0]["primitives"][0][
                    "attributes"
                ].__setitem__("POSITION", 9),
            ),
            (
                "buffer-view-index",
                lambda doc: doc["accessors"][0].__setitem__("bufferView", 9),
            ),
            (
                "buffer-index",
                lambda doc: doc["bufferViews"][0].__setitem__("buffer", 9),
            ),
        )
        for name, mutate in mutations:
            document, blob = _indexed_fixture()
            mutate(document)
            with self.subTest(name=name):
                self._assert_rejected(document, blob=blob)

    def test_cycles_and_multiple_parents_are_rejected(self) -> None:
        document, blob = _indexed_fixture()
        document["nodes"] = [{"mesh": 0, "children": [0]}]
        self._assert_rejected(document, blob=blob)

        document, blob = _indexed_fixture()
        document["nodes"] = [
            {"children": [2]},
            {"children": [2]},
            {"mesh": 0},
        ]
        document["scenes"] = [{"nodes": [0, 1]}]
        self._assert_rejected(document, blob=blob)

    def test_scene_cannot_repeat_a_descendant_as_a_root(self) -> None:
        document, blob = _indexed_fixture()
        document["nodes"] = [{"children": [1]}, {"mesh": 0}]
        document["scenes"] = [{"nodes": [0, 1]}]

        self._assert_rejected(document, blob=blob)

    def test_scene_traversal_work_cap_is_aggregate_across_scenes(self) -> None:
        document, blob = _indexed_fixture()
        document["nodes"] = [{"mesh": 0}, {"mesh": 0}]
        document["scenes"] = [{"nodes": [0]}, {"nodes": [1]}]
        del document["scene"]

        with mock.patch.object(gltf_verifier, "_MAX_SCENE_NODE_VISITS", 1):
            self._assert_rejected(document, blob=blob)

    def test_invalid_node_transforms_are_rejected(self) -> None:
        identity_matrix = [
            1.0,
            0.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            0.0,
            1.0,
            0.0,
            0.0,
            0.0,
            0.0,
            1.0,
        ]
        mutations = (
            ("translation-arity", {"translation": [0.0, 0.0]}),
            ("translation-numeric-string", {"translation": ["1.0", 0.0, 0.0]}),
            ("rotation-component", {"rotation": [0.0, 0.0, "bad", 1.0]}),
            ("zero-quaternion", {"rotation": [0.0, 0.0, 0.0, 0.0]}),
            ("scale-not-array", {"scale": "uniform"}),
            ("matrix-arity", {"matrix": identity_matrix[:-1]}),
            (
                "matrix-and-trs",
                {"matrix": identity_matrix, "translation": [0.0, 0.0, 0.0]},
            ),
            (
                "non-affine-matrix",
                {
                    "matrix": [
                        *identity_matrix[:3],
                        0.5,
                        *identity_matrix[4:],
                    ]
                },
            ),
            (
                "shear-matrix",
                {
                    "matrix": [
                        1.0,
                        0.0,
                        0.0,
                        0.0,
                        0.25,
                        1.0,
                        0.0,
                        0.0,
                        0.0,
                        0.0,
                        1.0,
                        0.0,
                        0.0,
                        0.0,
                        0.0,
                        1.0,
                    ]
                },
            ),
        )
        for name, fields in mutations:
            document, blob = _indexed_fixture()
            node = document["nodes"][0]
            self.assertIsInstance(node, dict)
            node.update(fields)
            with self.subTest(name=name):
                self._assert_rejected(document, blob=blob)

    def test_primitive_mode_and_position_contract_are_enforced(self) -> None:
        mutations = (
            (
                "lines",
                lambda doc: doc["meshes"][0]["primitives"][0].__setitem__(
                    "mode", 1
                ),
            ),
            (
                "missing-position",
                lambda doc: doc["meshes"][0]["primitives"][0].__setitem__(
                    "attributes", {}
                ),
            ),
            (
                "position-not-index",
                lambda doc: doc["meshes"][0]["primitives"][0][
                    "attributes"
                ].__setitem__("POSITION", "0"),
            ),
            (
                "position-not-vec3",
                lambda doc: doc["accessors"][0].__setitem__("type", "VEC2"),
            ),
            (
                "position-not-float",
                lambda doc: doc["accessors"][0].__setitem__("componentType", 5123),
            ),
            (
                "normalized-position",
                lambda doc: doc["accessors"][0].__setitem__("normalized", True),
            ),
        )
        for name, mutate in mutations:
            document, blob = _indexed_fixture()
            mutate(document)
            with self.subTest(name=name):
                self._assert_rejected(document, blob=blob)

    def test_zero_and_nondivisible_triangle_counts_are_rejected(self) -> None:
        document, blob = _indexed_fixture()
        document["accessors"][1]["count"] = 0
        self._assert_rejected(document, blob=blob)

        document, blob = _indexed_fixture(indices=(0, 1, 2, 0))
        self._assert_rejected(document, blob=blob)

        positions = _POSITIONS + ((0.0, 0.0, 1.0),)
        document, blob = _nonindexed_fixture(positions=positions)
        self._assert_rejected(document, blob=blob)

    def test_buffer_view_and_accessor_bounds_alignment_and_stride_are_enforced(
        self,
    ) -> None:
        mutations = (
            (
                "declared-buffer-size",
                lambda doc: doc["buffers"][0].__setitem__("byteLength", 45),
            ),
            (
                "view-bounds",
                lambda doc: doc["bufferViews"][0].__setitem__("byteLength", 35),
            ),
            (
                "view-alignment",
                lambda doc: doc["bufferViews"][0].__setitem__("byteOffset", 1),
            ),
            (
                "accessor-alignment",
                lambda doc: doc["accessors"][0].__setitem__("byteOffset", 2),
            ),
            (
                "short-stride",
                lambda doc: doc["bufferViews"][0].__setitem__("byteStride", 8),
            ),
            (
                "misaligned-stride",
                lambda doc: doc["bufferViews"][0].__setitem__("byteStride", 14),
            ),
            ("huge-count", lambda doc: doc["accessors"][0].__setitem__("count", 2**63)),
        )
        for name, mutate in mutations:
            document, blob = _indexed_fixture()
            mutate(document)
            with self.subTest(name=name):
                self._assert_rejected(document, blob=blob)

    def test_buffer_view_and_accessor_offsets_cannot_cancel_misalignment(
        self,
    ) -> None:
        document, blob = _indexed_fixture()
        shifted_blob = b"\0\0\0\0" + blob
        document["buffers"][0]["byteLength"] = len(shifted_blob)
        document["bufferViews"][0].update({"byteOffset": 2, "byteLength": 38})
        document["accessors"][0]["byteOffset"] = 2
        document["bufferViews"][1]["byteOffset"] += 4

        self._assert_rejected(document, blob=shifted_blob)

    def test_vertex_attributes_require_four_byte_alignment(self) -> None:
        document, blob = _indexed_fixture()
        attribute_bytes = b"\0\0" + struct.pack("<3H", 0, 1, 2)
        expanded_blob = blob + attribute_bytes
        document["buffers"][0]["byteLength"] = len(expanded_blob)
        document["bufferViews"].append(
            {
                "buffer": 0,
                "byteOffset": len(blob),
                "byteLength": len(attribute_bytes),
                "target": 34962,
            }
        )
        document["accessors"].append(
            {
                "bufferView": 2,
                "byteOffset": 2,
                "componentType": 5123,
                "count": 3,
                "type": "SCALAR",
            }
        )
        document["meshes"][0]["primitives"][0]["attributes"]["TEXCOORD_0"] = 2

        self._assert_rejected(document, blob=expanded_blob)

    def test_numeric_strings_in_accessor_bounds_are_rejected(self) -> None:
        document, blob = _indexed_fixture()
        document["accessors"][0]["min"] = ["0.0", 0.0, 0.0]

        self._assert_rejected(document, blob=blob)

    def test_position_bounds_are_required_and_must_match_payload(self) -> None:
        document, blob = _indexed_fixture()
        del document["accessors"][0]["min"]
        self._assert_rejected(document, blob=blob)

        document, blob = _indexed_fixture()
        document["accessors"][0]["max"] = [2.0, 1.0, 0.0]
        self._assert_rejected(document, blob=blob)

    def test_indices_must_be_scalar_unsigned_and_in_range(self) -> None:
        document, blob = _indexed_fixture(indices=(0, 1, 3))
        self._assert_rejected(document, blob=blob)

        for field, value in (("type", "VEC2"), ("componentType", 5126)):
            document, blob = _indexed_fixture()
            document["accessors"][1][field] = value
            with self.subTest(field=field):
                self._assert_rejected(document, blob=blob)

    def test_nonfinite_and_degenerate_positions_are_rejected(self) -> None:
        for name, positions in (
            ("nan", ((math.nan, 0.0, 0.0), _POSITIONS[1], _POSITIONS[2])),
            ("infinite", ((math.inf, 0.0, 0.0), _POSITIONS[1], _POSITIONS[2])),
            ("duplicate", (_POSITIONS[0], _POSITIONS[0], _POSITIONS[2])),
            ("collinear", ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0))),
        ):
            document, blob = _indexed_fixture(positions=positions)
            with self.subTest(name=name):
                self._assert_rejected(document, blob=blob)

    def test_sparse_and_compressed_geometry_are_rejected(self) -> None:
        document, blob = _indexed_fixture()
        document["accessors"][0]["sparse"] = {
            "count": 1,
            "indices": {"bufferView": 1, "componentType": 5123},
            "values": {"bufferView": 0},
        }
        self._assert_rejected(document, blob=blob)

        document, blob = _indexed_fixture()
        document["extensionsUsed"] = ["KHR_draco_mesh_compression"]
        document["meshes"][0]["primitives"][0]["extensions"] = {
            "KHR_draco_mesh_compression": {
                "bufferView": 0,
                "attributes": {"POSITION": 0},
            }
        }
        self._assert_rejected(document, blob=blob)

        document, blob = _indexed_fixture()
        document["extensionsUsed"] = ["EXT_meshopt_compression"]
        document["bufferViews"][0]["extensions"] = {
            "EXT_meshopt_compression": {
                "buffer": 0,
                "byteOffset": 0,
                "byteLength": 36,
                "byteStride": 12,
                "count": 3,
                "mode": "ATTRIBUTES",
                "filter": "NONE",
            }
        }
        self._assert_rejected(document, blob=blob)

    def test_unknown_required_extensions_are_rejected(self) -> None:
        document, blob = _indexed_fixture()
        document["extensionsUsed"] = ["VENDOR_required_geometry"]
        document["extensionsRequired"] = ["VENDOR_required_geometry"]

        self._assert_rejected(document, blob=blob)

    def test_unsafe_missing_and_malformed_resource_uris_are_rejected(self) -> None:
        for uri in (
            "../mesh.bin",
            "/tmp/mesh.bin",
            "https://example.invalid/mesh.bin",
            "file:///tmp/mesh.bin",
            "nested/mesh.bin",
            "nested\\mesh.bin",
            "nested%2fmesh.bin",
            "mesh%zz.bin",
            "a" * 1_025 + ".bin",
            "a" * 252 + ".bin",
        ):
            document, blob = _indexed_fixture(uri=uri)
            with self.subTest(uri=uri):
                path = self._write_case(
                    document,
                    blob=blob,
                    write_default_resource=False,
                )
                with self.assertRaisesRegex(
                    GltfVerificationError, "resource URI"
                ):
                    verify_gltf_mesh(path)

        document, blob = _indexed_fixture()
        self._assert_rejected(document, blob=blob, write_default_resource=False)

        for uri in (
            "data:application/octet-stream;base64,%%%",
            "data:application/octet-stream,not-base64",
        ):
            document, _ = _indexed_fixture(uri=uri)
            with self.subTest(uri=uri):
                self._assert_rejected(document, write_default_resource=False)

    def test_malformed_and_lone_surrogate_uris_raise_typed_errors(self) -> None:
        for name, uri in (
            ("malformed-authority", "http://["),
            ("lone-surrogate", "\ud800"),
        ):
            document, _ = _indexed_fixture(uri=uri)
            path = self._write_case(
                document,
                write_default_resource=False,
            )
            with self.subTest(name=name):
                with self.assertRaises(GltfVerificationError):
                    verify_gltf_mesh(path)

    def test_ancestor_open_failure_discards_private_path_context(self) -> None:
        document, blob = _indexed_fixture()
        path, private_root = self._privatize_case(
            self._write_case(document, blob=blob)
        )
        real_open = gltf_verifier.os.open

        def deny_private_ancestor(
            candidate: object, flags: int, *args: object, **kwargs: object
        ) -> int:
            if candidate == private_root.name:
                raise PermissionError(
                    errno.EACCES,
                    "private ancestor denied",
                    str(private_root),
                )
            return real_open(candidate, flags, *args, **kwargs)

        with mock.patch.object(
            gltf_verifier.os,
            "open",
            side_effect=deny_private_ancestor,
        ):
            with self.assertRaises(GltfVerificationError) as caught:
                verify_gltf_mesh(path)

        self.assertIsInstance(caught.exception.__cause__, PermissionError)
        self.assertEqual(caught.exception.__cause__.errno, errno.EACCES)
        self.assertIsNone(caught.exception.__cause__.filename)
        self.assertIsNone(caught.exception.__context__)
        self.assertIsNone(caught.exception.__cause__.__context__)
        self._assert_private_path_is_unreachable(caught.exception, private_root)

    def test_resource_stat_failure_discards_private_path_context(self) -> None:
        document, blob = _indexed_fixture()
        path, private_root = self._privatize_case(
            self._write_case(document, blob=blob)
        )
        real_stat = gltf_verifier.os.stat

        def deny_resource_stat(
            candidate: object, *args: object, **kwargs: object
        ) -> os.stat_result:
            if candidate == "mesh.bin":
                raise PermissionError(
                    errno.EACCES,
                    "resource stat denied",
                    str(private_root / "mesh.bin"),
                )
            return real_stat(candidate, *args, **kwargs)

        with mock.patch.object(
            gltf_verifier.os,
            "stat",
            side_effect=deny_resource_stat,
        ):
            with self.assertRaises(GltfVerificationError) as caught:
                verify_gltf_mesh(path)

        self.assertIn("mesh.bin", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, PermissionError)
        self.assertEqual(caught.exception.__cause__.errno, errno.EACCES)
        self.assertIsNone(caught.exception.__cause__.filename)
        self.assertIsNone(caught.exception.__context__)
        self.assertIsNone(caught.exception.__cause__.__context__)
        self._assert_private_path_is_unreachable(caught.exception, private_root)

    def test_resource_read_failure_discards_private_path_context(self) -> None:
        document, blob = _indexed_fixture()
        path, private_root = self._privatize_case(
            self._write_case(document, blob=blob)
        )
        real_open = gltf_verifier.os.open
        real_read = gltf_verifier.os.read
        resource_descriptors: set[int] = set()

        def track_resource_open(
            candidate: object, flags: int, *args: object, **kwargs: object
        ) -> int:
            descriptor = real_open(candidate, flags, *args, **kwargs)
            if candidate == "mesh.bin":
                resource_descriptors.add(descriptor)
            return descriptor

        def deny_resource_read(descriptor: int, size: int) -> bytes:
            if descriptor in resource_descriptors:
                raise OSError(
                    errno.EIO,
                    "resource read denied",
                    str(private_root / "mesh.bin"),
                )
            return real_read(descriptor, size)

        with mock.patch.object(
            gltf_verifier.os,
            "open",
            side_effect=track_resource_open,
        ), mock.patch.object(
            gltf_verifier.os,
            "read",
            side_effect=deny_resource_read,
        ):
            with self.assertRaises(GltfVerificationError) as caught:
                verify_gltf_mesh(path)

        self.assertIn("mesh.bin", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, OSError)
        self.assertEqual(caught.exception.__cause__.errno, errno.EIO)
        self.assertIsNone(caught.exception.__cause__.filename)
        self.assertIsNone(caught.exception.__context__)
        self.assertIsNone(caught.exception.__cause__.__context__)
        self._assert_private_path_is_unreachable(caught.exception, private_root)

    def test_symlinked_input_and_resource_are_rejected(self) -> None:
        document, blob = _indexed_fixture()
        target = self._write_case(document, blob=blob)
        link = target.parent / "linked.gltf"
        link.symlink_to(target.name)
        with self.assertRaises(GltfVerificationError):
            verify_gltf_mesh(link)

        document, blob = _indexed_fixture()
        path = self._write_case(
            document,
            write_default_resource=False,
            resources={"actual.bin": blob},
        )
        (path.parent / "mesh.bin").symlink_to("actual.bin")
        with self.assertRaises(GltfVerificationError):
            verify_gltf_mesh(path)

    def test_symlinked_parent_directory_is_rejected(self) -> None:
        document, blob = _indexed_fixture()
        target = self._write_case(document, blob=blob)
        linked_parent = self.root / "linked-parent"
        linked_parent.symlink_to(target.parent, target_is_directory=True)

        with self.assertRaises(GltfVerificationError):
            verify_gltf_mesh(linked_parent / target.name)

    def test_hard_linked_inputs_and_resources_are_rejected(self) -> None:
        document, blob = _indexed_fixture()
        path = self._write_case(document, blob=blob)
        os.link(path, path.parent / "model-alias.gltf")
        with self.assertRaises(GltfVerificationError):
            verify_gltf_mesh(path)

        document, blob = _indexed_fixture()
        path = self._write_case(document, blob=blob)
        os.link(path.parent / "mesh.bin", self.root / "external-mesh-alias.bin")
        with self.assertRaises(GltfVerificationError):
            verify_gltf_mesh(path)

    def test_original_directory_binding_is_rechecked_before_return(self) -> None:
        document, blob = _indexed_fixture()
        path = self._write_case(document, blob=blob)
        original_verifier = gltf_verifier._verify_stable_bundle

        def replace_directory(*args: object, **kwargs: object) -> None:
            original_verifier(*args, **kwargs)
            displaced = path.parent.with_name(path.parent.name + "-displaced")
            path.parent.rename(displaced)
            path.parent.mkdir()

        with mock.patch.object(
            gltf_verifier,
            "_verify_stable_bundle",
            side_effect=replace_directory,
        ):
            with self.assertRaisesRegex(
                GltfVerificationError, "path binding changed"
            ):
                verify_gltf_mesh(path)

    def test_empty_malformed_duplicate_and_nonfinite_json_are_rejected(self) -> None:
        self._assert_rejected({}, raw_json=b"")
        self._assert_rejected({}, raw_json="{")

        document, blob = _indexed_fixture()
        raw = json.dumps(document, separators=(",", ":"))
        duplicate = raw.replace('"scene":0', '"scene":0,"scene":0', 1)
        self._assert_rejected(document, blob=blob, raw_json=duplicate)

        nonfinite = raw.replace('"byteLength":44', '"byteLength":NaN', 1)
        self._assert_rejected(document, blob=blob, raw_json=nonfinite)

    def test_json_numeric_overflow_is_rejected_globally(self) -> None:
        document, blob = _indexed_fixture()
        document["asset"]["extras"] = {"overflow": 1.0}
        raw = json.dumps(document, separators=(",", ":"))
        marker = '"overflow":1.0'
        self.assertIn(marker, raw)
        overflow = raw.replace(marker, '"overflow":1e400', 1)
        self._assert_rejected(document, blob=blob, raw_json=overflow)

    def test_truncated_sidecar_and_nonregular_inputs_are_rejected(self) -> None:
        document, blob = _indexed_fixture()
        self._assert_rejected(document, blob=blob[:-1])

        with self.assertRaises(GltfVerificationError):
            verify_gltf_mesh(self.root)

        if not hasattr(os, "mkfifo"):
            self.skipTest("FIFO creation is unavailable")
        fifo = self.root / "model.gltf"
        os.mkfifo(fifo)
        # The verifier must open FIFOs with O_NONBLOCK and reject them immediately.
        with self.assertRaises(GltfVerificationError):
            verify_gltf_mesh(fifo)


if __name__ == "__main__":
    unittest.main()
