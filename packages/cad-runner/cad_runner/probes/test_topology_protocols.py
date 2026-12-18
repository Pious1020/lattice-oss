"""Regression coverage for solid-owner topology hash protocols."""

from __future__ import annotations

import unittest
from collections import Counter
from math import cos, sin, sqrt, tau

from .holes import extract_cylindrical_holes


class _TopologyCalls:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    def compare(self, left: str, right: object) -> bool:
        right_token = getattr(right, "topology_token", None)
        self.calls.append((left, right_token))
        return left == right_token


class _Axis:
    @staticmethod
    def Location() -> tuple[float, float, float]:
        return (0.0, 0.0, 0.0)

    @staticmethod
    def Direction() -> tuple[float, float, float]:
        return (0.0, 0.0, 1.0)


class _CylinderPosition:
    @staticmethod
    def XDirection() -> tuple[float, float, float]:
        return (1.0, 0.0, 0.0)

    @staticmethod
    def YDirection() -> tuple[float, float, float]:
        return (0.0, 1.0, 0.0)


class _Cylinder:
    @staticmethod
    def Radius() -> float:
        return 1.0

    @staticmethod
    def Axis() -> _Axis:
        return _Axis()

    @staticmethod
    def Position() -> _CylinderPosition:
        return _CylinderPosition()


class _CylinderAdaptor:
    @staticmethod
    def Cylinder() -> _Cylinder:
        return _Cylinder()

    @staticmethod
    def FirstUParameter() -> float:
        return 0.0

    @staticmethod
    def LastUParameter() -> float:
        return tau

    @staticmethod
    def FirstVParameter() -> float:
        return 0.0

    @staticmethod
    def LastVParameter() -> float:
        return 2.0

    @staticmethod
    def Value(u: float, v: float) -> tuple[float, float, float]:
        return (cos(u), sin(u), v)


class _ComparableWrappedHash:
    def __init__(self, value: int) -> None:
        self.value = value

    def HashCode(self, _upper_bound: int | None = None) -> int:
        return self.value


class _GlobalWrappedHash:
    def __init__(self, value: int) -> None:
        self.value = value

    def HashCode(self, _upper_bound: int | None = None) -> int:
        return self.value


class _OwnedWrappedHash:
    def __init__(self, value: int) -> None:
        self.value = value

    def HashCode(self, _upper_bound: int | None = None) -> int:
        return self.value


class _CylinderFace:
    def __init__(
        self,
        topology_token: str,
        calls: _TopologyCalls,
        *,
        is_global: bool,
        wrapped: object,
    ) -> None:
        self.topology_token = topology_token
        self._calls = calls
        self._is_global = is_global
        self.wrapped = wrapped

    @staticmethod
    def geomType() -> str:
        return "CYLINDER"

    @staticmethod
    def _geomAdaptor() -> _CylinderAdaptor:
        return _CylinderAdaptor()

    @staticmethod
    def positionAt(u: float, v: float) -> tuple[float, float, float]:
        return (cos(u), sin(u), v)

    @staticmethod
    def normalAt(point: tuple[float, float, float]) -> tuple[float, float, float]:
        x, y, _z = point
        radius = sqrt(x * x + y * y)
        return (-x / radius, -y / radius, 0.0)

    def isSame(self, other: object) -> bool:
        if not self._is_global:
            raise AttributeError("owned wrappers do not initiate comparisons")
        return self._calls.compare(self.topology_token, other)


class _DualHashFace(_CylinderFace):
    def __init__(
        self,
        topology_token: str,
        calls: _TopologyCalls,
        *,
        is_global: bool,
        direct_hash: int,
        wrapped_hash: int,
    ) -> None:
        super().__init__(
            topology_token,
            calls,
            is_global=is_global,
            wrapped=_ComparableWrappedHash(wrapped_hash),
        )
        self._direct_hash = direct_hash

    def hashCode(self) -> int:
        return self._direct_hash


class _WrappedOnlyFace(_CylinderFace):
    pass


class _Solid:
    def __init__(self, *faces: _CylinderFace) -> None:
        self._faces = faces

    def Faces(self) -> tuple[_CylinderFace, ...]:
        return self._faces


class _Shape:
    def __init__(
        self,
        faces: tuple[_CylinderFace, ...],
        solids: tuple[_Solid, ...],
    ) -> None:
        self._faces = faces
        self._solids = solids

    def Faces(self) -> tuple[_CylinderFace, ...]:
        return self._faces

    def Solids(self) -> tuple[_Solid, ...]:
        return self._solids


class TopologyProtocolTests(unittest.TestCase):
    def test_secondary_wrapped_keys_keep_twenty_face_lookup_linear(self) -> None:
        calls = _TopologyCalls()
        global_faces: list[_CylinderFace] = []
        solids: list[_Solid] = []
        face_count = 20

        for index in range(face_count):
            token = f"face-{index}"
            wrapped_hash = 10_000 + index
            global_faces.append(
                _DualHashFace(
                    token,
                    calls,
                    is_global=True,
                    direct_hash=1_000 + index,
                    wrapped_hash=wrapped_hash,
                )
            )
            solids.append(
                _Solid(
                    _DualHashFace(
                        token,
                        calls,
                        is_global=False,
                        direct_hash=2_000 + index,
                        wrapped_hash=wrapped_hash,
                    )
                )
            )

        holes = extract_cylindrical_holes(
            _Shape(tuple(global_faces), tuple(solids))
        )

        self.assertEqual(len(holes), face_count)
        self.assertLessEqual(len(calls.calls), 2 * face_count)
        self.assertTrue(all(left == right for left, right in calls.calls))
        self.assertEqual(
            {left for left, _right in calls.calls},
            {f"face-{index}" for index in range(face_count)},
        )

    def test_wrapped_hashes_from_different_receiver_types_are_disjoint(self) -> None:
        calls = _TopologyCalls()
        global_face = _WrappedOnlyFace(
            "target",
            calls,
            is_global=True,
            wrapped=_GlobalWrappedHash(11),
        )
        matching_owner = _WrappedOnlyFace(
            "target",
            calls,
            is_global=False,
            wrapped=_OwnedWrappedHash(22),
        )
        numeric_decoy = _WrappedOnlyFace(
            "decoy",
            calls,
            is_global=False,
            wrapped=_OwnedWrappedHash(11),
        )

        holes = extract_cylindrical_holes(
            _Shape(
                (global_face,),
                (_Solid(matching_owner), _Solid(numeric_decoy)),
            )
        )

        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].face_indices, (0,))
        self.assertEqual(
            Counter(calls.calls),
            Counter({("target", "target"): 1, ("target", "decoy"): 1}),
        )

    def test_hash_collisions_are_verified_before_faces_share_an_owner(self) -> None:
        calls = _TopologyCalls()
        global_faces = tuple(
            _DualHashFace(
                token,
                calls,
                is_global=True,
                direct_hash=7,
                wrapped_hash=7,
            )
            for token in ("split-a", "split-b")
        )
        matching_owners = tuple(
            _DualHashFace(
                token,
                calls,
                is_global=False,
                direct_hash=7,
                wrapped_hash=7,
            )
            for token in ("split-a", "split-b")
        )
        decoy = _DualHashFace(
            "decoy",
            calls,
            is_global=False,
            direct_hash=7,
            wrapped_hash=7,
        )

        holes = extract_cylindrical_holes(
            _Shape(global_faces, (_Solid(*matching_owners), _Solid(decoy)))
        )

        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].face_indices, (0, 1))
        self.assertTrue(
            {
                ("split-a", "split-a"),
                ("split-a", "decoy"),
                ("split-b", "split-b"),
                ("split-b", "decoy"),
            }.issubset(calls.calls)
        )


if __name__ == "__main__":
    unittest.main()
