"""Regression tests for curved cylindrical-face hole classification."""

from __future__ import annotations

import math
import unittest
from collections.abc import Callable

from cad_runner.probes.holes import extract_cylindrical_holes

Vector3 = tuple[float, float, float]


def _dot(left: Vector3, right: Vector3) -> float:
    return sum(a * b for a, b in zip(left, right))


def _cross(left: Vector3, right: Vector3) -> Vector3:
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


def _unit(vector: Vector3) -> Vector3:
    magnitude = math.sqrt(_dot(vector, vector))
    return tuple(component / magnitude for component in vector)  # type: ignore[return-value]


class FakeVector:
    """CadQuery-like vector exposing the conversion protocol used by probes."""

    def __init__(self, coordinates: Vector3) -> None:
        self._coordinates = coordinates

    def toTuple(self) -> Vector3:
        return self._coordinates


class FakeSurfacePoint(FakeVector):
    def __init__(self, coordinates: Vector3, radial: Vector3, u: float) -> None:
        super().__init__(coordinates)
        self.radial = radial
        self.u = u


class FakeAxis:
    def __init__(self, location: Vector3, direction: Vector3) -> None:
        self._location = FakeVector(location)
        self._direction = FakeVector(direction)

    def Location(self) -> FakeVector:
        return self._location

    def Direction(self) -> FakeVector:
        return self._direction


class FakePosition:
    def __init__(self, x_direction: Vector3, y_direction: Vector3) -> None:
        self._x_direction = FakeVector(x_direction)
        self._y_direction = FakeVector(y_direction)

    def XDirection(self) -> FakeVector:
        return self._x_direction

    def YDirection(self) -> FakeVector:
        return self._y_direction


class FakeCylinder:
    def __init__(
        self,
        origin: Vector3,
        direction: Vector3,
        radius: float,
        frame_rotation: float,
    ) -> None:
        self._axis = FakeAxis(origin, direction)
        self._radius = radius
        unit_axis = _unit(direction)
        reference = (
            (0.0, 0.0, 1.0)
            if abs(unit_axis[2]) < 0.9
            else (1.0, 0.0, 0.0)
        )
        first = _unit(_cross(reference, unit_axis))
        second = _cross(unit_axis, first)
        self.u_basis = tuple(
            math.cos(frame_rotation) * x + math.sin(frame_rotation) * y
            for x, y in zip(first, second)
        )
        self.v_basis = _cross(unit_axis, self.u_basis)  # type: ignore[arg-type]
        self._position = FakePosition(
            self.u_basis,  # type: ignore[arg-type]
            self.v_basis,
        )

    def Axis(self) -> FakeAxis:
        return self._axis

    def Radius(self) -> float:
        return self._radius

    def Position(self) -> FakePosition:
        return self._position


class FakeSurfaceAdaptor:
    """OpenCascade-like cylindrical adaptor with explicit UV bounds."""

    def __init__(
        self,
        cylinder: FakeCylinder,
        u_interval: tuple[float, float],
        v_interval: tuple[float, float],
    ) -> None:
        self._cylinder = cylinder
        self._u_interval = u_interval
        self._v_interval = v_interval

    def Cylinder(self) -> FakeCylinder:
        return self._cylinder

    def FirstUParameter(self) -> float:
        return self._u_interval[0]

    def LastUParameter(self) -> float:
        return self._u_interval[1]

    def FirstVParameter(self) -> float:
        return self._v_interval[0]

    def LastVParameter(self) -> float:
        return self._v_interval[1]


class FakeWrappedFace:
    def Orientation(self) -> str:
        return "REVERSED"


NormalPolicy = Callable[[FakeSurfacePoint, float], Vector3 | None]


def _inward(point: FakeSurfacePoint, _middle_u: float) -> Vector3:
    return tuple(-component for component in point.radial)  # type: ignore[return-value]


def _outward(point: FakeSurfacePoint, _middle_u: float) -> Vector3:
    return point.radial


def _conflicting(point: FakeSurfacePoint, middle_u: float) -> Vector3:
    if math.isclose(point.u, middle_u, rel_tol=0.0, abs_tol=1e-12):
        return _inward(point, middle_u)
    return _outward(point, middle_u)


def _unavailable(_point: FakeSurfacePoint, _middle_u: float) -> None:
    return None


class FakeCylindricalFace:
    """Parametric cylindrical face with normals tied to sampled surface points."""

    def __init__(
        self,
        *,
        origin: Vector3 = (0.0, 0.0, 0.0),
        direction: Vector3 = (0.0, 0.0, 1.0),
        radius: float = 2.0,
        u_interval: tuple[float, float] = (0.0, math.tau),
        v_interval: tuple[float, float] = (0.0, 4.0),
        normal_policy: NormalPolicy = _inward,
        wrapped: object | None = None,
        frame_rotation: float = 0.0,
    ) -> None:
        cylinder = FakeCylinder(
            origin, direction, radius, frame_rotation=frame_rotation
        )
        self._geomAdaptor = FakeSurfaceAdaptor(
            cylinder, u_interval, v_interval
        )
        self._origin = origin
        self._axis = _unit(direction)
        self._radius = radius
        self._middle_u = u_interval[0] + 0.5 * (
            u_interval[1] - u_interval[0]
        )
        self._normal_policy = normal_policy
        if wrapped is not None:
            self.wrapped = wrapped

        self._u_basis = cylinder.u_basis
        self._v_basis = cylinder.v_basis

    def geomType(self) -> str:
        return "CYLINDER"

    def positionAt(self, u: float, v: float) -> FakeSurfacePoint:
        radial = tuple(
            math.cos(u) * first + math.sin(u) * second
            for first, second in zip(self._u_basis, self._v_basis)
        )
        coordinates = tuple(
            origin
            + v * axis
            + self._radius * radial_component
            for origin, axis, radial_component in zip(
                self._origin, self._axis, radial
            )
        )
        return FakeSurfacePoint(
            coordinates,  # type: ignore[arg-type]
            radial,  # type: ignore[arg-type]
            u,
        )

    def normalAt(self, point: object | None = None) -> FakeVector | None:
        if not isinstance(point, FakeSurfacePoint):
            return None
        normal = self._normal_policy(point, self._middle_u)
        return None if normal is None else FakeVector(normal)


class FakeShape:
    def __init__(self, *faces: FakeCylindricalFace) -> None:
        self._faces = faces

    def Faces(self) -> tuple[FakeCylindricalFace, ...]:
        return self._faces


class CurvedSurfaceRegressionTests(unittest.TestCase):
    def test_full_inward_cylinder_uses_exact_v_endpoints(self) -> None:
        face = FakeCylindricalFace(
            origin=(3.0, -4.0, 10.0),
            radius=1.5,
            v_interval=(-2.0, 6.0),
        )

        holes = extract_cylindrical_holes(FakeShape(face))

        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].center, (3.0, -4.0, 12.0))
        self.assertEqual(holes[0].length, 8.0)
        self.assertEqual(holes[0].diameter, 3.0)
        self.assertEqual(holes[0].face_indices, (0,))

    def test_concave_open_half_cylinder_is_not_a_hole(self) -> None:
        groove = FakeCylindricalFace(u_interval=(-math.pi / 2.0, math.pi / 2.0))

        self.assertEqual(extract_cylindrical_holes(FakeShape(groove)), ())

    def test_two_circumferential_half_faces_union_into_one_hole(self) -> None:
        first = FakeCylindricalFace(u_interval=(0.0, math.pi))
        second = FakeCylindricalFace(u_interval=(math.pi, math.tau))

        holes = extract_cylindrical_holes(FakeShape(first, second))

        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].center, (0.0, 0.0, 2.0))
        self.assertEqual(holes[0].length, 4.0)
        self.assertEqual(holes[0].face_indices, (0, 1))

    def test_seam_wrapped_intervals_union_into_one_hole(self) -> None:
        around_seam = FakeCylindricalFace(
            u_interval=(5.0 * math.pi / 3.0, math.pi / 3.0)
        )
        remainder = FakeCylindricalFace(
            u_interval=(math.pi / 3.0, 5.0 * math.pi / 3.0)
        )

        holes = extract_cylindrical_holes(FakeShape(around_seam, remainder))

        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].face_indices, (0, 1))

    def test_independent_cylinder_frames_use_world_angular_coverage(self) -> None:
        first = FakeCylindricalFace(u_interval=(0.0, math.pi))
        second = FakeCylindricalFace(
            u_interval=(math.pi / 2.0, 3.0 * math.pi / 2.0),
            frame_rotation=math.pi / 2.0,
        )

        holes = extract_cylindrical_holes(FakeShape(first, second))

        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].face_indices, (0, 1))

    def test_different_frames_cannot_fake_full_angular_coverage(self) -> None:
        first = FakeCylindricalFace(u_interval=(0.0, math.pi))
        overlapping = FakeCylindricalFace(
            u_interval=(math.pi, math.tau),
            frame_rotation=math.pi,
        )

        self.assertEqual(
            extract_cylindrical_holes(FakeShape(first, overlapping)), ()
        )

    def test_complementary_halves_on_adjacent_axial_spans_are_not_a_hole(self) -> None:
        lower_half = FakeCylindricalFace(
            u_interval=(0.0, math.pi), v_interval=(0.0, 2.0)
        )
        upper_half = FakeCylindricalFace(
            u_interval=(math.pi, math.tau), v_interval=(2.0, 4.0)
        )

        self.assertEqual(
            extract_cylindrical_holes(FakeShape(lower_half, upper_half)), ()
        )

    def test_conflicting_inward_and_outward_normals_are_skipped(self) -> None:
        face = FakeCylindricalFace(normal_policy=_conflicting)

        self.assertEqual(extract_cylindrical_holes(FakeShape(face)), ())

    def test_missing_normals_are_skipped_despite_reversed_orientation(self) -> None:
        face = FakeCylindricalFace(
            normal_policy=_unavailable,
            wrapped=FakeWrappedFace(),
        )

        self.assertEqual(extract_cylindrical_holes(FakeShape(face)), ())
        self.assertEqual(
            extract_cylindrical_holes(
                FakeShape(face), include_external=True
            ),
            (),
        )

    def test_slightly_skew_axes_do_not_merge_with_strict_tolerance(self) -> None:
        skew_radians = math.radians(0.01)
        first = FakeCylindricalFace()
        second = FakeCylindricalFace(
            direction=(math.sin(skew_radians), 0.0, math.cos(skew_radians))
        )

        holes = extract_cylindrical_holes(
            FakeShape(first, second), angular_tolerance_degrees=0.001
        )

        self.assertEqual(len(holes), 2)
        self.assertEqual(tuple(hole.face_indices for hole in holes), ((0,), (1,)))

    def test_invalid_alignment_and_angular_tolerances_return_empty(self) -> None:
        shape = FakeShape(FakeCylindricalFace())
        invalid_options = (
            {"normal_alignment_epsilon": -1.0},
            {"normal_alignment_epsilon": math.nan},
            {"normal_alignment_epsilon": math.inf},
            {"normal_alignment_epsilon": 1.0001},
            {"angular_tolerance_degrees": -0.1},
            {"angular_tolerance_degrees": 90.1},
            {"angular_tolerance_degrees": math.nan},
            {"angular_tolerance_degrees": math.inf},
        )

        for options in invalid_options:
            with self.subTest(options=options):
                self.assertEqual(
                    extract_cylindrical_holes(shape, **options),  # type: ignore[arg-type]
                    (),
                )


if __name__ == "__main__":
    unittest.main()
