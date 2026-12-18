from __future__ import annotations

import base64
import errno
import hashlib
import json
import math
import stat
import struct
import traceback
import types
from pathlib import Path

import pytest

import cad_runner.topology_exporter as topology_exporter
from cad_runner.gltf_verifier import GltfVerificationError
from cad_runner.stl_verifier import StlVerificationError
from cad_runner.topology_exporter import (
    ExportIntegrityError,
    ExportRollbackError,
    ExportWriteError,
    GeometryExportError,
    MeshSettings,
    MetadataRollbackError,
    MetadataWriteError,
    ShapeMeasurements,
    ShapeValidationError,
    export_geometry,
    export_geometry_bundle,
    sha256_file,
    validate_shape,
)


class _Vector:
    def __init__(self, x: float, y: float, z: float) -> None:
        self._values = (x, y, z)

    def toTuple(self) -> tuple[float, float, float]:
        return self._values


class _BoundingBox:
    def __init__(self, side: float) -> None:
        self.xmin = self.ymin = self.zmin = 0.0
        self.xmax = self.ymax = self.zmax = side
        self.xlen = self.ylen = self.zlen = side
        self.DiagonalLength = math.sqrt(3.0) * side


class _Shape:
    def __init__(
        self,
        side: float = 10.0,
        *,
        valid: bool = True,
        volume: float | None = None,
        face_count: int = 6,
    ) -> None:
        self.side = side
        self.valid = valid
        self.volume = side**3 if volume is None else volume
        self.face_count = face_count
        self.wrapped = self

    def isValid(self) -> bool:
        return self.valid

    def IsNull(self) -> bool:
        return False

    def Volume(self) -> float:
        return self.volume

    def Faces(self) -> list[object]:
        return [object() for _ in range(self.face_count)]

    def Solids(self) -> list[_Shape]:
        return [self]

    def BoundingBox(self) -> _BoundingBox:
        return _BoundingBox(self.side)

    def Center(self) -> _Vector:
        half = self.side / 2.0
        return _Vector(half, half, half)

    def ShapeType(self) -> str:
        return "Solid"


class _TranslatedShape(_Shape):
    def __init__(self, side: float, offset: float) -> None:
        super().__init__(side)
        self.offset = offset

    def BoundingBox(self) -> _BoundingBox:
        box = _BoundingBox(self.side)
        box.xmin = box.ymin = box.zmin = self.offset
        maximum = self.offset + self.side
        box.xmax = box.ymax = box.zmax = maximum
        return box

    def Center(self) -> _Vector:
        center = self.offset + self.side / 2.0
        return _Vector(center, center, center)


class _Face(_Shape):
    def Solids(self) -> list[_Shape]:
        return []

    def ShapeType(self) -> str:
        return "Face"


class _Compound(_Shape):
    def __init__(self, solids: list[_Shape]) -> None:
        self.solids = solids
        super().__init__(
            max(solid.side for solid in solids),
            volume=sum(solid.Volume() for solid in solids),
            face_count=sum(len(solid.Faces()) for solid in solids),
            valid=all(solid.isValid() for solid in solids),
        )

    @classmethod
    def makeCompound(cls, solids: list[_Shape]) -> _Compound:
        return cls(list(solids))

    def Solids(self) -> list[_Shape]:
        return self.solids


class _Workplane:
    def __init__(self, values: list[_Shape] | None = None, *, obj=None) -> None:
        self.objects = list(values if values is not None else [obj])

    def val(self):
        return self.objects[0]

    def vals(self) -> list[_Shape]:
        return list(self.objects)

    def solids(self) -> _Workplane:
        solids = []
        for value in self.objects:
            solids.extend(value.Solids())
        return _Workplane(solids)


def _ascii_cube_stl(volume_mm3: float, *, open_mesh: bool = False) -> bytes:
    side = float(volume_mm3) ** (1.0 / 3.0)
    low = 0.0
    high = side
    v000 = (low, low, low)
    v100 = (high, low, low)
    v110 = (high, high, low)
    v010 = (low, high, low)
    v001 = (low, low, high)
    v101 = (high, low, high)
    v111 = (high, high, high)
    v011 = (low, high, high)
    triangles = [
        ((0, 0, -1), v000, v110, v100),
        ((0, 0, -1), v000, v010, v110),
        ((0, 0, 1), v001, v101, v111),
        ((0, 0, 1), v001, v111, v011),
        ((0, -1, 0), v000, v100, v101),
        ((0, -1, 0), v000, v101, v001),
        ((0, 1, 0), v010, v011, v111),
        ((0, 1, 0), v010, v111, v110),
        ((-1, 0, 0), v000, v001, v011),
        ((-1, 0, 0), v000, v011, v010),
        ((1, 0, 0), v100, v110, v111),
        ((1, 0, 0), v100, v111, v101),
    ]
    if open_mesh:
        triangles = triangles[:-1]

    lines = ["solid lattice"]
    for normal, first, second, third in triangles:
        lines.append("  facet normal " + " ".join(map(str, normal)))
        lines.append("    outer loop")
        for vertex in (first, second, third):
            coordinates = " ".join(format(value, ".17g") for value in vertex)
            lines.append(f"      vertex {coordinates}")
        lines.extend(("    endloop", "  endfacet"))
    lines.extend(("endsolid lattice", ""))
    return "\n".join(lines).encode("ascii")


def _indexed_triangle_gltf_payload() -> bytes:
    positions = (
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
    )
    return struct.pack("<9f3H", *positions, 0, 1, 2) + b"\0\0"


def _indexed_triangle_gltf_document(
    buffer_uri: str,
    *,
    byte_length: int,
    malformed_structure: bool = False,
) -> dict[str, object]:
    primitive_mode = 1 if malformed_structure else 4
    return {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": byte_length, "uri": buffer_uri}],
        "bufferViews": [
            {
                "buffer": 0,
                "byteOffset": 0,
                "byteLength": 36,
                "target": 34962,
            },
            {
                "buffer": 0,
                "byteOffset": 36,
                "byteLength": 6,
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
                "bufferView": 1,
                "byteOffset": 0,
                "componentType": 5123,
                "count": 3,
                "type": "SCALAR",
            },
        ],
        "meshes": [
            {
                "primitives": [
                    {
                        "attributes": {"POSITION": 0},
                        "indices": 1,
                        "mode": primitive_mode,
                    }
                ]
            }
        ],
        "nodes": [{"mesh": 0}],
        "scenes": [{"nodes": [0]}],
        "scene": 0,
    }


def _fake_cadquery(
    *,
    fail_suffix: str | None = None,
    missing_suffix: str | None = None,
    empty_suffix: str | None = None,
    poison_metadata: bool = False,
    gltf_mode: str = "sidecar",
    stl_mode: str = "closed-cube",
    stl_volume_multiplier: float = 1.0,
):
    module = types.SimpleNamespace()
    module.Shape = _Shape
    module.Solid = _Shape
    module.Compound = _Compound
    module.Workplane = _Workplane
    module.calls = []
    module._last_step_value = None

    def write_export(value, raw_path, **kwargs) -> None:
        path = Path(raw_path)
        module.calls.append({"path": path, "value": value, "kwargs": kwargs})
        suffix = path.suffix.lower()
        if suffix == fail_suffix:
            raise PermissionError(
                errno.EACCES,
                f"cannot write {suffix}",
                str(path),
            )
        if suffix == missing_suffix:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        if suffix == empty_suffix:
            path.write_bytes(b"")
            return
        if suffix == ".step":
            module._last_step_value = value
            path.write_bytes(b"ISO-10303-21;\nFAKE-STEP\nEND-ISO-10303-21;\n")
        elif suffix == ".stl":
            path.write_bytes(
                _ascii_cube_stl(
                    value.Volume() * stl_volume_multiplier,
                    open_mesh=stl_mode == "open",
                )
            )
        elif suffix in {".gltf", ".glb"}:
            sidecar = path.with_suffix(".bin")
            triangle_payload = _indexed_triangle_gltf_payload()
            assert len(triangle_payload) == 44
            data_uri = "data:application/octet-stream;base64," + base64.b64encode(
                triangle_payload
            ).decode("ascii")
            buffer_uri = {
                "sidecar": sidecar.name,
                "missing-sidecar": sidecar.name,
                "traversal-uri": "../outside.bin",
                "absolute-uri": "/tmp/outside.bin",
                "remote-uri": "https://example.invalid/raw_geometry.bin",
                "data-uri": data_uri,
                "local-byte-length-short": sidecar.name,
                "local-byte-length-long": sidecar.name,
                "data-byte-length-mismatch": data_uri,
                "malformed-data-uri": (
                    "data:application/octet-stream;base64,not-valid-base64!"
                ),
                "extra-sidecar": sidecar.name,
                "malformed-structure": sidecar.name,
            }[gltf_mode]
            if gltf_mode in {
                "sidecar",
                "extra-sidecar",
                "local-byte-length-short",
                "local-byte-length-long",
                "malformed-structure",
            }:
                sidecar.write_bytes(triangle_payload)
            if gltf_mode == "extra-sidecar":
                path.with_name("undeclared.bin").write_bytes(b"not-in-manifest")
            byte_length = {
                "local-byte-length-short": 43,
                "local-byte-length-long": 45,
                "data-byte-length-mismatch": 43,
            }.get(gltf_mode, len(triangle_payload))
            path.write_text(
                json.dumps(
                    _indexed_triangle_gltf_document(
                        buffer_uri,
                        byte_length=byte_length,
                        malformed_structure=gltf_mode == "malformed-structure",
                    )
                ),
                encoding="utf-8",
            )
            if poison_metadata:
                (path.parent / "compilation_metadata.json").mkdir()
        else:
            path.write_bytes(b"fake-export")

    def export(value, path, *args, **kwargs) -> None:
        write_export(value, path, **kwargs)

    def export_shape(value, export_type, path, *args, **kwargs) -> None:
        if args:
            kwargs.setdefault("tolerance", args[0])
        if len(args) > 1:
            kwargs.setdefault("angularTolerance", args[1])
        write_export(value, path, exportType=export_type, **kwargs)

    module.exporters = types.SimpleNamespace(
        export=export,
        exportShape=export_shape,
        ExportTypes=types.SimpleNamespace(STEP="STEP", STL="STL", GLTF="GLTF"),
    )

    class Assembly:
        def __init__(self) -> None:
            self.values = []

        def add(self, value, **_kwargs) -> None:
            self.values.append(value)

        def save(self, path, *args, **kwargs) -> None:
            value = self.values[0] if len(self.values) == 1 else _Compound(self.values)
            write_export(value, path, **kwargs)

    module.Assembly = Assembly

    def import_step(_path):
        value = module._last_step_value
        if isinstance(value, _Workplane):
            solids = value.vals()
        elif isinstance(value, _Compound):
            solids = value.Solids()
        else:
            solids = [value]
        return _Workplane(solids)

    module.importers = types.SimpleNamespace(importStep=import_step)
    return module


def _mesh_calls(cq_module) -> list[dict]:
    return [
        call
        for call in cq_module.calls
        if call["path"].suffix.lower() in {".stl", ".gltf", ".glb"}
    ]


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


def _assert_exception_graph_redacts(
    error: BaseException,
    *forbidden_values: object,
) -> None:
    forbidden = tuple(str(value) for value in forbidden_values)
    rendered = "".join(
        traceback.format_exception(type(error), error, error.__traceback__)
    )
    for value in forbidden:
        assert value not in rendered
    for exception in _exception_graph(error):
        for value in forbidden:
            assert value not in str(exception)
            assert all(value not in str(argument) for argument in exception.args)
            assert value not in str(getattr(exception, "filename", None))
            assert value not in str(getattr(exception, "filename2", None))


def _assert_sanitized_os_cause(
    error: BaseException,
    expected_type: type[OSError],
    expected_errno: int,
) -> None:
    assert isinstance(error.__cause__, expected_type)
    assert error.__cause__.errno == expected_errno
    assert error.__cause__.filename is None
    assert error.__cause__.filename2 is None
    assert error.__context__ is None
    assert error.__cause__.__context__ is None


def test_public_error_taxonomy_and_alias() -> None:
    for error_type in (
        ShapeValidationError,
        ExportWriteError,
        ExportIntegrityError,
        ExportRollbackError,
        MetadataWriteError,
        MetadataRollbackError,
    ):
        assert issubclass(error_type, GeometryExportError)
    assert export_geometry is export_geometry_bundle


@pytest.mark.parametrize(
    "shape",
    [
        _Shape(valid=False),
        _Shape(volume=0.0),
        _Shape(volume=float("nan")),
        _Shape(face_count=0),
    ],
    ids=["invalid-topology", "zero-volume", "nan-volume", "no-faces"],
)
def test_invalid_shape_fails_before_any_export(tmp_path: Path, shape: _Shape) -> None:
    cq = _fake_cadquery()

    with pytest.raises(ShapeValidationError):
        export_geometry_bundle(shape, tmp_path, cq_module=cq)

    assert cq.calls == []
    assert list(tmp_path.iterdir()) == []


def test_workplane_rejects_any_candidate_that_contributes_no_solids(
    tmp_path: Path,
) -> None:
    cq = _fake_cadquery()
    workplane = _Workplane([_Shape(), _Face()])

    with pytest.raises(
        ShapeValidationError, match="contributes no solid bodies"
    ):
        export_geometry_bundle(workplane, tmp_path, cq_module=cq)

    assert cq.calls == []
    assert list(tmp_path.iterdir()) == []


def test_sha256_file_hashes_exact_bytes(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.bin"
    artifact.write_bytes(b"abc")

    assert sha256_file(artifact) == hashlib.sha256(b"abc").hexdigest()
    assert sha256_file(artifact) == (
        "ba7816bf8f01cfea414140de5dae2223"
        "b00361a396177a9cb410ff61f20015ad"
    )


def test_valid_bundle_hashes_all_outputs_and_serializes_exact_metadata(
    tmp_path: Path,
) -> None:
    cq = _fake_cadquery()

    metadata = export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    expected = {
        "raw_geometry.step",
        "raw_geometry.stl",
        "raw_geometry.gltf",
        "raw_geometry.bin",
    }
    assert set(metadata["artifacts"]) == expected
    for relative_name in expected:
        path = tmp_path / relative_name
        record = metadata["artifacts"][relative_name]
        assert path.is_file() and path.stat().st_size > 0
        assert record["sha256"] == sha256_file(path)
        assert record["size_bytes"] == path.stat().st_size
    serialized = json.loads(
        (tmp_path / "compilation_metadata.json").read_text(encoding="utf-8")
    )
    assert serialized == metadata
    assert metadata["units"] == {
        "angle": "rad",
        "length": "mm",
        "volume": "mm3",
    }
    assert metadata["checks"] == [
        {"code": "artifact_manifest_integrity", "status": "passed"},
        {"code": "gltf_mesh_integrity", "status": "passed"},
        {"code": "shape_sanity", "status": "passed"},
        {"code": "step_reimport", "status": "passed"},
        {"code": "stl_mesh_integrity", "status": "passed"},
    ]
    assert metadata["mesh"]["gltf_verification"] == {
        "scene_count": 1,
        "node_count": 1,
        "reachable_mesh_count": 1,
        "primitive_count": 1,
        "triangle_count": 1,
    }
    assert metadata["mesh"]["stl_verification"]["format"] == "ascii"
    assert metadata["mesh"]["stl_verification"]["triangle_count"] == 12
    assert metadata["mesh"]["stl_verification"]["manifold_edge_count"] == 18
    assert metadata["mesh"]["stl_verification"]["volume_mm3"] == pytest.approx(
        1000.0
    )
    assert metadata["mesh"]["stl_verification"][
        "volume_delta_fraction"
    ] == pytest.approx(0.0, abs=1.0e-12)
    assert metadata["mesh"]["stl_verification"][
        "maximum_allowed_volume_delta_fraction"
    ] == pytest.approx(0.05)
    assert metadata["step_reimport_verified"] is True
    assert metadata["shape"]["volume_mm3"] == pytest.approx(1000.0)


def test_metadata_is_stage_independent_and_byte_deterministic(
    tmp_path: Path,
) -> None:
    first_stage = tmp_path / "first-stage"
    second_stage = tmp_path / "second-stage"
    first_stage.mkdir()
    second_stage.mkdir()

    first_metadata = export_geometry_bundle(
        _Shape(), first_stage, cq_module=_fake_cadquery()
    )
    second_metadata = export_geometry_bundle(
        _Shape(), second_stage, cq_module=_fake_cadquery()
    )
    first_serialized = (first_stage / "compilation_metadata.json").read_bytes()
    second_serialized = (second_stage / "compilation_metadata.json").read_bytes()

    assert first_metadata == second_metadata
    assert first_serialized == second_serialized
    for absolute_stage in (first_stage.resolve(), second_stage.resolve()):
        encoded_stage = str(absolute_stage).encode("utf-8")
        assert encoded_stage not in first_serialized
        assert encoded_stage not in second_serialized


def test_successful_bundle_seals_artifacts_and_metadata_read_only(
    tmp_path: Path,
) -> None:
    cq = _fake_cadquery()

    metadata = export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    published_names = set(metadata["artifacts"]) | {"compilation_metadata.json"}
    for name in published_names:
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o444


def test_metadata_link_permission_failure_is_typed_and_cleans_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cq = _fake_cadquery()
    real_link = topology_exporter.os.link

    def fail_metadata_link(source, destination, *args, **kwargs):
        if Path(destination).name == "compilation_metadata.json":
            raise PermissionError("metadata link denied")
        return real_link(source, destination, *args, **kwargs)

    monkeypatch.setattr(topology_exporter.os, "link", fail_metadata_link)

    with pytest.raises(MetadataWriteError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert isinstance(error.value.__cause__, PermissionError)
    assert list(tmp_path.iterdir()) == []


def test_noncanonical_stem_fails_before_export_calls(tmp_path: Path) -> None:
    cq = _fake_cadquery()

    with pytest.raises(ExportIntegrityError):
        export_geometry_bundle(_Shape(), tmp_path, stem="other", cq_module=cq)

    assert cq.calls == []
    assert list(tmp_path.iterdir()) == []


def test_explicit_mesh_settings_reach_stl_and_gltf(tmp_path: Path) -> None:
    cq = _fake_cadquery()
    settings = MeshSettings(
        linear_tolerance_mm=0.0125,
        angular_tolerance_rad=0.03125,
    )

    metadata = export_geometry_bundle(
        _Shape(), tmp_path, mesh_settings=settings, cq_module=cq
    )

    assert len(_mesh_calls(cq)) == 2
    for call in _mesh_calls(cq):
        assert call["kwargs"]["tolerance"] == pytest.approx(0.0125)
        assert call["kwargs"]["angularTolerance"] == pytest.approx(0.03125)
    assert metadata["mesh"]["linear_tolerance_mm"] == pytest.approx(0.0125)
    assert metadata["mesh"]["angular_tolerance_rad"] == pytest.approx(0.03125)
    assert metadata["mesh"]["linear_tolerance_auto_scaled"] is False
    assert metadata["mesh"]["linear_tolerance_policy"] == "explicit"
    assert metadata["mesh"]["linear_tolerance_scale"] is None
    assert metadata["mesh"]["linear_tolerance_floor_mm"] is None


@pytest.mark.parametrize(
    ("side_mm", "expected_volume_mm3", "expected_tolerance_mm"),
    [
        (1.0e-4, 1.0e-12, 1.0e-7),
        (
            1.0e-3 / math.sqrt(3.0),
            (1.0e-3 / math.sqrt(3.0)) ** 3,
            1.0e-7,
        ),
        (
            2.0e-3 / math.sqrt(3.0),
            (2.0e-3 / math.sqrt(3.0)) ** 3,
            2.0e-7,
        ),
        (0.001, 1.0e-9, math.sqrt(3.0) * 0.001e-4),
        (1.0, 1.0, math.sqrt(3.0) * 1.0e-4),
        (10.0, 1000.0, math.sqrt(3.0) * 10.0e-4),
        (25.4, 16387.064, math.sqrt(3.0) * 25.4e-4),
        (100.0, 1_000_000.0, math.sqrt(3.0) * 100.0e-4),
        (
            1_000_000.0,
            1.0e18,
            math.sqrt(3.0) * 1_000_000.0e-4,
        ),
    ],
)
def test_volume_and_scale_aware_mesh_tolerance(
    tmp_path: Path,
    side_mm: float,
    expected_volume_mm3: float,
    expected_tolerance_mm: float,
) -> None:
    cq = _fake_cadquery()
    shape = _Shape(side_mm)

    measurements = validate_shape(shape, cq_module=cq)
    metadata = export_geometry_bundle(shape, tmp_path, cq_module=cq)

    assert isinstance(measurements, ShapeMeasurements)
    assert measurements.volume_mm3 == pytest.approx(
        expected_volume_mm3, rel=1.0e-12, abs=0.0
    )
    assert measurements.bounding_box_diagonal_mm == pytest.approx(
        math.sqrt(3.0) * side_mm
    )
    assert metadata["shape"]["volume_mm3"] == pytest.approx(expected_volume_mm3)
    assert metadata["mesh"]["linear_tolerance_mm"] == pytest.approx(
        expected_tolerance_mm
    )
    assert metadata["mesh"]["linear_tolerance_auto_scaled"] is True
    assert (
        metadata["mesh"]["linear_tolerance_policy"]
        == "bbox_diagonal_relative_v2"
    )
    assert metadata["mesh"]["linear_tolerance_scale"] == pytest.approx(1.0e-4)
    assert metadata["mesh"]["linear_tolerance_floor_mm"] == pytest.approx(
        1.0e-7
    )
    assert metadata["mesh"]["angular_tolerance_rad"] == pytest.approx(0.05)
    assert len(_mesh_calls(cq)) == 2
    for call in _mesh_calls(cq):
        assert call["kwargs"]["tolerance"] == pytest.approx(
            expected_tolerance_mm
        )
        assert call["kwargs"]["angularTolerance"] == pytest.approx(0.05)


def test_workplane_preserves_all_solids(tmp_path: Path) -> None:
    cq = _fake_cadquery()
    workplane = _Workplane([_Shape(1.0), _Shape(2.0)])

    measurements = validate_shape(workplane, cq_module=cq)
    metadata = export_geometry_bundle(workplane, tmp_path, cq_module=cq)

    assert measurements.solid_count == 2
    assert measurements.volume_mm3 == pytest.approx(9.0)
    assert metadata["shape"]["solid_count"] == 2
    assert metadata["shape"]["volume_mm3"] == pytest.approx(9.0)


def test_tiny_step_volume_change_is_not_hidden_by_absolute_tolerance(
    tmp_path: Path,
) -> None:
    cq = _fake_cadquery()
    cq.importers.importStep = lambda _path: _Workplane(
        [_Shape(0.001, volume=2.0e-9)]
    )

    with pytest.raises(
        ExportIntegrityError, match="STEP re-import changed geometry"
    ):
        export_geometry_bundle(_Shape(0.001), tmp_path, cq_module=cq)

    assert list(tmp_path.iterdir()) == []


def test_step_reimport_face_count_change_is_rejected_and_cleans_stage(
    tmp_path: Path,
) -> None:
    cq = _fake_cadquery()
    cq.importers.importStep = lambda _path: _Workplane(
        [_Shape(10.0, face_count=7)]
    )

    with pytest.raises(
        ExportIntegrityError, match="STEP re-import changed geometry"
    ) as error:
        export_geometry_bundle(_Shape(10.0), tmp_path, cq_module=cq)

    diagnostic = str(error.value)
    assert (
        "expected(solid_count=1, face_count=6, volume_mm3=1000)"
        in diagnostic
    )
    assert (
        "actual(solid_count=1, face_count=7, volume_mm3=1000)"
        in diagnostic
    )
    assert str(tmp_path) not in diagnostic
    assert list(tmp_path.iterdir()) == []


def test_step_reimport_spatial_change_reports_every_compared_measurement(
    tmp_path: Path,
) -> None:
    cq = _fake_cadquery()
    cq.importers.importStep = lambda _path: _Workplane(
        [_TranslatedShape(10.0, 2.0)]
    )

    with pytest.raises(
        ExportIntegrityError, match="STEP re-import changed geometry"
    ) as error:
        export_geometry_bundle(_Shape(10.0), tmp_path, cq_module=cq)

    diagnostic = str(error.value)
    assert "expected_spatial(" in diagnostic
    assert "bbox_min_mm=[0.0, 0.0, 0.0]" in diagnostic
    assert "bbox_max_mm=[10.0, 10.0, 10.0]" in diagnostic
    assert "center_of_mass_mm=[5.0, 5.0, 5.0]" in diagnostic
    assert "actual_spatial(" in diagnostic
    assert "bbox_min_mm=[2.0, 2.0, 2.0]" in diagnostic
    assert "bbox_max_mm=[12.0, 12.0, 12.0]" in diagnostic
    assert "center_of_mass_mm=[7.0, 7.0, 7.0]" in diagnostic
    assert "bbox_diagonal_mm=" in diagnostic
    assert str(tmp_path) not in diagnostic
    assert list(tmp_path.iterdir()) == []


def test_step_reimport_permission_error_redacts_private_path_and_keeps_type(
    tmp_path: Path,
) -> None:
    cq = _fake_cadquery()

    def deny_step_read(path: str) -> None:
        raise PermissionError(errno.EACCES, "STEP read denied", path)

    cq.importers.importStep = deny_step_read

    with pytest.raises(
        ExportIntegrityError,
        match=r"STEP re-import failed for raw_geometry\.step",
    ) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    diagnostic = str(error.value)
    rendered = "".join(
        traceback.format_exception(
            type(error.value), error.value, error.value.__traceback__
        )
    )
    assert f"PermissionError(errno={errno.EACCES})" in diagnostic
    assert isinstance(error.value.__cause__, PermissionError)
    assert error.value.__cause__.errno == errno.EACCES
    assert error.value.__cause__.filename is None
    assert error.value.__context__ is None
    assert error.value.__cause__.__context__ is None
    assert all(
        str(tmp_path) not in str(exception)
        for exception in _exception_graph(error.value)
    )
    assert str(tmp_path) not in diagnostic
    assert str(tmp_path) not in rendered
    assert ".raw_geometry-export-" not in rendered
    assert list(tmp_path.iterdir()) == []


def test_step_reimport_measurement_error_discards_nested_private_causes(
    tmp_path: Path,
) -> None:
    cq = _fake_cadquery()
    private_path = tmp_path / ".raw_geometry-export-private" / "raw.step"

    class MeasurementFailureShape(_Shape):
        def BoundingBox(self) -> _BoundingBox:
            raise PermissionError(
                errno.EACCES, "measurement denied", str(private_path)
            )

    cq.importers.importStep = lambda _path: _Workplane(
        [MeasurementFailureShape()]
    )

    with pytest.raises(
        ExportIntegrityError,
        match="STEP re-import produced invalid geometry",
    ) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert isinstance(error.value.__cause__, ShapeValidationError)
    assert error.value.__context__ is None
    assert error.value.__cause__.__context__ is None
    assert all(
        str(tmp_path) not in str(exception)
        for exception in _exception_graph(error.value)
    )
    rendered = "".join(
        traceback.format_exception(
            type(error.value), error.value, error.value.__traceback__
        )
    )
    assert str(tmp_path) not in rendered
    assert ".raw_geometry-export-private" not in rendered
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("format_name", "suffix", "expected_suffixes"),
    [
        ("STEP", ".step", [".step"]),
        ("STL", ".stl", [".step", ".stl"]),
        ("GLTF", ".gltf", [".step", ".stl", ".gltf"]),
    ],
)
def test_exporter_permission_error_redacts_private_path_and_rolls_back(
    tmp_path: Path,
    format_name: str,
    suffix: str,
    expected_suffixes: list[str],
) -> None:
    cq = _fake_cadquery(fail_suffix=suffix)

    with pytest.raises(ExportWriteError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert str(error.value) == (
        f"{format_name} export failed for raw_geometry{suffix}: "
        f"PermissionError(errno={errno.EACCES})"
    )
    _assert_sanitized_os_cause(error.value, PermissionError, errno.EACCES)
    assert [call["path"].suffix for call in cq.calls] == expected_suffixes
    private_name = cq.calls[-1]["path"].parent.name
    assert private_name.startswith(".raw_geometry-export-")
    _assert_exception_graph_redacts(error.value, tmp_path, private_name)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("fault", "expected_message", "cause_type", "error_number"),
    [
        (
            "open",
            "cannot securely open export artifact raw_geometry.gltf: "
            f"PermissionError(errno={errno.EACCES})",
            PermissionError,
            errno.EACCES,
        ),
        (
            "read",
            "cannot hash export artifact raw_geometry.gltf: "
            f"OSError(errno={errno.EIO})",
            OSError,
            errno.EIO,
        ),
        (
            "stat",
            "cannot inspect export artifact while hashing: "
            f"raw_geometry.gltf: PermissionError(errno={errno.EACCES})",
            PermissionError,
            errno.EACCES,
        ),
    ],
)
def test_gltf_footprint_failure_redacts_private_path_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
    expected_message: str,
    cause_type: type[OSError],
    error_number: int,
) -> None:
    cq = _fake_cadquery()
    real_open = topology_exporter.os.open
    real_read = topology_exporter.os.read
    real_stat = topology_exporter.os.stat
    observed: list[Path] = []
    target_descriptor: list[int] = []
    injected = False

    def target_path(raw_path: object) -> Path | None:
        if not isinstance(raw_path, (str, topology_exporter.os.PathLike)):
            return None
        candidate = Path(raw_path)
        if candidate.name != "raw_geometry.gltf":
            return None
        if not observed:
            observed.append(candidate)
        return candidate

    def instrument_open(raw_path, flags, *args, **kwargs):
        nonlocal injected
        candidate = target_path(raw_path)
        if candidate is not None and fault == "open" and not injected:
            injected = True
            raise PermissionError(
                errno.EACCES,
                "footprint open denied",
                str(candidate),
            )
        descriptor = real_open(raw_path, flags, *args, **kwargs)
        if candidate is not None:
            target_descriptor.append(descriptor)
        return descriptor

    def instrument_read(descriptor, count):
        nonlocal injected
        if (
            fault == "read"
            and target_descriptor
            and descriptor == target_descriptor[-1]
            and not injected
        ):
            injected = True
            raise OSError(
                errno.EIO,
                "footprint read denied",
                str(observed[-1]),
            )
        return real_read(descriptor, count)

    def instrument_stat(raw_path, *args, **kwargs):
        nonlocal injected
        candidate = target_path(raw_path)
        if (
            candidate is not None
            and fault == "stat"
            and target_descriptor
            and not injected
        ):
            injected = True
            raise PermissionError(
                errno.EACCES,
                "footprint stat denied",
                str(candidate),
            )
        return real_stat(raw_path, *args, **kwargs)

    monkeypatch.setattr(topology_exporter.os, "open", instrument_open)
    monkeypatch.setattr(topology_exporter.os, "read", instrument_read)
    monkeypatch.setattr(topology_exporter.os, "stat", instrument_stat)

    with pytest.raises(ExportIntegrityError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert injected is True
    assert observed
    assert str(error.value) == expected_message
    _assert_sanitized_os_cause(error.value, cause_type, error_number)
    _assert_exception_graph_redacts(
        error.value,
        tmp_path,
        observed[0].parent.name,
    )
    assert [call["path"].suffix for call in cq.calls] == [
        ".step",
        ".stl",
        ".gltf",
    ]
    assert list(tmp_path.iterdir()) == []
    if target_descriptor:
        with pytest.raises(OSError) as closed:
            topology_exporter.os.fstat(target_descriptor[-1])
        assert closed.value.errno == errno.EBADF


def test_stage_lock_failure_redacts_path_and_closes_descriptor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cq = _fake_cadquery()
    real_fstat = topology_exporter.os.fstat
    observed_descriptors: list[int] = []

    def deny_first_fstat(descriptor: int):
        if not observed_descriptors:
            observed_descriptors.append(descriptor)
            raise PermissionError(
                errno.EACCES,
                "stage fstat denied",
                str(tmp_path),
            )
        return real_fstat(descriptor)

    monkeypatch.setattr(topology_exporter.os, "fstat", deny_first_fstat)

    with pytest.raises(ExportWriteError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert str(error.value) == (
        "cannot lock topology export staging directory: "
        f"PermissionError(errno={errno.EACCES})"
    )
    _assert_sanitized_os_cause(error.value, PermissionError, errno.EACCES)
    _assert_exception_graph_redacts(error.value, tmp_path)
    assert cq.calls == []
    assert list(tmp_path.iterdir()) == []
    assert observed_descriptors
    with pytest.raises(OSError) as closed:
        real_fstat(observed_descriptors[0])
    assert closed.value.errno == errno.EBADF


def test_non_directory_stage_error_redacts_caller_path(tmp_path: Path) -> None:
    cq = _fake_cadquery()
    stage_file = tmp_path / "private-stage-token"
    stage_file.write_bytes(b"not a directory")

    with pytest.raises(
        ExportIntegrityError,
        match="^staging path is not a directory$",
    ) as error:
        export_geometry_bundle(_Shape(), stage_file, cq_module=cq)

    _assert_exception_graph_redacts(
        error.value,
        tmp_path,
        stage_file.name,
    )
    assert cq.calls == []


def test_keyboard_interrupt_from_exporter_is_reraised_after_cleanup(
    tmp_path: Path,
) -> None:
    cq = _fake_cadquery()
    real_export = cq.exporters.export

    def interrupt_stl(value, path, *args, **kwargs) -> None:
        if Path(path).suffix.lower() == ".stl":
            raise KeyboardInterrupt("stop STL export")
        real_export(value, path, *args, **kwargs)

    cq.exporters.export = interrupt_stl

    with pytest.raises(KeyboardInterrupt, match="stop STL export"):
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert list(tmp_path.iterdir()) == []


def test_keyboard_interrupt_during_publication_rolls_back_owned_links(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cq = _fake_cadquery()
    real_link = topology_exporter.os.link

    linked: list[str] = []

    def interrupt_stl_link(source, destination, *args, **kwargs):
        if Path(destination).name == "raw_geometry.stl":
            assert linked
            raise KeyboardInterrupt("stop artifact publication")
        result = real_link(source, destination, *args, **kwargs)
        linked.append(Path(destination).name)
        return result

    monkeypatch.setattr(topology_exporter.os, "link", interrupt_stl_link)

    with pytest.raises(KeyboardInterrupt, match="stop artifact publication"):
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert list(tmp_path.iterdir()) == []


def test_post_link_stat_failure_redacts_path_and_rolls_back_owned_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cq = _fake_cadquery()
    real_link = topology_exporter.os.link
    real_stat = topology_exporter.os.stat
    linked: list[Path] = []
    failed: list[Path] = []

    def track_link(source, destination, *args, **kwargs):
        result = real_link(source, destination, *args, **kwargs)
        candidate = Path(destination)
        if candidate.parent == tmp_path:
            linked.append(candidate)
        return result

    def deny_first_linked_stat(raw_path, *args, **kwargs):
        candidate = (
            Path(raw_path)
            if isinstance(raw_path, (str, topology_exporter.os.PathLike))
            else None
        )
        if linked and candidate == linked[-1] and not failed:
            failed.append(candidate)
            raise PermissionError(
                errno.EACCES,
                "post-link stat denied",
                str(candidate),
            )
        return real_stat(raw_path, *args, **kwargs)

    monkeypatch.setattr(topology_exporter.os, "link", track_link)
    monkeypatch.setattr(topology_exporter.os, "stat", deny_first_linked_stat)

    with pytest.raises(ExportWriteError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert failed
    assert str(error.value) == (
        f"cannot publish export artifact {failed[0].name}: "
        f"PermissionError(errno={errno.EACCES})"
    )
    _assert_sanitized_os_cause(error.value, PermissionError, errno.EACCES)
    _assert_exception_graph_redacts(
        error.value,
        tmp_path,
        cq.calls[0]["path"].parent.name,
    )
    assert list(tmp_path.iterdir()) == []


def test_publication_rollback_failure_preserves_safe_primary_chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cq = _fake_cadquery()
    real_link = topology_exporter.os.link
    real_stat = topology_exporter.os.stat
    target: list[Path] = []
    foreign_source = tmp_path / "foreign-publication-sentinel"
    sentinel = b"foreign publication replacement"
    replaced = False

    def track_first_link(source, destination, *args, **kwargs):
        result = real_link(source, destination, *args, **kwargs)
        candidate = Path(destination)
        if candidate.parent == tmp_path and not target:
            target.append(candidate)
            foreign_source.write_bytes(sentinel)
        return result

    def replace_before_link_stat(raw_path, *args, **kwargs):
        nonlocal replaced
        candidate = (
            Path(raw_path)
            if isinstance(raw_path, (str, topology_exporter.os.PathLike))
            else None
        )
        if target and candidate == target[0] and not replaced:
            candidate.unlink()
            foreign_source.rename(candidate)
            replaced = True
            raise PermissionError(
                errno.EACCES,
                "post-link stat denied after replacement",
                str(candidate),
            )
        return real_stat(raw_path, *args, **kwargs)

    monkeypatch.setattr(topology_exporter.os, "link", track_first_link)
    monkeypatch.setattr(topology_exporter.os, "stat", replace_before_link_stat)

    with pytest.raises(ExportRollbackError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert replaced is True
    assert target
    assert target[0].read_bytes() == sentinel
    assert sorted(path.name for path in tmp_path.iterdir()) == [target[0].name]
    assert target[0].name in str(error.value)
    assert "changed identity" in str(error.value)
    assert isinstance(error.value.__cause__, ExportWriteError)
    assert str(error.value.__cause__) == (
        f"cannot publish export artifact {target[0].name}: "
        f"PermissionError(errno={errno.EACCES})"
    )
    _assert_sanitized_os_cause(
        error.value.__cause__,
        PermissionError,
        errno.EACCES,
    )
    _assert_exception_graph_redacts(
        error.value,
        tmp_path,
        cq.calls[0]["path"].parent.name,
    )


def test_private_artifact_collection_failure_redacts_path_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cq = _fake_cadquery()
    real_iterdir = Path.iterdir
    observed: list[Path] = []

    def deny_private_iterdir(path: Path):
        if path.name.startswith(".raw_geometry-export-") and not observed:
            observed.append(path)
            raise PermissionError(
                errno.EACCES,
                "private listing denied",
                str(path),
            )
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", deny_private_iterdir)

    with pytest.raises(ExportIntegrityError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert observed
    assert str(error.value) == (
        "cannot inspect private export directory: "
        f"PermissionError(errno={errno.EACCES})"
    )
    _assert_sanitized_os_cause(error.value, PermissionError, errno.EACCES)
    _assert_exception_graph_redacts(
        error.value,
        tmp_path,
        observed[0].name,
    )
    assert list(tmp_path.iterdir()) == []


def test_unverified_private_directory_is_never_recursively_deleted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cq = _fake_cadquery()
    real_open = topology_exporter.os.open
    real_fstat = topology_exporter.os.fstat
    real_stat = topology_exporter.os.stat
    real_rmtree = topology_exporter.shutil.rmtree
    observed: list[Path] = []
    private_descriptors: list[int] = []
    rmtree_calls: list[Path] = []

    def track_private_open(raw_path, flags, *args, **kwargs):
        descriptor = real_open(raw_path, flags, *args, **kwargs)
        candidate = (
            Path(raw_path)
            if isinstance(raw_path, (str, topology_exporter.os.PathLike))
            else None
        )
        if (
            candidate is not None
            and candidate.name.startswith(".raw_geometry-export-")
        ):
            private_descriptors.append(descriptor)
        return descriptor

    def deny_private_identity(raw_path, *args, **kwargs):
        candidate = (
            Path(raw_path)
            if isinstance(raw_path, (str, topology_exporter.os.PathLike))
            else None
        )
        if (
            candidate is not None
            and candidate.name.startswith(".raw_geometry-export-")
            and not observed
        ):
            observed.append(candidate)
            raise PermissionError(
                errno.EACCES,
                "private identity denied",
                str(candidate),
            )
        return real_stat(raw_path, *args, **kwargs)

    def track_rmtree(raw_path, *args, **kwargs):
        rmtree_calls.append(Path(raw_path))
        return real_rmtree(raw_path, *args, **kwargs)

    monkeypatch.setattr(topology_exporter.os, "open", track_private_open)
    monkeypatch.setattr(topology_exporter.os, "stat", deny_private_identity)
    monkeypatch.setattr(topology_exporter.shutil, "rmtree", track_rmtree)

    with pytest.raises(ExportRollbackError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert observed
    assert str(error.value) == (
        "cannot prove ownership of private export directory: "
        f"PermissionError(errno={errno.EACCES})"
    )
    _assert_sanitized_os_cause(error.value, PermissionError, errno.EACCES)
    _assert_exception_graph_redacts(
        error.value,
        tmp_path,
        observed[0].name,
    )
    assert rmtree_calls == []
    remaining = list(tmp_path.iterdir())
    assert remaining == observed
    assert remaining[0].is_dir()
    assert cq.calls == []
    assert len(private_descriptors) == 1
    with pytest.raises(OSError) as closed:
        real_fstat(private_descriptors[0])
    assert closed.value.errno == errno.EBADF


def test_private_retirement_failure_is_redacted_and_fully_rolled_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cq = _fake_cadquery()
    real_rmdir = Path.rmdir
    observed: list[Path] = []

    def deny_first_private_rmdir(path: Path):
        if path.name.startswith(".raw_geometry-export-") and not observed:
            observed.append(path)
            raise PermissionError(
                errno.EACCES,
                "private retirement denied",
                str(path),
            )
        return real_rmdir(path)

    monkeypatch.setattr(Path, "rmdir", deny_first_private_rmdir)

    with pytest.raises(ExportWriteError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert observed
    assert str(error.value) == (
        "cannot retire private export directory: "
        f"PermissionError(errno={errno.EACCES})"
    )
    _assert_sanitized_os_cause(error.value, PermissionError, errno.EACCES)
    _assert_exception_graph_redacts(
        error.value,
        tmp_path,
        observed[0].name,
    )
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("fault", ["open", "fstat"])
def test_hold_failure_redacts_path_closes_descriptors_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    cq = _fake_cadquery()
    real_open = topology_exporter.os.open
    real_fstat = topology_exporter.os.fstat
    public_open_counts: dict[str, int] = {}
    target_path: list[Path] = []
    hold_descriptors: list[int] = []
    injected = False

    def instrument_open(raw_path, flags, *args, **kwargs):
        nonlocal injected
        candidate = (
            Path(raw_path)
            if isinstance(raw_path, (str, topology_exporter.os.PathLike))
            else None
        )
        if candidate is not None and candidate.parent == tmp_path:
            count = public_open_counts.get(candidate.name, 0) + 1
            public_open_counts[candidate.name] = count
            if count == 2:
                if candidate.name == "raw_geometry.gltf":
                    target_path.append(candidate)
                if candidate.name == "raw_geometry.gltf" and fault == "open":
                    injected = True
                    raise PermissionError(
                        errno.EACCES,
                        "hold open denied",
                        str(candidate),
                    )
                descriptor = real_open(raw_path, flags, *args, **kwargs)
                hold_descriptors.append(descriptor)
                return descriptor
        return real_open(raw_path, flags, *args, **kwargs)

    def instrument_fstat(descriptor: int):
        nonlocal injected
        if (
            fault == "fstat"
            and hold_descriptors
            and target_path
            and descriptor == hold_descriptors[-1]
            and not injected
        ):
            injected = True
            raise PermissionError(
                errno.EACCES,
                "hold fstat denied",
                str(target_path[-1]),
            )
        return real_fstat(descriptor)

    monkeypatch.setattr(topology_exporter.os, "open", instrument_open)
    monkeypatch.setattr(topology_exporter.os, "fstat", instrument_fstat)

    with pytest.raises(ExportIntegrityError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    action = "retain" if fault == "open" else "inspect"
    assert injected is True
    assert target_path
    assert str(error.value) == (
        f"cannot {action} published export artifact raw_geometry.gltf: "
        f"PermissionError(errno={errno.EACCES})"
    )
    _assert_sanitized_os_cause(error.value, PermissionError, errno.EACCES)
    _assert_exception_graph_redacts(error.value, tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert len(hold_descriptors) == (1 if fault == "open" else 2)
    for descriptor in hold_descriptors:
        with pytest.raises(OSError) as closed:
            real_fstat(descriptor)
        assert closed.value.errno == errno.EBADF


def test_seal_failure_redacts_path_closes_descriptors_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cq = _fake_cadquery()
    real_open = topology_exporter.os.open
    real_fchmod = topology_exporter.os.fchmod
    real_fstat = topology_exporter.os.fstat
    public_open_counts: dict[str, int] = {}
    held_descriptors: dict[int, Path] = {}
    fchmod_counts: dict[int, int] = {}
    injected = False

    def instrument_open(raw_path, flags, *args, **kwargs):
        candidate = (
            Path(raw_path)
            if isinstance(raw_path, (str, topology_exporter.os.PathLike))
            else None
        )
        descriptor = real_open(raw_path, flags, *args, **kwargs)
        if candidate is not None and candidate.parent == tmp_path:
            count = public_open_counts.get(candidate.name, 0) + 1
            public_open_counts[candidate.name] = count
            if count == 2:
                held_descriptors[descriptor] = candidate
        return descriptor

    def deny_gltf_fchmod(descriptor: int, mode: int):
        nonlocal injected
        candidate = held_descriptors.get(descriptor)
        count = fchmod_counts.get(descriptor, 0) + 1
        fchmod_counts[descriptor] = count
        if (
            candidate is not None
            and candidate.name == "raw_geometry.gltf"
            and count == 2
            and not injected
        ):
            injected = True
            raise PermissionError(
                errno.EACCES,
                "artifact freeze denied",
                str(candidate),
            )
        return real_fchmod(descriptor, mode)

    monkeypatch.setattr(topology_exporter.os, "open", instrument_open)
    monkeypatch.setattr(topology_exporter.os, "fchmod", deny_gltf_fchmod)

    with pytest.raises(ExportWriteError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert injected is True
    assert str(error.value) == (
        "cannot freeze published export artifact raw_geometry.gltf: "
        f"PermissionError(errno={errno.EACCES})"
    )
    _assert_sanitized_os_cause(error.value, PermissionError, errno.EACCES)
    _assert_exception_graph_redacts(error.value, tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert {path.name for path in held_descriptors.values()} == {
        "raw_geometry.bin",
        "raw_geometry.gltf",
        "raw_geometry.step",
        "raw_geometry.stl",
    }
    for descriptor in held_descriptors:
        with pytest.raises(OSError) as closed:
            real_fstat(descriptor)
        assert closed.value.errno == errno.EBADF


@pytest.mark.parametrize("mutation", ["missing", "foreign"])
def test_artifact_rollback_distinguishes_absence_from_foreign_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    cq = _fake_cadquery()
    real_open = topology_exporter.os.open
    public_open_counts: dict[str, int] = {}
    mutated = False
    sentinel = b"foreign replacement must survive"

    def mutate_before_hold_failure(raw_path, flags, *args, **kwargs):
        nonlocal mutated
        candidate = (
            Path(raw_path)
            if isinstance(raw_path, (str, topology_exporter.os.PathLike))
            else None
        )
        if candidate is not None and candidate.parent == tmp_path:
            count = public_open_counts.get(candidate.name, 0) + 1
            public_open_counts[candidate.name] = count
            if candidate.name == "raw_geometry.gltf" and count == 2:
                replacement = tmp_path / "raw_geometry.step"
                foreign_source = tmp_path / "foreign-sentinel"
                if mutation == "foreign":
                    foreign_source.write_bytes(sentinel)
                replacement.unlink()
                if mutation == "foreign":
                    foreign_source.rename(replacement)
                mutated = True
                raise PermissionError(
                    errno.EACCES,
                    "hold denied after stage mutation",
                    str(candidate),
                )
        return real_open(raw_path, flags, *args, **kwargs)

    monkeypatch.setattr(
        topology_exporter.os,
        "open",
        mutate_before_hold_failure,
    )
    expected_type = (
        ExportIntegrityError if mutation == "missing" else ExportRollbackError
    )

    with pytest.raises(expected_type) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert mutated is True
    permission_causes = [
        exception
        for exception in _exception_graph(error.value)
        if isinstance(exception, PermissionError)
    ]
    assert len(permission_causes) == 1
    assert permission_causes[0].errno == errno.EACCES
    assert permission_causes[0].filename is None
    _assert_exception_graph_redacts(
        error.value,
        tmp_path,
        cq.calls[0]["path"].parent.name,
    )
    if mutation == "missing":
        assert str(error.value) == (
            "cannot retain published export artifact raw_geometry.gltf: "
            f"PermissionError(errno={errno.EACCES})"
        )
        assert list(tmp_path.iterdir()) == []
    else:
        assert "raw_geometry.step" in str(error.value)
        assert "changed identity" in str(error.value)
        assert sorted(path.name for path in tmp_path.iterdir()) == [
            "raw_geometry.step"
        ]
        assert (tmp_path / "raw_geometry.step").read_bytes() == sentinel


@pytest.mark.parametrize("fault", ["open", "fsync"])
def test_directory_durability_failure_redacts_path_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    cq = _fake_cadquery()
    real_open = topology_exporter.os.open
    real_fsync = topology_exporter.os.fsync
    real_fstat = topology_exporter.os.fstat
    stage_open_count = 0
    stage_descriptors: list[int] = []
    target_descriptor: list[int] = []
    injected = False

    def instrument_open(raw_path, flags, *args, **kwargs):
        nonlocal injected, stage_open_count
        candidate = (
            Path(raw_path)
            if isinstance(raw_path, (str, topology_exporter.os.PathLike))
            else None
        )
        if candidate == tmp_path:
            stage_open_count += 1
            if stage_open_count == 2 and fault == "open":
                injected = True
                raise PermissionError(
                    errno.EACCES,
                    "directory open denied",
                    str(tmp_path),
                )
        descriptor = real_open(raw_path, flags, *args, **kwargs)
        if candidate == tmp_path:
            stage_descriptors.append(descriptor)
            if stage_open_count == 2:
                target_descriptor.append(descriptor)
        return descriptor

    def instrument_fsync(descriptor: int):
        nonlocal injected
        if (
            fault == "fsync"
            and target_descriptor
            and descriptor == target_descriptor[-1]
            and not injected
        ):
            injected = True
            raise PermissionError(
                errno.EACCES,
                "directory fsync denied",
                str(tmp_path),
            )
        return real_fsync(descriptor)

    monkeypatch.setattr(topology_exporter.os, "open", instrument_open)
    monkeypatch.setattr(topology_exporter.os, "fsync", instrument_fsync)

    with pytest.raises(ExportWriteError) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    action = "open" if fault == "open" else "make"
    expected = (
        "cannot open staging directory for durability"
        if action == "open"
        else "cannot make staging directory durable"
    )
    assert injected is True
    assert str(error.value) == (
        f"{expected}: PermissionError(errno={errno.EACCES})"
    )
    _assert_sanitized_os_cause(error.value, PermissionError, errno.EACCES)
    _assert_exception_graph_redacts(error.value, tmp_path)
    assert list(tmp_path.iterdir()) == []
    for descriptor in stage_descriptors:
        with pytest.raises(OSError) as closed:
            real_fstat(descriptor)
        assert closed.value.errno == errno.EBADF


def test_open_stl_mesh_failure_is_typed_and_cleans_stage(tmp_path: Path) -> None:
    cq = _fake_cadquery(stl_mode="open")

    with pytest.raises(
        ExportIntegrityError,
        match=r"STL mesh verification failed for raw_geometry\.stl",
    ) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert isinstance(error.value.__cause__, StlVerificationError)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("side_mm", "expected_volume_mm3"),
    [(0.001, 1.0e-9), (1.0e6, 1.0e18)],
    ids=["tiny", "huge"],
)
def test_stl_volume_delta_just_inside_gate_is_recorded(
    tmp_path: Path,
    side_mm: float,
    expected_volume_mm3: float,
) -> None:
    multiplier = 1.049
    cq = _fake_cadquery(stl_volume_multiplier=multiplier)

    metadata = export_geometry_bundle(
        _Shape(side_mm),
        tmp_path,
        cq_module=cq,
    )

    verification = metadata["mesh"]["stl_verification"]
    assert verification["volume_mm3"] == pytest.approx(
        expected_volume_mm3 * multiplier,
        rel=1.0e-9,
        abs=expected_volume_mm3 * 1.0e-12,
    )
    assert verification["volume_delta_fraction"] == pytest.approx(
        multiplier - 1.0,
        rel=1.0e-9,
        abs=1.0e-12,
    )
    assert verification[
        "maximum_allowed_volume_delta_fraction"
    ] == pytest.approx(0.05, rel=0.0, abs=1.0e-12)
    assert {
        "code": "stl_mesh_integrity",
        "status": "passed",
    } in metadata["checks"]


@pytest.mark.parametrize(
    ("side_mm", "expected_volume_mm3"),
    [(0.001, 1.0e-9), (1.0e6, 1.0e18)],
    ids=["tiny", "huge"],
)
def test_stl_volume_delta_just_outside_gate_is_typed_and_cleans_stage(
    tmp_path: Path,
    side_mm: float,
    expected_volume_mm3: float,
) -> None:
    cq = _fake_cadquery(stl_volume_multiplier=1.051)

    with pytest.raises(
        ExportIntegrityError,
        match=r"STL mesh verification failed for raw_geometry\.stl",
    ) as error:
        export_geometry_bundle(
            _Shape(side_mm, volume=expected_volume_mm3),
            tmp_path,
            cq_module=cq,
        )

    assert isinstance(error.value.__cause__, StlVerificationError)
    diagnostic = str(error.value)
    assert "differs from expected geometry" in diagnostic
    assert "measured_volume_mm3=" in diagnostic
    assert "expected_volume_mm3=" in diagnostic
    assert "delta_fraction=" in diagnostic
    assert "maximum_delta=" in diagnostic
    assert str(tmp_path) not in diagnostic
    rendered = "".join(
        traceback.format_exception(
            type(error.value), error.value, error.value.__traceback__
        )
    )
    assert "StlVerificationError" in rendered
    assert "ExportIntegrityError" in rendered
    assert str(tmp_path) not in rendered
    assert ".raw_geometry-export-" not in rendered
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("mode", ["missing", "empty"])
def test_exporter_must_create_nonempty_file(tmp_path: Path, mode: str) -> None:
    options = (
        {"missing_suffix": ".stl"}
        if mode == "missing"
        else {"empty_suffix": ".stl"}
    )
    cq = _fake_cadquery(**options)

    with pytest.raises(ExportIntegrityError):
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)


def test_preexisting_output_is_rejected_before_export(tmp_path: Path) -> None:
    (tmp_path / "raw_geometry.step").write_bytes(b"do-not-overwrite")
    cq = _fake_cadquery()

    with pytest.raises(ExportIntegrityError):
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert cq.calls == []
    assert (tmp_path / "raw_geometry.step").read_bytes() == b"do-not-overwrite"


def test_symlink_stage_and_output_are_rejected(tmp_path: Path) -> None:
    real_stage = tmp_path / "real"
    real_stage.mkdir()
    linked_stage = tmp_path / "linked"
    linked_stage.symlink_to(real_stage, target_is_directory=True)
    cq = _fake_cadquery()
    with pytest.raises(ExportIntegrityError):
        export_geometry_bundle(_Shape(), linked_stage, cq_module=cq)

    target = tmp_path / "target.step"
    target.write_bytes(b"sentinel")
    (real_stage / "raw_geometry.step").symlink_to(target)
    with pytest.raises(ExportIntegrityError):
        export_geometry_bundle(_Shape(), real_stage, cq_module=cq)


def test_metadata_write_failure_is_typed(tmp_path: Path) -> None:
    cq = _fake_cadquery(poison_metadata=True)

    with pytest.raises(MetadataWriteError):
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)


@pytest.mark.parametrize(
    "gltf_mode",
    [
        "missing-sidecar",
        "traversal-uri",
        "absolute-uri",
        "remote-uri",
        "extra-sidecar",
    ],
)
def test_gltf_resource_closure_rejects_invalid_manifests_and_cleans_stage(
    tmp_path: Path,
    gltf_mode: str,
) -> None:
    cq = _fake_cadquery(gltf_mode=gltf_mode)

    with pytest.raises(ExportIntegrityError):
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert list(tmp_path.iterdir()) == []


def test_gltf_data_uri_is_valid_without_a_sidecar(tmp_path: Path) -> None:
    cq = _fake_cadquery(gltf_mode="data-uri")

    metadata = export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert set(metadata["artifacts"]) == {
        "raw_geometry.step",
        "raw_geometry.stl",
        "raw_geometry.gltf",
    }
    assert metadata["mesh"]["gltf_verification"] == {
        "scene_count": 1,
        "node_count": 1,
        "reachable_mesh_count": 1,
        "primitive_count": 1,
        "triangle_count": 1,
    }
    assert {
        "code": "gltf_mesh_integrity",
        "status": "passed",
    } in metadata["checks"]
    assert not (tmp_path / "raw_geometry.bin").exists()


def test_malformed_structural_gltf_is_typed_and_cleans_stage(
    tmp_path: Path,
) -> None:
    cq = _fake_cadquery(gltf_mode="malformed-structure")

    with pytest.raises(
        ExportIntegrityError,
        match=r"GLTF mesh verification failed for raw_geometry\.gltf",
    ) as error:
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert isinstance(error.value.__cause__, GltfVerificationError)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "gltf_mode",
    [
        "local-byte-length-short",
        "local-byte-length-long",
        "data-byte-length-mismatch",
        "malformed-data-uri",
    ],
)
def test_gltf_buffer_payload_must_be_valid_and_match_declared_length(
    tmp_path: Path,
    gltf_mode: str,
) -> None:
    cq = _fake_cadquery(gltf_mode=gltf_mode)

    with pytest.raises(ExportIntegrityError):
        export_geometry_bundle(_Shape(), tmp_path, cq_module=cq)

    assert list(tmp_path.iterdir()) == []
