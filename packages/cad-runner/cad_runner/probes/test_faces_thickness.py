"""Unit tests for planar face classification and thickness probes."""

from __future__ import annotations

import unittest

from cad_runner.probes.faces import (
    BOUNDARY_DIRECTIONS,
    classify_face_direction,
    classify_faces,
)
from cad_runner.probes.thickness import measure_thickness, probe_dimensions


class _Vector:
    def __init__(self, x: float, y: float, z: float) -> None:
        self.x = x
        self.y = y
        self.z = z

    def toTuple(self) -> tuple[float, float, float]:
        return (self.x, self.y, self.z)


class _Face:
    def __init__(
        self,
        center: tuple[float, float, float],
        normal: tuple[float, float, float],
        *,
        geometry_type: str = "PLANE",
        area: float = 1.0,
    ) -> None:
        self._center = _Vector(*center)
        self._normal = _Vector(*normal)
        self._geometry_type = geometry_type
        self._area = area

    def Center(self) -> _Vector:
        return self._center

    def normalAt(self) -> _Vector:
        return self._normal

    def geomType(self) -> str:
        return self._geometry_type

    def Area(self) -> float:
        return self._area


class _BoundingBox:
    def __init__(
        self,
        xmin: float,
        xmax: float,
        ymin: float,
        ymax: float,
        zmin: float,
        zmax: float,
    ) -> None:
        self.xmin = xmin
        self.xmax = xmax
        self.ymin = ymin
        self.ymax = ymax
        self.zmin = zmin
        self.zmax = zmax


class _Shape:
    def __init__(self, faces: list[_Face], bounding_box: _BoundingBox) -> None:
        self._faces = faces
        self._bounding_box = bounding_box

    def Faces(self) -> list[_Face]:
        return list(self._faces)

    def BoundingBox(self) -> _BoundingBox:
        return self._bounding_box


def _box_shape() -> _Shape:
    bounds = _BoundingBox(-2.0, 10.0, -3.0, 3.0, 1.0, 6.0)
    faces = [
        _Face((10.0, 0.0, 3.5), (1.0, 0.0, 0.0), area=30.0),
        _Face((-2.0, 0.0, 3.5), (-1.0, 0.0, 0.0), area=30.0),
        _Face((4.0, 3.0, 3.5), (0.0, 1.0, 0.0), area=60.0),
        _Face((4.0, -3.0, 3.5), (0.0, -1.0, 0.0), area=60.0),
        _Face((4.0, 0.0, 6.0), (0.0, 0.0, 1.0), area=72.0),
        _Face((4.0, 0.0, 1.0), (0.0, 0.0, -1.0), area=72.0),
    ]
    return _Shape(faces, bounds)


def _record(
    face_index: int,
    center: tuple[float, float, float],
    normal: tuple[float, float, float],
    *,
    surface_type: str = "PLANE",
) -> dict[str, object]:
    return {
        "face_index": face_index,
        "center": center,
        "normal": normal,
        "surface_type": surface_type,
    }


class FaceClassificationTests(unittest.TestCase):
    def test_classifies_all_six_box_directions(self) -> None:
        classified = classify_faces(_box_shape())

        self.assertEqual(tuple(classified), BOUNDARY_DIRECTIONS)
        self.assertEqual(
            {direction: len(records) for direction, records in classified.items()},
            {direction: 1 for direction in BOUNDARY_DIRECTIONS},
        )
        for direction, records in classified.items():
            self.assertEqual(records[0].direction, direction)

    def test_rejects_normal_outside_angular_tolerance(self) -> None:
        tilted = _Face((1.0, 0.0, 0.0), (1.0, 0.2, 0.0))

        self.assertIsNone(classify_face_direction(tilted, 5.0))
        self.assertEqual(classify_face_direction(tilted, 15.0), "+x")

    def test_non_planar_boundary_face_is_skipped_gracefully(self) -> None:
        shape = _Shape(
            [
                _Face(
                    (-1.0, 0.0, 0.0),
                    (-1.0, 0.0, 0.0),
                    geometry_type="CYLINDER",
                ),
                _Face(
                    (1.0, 0.0, 0.0),
                    (1.0, 0.0, 0.0),
                    geometry_type="CYLINDER",
                ),
            ],
            _BoundingBox(-1.0, 1.0, -1.0, 1.0, -1.0, 1.0),
        )

        classified = classify_faces(shape)

        self.assertTrue(all(not records for records in classified.values()))
        classifications = {
            "-x": [_record(0, (-1.0, 0.0, 0.0), (-1.0, 0.0, 0.0))],
            "+x": [_record(1, (1.0, 0.0, 0.0), (1.0, 0.0, 0.0))],
        }
        self.assertEqual(measure_thickness(shape, classifications), {})


class ThicknessProbeTests(unittest.TestCase):
    def test_measures_exact_xyz_box_thicknesses(self) -> None:
        dimensions = probe_dimensions(_box_shape())

        self.assertEqual(dimensions, {"x": 12.0, "y": 6.0, "z": 5.0})

    def test_reports_provenance_for_winning_split_face_pair(self) -> None:
        faces = [
            _Face((0.0, 0.0, 0.0), (-1.0, 0.0, 0.0)),
            _Face((2.0, 1.0, 0.0), (-1.0, 0.0, 0.0)),
            _Face((10.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
            _Face((5.0, 1.0, 0.0), (1.0, 0.0, 0.0)),
        ]
        shape = _Shape(faces, _BoundingBox(0.0, 10.0, 0.0, 1.0, 0.0, 0.0))
        classifications = {
            "-x": [
                _record(0, (0.0, 0.0, 0.0), (-1.0, 0.0, 0.0)),
                _record(1, (2.0, 1.0, 0.0), (-1.0, 0.0, 0.0)),
            ],
            "+x": [
                _record(2, (10.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
                _record(3, (5.0, 1.0, 0.0), (1.0, 0.0, 0.0)),
            ],
        }

        measurement = measure_thickness(shape, classifications)["x"]

        self.assertEqual(measurement.distance, 3.0)
        self.assertEqual(measurement.negative_face_indices, (1,))
        self.assertEqual(measurement.positive_face_indices, (3,))

    def test_omits_axis_when_opposite_face_is_missing(self) -> None:
        shape = _Shape(
            [_Face((0.0, 0.0, 0.0), (-1.0, 0.0, 0.0))],
            _BoundingBox(0.0, 1.0, 0.0, 1.0, 0.0, 1.0),
        )
        classifications = {
            "-x": [_record(0, (0.0, 0.0, 0.0), (-1.0, 0.0, 0.0))]
        }

        self.assertNotIn("x", measure_thickness(shape, classifications))


if __name__ == "__main__":
    unittest.main()
