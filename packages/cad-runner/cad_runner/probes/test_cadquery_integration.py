"""Optional integration coverage against real CadQuery/OpenCascade geometry."""

from __future__ import annotations

import unittest

import pytest

try:
    import cadquery as cq
except ImportError:  # pragma: no cover - exercised only in minimal environments
    cq = None  # type: ignore[assignment]

from cad_runner.probes import (
    classify_faces,
    extract_circular_edges,
    extract_cylindrical_holes,
    probe_dimensions,
)


@unittest.skipUnless(cq is not None, "CadQuery is not installed")
class CadQueryProbeIntegrationTests(unittest.TestCase):
    def test_box_boundaries_and_dimensions(self) -> None:
        shape = cq.Workplane("XY").box(12.0, 6.0, 5.0).val()

        classified = classify_faces(shape)

        self.assertEqual(
            {direction: len(faces) for direction, faces in classified.items()},
            {
                "+x": 1,
                "-x": 1,
                "+y": 1,
                "-y": 1,
                "+z": 1,
                "-z": 1,
            },
        )
        assert probe_dimensions(shape) == pytest.approx(
            {"x": 12.0, "y": 6.0, "z": 5.0}
        )

    def test_through_hole_center_diameter_axis_and_length(self) -> None:
        shape = (
            cq.Workplane("XY")
            .box(10.0, 10.0, 4.0)
            .faces(">Z")
            .workplane()
            .hole(2.0)
            .val()
        )

        holes = extract_cylindrical_holes(shape)

        self.assertEqual(len(holes), 1)
        hole = holes[0]
        self.assertAlmostEqual(hole.center[0], 0.0, places=7)
        self.assertAlmostEqual(hole.center[1], 0.0, places=7)
        self.assertAlmostEqual(hole.center[2], 0.0, places=7)
        self.assertAlmostEqual(hole.diameter, 2.0, places=7)
        self.assertAlmostEqual(hole.length or 0.0, 4.0, places=7)
        self.assertAlmostEqual(abs(hole.axis[2]), 1.0, places=7)

        circular_edges = extract_circular_edges(shape)
        hole_rims = [
            edge
            for edge in circular_edges
            if abs(edge.diameter - 2.0) < 1e-7 and edge.is_closed is True
        ]
        self.assertEqual(len(hole_rims), 2)

    def test_external_cylinder_is_not_reported_as_a_hole(self) -> None:
        shape = cq.Workplane("XY").circle(3.0).extrude(5.0).val()

        self.assertEqual(extract_cylindrical_holes(shape), ())
        external = extract_cylindrical_holes(shape, include_external=True)

        self.assertEqual(len(external), 1)
        self.assertAlmostEqual(external[0].diameter, 6.0, places=7)
        self.assertAlmostEqual(external[0].center[2], 2.5, places=7)
        self.assertAlmostEqual(external[0].length or 0.0, 5.0, places=7)

    def test_open_cylindrical_side_groove_is_not_reported_as_a_hole(self) -> None:
        block = cq.Workplane("XY").box(10.0, 10.0, 4.0)
        side_cutter = (
            cq.Workplane("XY")
            .center(5.0, 0.0)
            .circle(2.0)
            .extrude(4.0, both=True)
        )
        shape = block.cut(side_cutter).val()

        self.assertEqual(extract_cylindrical_holes(shape), ())


if __name__ == "__main__":
    unittest.main()
