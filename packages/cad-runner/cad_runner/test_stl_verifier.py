from __future__ import annotations

import errno
import math
import os
import struct
import traceback
from pathlib import Path

import pytest

import cad_runner.stl_verifier as stl_verifier
from cad_runner.stl_verifier import (
    StlMeshMeasurements,
    StlVerificationError,
    verify_stl_body_meshes,
    verify_stl_mesh,
)


Point = tuple[float, float, float]
Triangle = tuple[Point, Point, Point]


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


def _cube_triangles(
    side: float = 1.0,
    origin: Point = (0.0, 0.0, 0.0),
) -> list[Triangle]:
    """Return a consistently outward-wound, 12-triangle cube at the origin."""
    x, y, z = origin
    p000 = (x, y, z)
    p100 = (x + side, y, z)
    p110 = (x + side, y + side, z)
    p010 = (x, y + side, z)
    p001 = (x, y, z + side)
    p101 = (x + side, y, z + side)
    p111 = (x + side, y + side, z + side)
    p011 = (x, y + side, z + side)

    return [
        (p000, p110, p100),
        (p000, p010, p110),
        (p001, p101, p111),
        (p001, p111, p011),
        (p000, p100, p101),
        (p000, p101, p001),
        (p010, p011, p111),
        (p010, p111, p110),
        (p000, p001, p011),
        (p000, p011, p010),
        (p100, p110, p111),
        (p100, p111, p101),
    ]


def _coplanar_closed_shell(
    origin: Point = (0.0, 0.0, 0.0),
) -> list[Triangle]:
    x, y, z = origin
    a = (x, y, z)
    b = (x + 1.0, y, z)
    c = (x + 1.0, y + 1.0, z)
    d = (x, y + 1.0, z)
    return [(a, c, b), (a, b, d), (a, d, c), (b, c, d)]


def _normal(triangle: Triangle) -> Point:
    a, b, c = triangle
    ab = tuple(b[index] - a[index] for index in range(3))
    ac = tuple(c[index] - a[index] for index in range(3))
    cross = (
        ab[1] * ac[2] - ab[2] * ac[1],
        ab[2] * ac[0] - ab[0] * ac[2],
        ab[0] * ac[1] - ab[1] * ac[0],
    )
    magnitude = math.sqrt(sum(component * component for component in cross))
    if magnitude == 0.0:
        return (0.0, 0.0, 0.0)
    return tuple(component / magnitude for component in cross)


def _ascii_stl_bytes(triangles: list[Triangle]) -> bytes:
    lines = ["solid deterministic-test-mesh"]
    for triangle in triangles:
        normal = _normal(triangle)
        lines.append(
            "  facet normal " + " ".join(format(value, ".17g") for value in normal)
        )
        lines.append("    outer loop")
        for vertex in triangle:
            lines.append(
                "      vertex "
                + " ".join(format(value, ".17g") for value in vertex)
            )
        lines.extend(("    endloop", "  endfacet"))
    lines.append("endsolid deterministic-test-mesh")
    return ("\n".join(lines) + "\n").encode("ascii")


def _binary_stl_bytes(
    triangles: list[Triangle],
    *,
    declared_triangle_count: int | None = None,
    header: bytes = b"lattice deterministic binary STL fixture",
) -> bytes:
    header = header[:80].ljust(80, b"\0")
    count = len(triangles) if declared_triangle_count is None else declared_triangle_count
    records = []
    for triangle in triangles:
        normal = _normal(triangle)
        values = (*normal, *(coordinate for vertex in triangle for coordinate in vertex))
        records.append(struct.pack("<12fH", *values, 0))
    return header + struct.pack("<I", count) + b"".join(records)


def _write_stl(path: Path, triangles: list[Triangle], file_format: str) -> None:
    if file_format == "ascii":
        path.write_bytes(_ascii_stl_bytes(triangles))
    else:
        path.write_bytes(_binary_stl_bytes(triangles))


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
@pytest.mark.parametrize("side", (0.001, 1.0, 10.0, 1_000_000.0))
def test_closed_cube_volume_is_scale_stable(
    tmp_path: Path, side: float, file_format: str
) -> None:
    path = tmp_path / f"cube-{side}-{file_format}.stl"
    _write_stl(path, _cube_triangles(side), file_format)
    expected_volume = side**3

    measurements = verify_stl_mesh(path, expected_volume_mm3=expected_volume)

    assert isinstance(measurements, StlMeshMeasurements)
    assert measurements.format == file_format
    assert measurements.triangle_count == 12
    assert measurements.manifold_edge_count == 18
    assert measurements.volume_mm3 == pytest.approx(expected_volume, rel=1e-5)
    assert measurements.volume_delta_fraction <= 1e-5
    assert measurements.maximum_allowed_volume_delta_fraction == 0.05


@pytest.mark.parametrize(
    ("file_format", "origin", "side"),
    (
        ("ascii", (1e12, -1e12, 1e12), 10.0),
        ("binary", (1_000_000.0, -2_000_000.0, 3_000_000.0), 16.0),
    ),
)
def test_translated_cube_volume_is_origin_independent(
    tmp_path: Path, file_format: str, origin: Point, side: float
) -> None:
    path = tmp_path / f"translated-{file_format}.stl"
    _write_stl(path, _cube_triangles(side, origin), file_format)

    measurements = verify_stl_mesh(path, expected_volume_mm3=side**3)

    assert measurements.volume_mm3 == pytest.approx(side**3, rel=1e-5)
    assert measurements.volume_delta_fraction <= 1e-5


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
def test_far_separated_closed_components_use_summed_local_volumes(
    tmp_path: Path, file_format: str
) -> None:
    triangles = _cube_triangles() + _cube_triangles(
        2.0, (1_000_000.0, -2_000_000.0, 3_000_000.0)
    )
    path = tmp_path / f"separate-cubes-{file_format}.stl"
    _write_stl(path, triangles, file_format)

    measurements = verify_stl_mesh(path, expected_volume_mm3=9.0)

    assert measurements.volume_mm3 == pytest.approx(9.0)
    assert measurements.triangle_count == 24
    assert measurements.manifold_edge_count == 36


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
@pytest.mark.parametrize("globally_reversed", (False, True))
def test_nested_cavity_shell_preserves_signed_component_volume(
    tmp_path: Path, file_format: str, globally_reversed: bool
) -> None:
    outer = _cube_triangles(3.0)
    inner = [
        (triangle[0], triangle[2], triangle[1])
        for triangle in _cube_triangles(1.0, (1.0, 1.0, 1.0))
    ]
    triangles = outer + inner
    if globally_reversed:
        triangles = [
            (triangle[0], triangle[2], triangle[1])
            for triangle in triangles
        ]
    path = tmp_path / f"cavity-{file_format}-{globally_reversed}.stl"
    _write_stl(path, triangles, file_format)

    measurements = verify_stl_mesh(path, expected_volume_mm3=26.0)

    assert measurements.volume_mm3 == pytest.approx(26.0)
    assert measurements.triangle_count == 24
    assert measurements.manifold_edge_count == 36


def test_binary_stl_with_solid_prefixed_header_is_not_misclassified(
    tmp_path: Path,
) -> None:
    path = tmp_path / "solid-header-binary.stl"
    path.write_bytes(
        _binary_stl_bytes(
            _cube_triangles(),
            header=b"solid this is still an unambiguous binary STL",
        )
    )

    measurements = verify_stl_mesh(path, expected_volume_mm3=1.0)

    assert measurements.format == "binary"
    assert measurements.triangle_count == 12


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
def test_global_winding_reversal_is_accepted(
    tmp_path: Path, file_format: str
) -> None:
    reversed_triangles = [
        (triangle[0], triangle[2], triangle[1]) for triangle in _cube_triangles()
    ]
    path = tmp_path / f"reversed-{file_format}.stl"
    _write_stl(path, reversed_triangles, file_format)

    measurements = verify_stl_mesh(path, expected_volume_mm3=1.0)

    assert measurements.volume_mm3 == pytest.approx(1.0)
    assert measurements.triangle_count == 12
    assert measurements.manifold_edge_count == 18


@pytest.mark.parametrize(
    ("file_format", "payload"),
    (
        ("ascii", _ascii_stl_bytes([])),
        ("binary", _binary_stl_bytes([])),
    ),
)
def test_zero_facets_are_rejected(
    tmp_path: Path, file_format: str, payload: bytes
) -> None:
    path = tmp_path / f"zero-facets-{file_format}.stl"
    path.write_bytes(payload)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
def test_single_open_triangle_is_rejected(
    tmp_path: Path, file_format: str
) -> None:
    path = tmp_path / f"open-triangle-{file_format}.stl"
    _write_stl(path, [_cube_triangles()[0]], file_format)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
def test_mixed_winding_is_rejected(tmp_path: Path, file_format: str) -> None:
    triangles = _cube_triangles()
    first = triangles[0]
    triangles[0] = (first[0], first[2], first[1])
    path = tmp_path / f"mixed-winding-{file_format}.stl"
    _write_stl(path, triangles, file_format)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
def test_nonmanifold_duplicate_face_is_rejected(
    tmp_path: Path, file_format: str
) -> None:
    triangles = _cube_triangles()
    triangles.append(triangles[0])
    path = tmp_path / f"duplicate-face-{file_format}.stl"
    _write_stl(path, triangles, file_format)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


def test_touching_declared_bodies_are_each_strictly_manifold(tmp_path: Path) -> None:
    left = tmp_path / "left-body.stl"
    right = tmp_path / "right-body.stl"
    _write_stl(left, _cube_triangles(origin=(0.0, 0.0, 0.0)), "binary")
    _write_stl(right, _cube_triangles(origin=(1.0, 0.0, 0.0)), "binary")

    measured = verify_stl_body_meshes(
        ((left, 1.0), (right, 1.0)),
        expected_solid_count=2,
        expected_total_volume_mm3=2.0,
    )

    assert measured.expected_solid_count == 2
    assert measured.as_metadata()["manifold_scope"] == "per_declared_body"
    assert len(measured.bodies) == 2


def test_declared_body_set_rejects_one_nonmanifold_body(tmp_path: Path) -> None:
    valid = tmp_path / "valid-body.stl"
    malformed = tmp_path / "malformed-body.stl"
    _write_stl(valid, _cube_triangles(), "binary")
    malformed_triangles = _cube_triangles(origin=(1.0, 0.0, 0.0))
    malformed_triangles.append(malformed_triangles[0])
    _write_stl(malformed, malformed_triangles, "binary")

    with pytest.raises(StlVerificationError):
        verify_stl_body_meshes(
            ((valid, 1.0), (malformed, 1.0)),
            expected_solid_count=2,
            expected_total_volume_mm3=2.0,
        )


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
def test_nan_vertex_is_rejected(tmp_path: Path, file_format: str) -> None:
    triangles = _cube_triangles()
    first = triangles[0]
    triangles[0] = ((math.nan, *first[0][1:]), first[1], first[2])
    path = tmp_path / f"nan-vertex-{file_format}.stl"
    _write_stl(path, triangles, file_format)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


def test_nan_binary_stored_normal_is_rejected(tmp_path: Path) -> None:
    payload = bytearray(_binary_stl_bytes(_cube_triangles()))
    struct.pack_into("<f", payload, 84, math.nan)
    path = tmp_path / "nan-normal-binary.stl"
    path.write_bytes(payload)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
@pytest.mark.parametrize("degeneracy", ("repeated-vertex", "collinear"))
def test_degenerate_triangle_is_rejected(
    tmp_path: Path, file_format: str, degeneracy: str
) -> None:
    if degeneracy == "repeated-vertex":
        triangles = _cube_triangles()
        a, _, c = triangles[0]
        triangles[0] = (a, a, c)
    else:
        triangles = [((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0))]
    path = tmp_path / f"{degeneracy}-{file_format}.stl"
    _write_stl(path, triangles, file_format)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
def test_numerically_meaningless_sliver_is_rejected(
    tmp_path: Path, file_format: str
) -> None:
    sliver = [
        (
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (1.0, math.ulp(1.0), 0.0),
        )
    ]
    path = tmp_path / f"sliver-{file_format}.stl"
    _write_stl(path, sliver, file_format)

    with pytest.raises(StlVerificationError, match="degenerate"):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
def test_closed_coplanar_zero_volume_shell_is_rejected(
    tmp_path: Path, file_format: str
) -> None:
    path = tmp_path / f"coplanar-shell-{file_format}.stl"
    _write_stl(path, _coplanar_closed_shell(), file_format)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


@pytest.mark.parametrize("file_format", ("ascii", "binary"))
def test_zero_volume_component_cannot_hide_beside_valid_cube(
    tmp_path: Path, file_format: str
) -> None:
    triangles = _cube_triangles() + _coplanar_closed_shell(
        (1_000.0, -2_000.0, 3_000.0)
    )
    path = tmp_path / f"cube-plus-zero-component-{file_format}.stl"
    _write_stl(path, triangles, file_format)

    with pytest.raises(StlVerificationError, match="component .*non-zero"):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


@pytest.mark.parametrize(
    "payload",
    (
        _binary_stl_bytes(_cube_triangles())[:-7],
        _binary_stl_bytes(_cube_triangles(), declared_triangle_count=13),
        _binary_stl_bytes(_cube_triangles(), declared_triangle_count=11),
    ),
    ids=("truncated-record", "declared-count-too-large", "declared-count-too-small"),
)
def test_truncated_or_mismatched_binary_triangle_count_is_rejected(
    tmp_path: Path, payload: bytes
) -> None:
    path = tmp_path / "malformed-binary.stl"
    path.write_bytes(payload)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


@pytest.mark.parametrize(
    "malformation",
    ("missing-endfacet", "wrong-vertex-count", "invalid-number", "trailing-junk"),
)
def test_malformed_ascii_is_rejected(tmp_path: Path, malformation: str) -> None:
    payload = _ascii_stl_bytes(_cube_triangles())
    if malformation == "missing-endfacet":
        payload = payload.replace(b"  endfacet\n", b"", 1)
    elif malformation == "wrong-vertex-count":
        payload = payload.replace(b"      vertex 0 0 0\n", b"", 1)
    elif malformation == "invalid-number":
        payload = payload.replace(b"      vertex 0 0 0\n", b"      vertex nope 0 0\n", 1)
    else:
        payload += b"trailing junk\n"
    path = tmp_path / f"{malformation}.stl"
    path.write_bytes(payload)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


def test_symlink_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "target.stl"
    _write_stl(target, _cube_triangles(), "ascii")
    link = tmp_path / "linked.stl"
    link.symlink_to(target)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(link, expected_volume_mm3=1.0)


def test_empty_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "empty.stl"
    path.write_bytes(b"")

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


def test_missing_file_diagnostic_uses_basename_without_private_path(
    tmp_path: Path,
) -> None:
    private_root = tmp_path / ".raw_geometry-export-private-token"
    path = private_root / "raw_geometry.stl"

    with pytest.raises(StlVerificationError) as error:
        verify_stl_mesh(path, expected_volume_mm3=1.0)

    diagnostic = str(error.value)
    rendered = "".join(
        traceback.format_exception(
            type(error.value), error.value, error.value.__traceback__
        )
    )
    assert "cannot securely open STL file" in diagnostic
    assert "raw_geometry.stl" in diagnostic
    assert str(tmp_path) not in diagnostic
    assert str(tmp_path) not in rendered
    assert ".raw_geometry-export-private-token" not in rendered
    assert isinstance(error.value.__cause__, FileNotFoundError)
    assert error.value.__cause__.errno == errno.ENOENT
    assert error.value.__cause__.filename is None
    assert error.value.__context__ is None
    assert error.value.__cause__.__context__ is None
    assert all(
        str(tmp_path) not in str(exception)
        for exception in _exception_graph(error.value)
    )


def test_permission_error_diagnostic_keeps_safe_cause_without_private_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private_root = tmp_path / ".raw_geometry-export-private-token"
    private_root.mkdir()
    path = private_root / "raw_geometry.stl"
    path.write_text("solid lattice\nendsolid lattice\n")

    def deny_open(candidate: str | bytes, _flags: int) -> int:
        raise PermissionError(errno.EACCES, "STL read denied", candidate)

    monkeypatch.setattr(stl_verifier.os, "open", deny_open)

    with pytest.raises(StlVerificationError) as error:
        verify_stl_mesh(path, expected_volume_mm3=1.0)

    rendered = "".join(
        traceback.format_exception(
            type(error.value), error.value, error.value.__traceback__
        )
    )
    assert "raw_geometry.stl" in str(error.value)
    assert isinstance(error.value.__cause__, PermissionError)
    assert error.value.__cause__.errno == errno.EACCES
    assert error.value.__cause__.filename is None
    assert error.value.__context__ is None
    assert error.value.__cause__.__context__ is None
    assert all(
        str(tmp_path) not in str(exception)
        for exception in _exception_graph(error.value)
    )
    assert str(tmp_path) not in rendered
    assert ".raw_geometry-export-private-token" not in rendered


def test_stat_error_discards_raw_path_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / ".raw_geometry-export-private-token" / "raw_geometry.stl"
    path.parent.mkdir()
    _write_stl(path, _cube_triangles(), "ascii")

    def deny_stat(
        candidate: str | bytes, *, follow_symlinks: bool
    ) -> os.stat_result:
        assert follow_symlinks is False
        raise PermissionError(errno.EACCES, "stat denied", candidate)

    monkeypatch.setattr(stl_verifier.os, "stat", deny_stat)

    with pytest.raises(StlVerificationError) as error:
        verify_stl_mesh(path, expected_volume_mm3=1.0)

    assert isinstance(error.value.__cause__, PermissionError)
    assert error.value.__context__ is None
    assert error.value.__cause__.__context__ is None
    assert all(
        str(tmp_path) not in str(exception)
        for exception in _exception_graph(error.value)
    )


def test_parse_error_discards_raw_path_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / ".raw_geometry-export-private-token" / "raw_geometry.stl"
    path.parent.mkdir()
    _write_stl(path, _cube_triangles(), "ascii")

    def deny_parse(_triangles: object) -> tuple[int, int, list[int]]:
        raise OSError(errno.EIO, "parse denied", str(path))

    monkeypatch.setattr(stl_verifier, "_measure_topology", deny_parse)

    with pytest.raises(StlVerificationError) as error:
        verify_stl_mesh(path, expected_volume_mm3=1.0)

    assert isinstance(error.value.__cause__, OSError)
    assert error.value.__cause__.errno == errno.EIO
    assert error.value.__context__ is None
    assert error.value.__cause__.__context__ is None
    assert all(
        str(tmp_path) not in str(exception)
        for exception in _exception_graph(error.value)
    )


def test_directory_is_rejected(tmp_path: Path) -> None:
    directory = tmp_path / "mesh-directory.stl"
    directory.mkdir()

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(directory, expected_volume_mm3=1.0)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFO support")
def test_fifo_is_rejected_without_waiting_for_a_writer(tmp_path: Path) -> None:
    fifo = tmp_path / "mesh-fifo.stl"
    os.mkfifo(fifo)

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(fifo, expected_volume_mm3=1.0)


def test_embedded_nul_path_is_typed() -> None:
    with pytest.raises(StlVerificationError) as error:
        verify_stl_mesh("invalid\0mesh.stl", expected_volume_mm3=1.0)

    assert isinstance(error.value.__cause__, ValueError)
    assert "invalid" not in str(error.value.__cause__)


def test_oversized_sparse_file_is_rejected_before_parsing(tmp_path: Path) -> None:
    path = tmp_path / "oversized.stl"
    with path.open("wb") as stream:
        stream.truncate(512 * 1024 * 1024 + 1)

    with pytest.raises(StlVerificationError, match="byte safety limit"):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


def test_binary_triangle_limit_is_rejected_before_record_reads(
    tmp_path: Path,
) -> None:
    triangle_count = 500_001
    path = tmp_path / "too-many-triangles.stl"
    with path.open("wb") as stream:
        stream.write(b"triangle-limit".ljust(80, b"\0"))
        stream.write(struct.pack("<I", triangle_count))
        stream.truncate(84 + 50 * triangle_count)

    with pytest.raises(StlVerificationError, match="triangle safety limit"):
        verify_stl_mesh(path, expected_volume_mm3=1.0)


def test_expected_volume_mismatch_over_five_percent_is_rejected(
    tmp_path: Path,
) -> None:
    path = tmp_path / "volume-mismatch.stl"
    _write_stl(path, _cube_triangles(), "ascii")

    with pytest.raises(StlVerificationError) as error:
        verify_stl_mesh(path, expected_volume_mm3=1.06)

    diagnostic = str(error.value)
    assert "STL mesh volume differs from expected geometry" in diagnostic
    assert "measured_volume_mm3=1" in diagnostic
    assert "delta_fraction=" in diagnostic
    expected_text = diagnostic.split("expected_volume_mm3=", 1)[1].split(
        ",", 1
    )[0]
    maximum_text = diagnostic.split("maximum_delta=", 1)[1]
    assert float(expected_text) == pytest.approx(1.06)
    assert float(maximum_text) == pytest.approx(0.05)
    assert str(tmp_path) not in diagnostic


@pytest.mark.parametrize(
    "expected_volume_mm3",
    (0.0, -1.0, math.nan, math.inf),
    ids=("zero", "negative", "nan", "infinity"),
)
def test_invalid_expected_volume_is_rejected(
    tmp_path: Path, expected_volume_mm3: float
) -> None:
    path = tmp_path / "invalid-expected-volume.stl"
    _write_stl(path, _cube_triangles(), "ascii")

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(path, expected_volume_mm3=expected_volume_mm3)


@pytest.mark.parametrize(
    "maximum_volume_delta_fraction",
    (-1.0, math.nan, math.inf),
    ids=("negative", "nan", "infinity"),
)
def test_invalid_maximum_volume_delta_is_rejected(
    tmp_path: Path, maximum_volume_delta_fraction: float
) -> None:
    path = tmp_path / "invalid-maximum-delta.stl"
    _write_stl(path, _cube_triangles(), "ascii")

    with pytest.raises(StlVerificationError):
        verify_stl_mesh(
            path,
            expected_volume_mm3=1.0,
            maximum_volume_delta_fraction=maximum_volume_delta_fraction,
        )


def test_zero_maximum_volume_delta_is_allowed(tmp_path: Path) -> None:
    path = tmp_path / "zero-maximum-delta.stl"
    _write_stl(path, _cube_triangles(), "ascii")
    baseline = verify_stl_mesh(path, expected_volume_mm3=1.0)

    measurements = verify_stl_mesh(
        path,
        expected_volume_mm3=baseline.volume_mm3,
        maximum_volume_delta_fraction=0.0,
    )

    assert measurements.volume_delta_fraction == 0.0
    assert measurements.maximum_allowed_volume_delta_fraction == 0.0


def test_measurement_metadata_fields(tmp_path: Path) -> None:
    path = tmp_path / "metadata.stl"
    _write_stl(path, _cube_triangles(), "ascii")

    measurements = verify_stl_mesh(
        path,
        expected_volume_mm3=1.0,
        maximum_volume_delta_fraction=0.0125,
    )

    assert measurements.format == "ascii"
    assert measurements.triangle_count == 12
    assert measurements.manifold_edge_count == 18
    assert measurements.volume_mm3 == pytest.approx(1.0)
    assert measurements.volume_delta_fraction == pytest.approx(0.0)
    assert measurements.maximum_allowed_volume_delta_fraction == 0.0125


def test_measurements_as_metadata_has_exact_mapping() -> None:
    measurements = StlMeshMeasurements(
        format="binary",
        triangle_count=24,
        manifold_edge_count=36,
        volume_mm3=123.5,
        volume_delta_fraction=0.012,
        maximum_allowed_volume_delta_fraction=0.025,
    )

    assert measurements.as_metadata() == {
        "format": "binary",
        "triangle_count": 24,
        "manifold_edge_count": 36,
        "volume_mm3": 123.5,
        "volume_delta_fraction": 0.012,
        "maximum_allowed_volume_delta_fraction": 0.025,
        # Kernels emit exactly zero-area facets where a triangle fan closes on a
        # surface pole or axis.  They are dropped before the closure, manifold
        # and orientation proofs and reported separately, so a reader can always
        # see that facets were discarded and how many.  It stays in the exact
        # mapping deliberately: this evidence must never become invisible.
        "zero_area_facet_count": 0,
    }
