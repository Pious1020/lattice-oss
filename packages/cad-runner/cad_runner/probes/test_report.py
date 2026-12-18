"""Integration tests for the combined dimensional probe report."""

from __future__ import annotations

import json
import unittest

from cad_runner.probes.report import analyze_shape, dimensional_report
from cad_runner.probes.test_faces_thickness import _box_shape
from cad_runner.probes.test_holes import (
    FakeCircle,
    FakeCircularEdge,
    FakeCylinder,
    FakeCylindricalFace,
)


class _CombinedProbeShape:
    """Box boundaries plus one circular edge and one cylindrical hole face."""

    def __init__(self) -> None:
        box = _box_shape()
        cylinder = FakeCylinder(
            (4.0, 0.0, 1.0),
            (0.0, 0.0, 1.0),
            1.0,
        )
        self.hole_face = FakeCylindricalFace(
            cylinder,
            (1.0, 3.5, 6.0),
            (-1.0, 0.0, 0.0),
        )
        self.circular_edge = FakeCircularEdge(
            FakeCircle((4.0, 0.0, 6.0), (0.0, 0.0, 1.0), 1.0)
        )
        self._faces = (*box.Faces(), self.hole_face)
        self._bounding_box = box.BoundingBox()

    def Faces(self) -> tuple[object, ...]:
        return self._faces

    def Edges(self) -> tuple[object, ...]:
        return (self.circular_edge,)

    def BoundingBox(self) -> object:
        return self._bounding_box


class CombinedReportTests(unittest.TestCase):
    def test_analyze_shape_composes_every_probe_result(self) -> None:
        shape = _CombinedProbeShape()

        profile = analyze_shape(shape)

        self.assertEqual(
            {
                direction: tuple(item.face_index for item in records)
                for direction, records in profile.faces.items()
            },
            {
                "+x": (0,),
                "-x": (1,),
                "+y": (2,),
                "-y": (3,),
                "+z": (4,),
                "-z": (5,),
            },
        )
        self.assertEqual(
            {
                axis: measurement.distance
                for axis, measurement in profile.thicknesses.items()
            },
            {"x": 12.0, "y": 6.0, "z": 5.0},
        )

        self.assertEqual(len(profile.circular_edges), 1)
        circular_edge = profile.circular_edges[0]
        self.assertEqual(circular_edge.center, (4.0, 0.0, 6.0))
        self.assertEqual(circular_edge.diameter, 2.0)
        self.assertEqual(circular_edge.axis, (0.0, 0.0, 1.0))
        self.assertIs(circular_edge.original_edge, shape.circular_edge)

        self.assertEqual(len(profile.holes), 1)
        hole = profile.holes[0]
        self.assertEqual(hole.center, (4.0, 0.0, 3.5))
        self.assertEqual(hole.diameter, 2.0)
        self.assertEqual(hole.axis, (0.0, 0.0, 1.0))
        self.assertEqual(hole.length, 5.0)
        self.assertEqual(hole.face_indices, (6,))

    def test_dimensional_report_is_json_safe_without_backend_handles(self) -> None:
        report = dimensional_report(_CombinedProbeShape())

        decoded = json.loads(json.dumps(report, sort_keys=True))

        self.assertEqual(
            set(decoded),
            {"faces", "thicknesses", "holes", "circular_edges"},
        )
        for direction, records in decoded["faces"].items():
            self.assertEqual(len(records), 1)
            for record in records:
                self.assertEqual(record["direction"], direction)
                self.assertEqual(
                    set(record),
                    {
                        "direction",
                        "face_index",
                        "center",
                        "normal",
                        "area",
                        "surface_type",
                    },
                )

        for axis, measurement in decoded["thicknesses"].items():
            self.assertEqual(measurement["axis"], axis)
            self.assertEqual(measurement["negative_direction"], f"-{axis}")
            self.assertEqual(measurement["positive_direction"], f"+{axis}")
            self.assertEqual(
                set(measurement),
                {
                    "axis",
                    "distance",
                    "negative_direction",
                    "positive_direction",
                    "negative_face_indices",
                    "positive_face_indices",
                },
            )

        self.assertEqual(decoded["holes"][0]["axis"], [0.0, 0.0, 1.0])
        self.assertEqual(
            set(decoded["holes"][0]),
            {"center", "diameter", "axis", "length", "face_indices"},
        )
        self.assertEqual(
            decoded["circular_edges"][0]["axis"],
            [0.0, 0.0, 1.0],
        )
        self.assertEqual(
            set(decoded["circular_edges"][0]),
            {
                "edge_index",
                "center",
                "diameter",
                "axis",
                "is_closed",
                "sweep_radians",
            },
        )
        self.assertIsNone(decoded["circular_edges"][0]["is_closed"])
        self.assertIsNone(decoded["circular_edges"][0]["sweep_radians"])


if __name__ == "__main__":
    unittest.main()
