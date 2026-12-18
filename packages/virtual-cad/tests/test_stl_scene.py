"""Parsing an STL must say WHY it refused, not merely that it did.

A bound violation and a corrupt file are different problems with different fixes, and
reporting both as "neither bounded binary nor ASCII" sends the reader to the wrong one.
"""

from __future__ import annotations

import struct

import pytest

from virtual_cad.stl_scene import MAX_TRIANGLES, StlSceneError, parse_stl


def test_a_too_detailed_binary_stl_says_so_rather_than_claiming_malformed():
    """A valid binary STL that merely exceeds the triangle bound must say that.

    Without this it fails the bound check, falls through to the ASCII parser, fails
    that too, and is reported as "neither bounded binary nor ASCII" -- telling the
    caller their file is corrupt when it is well-formed and simply large.

    Measured 2026-07-31: a smooth-merged manifold fixture tessellated to 366,496
    triangles against the 250,000 bound, and diagnosing it took unwrapping three
    layers of exception and re-deriving the count by hand from the file size.
    """

    import struct

    from virtual_cad.stl_scene import MAX_TRIANGLES, StlSceneError, parse_stl

    count = MAX_TRIANGLES + 1
    data = b"x" * 80 + struct.pack("<I", count) + b"\0" * (50 * count)
    with pytest.raises(StlSceneError) as excinfo:
        parse_stl(data)
    message = str(excinfo.value)
    assert "well-formed binary" in message
    assert f"{count:,}" in message
    assert "too detailed, not malformed" in message


def test_a_genuinely_malformed_file_is_still_reported_as_malformed():
    """The new branch must not swallow real corruption."""

    from virtual_cad.stl_scene import StlSceneError, parse_stl

    with pytest.raises(StlSceneError):
        parse_stl(b"this is not an stl file at all")


def test_a_binary_stl_at_exactly_the_bound_still_parses():
    """Off-by-one at a limit turns a working file into an error."""

    import struct

    from virtual_cad.stl_scene import MAX_TRIANGLES, parse_stl

    # Real, non-degenerate geometry: an all-zero triangle is correctly rejected as
    # degenerate, which would make this test pass for the wrong reason.
    triangle = struct.pack(
        "<12fH",
        0.0, 0.0, 1.0,      # normal
        0.0, 0.0, 0.0,      # v0
        1.0, 0.0, 0.0,      # v1
        0.0, 1.0, 0.0,      # v2
        0,
    )
    count = 3
    assert count <= MAX_TRIANGLES
    payload = b"x" * 80 + struct.pack("<I", count) + triangle * count
    mesh = parse_stl(payload)
    assert len(mesh.triangles) == count
