"""Regression tests for face orientation and shared-normal thickness logic."""

from __future__ import annotations

import math
import unittest

from cad_runner.probes.faces import (
    BOUNDARY_DIRECTIONS,
    classify_face_direction,
    classify_faces,
)
from cad_runner.probes.thickness import measure_thickness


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
        nested_normal: bool = False,
    ) -> None:
        self._center = _Vector(*center)
        self._normal = _Vector(*normal)
        self._nested_normal = nested_normal

    def Center(self) -> _Vector:
        return self._center

    def normalAt(self) -> _Vector | tuple[_Vector]:
        if self._nested_normal:
            return (self._normal,)
        return self._normal

    def geomType(self) -> str:
        return "PLANE"

    def Area(self) -> float:
        return 1.0


class _BoundingBox:
    def __init__(
        self,
        xmin: float,
        xmax: float,
        ymin: float = -1.0,
        ymax: float = 1.0,
        zmin: float = -1.0,
        zmax: float = 1.0,
    ) -> None:
        self.xmin = xmin
        self.xmax = xmax
        self.ymin = ymin
        self.ymax = ymax
        self.zmin = zmin
        self.zmax = zmax


class _Shape:
    def __init__(self, faces: list[_Face], bounds: _BoundingBox) -> None:
        self._faces = faces
        self._bounds = bounds

    def Faces(self) -> list[_Face]:
        return list(self._faces)

    def BoundingBox(self) -> _BoundingBox:
        return self._bounds


class _Workplane:
    def __init__(self, shape: _Shape) -> None:
        self._shape = shape

    def val(self) -> _Shape:
        return self._shape


def _record(
    face_index: int,
    center: tuple[float, float, float],
    normal: tuple[float, float, float],
) -> dict[str, object]:
    return {
        "face_index": face_index,
        "center": center,
        "normal": normal,
        "surface_type": "PLANE",
    }


class FaceOrientationRegressionTests(unittest.TestCase):
    def test_workplane_val_unwraps_for_classification_and_thickness(self) -> None:
        shape = _Shape(
            [
                _Face((0.0, 0.0, 0.0), (-1.0, 0.0, 0.0)),
                _Face((4.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
            ],
            _BoundingBox(0.0, 4.0),
        )
        workplane = _Workplane(shape)

        classified = classify_faces(workplane)
        measured = measure_thickness(workplane, classified)

        self.assertEqual([item.face_index for item in classified["-x"]], [0])
        self.assertEqual([item.face_index for item in classified["+x"]], [1])
        self.assertEqual(measured["x"].distance, 4.0)

    def test_normal_at_tuple_containing_vector_is_unwrapped(self) -> None:
        face = _Face(
            (0.0, 1.0, 0.0),
            (0.0, 1.0, 0.0),
            nested_normal=True,
        )

        self.assertEqual(classify_face_direction(face), "+y")

        shape = _Shape([face], _BoundingBox(-1.0, 1.0))
        classified = classify_faces(shape)
        self.assertEqual([item.face_index for item in classified["+y"]], [0])

    def test_near_cardinal_normal_obeys_angular_tolerance_boundary(self) -> None:
        tolerance = 5.0
        at_limit = math.radians(tolerance)
        outside = math.radians(tolerance + 0.01)
        accepted = _Face(
            (0.0, 0.0, 0.0),
            (math.cos(at_limit), math.sin(at_limit), 0.0),
        )
        rejected = _Face(
            (0.0, 0.0, 0.0),
            (math.cos(outside), math.sin(outside), 0.0),
        )

        self.assertEqual(classify_face_direction(accepted, tolerance), "+x")
        self.assertIsNone(classify_face_direction(rejected, tolerance))

    def test_angular_tolerance_above_ninety_is_invalid(self) -> None:
        face = _Face((1.0, 0.0, 0.0), (1.0, 0.0, 0.0))
        shape = _Shape([face], _BoundingBox(-1.0, 1.0))

        self.assertIsNone(classify_face_direction(face, 90.0001))
        self.assertEqual(
            classify_faces(shape, angular_tolerance_degrees=90.0001),
            {direction: [] for direction in BOUNDARY_DIRECTIONS},
        )
        self.assertEqual(
            measure_thickness(
                shape,
                classifications={},
                angular_tolerance_degrees=90.0001,
            ),
            {},
        )

    def test_noisy_antiparallel_faces_use_shared_normal_projection(self) -> None:
        negative_normal = (-1.0, -0.01, 0.0)
        positive_normal = (1.0, 0.02, 0.0)
        negative_center = (0.0, 0.0, 0.0)
        positive_center = (10.0, 3.0, 0.0)
        shape = _Shape(
            [
                _Face(negative_center, negative_normal),
                _Face(positive_center, positive_normal),
            ],
            _BoundingBox(0.0, 10.0, 0.0, 3.0),
        )
        classifications = {
            "-x": [_record(0, negative_center, negative_normal)],
            "+x": [_record(1, positive_center, positive_normal)],
        }

        measurement = measure_thickness(shape, classifications)["x"]

        negative_unit = _unit(negative_normal)
        positive_unit = _unit(positive_normal)
        shared_normal = _unit(
            tuple(
                positive - negative
                for positive, negative in zip(positive_unit, negative_unit)
            )
        )
        expected = sum(
            (positive - negative) * normal
            for positive, negative, normal in zip(
                positive_center,
                negative_center,
                shared_normal,
            )
        )
        self.assertAlmostEqual(measurement.distance, expected)
        self.assertNotAlmostEqual(measurement.distance, 10.0)

    def test_stale_out_of_range_classifications_are_omitted(self) -> None:
        shape = _Shape(
            [
                _Face((0.0, 0.0, 0.0), (-1.0, 0.0, 0.0)),
                _Face((5.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
            ],
            _BoundingBox(0.0, 5.0),
        )
        classifications = {
            "-x": [
                _record(0, (0.0, 0.0, 0.0), (-1.0, 0.0, 0.0)),
                _record(99, (-100.0, 0.0, 0.0), (-1.0, 0.0, 0.0)),
            ],
            "+x": [_record(1, (5.0, 0.0, 0.0), (1.0, 0.0, 0.0))],
        }

        measurement = measure_thickness(shape, classifications)["x"]
        self.assertEqual(measurement.distance, 5.0)
        self.assertEqual(measurement.negative_face_indices, (0,))

        stale_only = {
            "-x": [_record(98, (0.0, 0.0, 0.0), (-1.0, 0.0, 0.0))],
            "+x": [_record(99, (5.0, 0.0, 0.0), (1.0, 0.0, 0.0))],
        }
        self.assertEqual(measure_thickness(shape, stale_only), {})


def _unit(
    vector: tuple[float, float, float],
) -> tuple[float, float, float]:
    magnitude = math.sqrt(sum(component * component for component in vector))
    return tuple(component / magnitude for component in vector)


if __name__ == "__main__":
    unittest.main()
