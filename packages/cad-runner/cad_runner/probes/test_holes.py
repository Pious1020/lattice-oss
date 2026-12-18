"""Focused unit tests for circular-edge and cylindrical-hole probing."""

from __future__ import annotations

import unittest
from math import sqrt, tau

from cad_runner.probes.holes import extract_circular_edges, extract_cylindrical_holes


class FakeVector:
    """Small CadQuery-like vector exposing the ``toTuple`` protocol."""

    def __init__(self, x: float, y: float, z: float) -> None:
        self._coordinates = (x, y, z)

    def toTuple(self) -> tuple[float, float, float]:
        return self._coordinates


class FakeAxis:
    """OpenCascade-like axis placement used by circle and cylinder geometry."""

    def __init__(
        self,
        location: tuple[float, float, float],
        direction: tuple[float, float, float],
    ) -> None:
        self._location = FakeVector(*location)
        self._direction = FakeVector(*direction)

    def Location(self) -> FakeVector:
        return self._location

    def Direction(self) -> FakeVector:
        return self._direction


class FakeCircle:
    def __init__(
        self,
        center: tuple[float, float, float],
        direction: tuple[float, float, float],
        radius: float,
    ) -> None:
        self._axis = FakeAxis(center, direction)
        self._radius = radius

    def Axis(self) -> FakeAxis:
        return self._axis

    def Radius(self) -> float:
        return self._radius


class FakeCurveAdaptor:
    def __init__(self, circle: FakeCircle) -> None:
        self._circle = circle

    def Circle(self) -> FakeCircle:
        return self._circle


class RaisingCurveAdaptor:
    def Circle(self) -> FakeCircle:
        raise RuntimeError("malformed curve")


class FakeCircularEdge:
    def __init__(self, circle: FakeCircle) -> None:
        self._geomAdaptor = FakeCurveAdaptor(circle)

    def geomType(self) -> str:
        return "CIRCLE"


class MalformedCircularEdge:
    def __init__(self) -> None:
        self._geomAdaptor = RaisingCurveAdaptor()

    def geomType(self) -> str:
        return "CIRCLE"


class FakeCylinder:
    def __init__(
        self,
        origin: tuple[float, float, float],
        direction: tuple[float, float, float],
        radius: float,
    ) -> None:
        self._axis = FakeAxis(origin, direction)
        self._radius = radius
        magnitude = sqrt(sum(component * component for component in direction))
        axis = tuple(component / magnitude for component in direction)
        x_direction = (1.0, 0.0, 0.0)
        y_direction = (0.0, axis[2], -axis[1])
        self._position = FakePosition(x_direction, y_direction)

    def Axis(self) -> FakeAxis:
        return self._axis

    def Radius(self) -> float:
        return self._radius

    def Position(self) -> "FakePosition":
        return self._position


class FakePosition:
    def __init__(
        self,
        x_direction: tuple[float, float, float],
        y_direction: tuple[float, float, float],
    ) -> None:
        self._x_direction = FakeVector(*x_direction)
        self._y_direction = FakeVector(*y_direction)

    def XDirection(self) -> FakeVector:
        return self._x_direction

    def YDirection(self) -> FakeVector:
        return self._y_direction


class FakeSurfaceAdaptor:
    def __init__(
        self,
        cylinder: FakeCylinder,
        v_interval: tuple[float, float],
    ) -> None:
        self._cylinder = cylinder
        self._v_interval = v_interval

    def Cylinder(self) -> FakeCylinder:
        return self._cylinder

    def FirstUParameter(self) -> float:
        return 0.0

    def LastUParameter(self) -> float:
        return tau

    def FirstVParameter(self) -> float:
        return self._v_interval[0]

    def LastVParameter(self) -> float:
        return self._v_interval[1]


class RaisingSurfaceAdaptor:
    def Cylinder(self) -> FakeCylinder:
        raise RuntimeError("malformed surface")


class FakeCylindricalFace:
    """Cylindrical face with sampled axial points and a fixed radial normal."""

    def __init__(
        self,
        cylinder: FakeCylinder,
        axial_points: tuple[float, float, float],
        normal: tuple[float, float, float],
    ) -> None:
        self._geomAdaptor = FakeSurfaceAdaptor(
            cylinder, (min(axial_points), max(axial_points))
        )
        self._cylinder = cylinder
        self._axial_points = axial_points
        self._normal = FakeVector(*normal)

    def geomType(self) -> str:
        return "CYLINDER"

    def positionAt(self, _u: float, v: float) -> FakeVector:
        axial_position = min(
            self._axial_points, key=lambda candidate: abs(candidate - v)
        )
        origin = self._cylinder.Axis().Location().toTuple()
        radius = self._cylinder.Radius()
        return FakeVector(origin[0] + radius, origin[1], axial_position)

    def normalAt(self, *_args: object) -> FakeVector:
        return self._normal


class MalformedCylindricalFace:
    def __init__(self) -> None:
        self._geomAdaptor = RaisingSurfaceAdaptor()

    def geomType(self) -> str:
        return "CYLINDER"


class FakePlanarFace:
    def geomType(self) -> str:
        return "PLANE"


class FakeShape:
    def __init__(
        self,
        *,
        edges: tuple[object, ...] = (),
        faces: tuple[object, ...] = (),
    ) -> None:
        self._edges = edges
        self._faces = faces

    def Edges(self) -> tuple[object, ...]:
        return self._edges

    def Faces(self) -> tuple[object, ...]:
        return self._faces


class CircularEdgeProbeTests(unittest.TestCase):
    def test_extracts_center_diameter_axis_and_original_edge(self) -> None:
        edge = FakeCircularEdge(
            FakeCircle((3.0, -2.0, 8.5), (0.0, 0.0, 4.0), 2.25)
        )

        features = extract_circular_edges(FakeShape(edges=(edge,)))

        self.assertEqual(len(features), 1)
        feature = features[0]
        self.assertEqual(feature.edge_index, 0)
        self.assertEqual(feature.center, (3.0, -2.0, 8.5))
        self.assertEqual(feature.diameter, 4.5)
        self.assertEqual(feature.axis, (0.0, 0.0, 1.0))
        self.assertIs(feature.original_edge, edge)

    def test_canonicalizes_a_negative_circle_axis(self) -> None:
        edge = FakeCircularEdge(
            FakeCircle((0.0, 0.0, 0.0), (0.0, 0.0, -7.0), 1.0)
        )

        (feature,) = extract_circular_edges(FakeShape(edges=(edge,)))

        self.assertEqual(feature.axis, (0.0, 0.0, 1.0))

    def test_axis_sign_uses_dominant_component_not_coordinate_noise(self) -> None:
        edge = FakeCircularEdge(
            FakeCircle((0.0, 0.0, 0.0), (-1e-12, 0.0, 1.0), 1.0)
        )

        (feature,) = extract_circular_edges(FakeShape(edges=(edge,)))

        self.assertGreater(feature.axis[2], 0.0)

    def test_skips_malformed_curves_and_preserves_source_index(self) -> None:
        valid_edge = FakeCircularEdge(
            FakeCircle((1.0, 2.0, 3.0), (1.0, 0.0, 0.0), 0.5)
        )

        features = extract_circular_edges(
            FakeShape(edges=(MalformedCircularEdge(), valid_edge))
        )

        self.assertEqual(len(features), 1)
        self.assertEqual(features[0].edge_index, 1)
        self.assertIs(features[0].original_edge, valid_edge)


class CylindricalHoleProbeTests(unittest.TestCase):
    def test_detects_an_inward_facing_cylinder(self) -> None:
        cylinder = FakeCylinder((1.0, 2.0, 10.0), (0.0, 0.0, 2.0), 2.0)
        face = FakeCylindricalFace(
            cylinder, (0.0, 2.0, 4.0), (-1.0, 0.0, 0.0)
        )

        holes = extract_cylindrical_holes(FakeShape(faces=(face,)))

        self.assertEqual(len(holes), 1)
        hole = holes[0]
        self.assertEqual(hole.center, (1.0, 2.0, 2.0))
        self.assertEqual(hole.diameter, 4.0)
        self.assertEqual(hole.axis, (0.0, 0.0, 1.0))
        self.assertEqual(hole.length, 4.0)
        self.assertEqual(hole.face_indices, (0,))

    def test_excludes_outward_cylinders_by_default_and_can_include_them(self) -> None:
        cylinder = FakeCylinder((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 3.0)
        face = FakeCylindricalFace(
            cylinder, (-2.0, 0.0, 2.0), (1.0, 0.0, 0.0)
        )
        shape = FakeShape(faces=(face,))

        self.assertEqual(extract_cylindrical_holes(shape), ())

        holes = extract_cylindrical_holes(shape, include_external=True)
        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].diameter, 6.0)
        self.assertEqual(holes[0].length, 4.0)

    def test_deduplicates_coaxial_split_faces_and_retains_face_provenance(self) -> None:
        first = FakeCylindricalFace(
            FakeCylinder((2.0, -1.0, 100.0), (0.0, 0.0, 1.0), 3.0),
            (0.0, 1.0, 2.0),
            (-1.0, 0.0, 0.0),
        )
        second = FakeCylindricalFace(
            FakeCylinder((2.0, -1.0, -10.0), (0.0, 0.0, -5.0), 3.0),
            (2.0, 3.5, 5.0),
            (-1.0, 0.0, 0.0),
        )
        shape = FakeShape(faces=(FakePlanarFace(), first, second))

        holes = extract_cylindrical_holes(shape)

        self.assertEqual(len(holes), 1)
        hole = holes[0]
        self.assertEqual(hole.center, (2.0, -1.0, 2.5))
        self.assertEqual(hole.diameter, 6.0)
        self.assertEqual(hole.axis, (0.0, 0.0, 1.0))
        self.assertEqual(hole.length, 5.0)
        self.assertEqual(hole.face_indices, (1, 2))

    def test_keeps_axially_separated_coaxial_holes_distinct(self) -> None:
        cylinder = FakeCylinder((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 1.0)
        lower = FakeCylindricalFace(
            cylinder, (0.0, 1.0, 2.0), (-1.0, 0.0, 0.0)
        )
        upper = FakeCylindricalFace(
            cylinder, (5.0, 6.0, 7.0), (-1.0, 0.0, 0.0)
        )

        holes = extract_cylindrical_holes(FakeShape(faces=(lower, upper)))

        self.assertEqual(len(holes), 2)
        self.assertEqual([hole.center[2] for hole in holes], [1.0, 6.0])

    def test_bridge_face_transitively_unions_existing_split_groups(self) -> None:
        cylinder = FakeCylinder((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 1.0)
        lower = FakeCylindricalFace(
            cylinder, (0.0, 1.0, 2.0), (-1.0, 0.0, 0.0)
        )
        upper = FakeCylindricalFace(
            cylinder, (4.0, 5.0, 6.0), (-1.0, 0.0, 0.0)
        )
        bridge = FakeCylindricalFace(
            cylinder, (2.0, 3.0, 4.0), (-1.0, 0.0, 0.0)
        )

        holes = extract_cylindrical_holes(
            FakeShape(faces=(lower, upper, bridge))
        )

        self.assertEqual(len(holes), 1)
        self.assertEqual(holes[0].center, (0.0, 0.0, 3.0))
        self.assertEqual(holes[0].length, 6.0)
        self.assertEqual(holes[0].face_indices, (0, 1, 2))

    def test_uses_normal_from_the_same_surface_sample(self) -> None:
        class SampleAwareFace(FakeCylindricalFace):
            def __init__(self, *args: object, **kwargs: object) -> None:
                super().__init__(*args, **kwargs)
                self.position_results: list[FakeVector] = []
                self.normal_arguments: list[tuple[object, ...]] = []

            def positionAt(self, u: float, v: float) -> FakeVector:
                result = super().positionAt(u, v)
                self.position_results.append(result)
                return result

            def normalAt(self, *args: object) -> FakeVector:
                self.normal_arguments.append(args)
                if args and any(args[0] is point for point in self.position_results):
                    return FakeVector(-1.0, 0.0, 0.0)
                return FakeVector(1.0, 0.0, 0.0)

        face = SampleAwareFace(
            FakeCylinder((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 2.0),
            (0.0, 1.0, 2.0),
            (-1.0, 0.0, 0.0),
        )

        holes = extract_cylindrical_holes(FakeShape(faces=(face,)))

        self.assertEqual(len(holes), 1)
        self.assertIs(face.normal_arguments[0][0], face.position_results[0])

    def test_skips_malformed_cylindrical_geometry(self) -> None:
        shape = FakeShape(faces=(MalformedCylindricalFace(),))

        self.assertEqual(extract_cylindrical_holes(shape), ())
        self.assertEqual(extract_cylindrical_holes(shape, include_external=True), ())


if __name__ == "__main__":
    unittest.main()
