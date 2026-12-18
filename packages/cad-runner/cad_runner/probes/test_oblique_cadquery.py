"""CadQuery integration coverage for non-Z and blind cylindrical holes."""

from __future__ import annotations

import unittest

try:
    import cadquery as cq
except ImportError:  # pragma: no cover - exercised only in minimal environments
    cq = None  # type: ignore[assignment]

from cad_runner.probes import extract_cylindrical_holes


@unittest.skipUnless(cq is not None, "CadQuery is not installed")
class ObliqueCadQueryHoleTests(unittest.TestCase):
    def test_through_hole_along_global_x(self) -> None:
        block = (
            cq.Workplane("XY")
            .box(12.0, 10.0, 8.0, centered=(True, True, True))
            .val()
        )
        cutter = cq.Solid.makeCylinder(
            1.5,
            14.0,
            cq.Vector(-7.0, 0.0, 0.0),
            cq.Vector(1.0, 0.0, 0.0),
        )

        holes = extract_cylindrical_holes(block.cut(cutter))

        self.assertEqual(len(holes), 1)
        hole = holes[0]
        self.assertAlmostEqual(hole.axis[0], 1.0, delta=1e-6)
        self.assertAlmostEqual(hole.axis[1], 0.0, delta=1e-6)
        self.assertAlmostEqual(hole.axis[2], 0.0, delta=1e-6)
        self.assertAlmostEqual(hole.diameter, 3.0, delta=1e-6)
        for actual, expected in zip(hole.center, (0.0, 0.0, 0.0)):
            self.assertAlmostEqual(actual, expected, delta=1e-6)
        self.assertIsNotNone(hole.length)
        self.assertAlmostEqual(hole.length or 0.0, 12.0, delta=1e-6)

    def test_blind_hole_from_top_face_along_negative_z(self) -> None:
        depth = 3.25
        entry = (2.0, -1.0, 4.0)
        block = (
            cq.Workplane("XY")
            .box(12.0, 10.0, 8.0, centered=(True, True, True))
            .val()
        )
        cutter = cq.Solid.makeCylinder(
            1.0,
            depth + 0.5,
            cq.Vector(entry[0], entry[1], entry[2] + 0.5),
            cq.Vector(0.0, 0.0, -1.0),
        )

        holes = extract_cylindrical_holes(block.cut(cutter))

        self.assertEqual(len(holes), 1)
        hole = holes[0]
        expected_center = (entry[0], entry[1], entry[2] - depth / 2.0)
        for actual, expected in zip(hole.center, expected_center):
            self.assertAlmostEqual(actual, expected, delta=1e-6)
        self.assertIsNotNone(hole.length)
        self.assertAlmostEqual(hole.length or 0.0, depth, delta=1e-6)
        self.assertAlmostEqual(hole.diameter, 2.0, delta=1e-6)
        self.assertAlmostEqual(hole.axis[2], 1.0, delta=1e-6)


if __name__ == "__main__":
    unittest.main()
