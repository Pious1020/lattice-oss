"""Focused regressions for cylindrical-face UV sampling and slab coverage."""

from __future__ import annotations

import math
import unittest

from cad_runner.probes.holes import extract_cylindrical_holes

Vector3 = tuple[float, float, float]


class _Vector:
    def __init__(self, coordinates: Vector3) -> None:
        self._coordinates = coordinates

    def toTuple(self) -> Vector3:
        return self._coordinates


class _SurfacePoint(_Vector):
    def __init__(self, coordinates: Vector3, radial: Vector3) -> None:
        super().__init__(coordinates)
        self.radial = radial


class _Axis:
    def __init__(self, location: Vector3) -> None:
        self._location = _Vector(location)
        self._direction = _Vector((0.0, 0.0, 1.0))

    def Location(self) -> _Vector:
        return self._location

    def Direction(self) -> _Vector:
        return self._direction


class _Position:
    def XDirection(self) -> _Vector:
        return _Vector((1.0, 0.0, 0.0))

    def YDirection(self) -> _Vector:
        return _Vector((0.0, 1.0, 0.0))


class _Cylinder:
    def __init__(self, origin: Vector3, radius: float) -> None:
        self.origin = origin
        self.radius = radius
        self._axis = _Axis(origin)
        self._position = _Position()

    def Axis(self) -> _Axis:
        return self._axis

    def Radius(self) -> float:
        return self.radius

    def Position(self) -> _Position:
        return self._position

    def point_at(self, u: float, v: float) -> _SurfacePoint:
        radial = (math.cos(u), math.sin(u), 0.0)
        coordinates = (
            self.origin[0] + self.radius * radial[0],
            self.origin[1] + self.radius * radial[1],
            self.origin[2] + v,
        )
        return _SurfacePoint(coordinates, radial)


class _SurfaceAdaptor:
    """OCC-like adaptor whose ``Value`` always consumes native UV values."""

    def __init__(
        self,
        cylinder: _Cylinder,
        u_interval: tuple[float, float] | None,
        v_interval: tuple[float, float] | None,
    ) -> None:
        self._cylinder = cylinder
        self._u_interval = u_interval
        self._v_interval = v_interval

    def Cylinder(self) -> _Cylinder:
        return self._cylinder

    def FirstUParameter(self) -> float:
        if self._u_interval is None:
            raise RuntimeError("U bounds unavailable")
        return self._u_interval[0]

    def LastUParameter(self) -> float:
        if self._u_interval is None:
            raise RuntimeError("U bounds unavailable")
        return self._u_interval[1]

    def FirstVParameter(self) -> float:
        if self._v_interval is None:
            raise RuntimeError("V bounds unavailable")
        return self._v_interval[0]

    def LastVParameter(self) -> float:
        if self._v_interval is None:
            raise RuntimeError("V bounds unavailable")
        return self._v_interval[1]

    def Value(self, u: float, v: float) -> _SurfacePoint:
        return self._cylinder.point_at(u, v)


class _CylindricalFace:
    def __init__(
        self,
        *,
        origin: Vector3 = (0.0, 0.0, 0.0),
        radius: float = 2.0,
        u_interval: tuple[float, float] | None = (0.0, math.tau),
        v_interval: tuple[float, float] | None = (0.0, 4.0),
        normalized_position_at: bool = False,
        lose_positions_after_normal: bool = False,
    ) -> None:
        cylinder = _Cylinder(origin, radius)
        self._geomAdaptor = _SurfaceAdaptor(
            cylinder, u_interval, v_interval
        )
        self._u_interval = u_interval
        self._v_interval = v_interval
        self._normalized_position_at = normalized_position_at
        self._lose_positions_after_normal = lose_positions_after_normal
        self._positions_lost = False

    def geomType(self) -> str:
        return "CYLINDER"

    @staticmethod
    def _denormalize(
        parameter: float, interval: tuple[float, float] | None
    ) -> float:
        if interval is None:
            return parameter
        first, last = interval
        return first + parameter * (last - first)

    def positionAt(self, u: float, v: float) -> _SurfacePoint:
        if self._positions_lost:
            raise RuntimeError("surface points unavailable")
        if self._normalized_position_at:
            u = self._denormalize(u, self._u_interval)
            v = self._denormalize(v, self._v_interval)
        return self._geomAdaptor.Value(u, v)

    def normalAt(self, point: object | None = None) -> _Vector | None:
        if not isinstance(point, _SurfacePoint):
            return None
        if self._lose_positions_after_normal:
            # Normal classification invalidates any later backend point lookup,
            # while points already captured in the current snapshot stay valid.
            self._positions_lost = True
        return _Vector(tuple(-component for component in point.radial))


class _Shape:
    def __init__(self, *faces: _CylindricalFace) -> None:
        self._faces = faces

    def Faces(self) -> tuple[_CylindricalFace, ...]:
        return self._faces


class DualModeUvSamplingTests(unittest.TestCase):
    def test_native_and_normalized_position_at_produce_identical_hole(self) -> None:
        options = {
            "origin": (3.0, -4.0, 10.0),
            "radius": 1.5,
            "u_interval": (0.7, 0.7 + math.tau),
            "v_interval": (-2.0, 6.0),
        }
        native = extract_cylindrical_holes(
            _Shape(_CylindricalFace(**options))
        )
        normalized = extract_cylindrical_holes(
            _Shape(
                _CylindricalFace(
                    **options,
                    normalized_position_at=True,
                )
            )
        )

        self.assertEqual(native, normalized)
        self.assertEqual(len(native), 1)
        self.assertEqual(native[0].center, (3.0, -4.0, 12.0))
        self.assertEqual(native[0].length, 8.0)

    def test_short_unknown_arc_does_not_mask_partial_distant_slab(self) -> None:
        partial = _CylindricalFace(
            u_interval=(0.0, math.pi),
            v_interval=(0.0, 4.0),
        )
        short_unknown_arc = _CylindricalFace(
            u_interval=None,
            v_interval=(0.0, 1.0),
        )

        holes = extract_cylindrical_holes(
            _Shape(partial, short_unknown_arc)
        )

        self.assertEqual(holes, ())

    def test_axial_range_survives_backend_loss_after_first_normal(self) -> None:
        face = _CylindricalFace(
            origin=(3.0, -4.0, 10.0),
            radius=1.5,
            u_interval=(0.7, 0.7 + math.tau),
            v_interval=(-2.0, 6.0),
            lose_positions_after_normal=True,
        )

        holes = extract_cylindrical_holes(_Shape(face))

        self.assertTrue(face._positions_lost)
        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].face_indices, (0,))
        self.assertEqual(holes[0].center, (3.0, -4.0, 12.0))
        self.assertEqual(holes[0].length, 8.0)


if __name__ == "__main__":
    unittest.main()
