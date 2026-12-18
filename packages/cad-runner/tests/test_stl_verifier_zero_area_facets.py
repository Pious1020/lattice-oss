"""Zero-area facets at kernel poles must not condemn a valid closed solid.

OCC closes a triangle fan at a surface pole -- a sphere apex, a revolve seam,
the end of a bore -- by emitting a facet whose second and third corners are the
same point.  The facet has no area and describes no surface.  Before this was
handled, one such facet failed the whole part with "STL triangle N repeats a
vertex", which is why a perfectly manufacturable domed piston could never pass.

The guarantee is unchanged: the surviving mesh still has to prove closure,
2-manifoldness, consistent orientation and a positive volume.  These tests pin
both halves of that -- the zero-area facet is dropped and counted, and a facet
with three *distinct* corners is still fatal, because deleting one of those
would tear a real hole in the surface.
"""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from cad_runner.stl_verifier import (
    StlVerificationError,
    verify_stl_mesh,
)

_Vertex = tuple[float, float, float]
_Triangle = tuple[_Vertex, _Vertex, _Vertex]


def _unit_tetrahedron() -> list[_Triangle]:
    """A closed, outward-oriented tetrahedron of volume 1/6 mm^3."""

    a: _Vertex = (0.0, 0.0, 0.0)
    b: _Vertex = (1.0, 0.0, 0.0)
    c: _Vertex = (0.0, 1.0, 0.0)
    d: _Vertex = (0.0, 0.0, 1.0)
    return [(a, c, b), (a, b, d), (a, d, c), (b, c, d)]


def _write_binary_stl(path: Path, triangles: list[_Triangle]) -> Path:
    payload = bytearray(b"\0" * 80)
    payload += struct.pack("<I", len(triangles))
    for first, second, third in triangles:
        payload += struct.pack("<3f", 0.0, 0.0, 0.0)
        for vertex in (first, second, third):
            payload += struct.pack("<3f", *vertex)
        payload += struct.pack("<H", 0)
    path.write_bytes(bytes(payload))
    return path


def test_pole_facet_is_dropped_and_the_solid_still_verifies(tmp_path: Path) -> None:
    triangles = _unit_tetrahedron()
    # Exactly what a kernel emits where a fan closes on a pole: two corners are
    # one point, so the facet spans no area at all.
    pole: _Vertex = (0.0, 0.0, 1.0)
    triangles.append(((1.0, 0.0, 0.0), pole, pole))
    stl = _write_binary_stl(tmp_path / "pole.stl", triangles)

    measurements = verify_stl_mesh(stl, expected_volume_mm3=1.0 / 6.0)

    assert measurements.zero_area_facet_count == 1
    # The count reports proven surface triangles, not raw file records.
    assert measurements.triangle_count == 4
    assert measurements.as_metadata()["zero_area_facet_count"] == 1


def test_a_clean_mesh_reports_no_dropped_facets(tmp_path: Path) -> None:
    stl = _write_binary_stl(tmp_path / "clean.stl", _unit_tetrahedron())

    measurements = verify_stl_mesh(stl, expected_volume_mm3=1.0 / 6.0)

    assert measurements.zero_area_facet_count == 0
    assert measurements.triangle_count == 4


def test_a_sliver_with_three_distinct_corners_still_fails(tmp_path: Path) -> None:
    triangles = _unit_tetrahedron()
    # Collinear but distinct: all three of its edges are real, so removing it
    # would open a hole.  This must stay fatal rather than be swept up as a
    # pole artefact.
    triangles.append(((0.0, 0.0, 0.0), (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)))
    stl = _write_binary_stl(tmp_path / "sliver.stl", triangles)

    with pytest.raises(StlVerificationError, match="degenerate"):
        verify_stl_mesh(stl, expected_volume_mm3=1.0 / 6.0)


def test_dropping_a_facet_cannot_rescue_an_open_mesh(tmp_path: Path) -> None:
    # An open surface plus a pole facet must still fail: the fix removes facets
    # that prove nothing, it does not excuse a mesh that is genuinely not closed.
    triangles = _unit_tetrahedron()[:-1]
    pole: _Vertex = (0.0, 0.0, 1.0)
    triangles.append(((1.0, 0.0, 0.0), pole, pole))
    stl = _write_binary_stl(tmp_path / "open.stl", triangles)

    with pytest.raises(StlVerificationError, match="not closed"):
        verify_stl_mesh(stl, expected_volume_mm3=1.0 / 6.0)
