"""Regression tests for circular-edge closure and sweep metadata."""

from __future__ import annotations

import unittest
from math import pi, tau

from cad_runner.probes.holes import extract_circular_edges


class _Vector:
    def __init__(self, coordinates: tuple[float, float, float]) -> None:
        self._coordinates = coordinates

    def toTuple(self) -> tuple[float, float, float]:
        return self._coordinates


class _Axis:
    def __init__(
        self,
        location: tuple[float, float, float],
        direction: tuple[float, float, float],
    ) -> None:
        self._location = _Vector(location)
        self._direction = _Vector(direction)

    def Location(self) -> _Vector:
        return self._location

    def Direction(self) -> _Vector:
        return self._direction


class _Circle:
    def __init__(
        self,
        center: tuple[float, float, float],
        direction: tuple[float, float, float],
        radius: float,
    ) -> None:
        self._axis = _Axis(center, direction)
        self._radius = radius

    def Axis(self) -> _Axis:
        return self._axis

    def Radius(self) -> float:
        return self._radius


class _CurveAdaptor:
    def __init__(
        self,
        circle: _Circle,
        *,
        is_closed: bool,
        first_parameter: float,
        last_parameter: float,
    ) -> None:
        self._circle = circle
        self._is_closed = is_closed
        self._first_parameter = first_parameter
        self._last_parameter = last_parameter

    def Circle(self) -> _Circle:
        return self._circle

    def IsClosed(self) -> bool:
        return self._is_closed

    def FirstParameter(self) -> float:
        return self._first_parameter

    def LastParameter(self) -> float:
        return self._last_parameter


class _CircularEdge:
    def __init__(self, adaptor: _CurveAdaptor) -> None:
        self._geomAdaptor = adaptor

    def geomType(self) -> str:
        return "CIRCLE"


class _Shape:
    def __init__(self, edges: tuple[_CircularEdge, ...]) -> None:
        self._edges = edges

    def Edges(self) -> tuple[_CircularEdge, ...]:
        return self._edges


class CircularEdgeMetadataTests(unittest.TestCase):
    def test_equal_radius_full_circle_and_quarter_arc_remain_distinct(self) -> None:
        circle = _Circle((2.0, -3.0, 5.0), (0.0, 0.0, -4.0), 3.0)
        full_circle = _CircularEdge(
            _CurveAdaptor(
                circle,
                is_closed=True,
                first_parameter=0.0,
                last_parameter=tau,
            )
        )
        quarter_arc = _CircularEdge(
            _CurveAdaptor(
                circle,
                is_closed=False,
                first_parameter=-pi / 4.0,
                last_parameter=pi / 4.0,
            )
        )

        full_feature, arc_feature = extract_circular_edges(
            _Shape((full_circle, quarter_arc))
        )

        self.assertEqual(full_feature.diameter, arc_feature.diameter)
        self.assertEqual(full_feature.axis, (0.0, 0.0, 1.0))
        self.assertEqual(arc_feature.axis, (0.0, 0.0, 1.0))
        self.assertIs(full_feature.is_closed, True)
        self.assertIs(arc_feature.is_closed, False)
        self.assertAlmostEqual(full_feature.sweep_radians, tau)
        self.assertAlmostEqual(arc_feature.sweep_radians, pi / 2.0)


if __name__ == "__main__":
    unittest.main()
