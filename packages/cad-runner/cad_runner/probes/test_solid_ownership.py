"""Regression tests for solid-aware cylindrical-hole deduplication."""

from __future__ import annotations

import unittest
from math import tau

from cad_runner.probes.holes import extract_cylindrical_holes

Vector3 = tuple[float, float, float]


class FakeVector:
    def __init__(self, coordinates: Vector3) -> None:
        self._coordinates = coordinates

    def toTuple(self) -> Vector3:
        return self._coordinates


class FakeAxis:
    def __init__(self) -> None:
        self._location = FakeVector((0.0, 0.0, 0.0))
        self._direction = FakeVector((0.0, 0.0, 1.0))

    def Location(self) -> FakeVector:
        return self._location

    def Direction(self) -> FakeVector:
        return self._direction


class FakePosition:
    def XDirection(self) -> FakeVector:
        return FakeVector((1.0, 0.0, 0.0))

    def YDirection(self) -> FakeVector:
        return FakeVector((0.0, 1.0, 0.0))


class FakeCylinder:
    def __init__(self, radius: float) -> None:
        self._axis = FakeAxis()
        self._position = FakePosition()
        self._radius = radius

    def Axis(self) -> FakeAxis:
        return self._axis

    def Position(self) -> FakePosition:
        return self._position

    def Radius(self) -> float:
        return self._radius


class FakeSurfaceAdaptor:
    def __init__(
        self, cylinder: FakeCylinder, axial_range: tuple[float, float]
    ) -> None:
        self._cylinder = cylinder
        self._axial_range = axial_range

    def Cylinder(self) -> FakeCylinder:
        return self._cylinder

    def FirstUParameter(self) -> float:
        return 0.0

    def LastUParameter(self) -> float:
        return tau

    def FirstVParameter(self) -> float:
        return self._axial_range[0]

    def LastVParameter(self) -> float:
        return self._axial_range[1]


class FakeCylindricalFace:
    """Full inward cylinder carrying an exact axial interval."""

    def __init__(
        self, axial_range: tuple[float, float], radius: float = 2.0
    ) -> None:
        self._radius = radius
        self._geomAdaptor = FakeSurfaceAdaptor(
            FakeCylinder(radius), axial_range
        )

    def geomType(self) -> str:
        return "CYLINDER"

    def positionAt(self, _u: float, v: float) -> FakeVector:
        return FakeVector((self._radius, 0.0, v))

    def normalAt(self, _point: object | None = None) -> FakeVector:
        return FakeVector((-1.0, 0.0, 0.0))


class FakeSolid:
    def __init__(self, *faces: FakeCylindricalFace) -> None:
        self._faces = faces

    def Faces(self) -> tuple[FakeCylindricalFace, ...]:
        return self._faces


class FakeMultiSolidShape:
    def __init__(
        self,
        faces: tuple[FakeCylindricalFace, ...],
        solids: tuple[FakeSolid, ...],
    ) -> None:
        self._faces = faces
        self._solids = solids

    def Faces(self) -> tuple[FakeCylindricalFace, ...]:
        return self._faces

    def Solids(self) -> tuple[FakeSolid, ...]:
        return self._solids


class FakeShapeWithoutSolidMetadata:
    def __init__(self, *faces: FakeCylindricalFace) -> None:
        self._faces = faces

    def Faces(self) -> tuple[FakeCylindricalFace, ...]:
        return self._faces


def _touching_faces() -> tuple[FakeCylindricalFace, FakeCylindricalFace]:
    return FakeCylindricalFace((0.0, 2.0)), FakeCylindricalFace((2.0, 5.0))


class SolidOwnershipRegressionTests(unittest.TestCase):
    def test_touching_cylinders_owned_by_different_solids_stay_distinct(
        self,
    ) -> None:
        lower, upper = _touching_faces()
        shape = FakeMultiSolidShape(
            (lower, upper), (FakeSolid(lower), FakeSolid(upper))
        )

        holes = extract_cylindrical_holes(shape)

        self.assertEqual(len(holes), 2)
        self.assertEqual(
            tuple(hole.face_indices for hole in holes), ((0,), (1,))
        )
        self.assertEqual(tuple(hole.length for hole in holes), (2.0, 3.0))

    def test_axially_split_faces_owned_by_one_solid_merge(self) -> None:
        lower, upper = _touching_faces()
        shape = FakeMultiSolidShape(
            (lower, upper), (FakeSolid(lower, upper),)
        )

        holes = extract_cylindrical_holes(shape)

        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].center, (0.0, 0.0, 2.5))
        self.assertEqual(holes[0].length, 5.0)
        self.assertEqual(holes[0].face_indices, (0, 1))

    def test_missing_solid_metadata_preserves_geometric_merge(self) -> None:
        lower, upper = _touching_faces()

        holes = extract_cylindrical_holes(
            FakeShapeWithoutSolidMetadata(lower, upper)
        )

        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].length, 5.0)
        self.assertEqual(holes[0].face_indices, (0, 1))


if __name__ == "__main__":
    unittest.main()
