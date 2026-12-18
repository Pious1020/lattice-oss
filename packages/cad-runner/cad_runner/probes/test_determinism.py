"""Determinism and topology-owner lookup regressions for geometry probes."""

from __future__ import annotations

import unittest
from math import tau

from cad_runner.probes.holes import extract_cylindrical_holes
from cad_runner.probes.thickness import measure_thickness

Vector3 = tuple[float, float, float]


def _record(
    face_index: int,
    center: Vector3,
    normal: Vector3,
) -> dict[str, object]:
    return {
        "face_index": face_index,
        "center": center,
        "normal": normal,
        "surface_type": "PLANE",
    }


class _TopologyCounter:
    def __init__(self) -> None:
        self.hash_code_calls = 0
        self.is_same_calls = 0


class _Vector:
    def __init__(self, coordinates: Vector3) -> None:
        self._coordinates = coordinates

    def toTuple(self) -> Vector3:
        return self._coordinates


class _Axis:
    def Location(self) -> _Vector:
        return _Vector((0.0, 0.0, 0.0))

    def Direction(self) -> _Vector:
        return _Vector((0.0, 0.0, 1.0))


class _Position:
    def XDirection(self) -> _Vector:
        return _Vector((1.0, 0.0, 0.0))

    def YDirection(self) -> _Vector:
        return _Vector((0.0, 1.0, 0.0))


class _Cylinder:
    def Axis(self) -> _Axis:
        return _Axis()

    def Position(self) -> _Position:
        return _Position()

    def Radius(self) -> float:
        return 2.0


class _SurfaceAdaptor:
    def Cylinder(self) -> _Cylinder:
        return _Cylinder()

    def FirstUParameter(self) -> float:
        return 0.0

    def LastUParameter(self) -> float:
        return tau

    def FirstVParameter(self) -> float:
        return 0.0

    def LastVParameter(self) -> float:
        return 2.0


class _TopologyFace:
    """A CadQuery-like face wrapper with stable topology but unstable identity."""

    def __init__(
        self,
        topology_key: int,
        counter: _TopologyCounter,
        *,
        hash_key: int | None = None,
    ) -> None:
        self._topology_key = topology_key
        self._hash_key = topology_key if hash_key is None else hash_key
        self._counter = counter
        self._geomAdaptor = _SurfaceAdaptor()

    def hashCode(self) -> int:
        self._counter.hash_code_calls += 1
        return self._hash_key

    def isSame(self, other: object) -> bool:
        self._counter.is_same_calls += 1
        return (
            isinstance(other, _TopologyFace)
            and self._topology_key == other._topology_key
        )

    def geomType(self) -> str:
        return "CYLINDER"

    def positionAt(self, _u: float, v: float) -> _Vector:
        return _Vector((2.0, 0.0, v))

    def normalAt(self, _point: object | None = None) -> _Vector:
        return _Vector((-1.0, 0.0, 0.0))


class _HashOnlyFace(_TopologyFace):
    """A topology face whose only callable lookup metadata is ``hashCode``."""

    isSame = None


class _Solid:
    def __init__(self, faces: tuple[_TopologyFace, ...]) -> None:
        self._faces = faces

    def Faces(self) -> tuple[_TopologyFace, ...]:
        return self._faces


class _Compound:
    def __init__(
        self,
        faces: tuple[_TopologyFace, ...],
        solids: tuple[_Solid, ...],
    ) -> None:
        self._faces = faces
        self._solids = solids

    def Faces(self) -> tuple[_TopologyFace, ...]:
        return self._faces

    def Solids(self) -> tuple[_Solid, ...]:
        return self._solids


class ThicknessDeterminismTests(unittest.TestCase):
    def test_equal_separations_choose_lowest_face_pair_in_any_record_order(
        self,
    ) -> None:
        negative = (
            _record(7, (0.0, 7.0, 0.0), (-1.0, 0.0, 0.0)),
            _record(2, (0.0, 2.0, 0.0), (-1.0, 0.0, 0.0)),
        )
        positive = (
            _record(9, (4.0, 9.0, 0.0), (1.0, 0.0, 0.0)),
            _record(4, (4.0, 4.0, 0.0), (1.0, 0.0, 0.0)),
        )

        for negative_order in (negative, tuple(reversed(negative))):
            for positive_order in (positive, tuple(reversed(positive))):
                with self.subTest(
                    negative=tuple(
                        record["face_index"] for record in negative_order
                    ),
                    positive=tuple(
                        record["face_index"] for record in positive_order
                    ),
                ):
                    measurement = measure_thickness(
                        object(),
                        {"-x": negative_order, "+x": positive_order},
                    )["x"]

                    self.assertEqual(measurement.distance, 4.0)
                    self.assertEqual(measurement.negative_face_indices, (2,))
                    self.assertEqual(measurement.positive_face_indices, (4,))


class SolidOwnerLookupPerformanceTests(unittest.TestCase):
    def test_hash_index_matches_wrappers_without_quadratic_topology_scan(
        self,
    ) -> None:
        face_count = 20
        owner_boundary = face_count // 2
        counter = _TopologyCounter()
        shape_faces = tuple(
            _TopologyFace(topology_key, counter)
            for topology_key in range(face_count)
        )
        first_owner_faces = tuple(
            _TopologyFace(topology_key, counter)
            for topology_key in range(owner_boundary)
        )
        second_owner_faces = tuple(
            _TopologyFace(topology_key, counter)
            for topology_key in range(owner_boundary, face_count)
        )
        shape = _Compound(
            shape_faces,
            (_Solid(first_owner_faces), _Solid(second_owner_faces)),
        )

        holes = extract_cylindrical_holes(shape)

        self.assertCountEqual(
            [hole.face_indices for hole in holes],
            (
                tuple(range(owner_boundary)),
                tuple(range(owner_boundary, face_count)),
            ),
        )
        self.assertGreaterEqual(counter.hash_code_calls, face_count)
        self.assertLess(counter.hash_code_calls, face_count * 3)
        self.assertGreaterEqual(counter.is_same_calls, face_count)
        self.assertLess(counter.is_same_calls, face_count * 3)

    def test_hash_collisions_still_resolve_and_merge_same_owner_faces(
        self,
    ) -> None:
        counter = _TopologyCounter()
        colliding_hash = 7
        shape_faces = tuple(
            _TopologyFace(
                topology_key,
                counter,
                hash_key=colliding_hash,
            )
            for topology_key in range(3)
        )
        first_owner_faces = tuple(
            _TopologyFace(
                topology_key,
                counter,
                hash_key=colliding_hash,
            )
            for topology_key in range(2)
        )
        second_owner_faces = (
            _TopologyFace(2, counter, hash_key=colliding_hash),
        )
        shape = _Compound(
            shape_faces,
            (_Solid(first_owner_faces), _Solid(second_owner_faces)),
        )

        holes = extract_cylindrical_holes(shape)

        self.assertCountEqual(
            [hole.face_indices for hole in holes],
            ((0, 1), (2,)),
        )

    def test_hash_collisions_do_not_assign_multi_owner_face(self) -> None:
        counter = _TopologyCounter()
        colliding_hash = 7
        shape_faces = tuple(
            _TopologyFace(
                topology_key,
                counter,
                hash_key=colliding_hash,
            )
            for topology_key in range(3)
        )
        first_owner_faces = (
            _TopologyFace(0, counter, hash_key=colliding_hash),
            _TopologyFace(2, counter, hash_key=colliding_hash),
        )
        second_owner_faces = (
            _TopologyFace(1, counter, hash_key=colliding_hash),
            _TopologyFace(2, counter, hash_key=colliding_hash),
        )
        shape = _Compound(
            shape_faces,
            (_Solid(first_owner_faces), _Solid(second_owner_faces)),
        )

        holes = extract_cylindrical_holes(shape)

        self.assertCountEqual(
            [hole.face_indices for hole in holes],
            ((0,), (1,), (2,)),
        )

    def test_unresolved_bridge_does_not_join_known_solid_owners(self) -> None:
        counter = _TopologyCounter()
        shape_faces = tuple(
            _TopologyFace(topology_key, counter)
            for topology_key in range(3)
        )
        shape = _Compound(
            shape_faces,
            (
                _Solid((_TopologyFace(0, counter),)),
                _Solid((_TopologyFace(2, counter),)),
            ),
        )

        holes = extract_cylindrical_holes(shape)

        self.assertCountEqual(
            [hole.face_indices for hole in holes],
            ((0,), (1,), (2,)),
        )

    def test_hash_only_faces_keep_exact_multi_solid_owners_separate(self) -> None:
        counter = _TopologyCounter()
        shape_faces = tuple(
            _HashOnlyFace(topology_key, counter)
            for topology_key in range(2)
        )
        shape = _Compound(
            shape_faces,
            tuple(
                _Solid((_HashOnlyFace(topology_key, counter),))
                for topology_key in range(2)
            ),
        )

        holes = extract_cylindrical_holes(shape)

        self.assertCountEqual(
            [hole.face_indices for hole in holes],
            ((0,), (1,)),
        )


if __name__ == "__main__":
    unittest.main()
