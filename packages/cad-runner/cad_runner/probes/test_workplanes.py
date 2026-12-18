"""Focused regressions for Workplane-like geometry probe protocols."""

from __future__ import annotations

import unittest

from cad_runner.probes.faces import classify_faces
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
        geometry_type: str = "PLANE",
    ) -> None:
        self._center = _Vector(*center)
        self._normal = _Vector(*normal)
        self._geometry_type = geometry_type

    def Center(self) -> _Vector:
        return self._center

    def normalAt(self) -> _Vector:
        return self._normal

    def geomType(self) -> str:
        return self._geometry_type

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


class _WrappedGap:
    def __init__(self, gap: float) -> None:
        self._gap = gap

    def GetGap(self) -> float:
        return self._gap


class _WrappedGapBoundingBox(_BoundingBox):
    def __init__(self, xmin: float, xmax: float, gap: float) -> None:
        super().__init__(xmin, xmax)
        self.wrapped = _WrappedGap(gap)


class _DirectGapBoundingBox(_BoundingBox):
    def __init__(self, xmin: float, xmax: float, gap: float) -> None:
        super().__init__(xmin, xmax)
        self.gap = gap


class _DirectGetGapBoundingBox(_BoundingBox):
    def __init__(self, xmin: float, xmax: float, gap: float) -> None:
        super().__init__(xmin, xmax)
        self._gap = gap

    def GetGap(self) -> float:
        return self._gap


class _Shape:
    def __init__(self, faces: list[_Face], bounding_box: _BoundingBox) -> None:
        self._faces = faces
        self._bounding_box = bounding_box

    def Faces(self) -> list[_Face]:
        return list(self._faces)

    def BoundingBox(self) -> _BoundingBox:
        return self._bounding_box


class _FaceSelection:
    def __init__(self, faces: list[_Face]) -> None:
        self._faces = faces

    def vals(self) -> list[_Face]:
        return list(self._faces)


class _MultiValueWorkplane:
    def __init__(self, shapes: list[_Shape], selected_faces: list[_Face]) -> None:
        self._shapes = shapes
        self._selected_faces = selected_faces

    def vals(self) -> list[_Shape]:
        return list(self._shapes)

    def faces(self) -> _FaceSelection:
        return _FaceSelection(self._selected_faces)


class _SingleValueWorkplane:
    def __init__(self, shape: _Shape) -> None:
        self._shape = shape

    def val(self) -> _Shape:
        return self._shape


class WorkplaneProbeRegressionTests(unittest.TestCase):
    def test_multi_value_workplane_uses_union_bounds_and_selector_face_order(self) -> None:
        left_outer = _Face((0.0, 0.0, 0.0), (-1.0, 0.0, 0.0))
        left_inner = _Face((2.0, 0.0, 0.0), (1.0, 0.0, 0.0), "CYLINDER")
        right_inner = _Face((10.0, 0.0, 0.0), (-1.0, 0.0, 0.0), "CYLINDER")
        right_outer = _Face((13.0, 0.0, 0.0), (1.0, 0.0, 0.0))
        workplane = _MultiValueWorkplane(
            [
                _Shape([left_outer, left_inner], _BoundingBox(0.0, 2.0)),
                _Shape([right_inner, right_outer], _BoundingBox(10.0, 13.0)),
            ],
            # Deliberately differs from flattening each shape's Faces() result.
            [right_outer, left_outer, left_inner, right_inner],
        )

        classified = classify_faces(workplane)
        measured = measure_thickness(workplane, classified)

        self.assertEqual([record.face_index for record in classified["-x"]], [1])
        self.assertEqual([record.face_index for record in classified["+x"]], [0])
        self.assertEqual(measured["x"].distance, 13.0)
        self.assertEqual(measured["x"].negative_face_indices, (1,))
        self.assertEqual(measured["x"].positive_face_indices, (0,))

    def test_expanded_bounds_accept_faces_via_wrapped_and_direct_gap_protocols(self) -> None:
        gap = 0.25
        boxes = (
            _WrappedGapBoundingBox(-gap, 4.0 + gap, gap),
            _DirectGapBoundingBox(-gap, 4.0 + gap, gap),
            _DirectGetGapBoundingBox(-gap, 4.0 + gap, gap),
        )

        for bounding_box in boxes:
            with self.subTest(protocol=type(bounding_box).__name__):
                shape = _Shape(
                    [
                        _Face((0.0, 0.0, 0.0), (-1.0, 0.0, 0.0)),
                        _Face((4.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
                    ],
                    bounding_box,
                )

                classified = classify_faces(shape, boundary_tolerance=0.0)

                self.assertEqual(
                    [record.face_index for record in classified["-x"]], [0]
                )
                self.assertEqual(
                    [record.face_index for record in classified["+x"]], [1]
                )

    def test_single_value_val_fallback_supports_classification_and_thickness(self) -> None:
        shape = _Shape(
            [
                _Face((1.0, 0.0, 0.0), (-1.0, 0.0, 0.0)),
                _Face((6.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
            ],
            _BoundingBox(1.0, 6.0),
        )
        workplane = _SingleValueWorkplane(shape)

        classified = classify_faces(workplane)
        measured = measure_thickness(workplane, classified)

        self.assertEqual([record.face_index for record in classified["-x"]], [0])
        self.assertEqual([record.face_index for record in classified["+x"]], [1])
        self.assertEqual(measured["x"].distance, 5.0)


if __name__ == "__main__":
    unittest.main()
