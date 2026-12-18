from __future__ import annotations

import math
from pathlib import Path

import cadquery as cq
import pytest
from cadquery import exporters

from cad_runner.runtime_diagnostics import diagnose_cadquery_exception
from cad_runner.stl_verifier import StlVerificationError, verify_stl_mesh
from cad_runner.topology_exporter import export_geometry_bundle


def _non_manifold_diagnostic(
    part: cq.Workplane,
    path: Path,
) -> tuple[str, str]:
    exporters.export(part, str(path), tolerance=0.05)
    with pytest.raises(StlVerificationError) as raised:
        verify_stl_mesh(path, expected_volume_mm3=part.val().Volume())
    diagnostic = diagnose_cadquery_exception(raised.value, None)
    assert diagnostic is not None
    return diagnostic


def _assert_actionable_non_manifold_diagnostic(
    diagnostic: tuple[str, str],
) -> None:
    error_type, error = diagnostic
    assert error_type == "StlNonManifoldEdgeError"
    assert error.startswith("STL non-manifold edge from (")
    assert " to (" in error
    assert "incident triangle count=4." in error
    assert "Likely tangent or coincident Boolean contact." in error
    assert "Additive solids must overlap by positive volume" in error
    assert "subtractive cutters must cross the target boundary" in error
    assert "Do not use face-, edge-, point-, or tangent-only contact." in error


def test_tangent_union_reports_edge_endpoints_and_boolean_repair_rule(
    tmp_path: Path,
) -> None:
    main = cq.Workplane("XY").circle(10).extrude(20)
    # The bridge begins exactly at the main cylinder's tangent line x=10.
    bridge = cq.Workplane("XY").transformed(offset=(15, 0, 10)).box(10, 10, 20)

    diagnostic = _non_manifold_diagnostic(main.union(bridge), tmp_path / "tangent-union.stl")

    _assert_actionable_non_manifold_diagnostic(diagnostic)
    assert "from (10,0,0) to (10,0,20)" in diagnostic[1]


def test_exporter_verifies_touching_solid_bodies_independently(
    tmp_path: Path,
) -> None:
    main = cq.Workplane("XY").circle(10).extrude(20)
    bridge = cq.Workplane("XY").transformed(offset=(15, 0, 10)).box(10, 10, 20)

    metadata = export_geometry_bundle(main.union(bridge), tmp_path)

    assert metadata["shape"]["solid_count"] == 2
    assert metadata["mesh"]["stl_verification"]["manifold_scope"] == (
        "per_declared_body"
    )
    assert metadata["mesh"]["stl_verification"]["body_count"] == 2
    assert (tmp_path / "raw_geometry.stl").is_file()


def test_strict_merged_mesh_still_rejects_touching_body_incidence(
    tmp_path: Path,
) -> None:
    main = cq.Workplane("XY").circle(10).extrude(20)
    bridge = cq.Workplane("XY").transformed(offset=(15, 0, 10)).box(10, 10, 20)

    diagnostic = _non_manifold_diagnostic(
        main.union(bridge),
        tmp_path / "strict-touching-bodies.stl",
    )

    _assert_actionable_non_manifold_diagnostic(diagnostic)
    assert "from (10,0,0) to (10,0,20)" in diagnostic[1]


def test_tangent_poppet_groove_cut_reports_edge_endpoints_and_boolean_repair_rule(
    tmp_path: Path,
) -> None:
    stem = cq.Workplane("XY").circle(3.5).extrude(30)
    part = stem
    # Each radius-1 cutter has its outermost point exactly at the radius-3.5
    # stem boundary. It is tangent instead of crossing the target boundary.
    for angle_deg in (0, 120, 240):
        x = 2.5 * math.cos(math.radians(angle_deg))
        y = 2.5 * math.sin(math.radians(angle_deg))
        groove = cq.Workplane("XY").circle(1).extrude(5).translate((x, y, 12))
        part = part.cut(groove)

    diagnostic = _non_manifold_diagnostic(part, tmp_path / "tangent-poppet-groove.stl")

    _assert_actionable_non_manifold_diagnostic(diagnostic)
