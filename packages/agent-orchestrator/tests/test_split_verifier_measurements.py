from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path

import cadquery as cq
import pytest

from cad_runner import step_measurements as measurements


def test_box_measurements_include_bbox_volume_and_automatic_walls():
    loaded = cq.Workplane("XY").box(
        10.0, 20.0, 30.0, centered=(False, False, False)
    )

    result = measurements.measure_loaded_shape(loaded)

    assert result["status"] == "ok", result
    facts = result["facts"]
    assert facts["bounding_box_mm"] == pytest.approx(
        {
            "x_min": 0.0,
            "x_max": 10.0,
            "x_size": 10.0,
            "y_min": 0.0,
            "y_max": 20.0,
            "y_size": 20.0,
            "z_min": 0.0,
            "z_max": 30.0,
            "z_size": 30.0,
        },
        abs=1e-7,
    )
    assert facts["volume_mm3"] == pytest.approx(6000.0, abs=1e-7)
    assert facts["center_of_mass_mm"] == pytest.approx([5.0, 10.0, 15.0])
    walls = facts["wall_thickness_probes"]
    assert len(walls) == 6
    assert all(item["status"] == "measured" for item in walls)
    assert sorted(item["thickness_mm"] for item in walls) == pytest.approx(
        [10.0, 10.0, 20.0, 20.0, 30.0, 30.0], abs=1e-6
    )
    assert facts["minimum_wall_thickness_mm"] == pytest.approx(10.0, abs=1e-6)


def test_extracts_and_matches_one_offset_through_hole():
    loaded = (
        cq.Workplane("XY")
        .box(30.0, 20.0, 8.0, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .pushPoints([(4.0, -3.0)])
        .hole(6.0)
    )

    result = measurements.measure_loaded_shape(
        loaded,
        hole_probes=[
            {
                "id": "mount",
                "axis": [0.0, 0.0, 1.0],
                "center_mm": [4.0, -3.0, 4.0],
                "diameter_mm": 6.0,
                "center_tolerance_mm": 1e-5,
                "diameter_tolerance_mm": 1e-5,
            }
        ],
    )

    assert result["status"] == "ok", result
    holes = result["facts"]["holes"]
    assert len(holes) == 1
    hole = holes[0]
    assert hole["is_internal"] is True
    assert hole["feature_kind"] == "through_hole"
    assert hole["circumferential_coverage_complete"] is True
    assert hole["through"] is True
    assert hole["blind"] is False
    assert hole["center_mm"] == pytest.approx([4.0, -3.0, 4.0], abs=1e-6)
    assert hole["diameter_mm"] == pytest.approx(6.0, abs=1e-6)
    assert hole["length_mm"] == pytest.approx(8.0, abs=1e-6)
    assert hole["depth_mm"] == pytest.approx(8.0, abs=1e-6)
    assert hole["radius_mm"] == pytest.approx(3.0, abs=1e-6)
    assert [abs(value) for value in hole["axis"]] == pytest.approx([0.0, 0.0, 1.0])
    assert hole["measurement_method_version"] == measurements.MEASUREMENT_METHOD_VERSION
    assert hole["solid_id"].startswith("solid-")
    assert hole["topology_refs"] == [
        {
            "solid_id": hole["solid_id"],
            "kind": "face",
            "index": hole["face_index"],
        }
    ]
    assert result["facts"]["hole_probe_results"][0]["matched"] is True


def test_blind_hole_remains_eligible_on_the_outer_shell():
    loaded = (
        cq.Workplane("XY")
        .box(30.0, 20.0, 8.0, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .pushPoints([(4.0, -3.0)])
        .hole(6.0, depth=3.0)
    )

    result = measurements.measure_loaded_shape(
        loaded,
        hole_probes=[
            {
                "id": "blind-mount",
                "axis": [0.0, 0.0, 1.0],
                "center_mm": [4.0, -3.0, 6.5],
                "diameter_mm": 6.0,
                "center_tolerance_mm": 1e-5,
                "diameter_tolerance_mm": 1e-5,
            }
        ],
    )

    assert result["status"] == "ok", result
    assert len(result["facts"]["holes"]) == 1
    hole = result["facts"]["holes"][0]
    assert hole["center_mm"] == pytest.approx([4.0, -3.0, 6.5], abs=1e-6)
    assert hole["length_mm"] == pytest.approx(3.0, abs=1e-6)
    assert result["facts"]["hole_probe_results"][0]["matched"] is True


def test_one_physical_hole_cannot_satisfy_two_probe_requirements():
    loaded = (
        cq.Workplane("XY")
        .box(30.0, 20.0, 8.0, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .pushPoints([(4.0, -3.0)])
        .hole(6.0)
    )
    probe = {
        "axis": [0.0, 0.0, 1.0],
        "center_mm": [4.0, -3.0, 4.0],
        "diameter_mm": 6.0,
        "center_tolerance_mm": 1e-5,
        "diameter_tolerance_mm": 1e-5,
    }

    result = measurements.measure_loaded_shape(
        loaded,
        hole_probes=[
            {**probe, "id": "mount-a"},
            {**probe, "id": "mount-b"},
        ],
    )

    assert result["status"] == "ok", result
    probe_results = result["facts"]["hole_probe_results"]
    assert [item["matched"] for item in probe_results] == [True, False]
    assert probe_results[1]["actual"] == result["facts"]["holes"][0]
    assert probe_results[1]["center_error_mm"] == pytest.approx(0.0)


def test_hole_assignment_reroutes_a_tied_probe_to_maximize_matches():
    def hole(center_x: float) -> dict[str, object]:
        return {
            "axis": [0.0, 0.0, 1.0],
            "center_mm": [center_x, 0.0, 4.0],
            "diameter_mm": 6.0,
            "length_mm": 8.0,
        }

    holes = [hole(0.0), hole(2.0)]
    results = measurements._hole_probe_results(
        holes,
        [
            {
                "id": "flexible",
                "axis": [0.0, 0.0, 1.0],
                "center_mm": [1.0, 0.0, 4.0],
                "diameter_mm": 6.0,
                "center_tolerance_mm": 1.1,
                "diameter_tolerance_mm": 0.0,
            },
            {
                "id": "constrained",
                "axis": [0.0, 0.0, 1.0],
                "center_mm": [0.0, 0.0, 4.0],
                "diameter_mm": 6.0,
                "center_tolerance_mm": 0.1,
                "diameter_tolerance_mm": 0.0,
            },
        ],
    )

    assert [item["matched"] for item in results] == [True, True]
    assert results[0]["actual"] is holes[1]
    assert results[1]["actual"] is holes[0]


def test_rotated_through_hole_reports_axis_center_and_axial_length():
    axis = cq.Vector(1.0, 1.0, 0.0).normalized()
    plate = cq.Workplane("XY").box(20.0, 20.0, 10.0, centered=(True, True, True))
    cutter = cq.Solid.makeCylinder(
        2.0,
        50.0,
        cq.Vector(-25.0 * axis.x, -25.0 * axis.y, 0.0),
        axis,
    )
    loaded = plate.cut(cq.Workplane("XY").newObject([cutter]))

    result = measurements.measure_loaded_shape(
        loaded,
        hole_probes=[
            {
                "id": "diagonal-bore",
                "axis": [axis.x, axis.y, axis.z],
                "center_mm": [0.0, 0.0, 0.0],
                "diameter_mm": 4.0,
                "center_tolerance_mm": 1e-5,
                "diameter_tolerance_mm": 1e-5,
            },
            {
                "id": "wrong-axis",
                "axis": [0.0, 0.0, 1.0],
                "center_mm": [0.0, 0.0, 0.0],
                "diameter_mm": 4.0,
                "center_tolerance_mm": 1e-5,
                "diameter_tolerance_mm": 1e-5,
            },
        ],
    )

    assert result["status"] == "ok", result
    assert len(result["facts"]["holes"]) == 1
    hole = result["facts"]["holes"][0]
    assert hole["axis"] == pytest.approx([axis.x, axis.y, axis.z], abs=1e-7)
    assert hole["center_mm"] == pytest.approx([0.0, 0.0, 0.0], abs=1e-7)
    assert hole["diameter_mm"] == pytest.approx(4.0, abs=1e-7)
    assert hole["length_mm"] == pytest.approx(20.0 * 2**0.5, abs=1e-7)
    assert [probe["matched"] for probe in result["facts"]["hole_probe_results"]] == [
        True,
        False,
    ]


def test_open_semicylindrical_edge_notch_is_not_reported_as_a_hole(tmp_path):
    plate = cq.Workplane("XY").box(
        30.0, 20.0, 8.0, centered=(True, True, False)
    )
    edge_notch = cq.Solid.makeCylinder(
        3.0,
        8.0,
        cq.Vector(15.0, 0.0, 8.0),
        cq.Vector(0.0, 0.0, -1.0),
    )
    loaded = plate.cut(cq.Workplane("XY").newObject([edge_notch]))
    step_path = tmp_path / "edge-notch.step"
    cq.exporters.export(loaded, str(step_path))
    step_sha256 = hashlib.sha256(step_path.read_bytes()).hexdigest()

    result = measurements.measure_step_file(
        step_path,
        expected_sha256=step_sha256,
        hole_probes=[
            {
                "id": "must-not-match-open-notch",
                "axis": [0.0, 0.0, 1.0],
                "center_mm": [15.0, 0.0, 4.0],
                "diameter_mm": 6.0,
                "center_tolerance_mm": 1e-5,
                "diameter_tolerance_mm": 1e-5,
            }
        ],
    )

    assert result["status"] == "ok", result
    surfaces = result["facts"]["cylindrical_surfaces"]
    assert len(surfaces) == 1
    surface = surfaces[0]
    assert surface["feature_kind"] == "open_profile_through_bore"
    assert surface["circumferential_coverage_complete"] is False
    assert surface["through"] is True
    assert surface["blind"] is False
    assert surface["artifact_sha256"] == step_sha256
    assert surface["center_mm"] == pytest.approx([15.0, 0.0, 4.0])
    assert surface["diameter_mm"] == pytest.approx(6.0)
    assert result["facts"]["holes"] == []
    assert result["facts"]["hole_probe_results"] == [
        {
            "actual": None,
            "axial_tolerance_mm": 1e-5,
            "center_error_mm": None,
            "expected_center_mm": [15.0, 0.0, 4.0],
            "expected_diameter_mm": 6.0,
            "id": "must-not-match-open-notch",
            "matched": False,
        }
    ]


def test_sealed_internal_cylindrical_cavity_cannot_satisfy_a_hole_probe():
    block = cq.Workplane("XY").box(
        20.0, 20.0, 20.0, centered=(True, True, False)
    )
    sealed_cavity = cq.Solid.makeCylinder(
        3.0,
        4.0,
        cq.Vector(0.0, 0.0, 8.0),
        cq.Vector(0.0, 0.0, 1.0),
    )
    loaded = block.cut(cq.Workplane("XY").newObject([sealed_cavity]))
    solid = measurements.select_single_solid(loaded)

    assert len(solid.Shells()) == 2

    result = measurements.measure_loaded_shape(
        loaded,
        hole_probes=[
            {
                "id": "must-not-match-sealed-cavity",
                "axis": [0.0, 0.0, 1.0],
                "center_mm": [0.0, 0.0, 10.0],
                "diameter_mm": 6.0,
                "center_tolerance_mm": 1e-5,
                "diameter_tolerance_mm": 1e-5,
            }
        ],
    )

    assert result["status"] == "ok", result
    assert result["facts"]["holes"] == []
    probe_result = result["facts"]["hole_probe_results"][0]
    assert probe_result["matched"] is False
    assert probe_result["actual"] is None


def test_hole_measurement_fails_closed_when_outer_shell_is_unreadable():
    class UnreadableSolid:
        @property
        def wrapped(self):
            raise RuntimeError("kernel wrapper failed")

    with pytest.raises(
        measurements.StepMeasurementError,
        match="outer shell could not be inspected",
    ):
        measurements.measure_hole_sizes(UnreadableSolid())


def test_outer_shell_rejects_wrapper_alias_before_protocol_dispatch(monkeypatch):
    import OCP.BRepClass3d as brep_class_module

    dispatches = []

    class ShellAlias:
        def IsNull(self):
            dispatches.append("is-null")
            return False

        def ShapeType(self):
            dispatches.append("shape-type")
            return None

    class FakeBRepClass3d:
        @staticmethod
        def OuterShell_s(_wrapped):
            return ShellAlias()

    class FakeSolid:
        wrapped = object()

    monkeypatch.setattr(brep_class_module, "BRepClass3d", FakeBRepClass3d)

    with pytest.raises(
        measurements.StepMeasurementError,
        match="invalid outer-shell wrapper",
    ):
        measurements.measure_hole_sizes(FakeSolid())

    assert dispatches == []


def test_outer_shell_faces_reject_list_subclass_without_collection_dispatch(
    monkeypatch,
):
    dispatches = []
    solid = cq.Workplane("XY").box(2.0, 3.0, 4.0).val()

    class DispatchList(list):
        def __bool__(self):
            dispatches.append("bool")
            return True

        def __len__(self):
            dispatches.append("len")
            return 0

        def __iter__(self):
            dispatches.append("iter")
            return super().__iter__()

        def __getitem__(self, key):
            dispatches.append(("getitem", key))
            return super().__getitem__(key)

    class FakeShell:
        def Faces(self):
            return DispatchList()

    monkeypatch.setattr(
        cq.Shape,
        "cast",
        staticmethod(lambda _wrapped: FakeShell()),
    )

    with pytest.raises(
        measurements.StepMeasurementError,
        match="outer shell returned an invalid face collection",
    ):
        measurements.measure_hole_sizes(solid)

    assert dispatches == []


def test_hole_faces_reject_wrapper_alias_before_geometry_dispatch(monkeypatch):
    dispatches = []

    class FaceAlias:
        def geomType(self):
            dispatches.append("geom-type")
            return "CYLINDER"

        def _geomAdaptor(self):
            dispatches.append("geom-adaptor")
            raise AssertionError("invalid face wrappers must not be inspected")

    monkeypatch.setattr(
        measurements,
        "_outer_shell_faces",
        lambda _solid: [FaceAlias()],
    )

    with pytest.raises(
        measurements.StepMeasurementError,
        match="invalid face wrapper",
    ):
        measurements.measure_hole_sizes(object())

    assert dispatches == []


def test_cylinder_radius_rejects_coercible_kernel_values_without_coercion(
    monkeypatch,
):
    coercion_calls = []

    class FloatCoercible:
        def __float__(self):
            coercion_calls.append(True)
            return 3.0

    class FakeCylinder:
        def __init__(self, radius):
            self.radius = radius

        def Radius(self):
            return self.radius

    class FakeAdaptor:
        def __init__(self, radius):
            self.radius = radius

        def Cylinder(self):
            return FakeCylinder(self.radius)

    class FakeFace:
        def __init__(self, radius):
            self.radius = radius

        def geomType(self):
            return "CYLINDER"

        def _geomAdaptor(self):
            return FakeAdaptor(self.radius)

    monkeypatch.setattr(
        measurements,
        "_has_complete_cylindrical_circumference",
        lambda _face, *, face_index: True,
    )

    for invalid_radius in (True, "3.0", FloatCoercible()):
        with pytest.raises(
            measurements.StepMeasurementError,
            match="cylindrical face 0 could not be measured",
        ):
            measurements._cylinder_feature(
                FakeFace(invalid_radius),
                face_index=0,
            )

    assert coercion_calls == []


def test_cylinder_vertices_reject_list_subclass_without_collection_dispatch(
    monkeypatch,
):
    dispatches = []

    class DispatchList(list):
        def __bool__(self):
            dispatches.append("bool")
            return True

        def __len__(self):
            dispatches.append("len")
            return 0

        def __iter__(self):
            dispatches.append("iter")
            return super().__iter__()

        def __getitem__(self, key):
            dispatches.append(("getitem", key))
            return super().__getitem__(key)

    class FakePoint:
        def X(self):
            return 0.0

        def Y(self):
            return 0.0

        def Z(self):
            return 0.0

    class FakeDirection:
        def X(self):
            return 0.0

        def Y(self):
            return 0.0

        def Z(self):
            return 1.0

    class FakeAxis:
        def Location(self):
            return FakePoint()

        def Direction(self):
            return FakeDirection()

    class FakeCylinder:
        def Radius(self):
            return 3.0

        def Axis(self):
            return FakeAxis()

    class FakeAdaptor:
        def Cylinder(self):
            return FakeCylinder()

    class FakeVector:
        def toTuple(self):
            return (0.0, 0.0, 0.0)

    class FakeFace:
        def geomType(self):
            return "CYLINDER"

        def _geomAdaptor(self):
            return FakeAdaptor()

        def Center(self):
            return FakeVector()

        def Vertices(self):
            return DispatchList()

    monkeypatch.setattr(
        measurements,
        "_has_complete_cylindrical_circumference",
        lambda _face, *, face_index: face_index == 0,
    )

    with pytest.raises(
        measurements.StepMeasurementError,
        match="cylindrical face 0 could not be measured",
    ):
        measurements._cylinder_feature(FakeFace(), face_index=0)

    assert dispatches == []


def test_cylinder_uv_bounds_reject_coercible_values_without_coercion(monkeypatch):
    import OCP.BRepTools as brep_tools_module

    coercion_calls = []

    class FloatSubclass(float):
        def __float__(self):
            coercion_calls.append(True)
            return 0.0

    class FloatCoercible:
        def __float__(self):
            coercion_calls.append(True)
            return 0.0

    class FakeBRepTools:
        bounds = (0.0, math.tau, 0.0, 1.0)

        @classmethod
        def UVBounds_s(cls, _wrapped):
            return cls.bounds

    class FakeFace:
        wrapped = object()

    monkeypatch.setattr(brep_tools_module, "BRepTools", FakeBRepTools)

    for invalid_bound in (True, "0.0", FloatSubclass(0.0), FloatCoercible()):
        FakeBRepTools.bounds = (invalid_bound, math.tau, 0.0, 1.0)
        with pytest.raises(
            measurements.StepMeasurementError,
            match="non-finite parameter bounds",
        ):
            measurements._has_complete_cylindrical_circumference(
                FakeFace(),
                face_index=0,
            )

    assert coercion_calls == []


def test_cylinder_classifier_rejects_state_alias_without_dispatch(monkeypatch):
    import OCP.BRepClass as brep_class_module
    import OCP.BRepTools as brep_tools_module
    from OCP.TopAbs import TopAbs_IN

    dispatches = []

    class StateAlias:
        def __bool__(self):
            dispatches.append("bool")
            return True

        def __eq__(self, _other):
            dispatches.append("eq")
            return True

        def __hash__(self):
            dispatches.append("hash")
            return hash(TopAbs_IN)

    class FakeClassifier:
        def Perform(self, _face, _point, _tolerance):
            pass

        def State(self):
            return StateAlias()

    class FakeBRepTools:
        @staticmethod
        def UVBounds_s(_wrapped):
            return (0.0, math.tau, 0.0, 1.0)

    class FakeFace:
        wrapped = object()

    monkeypatch.setattr(
        brep_class_module,
        "BRepClass_FaceClassifier",
        FakeClassifier,
    )
    monkeypatch.setattr(brep_tools_module, "BRepTools", FakeBRepTools)

    assert (
        measurements._has_complete_cylindrical_circumference(
            FakeFace(),
            face_index=0,
        )
        is False
    )
    assert dispatches == []


def test_counterbore_preserves_both_closed_cylindrical_hole_segments():
    loaded = (
        cq.Workplane("XY")
        .box(30.0, 20.0, 8.0, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .cboreHole(6.0, 10.0, 2.0)
    )

    result = measurements.measure_loaded_shape(loaded)

    assert result["status"] == "ok", result
    holes = result["facts"]["holes"]
    assert [hole["diameter_mm"] for hole in holes] == pytest.approx([6.0, 10.0])
    assert [hole["length_mm"] for hole in holes] == pytest.approx([6.0, 2.0])
    assert all(hole["is_internal"] for hole in holes)


def test_duplicate_and_contiguous_coaxial_segments_form_one_physical_hole():
    def segment(
        face_index: int,
        center_z: float,
        length: float,
        axis: list[float],
    ) -> dict[str, object]:
        return {
            "axis": axis,
            "center_mm": [3.0, -2.0, center_z],
            "diameter_mm": 6.0,
            "face_index": face_index,
            "feature_kind": "cylindrical_hole_candidate",
            "is_internal": True,
            "length_mm": length,
        }

    holes = measurements._coalesce_coaxial_hole_segments(
        [
            segment(4, 2.5, 5.0, [0.0, 0.0, 1.0]),
            segment(3, 2.5, 5.0, [0.0, 0.0, -1.0]),
            segment(7, 7.5, 5.0, [0.0, 0.0, 1.0]),
            segment(8, 20.0, 2.0, [0.0, 0.0, 1.0]),
        ]
    )

    assert len(holes) == 2
    assert holes[0]["face_index"] == 3
    assert holes[0]["axis"] == pytest.approx([0.0, 0.0, 1.0])
    assert holes[0]["center_mm"] == pytest.approx([3.0, -2.0, 5.0])
    assert holes[0]["length_mm"] == pytest.approx(10.0)
    assert holes[1]["center_mm"] == pytest.approx([3.0, -2.0, 20.0])
    assert holes[1]["length_mm"] == pytest.approx(2.0)


def test_preserves_multiple_solids_and_rejects_zero_solid_geometry():
    first = cq.Workplane("XY").box(2, 2, 2).val()
    second = cq.Workplane("XY").box(2, 2, 2).translate((5, 0, 0)).val()

    multiple = measurements.measure_loaded_shape(
        cq.Compound.makeCompound([first, second])
    )
    zero = measurements.measure_loaded_shape(cq.Workplane("XY").circle(3.0))

    assert multiple["status"] == "ok", multiple
    facts = multiple["facts"]
    assert facts["solid_count"] == 2
    assert facts["solid_policy"] == "all_relevant_solids"
    assert facts["volume_mm3"] == pytest.approx(16.0)
    assert facts["center_of_mass_mm"] == pytest.approx([2.5, 0.0, 0.0])
    assert facts["bounding_box_mm"]["x_size"] == pytest.approx(7.0)
    assert [solid["topology_path"] for solid in facts["solids"]] == [
        "root/0/0",
        "root/0/1",
    ]
    assert len(facts["topology_duplicate_groups"]) == 1
    assert facts["topology_duplicate_groups"][0]["coincident"] is False
    assert zero["status"] == "error"
    assert "contains no solid bodies" in zero["error"]


def test_empty_workplane_is_rejected_as_zero_solid_geometry():
    result = measurements.measure_loaded_shape(cq.Workplane("XY"))

    assert result["status"] == "error"
    assert result["error_type"] == "StepMeasurementError"
    assert "contains no solid bodies" in result["error"]
    assert "facts" not in result


def test_root_shape_iteration_stops_at_topology_limit(monkeypatch):
    solid = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    loaded = cq.Workplane("XY").newObject([solid, solid, solid, solid])

    monkeypatch.setattr(measurements, "MAX_TOPOLOGY_ROOT_NODES", 3)

    result = measurements.measure_loaded_shape(loaded)

    assert result["status"] == "error"
    assert result["error_type"] == "StepMeasurementError"
    assert "topology-node limit" in result["error"]


def test_topology_node_limit_includes_one_admitted_solid(monkeypatch):
    solid = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    monkeypatch.setattr(measurements, "MAX_TOPOLOGY_ROOT_NODES", 1)

    selected = measurements.select_single_solid(solid)

    assert type(selected) is cq.Solid
    assert selected.Volume() == pytest.approx(8.0)


def test_root_collection_rejects_list_subclass_without_dispatch(monkeypatch):
    dispatches = []
    solid = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()

    class DispatchList(list):
        def __bool__(self):
            dispatches.append("bool")
            return True

        def __len__(self):
            dispatches.append("len")
            return 1

        def __iter__(self):
            dispatches.append("iter")
            return super().__iter__()

        def __getitem__(self, key):
            dispatches.append(("getitem", key))
            return super().__getitem__(key)

    loaded = cq.Workplane("XY").newObject([solid])
    monkeypatch.setattr(
        cq.Workplane,
        "vals",
        lambda _workplane: DispatchList([solid]),
    )

    with pytest.raises(
        measurements.StepMeasurementError,
        match="invalid root collection",
    ):
        measurements.select_single_solid(loaded)

    assert dispatches == []


def test_loaded_alias_is_rejected_before_attribute_dispatch():
    dispatches = []

    class LoadedAlias:
        def __getattribute__(self, name):
            dispatches.append(("getattribute", name))
            raise AssertionError("unsupported loaded objects must not be inspected")

        def __getattr__(self, name):
            dispatches.append(("getattr", name))
            raise AssertionError("unsupported loaded objects must not be inspected")

    with pytest.raises(
        measurements.StepMeasurementError,
        match="unsupported CadQuery object",
    ):
        measurements.select_single_solid(LoadedAlias())

    assert dispatches == []


def test_compound_iterator_rejects_truthy_state_without_bool_dispatch(monkeypatch):
    import OCP.TopoDS as topods_module

    dispatches = []
    solid = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    compound = cq.Compound.makeCompound([solid])

    class TruthyState:
        def __bool__(self):
            dispatches.append("bool")
            return True

    class FakeIterator:
        def __init__(self, _wrapped):
            pass

        def More(self):
            return TruthyState()

        def Value(self):
            raise AssertionError("invalid iterator state must stop before child reads")

        def Next(self):
            raise AssertionError("invalid iterator state must stop before advancement")

    monkeypatch.setattr(topods_module, "TopoDS_Iterator", FakeIterator)

    with pytest.raises(
        measurements.StepMeasurementError,
        match="compound iterator returned an invalid state",
    ):
        measurements.select_single_solid(compound)

    assert dispatches == []


def test_compound_iterator_rejects_child_alias_before_method_dispatch(monkeypatch):
    import OCP.TopoDS as topods_module

    dispatches = []
    solid = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    compound = cq.Compound.makeCompound([solid])

    class ChildAlias:
        def IsNull(self):
            dispatches.append("is-null")
            return False

        def ShapeType(self):
            dispatches.append("shape-type")
            return None

    class FakeIterator:
        def __init__(self, _wrapped):
            pass

        def More(self):
            return True

        def Value(self):
            return ChildAlias()

        def Next(self):
            dispatches.append("next")

    monkeypatch.setattr(topods_module, "TopoDS_Iterator", FakeIterator)

    with pytest.raises(
        measurements.StepMeasurementError,
        match="compound iterator returned an invalid child",
    ):
        measurements.select_single_solid(compound)

    assert dispatches == []


def test_compound_iterator_rejects_advancement_alias_without_dispatch(monkeypatch):
    import OCP.TopoDS as topods_module

    dispatches = []
    solid = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    compound = cq.Compound.makeCompound([solid])

    class AdvancementAlias:
        def __bool__(self):
            dispatches.append("bool")
            return False

        def __eq__(self, _other):
            dispatches.append("eq")
            return True

    class FakeIterator:
        def __init__(self, _wrapped):
            pass

        def More(self):
            return True

        def Value(self):
            return solid.wrapped

        def Next(self):
            return AdvancementAlias()

    monkeypatch.setattr(topods_module, "TopoDS_Iterator", FakeIterator)

    with pytest.raises(
        measurements.StepMeasurementError,
        match="compound iterator returned an invalid advancement",
    ):
        measurements.select_single_solid(compound)

    assert dispatches == []


def test_nonprogressing_compound_iterator_stops_at_topology_limit(monkeypatch):
    import OCP.TopoDS as topods_module

    solid = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    compound = cq.Compound.makeCompound([solid])
    value_calls = 0
    next_calls = 0

    class FakeIterator:
        def __init__(self, _wrapped):
            pass

        def More(self):
            return True

        def Value(self):
            nonlocal value_calls
            value_calls += 1
            return solid.wrapped

        def Next(self):
            nonlocal next_calls
            next_calls += 1
            return None

    monkeypatch.setattr(topods_module, "TopoDS_Iterator", FakeIterator)
    monkeypatch.setattr(measurements, "MAX_TOPOLOGY_ROOT_NODES", 3)

    with pytest.raises(
        measurements.StepMeasurementError,
        match="topology-node limit",
    ):
        measurements.select_single_solid(compound)

    assert value_calls == 3
    assert next_calls == 2


def test_cyclic_compound_children_stop_at_topology_limit(monkeypatch):
    import OCP.TopoDS as topods_module

    solid = cq.Workplane("XY").box(2.0, 2.0, 2.0).val()
    compound = cq.Compound.makeCompound([solid])
    iterator_count = 0
    value_calls = 0
    next_calls = 0

    class CyclicIterator:
        def __init__(self, _wrapped):
            nonlocal iterator_count
            iterator_count += 1
            self.more = True

        def More(self):
            return self.more

        def Value(self):
            nonlocal value_calls
            value_calls += 1
            return compound.wrapped

        def Next(self):
            nonlocal next_calls
            next_calls += 1
            self.more = False
            return None

    monkeypatch.setattr(topods_module, "TopoDS_Iterator", CyclicIterator)
    monkeypatch.setattr(measurements, "MAX_TOPOLOGY_ROOT_NODES", 3)

    with pytest.raises(
        measurements.StepMeasurementError,
        match="topology-node limit",
    ):
        measurements.select_single_solid(compound)

    assert iterator_count == 3
    assert value_calls == 3
    assert next_calls == 2


def test_accepts_single_solid_inside_compound_wrappers():
    solid = cq.Workplane("XY").box(2, 3, 4).val()
    direct = cq.Compound.makeCompound([solid])
    nested = cq.Compound.makeCompound([direct])

    for loaded in (direct, nested):
        result = measurements.measure_loaded_shape(loaded)

        assert result["status"] == "ok", result
        assert result["facts"]["solid_count"] == 1
        assert result["facts"]["volume_mm3"] == pytest.approx(24.0)


def test_solid_validity_rejects_truthy_alias_without_bool_dispatch(monkeypatch):
    dispatches = []
    root = cq.Workplane("XY").box(2.0, 3.0, 4.0).val()

    class TruthyAlias:
        def __bool__(self):
            dispatches.append("bool")
            return True

    monkeypatch.setattr(
        cq.Solid,
        "isValid",
        lambda _solid: TruthyAlias(),
    )
    monkeypatch.setattr(
        cq.Solid,
        "Faces",
        lambda _solid: (_ for _ in ()).throw(
            AssertionError("invalid validity must stop before face collection")
        ),
    )

    with pytest.raises(
        measurements.StepMeasurementError,
        match="contains an invalid solid",
    ):
        measurements.select_single_solid(root)

    assert dispatches == []


def test_solid_cast_rejects_custom_wrapper_before_method_dispatch(monkeypatch):
    dispatches = []
    root = cq.Workplane("XY").box(2.0, 3.0, 4.0).val()

    class SolidAlias:
        def isValid(self):
            dispatches.append("is-valid")
            return True

        def Faces(self):
            dispatches.append("faces")
            return []

    monkeypatch.setattr(
        cq.Shape,
        "cast",
        staticmethod(lambda _wrapped: SolidAlias()),
    )

    with pytest.raises(
        measurements.StepMeasurementError,
        match="invalid CadQuery solid wrapper",
    ):
        measurements.select_single_solid(root)

    assert dispatches == []


def test_solid_faces_rejects_list_subclass_without_collection_dispatch(monkeypatch):
    dispatches = []
    root = cq.Workplane("XY").box(2.0, 3.0, 4.0).val()

    class DispatchList(list):
        def __bool__(self):
            dispatches.append("bool")
            return True

        def __len__(self):
            dispatches.append("len")
            return 0

        def __iter__(self):
            dispatches.append("iter")
            return super().__iter__()

        def __getitem__(self, key):
            dispatches.append(("getitem", key))
            return super().__getitem__(key)

    monkeypatch.setattr(
        cq.Solid,
        "Faces",
        lambda _solid: DispatchList(),
    )

    with pytest.raises(
        measurements.StepMeasurementError,
        match="invalid face collection",
    ):
        measurements.select_single_solid(root)

    assert dispatches == []


def test_repeated_solid_faces_rejects_list_subclass_before_wall_dispatch(monkeypatch):
    dispatches = []
    face_calls = 0
    real_faces = cq.Solid.Faces

    class DispatchList(list):
        def __bool__(self):
            dispatches.append("bool")
            return True

        def __len__(self):
            dispatches.append("len")
            return super().__len__()

        def __iter__(self):
            dispatches.append("iter")
            return super().__iter__()

        def __getitem__(self, key):
            dispatches.append(("getitem", key))
            return super().__getitem__(key)

    def staged_faces(solid):
        nonlocal face_calls
        face_calls += 1
        faces = real_faces(solid)
        return faces if face_calls < 3 else DispatchList(faces)

    monkeypatch.setattr(cq.Solid, "Faces", staged_faces)

    result = measurements.measure_loaded_shape(
        cq.Workplane("XY").box(2.0, 3.0, 4.0)
    )

    assert result["status"] == "error"
    assert result["error_type"] == "StepMeasurementError"
    assert "automatic wall measurement returned an invalid face collection" in result[
        "error"
    ]
    assert face_calls == 3
    assert dispatches == []


def test_automatic_wall_faces_reject_wrapper_alias_before_geometry_dispatch(
    monkeypatch,
):
    dispatches = []
    face_calls = 0
    real_faces = cq.Solid.Faces

    class FaceAlias:
        def geomType(self):
            dispatches.append("geom-type")
            return "PLANE"

        def Center(self):
            dispatches.append("center")
            raise AssertionError("invalid face wrappers must not be inspected")

        def normalAt(self, _center):
            dispatches.append("normal")
            raise AssertionError("invalid face wrappers must not be inspected")

    def staged_faces(solid):
        nonlocal face_calls
        face_calls += 1
        return real_faces(solid) if face_calls < 3 else [FaceAlias()]

    monkeypatch.setattr(cq.Solid, "Faces", staged_faces)

    result = measurements.measure_loaded_shape(
        cq.Workplane("XY").box(2.0, 3.0, 4.0)
    )

    assert result["status"] == "error"
    assert result["error_type"] == "StepMeasurementError"
    assert "automatic wall measurement returned an invalid face wrapper" in result[
        "error"
    ]
    assert face_calls == 3
    assert dispatches == []


def test_automatic_wall_geometry_type_alias_becomes_incomplete_without_dispatch(
    monkeypatch,
):
    dispatches = []
    solid = cq.Workplane("XY").box(2.0, 3.0, 4.0).val()

    class GeometryTypeAlias(str):
        def __bool__(self):
            dispatches.append("bool")
            return True

        def __eq__(self, _other):
            dispatches.append("eq")
            return True

        def __ne__(self, _other):
            dispatches.append("ne")
            return False

    monkeypatch.setattr(
        cq.Face,
        "geomType",
        lambda _face: GeometryTypeAlias("PLANE"),
    )

    results = measurements._automatic_wall_probes(solid)
    complete = measurements._has_complete_automatic_wall_scope(
        solid,
        solid.Faces(),
    )

    assert len(results) == 6
    assert all(result["status"] == "not_evaluable" for result in results)
    assert all(
        result["error"] == "faces[0].geometry_type must be an exact string"
        or result["error"].endswith(".geometry_type must be an exact string")
        for result in results
    )
    assert complete is False
    assert dispatches == []


def test_automatic_wall_center_alias_becomes_not_evaluable_without_tuple_dispatch(
    monkeypatch,
):
    dispatches = []
    solid = cq.Workplane("XY").box(2.0, 3.0, 4.0).val()

    class VectorAlias:
        def toTuple(self):
            dispatches.append("to-tuple")
            return (0.0, 0.0, 0.0)

    monkeypatch.setattr(cq.Face, "Center", lambda _face: VectorAlias())

    results = measurements._automatic_wall_probes(solid)

    assert len(results) == 6
    assert all(result["status"] == "not_evaluable" for result in results)
    assert all(
        result["error"].endswith(".center must be an exact CadQuery vector")
        for result in results
    )
    assert all(result["point_mm"] is None for result in results)
    assert all(result["normal"] is None for result in results)
    assert dispatches == []


def test_wall_completeness_rejects_staged_face_alias_without_dispatch(monkeypatch):
    dispatches = []
    face_calls = 0
    real_faces = cq.Solid.Faces
    solid = cq.Workplane("XY").box(2.0, 3.0, 4.0).val()

    class FaceAlias:
        def geomType(self):
            dispatches.append("geom-type")
            return "PLANE"

        def Center(self):
            dispatches.append("center")
            raise AssertionError("invalid completeness faces must not be inspected")

        def normalAt(self, _center):
            dispatches.append("normal")
            raise AssertionError("invalid completeness faces must not be inspected")

    def staged_faces(current_solid):
        nonlocal face_calls
        face_calls += 1
        faces = real_faces(current_solid)
        if face_calls == 1:
            return faces
        return [FaceAlias(), *faces[1:]]

    monkeypatch.setattr(cq.Solid, "Faces", staged_faces)

    summary = measurements.measure_wall_thickness_summary(solid)

    assert face_calls == 2
    assert len(summary["wall_thickness_probes"]) == 6
    assert all(
        probe["status"] == "measured"
        for probe in summary["wall_thickness_probes"]
    )
    assert summary["wall_thickness_evidence_complete"] is False
    assert summary["minimum_wall_thickness_mm"] is None
    assert summary["minimum_wall_thickness_coordinate_mm"] is None
    assert summary["wall_thickness_scope"] == "incomplete_automatic_face_centers"
    assert dispatches == []


@pytest.mark.parametrize("extra_kind", ["wire", "face"])
@pytest.mark.parametrize("wrapped", [False, True], ids=["direct", "wrapped"])
def test_rejects_compound_with_solid_and_free_topology(extra_kind, wrapped):
    solid = cq.Workplane("XY").box(2, 3, 4).val()
    if extra_kind == "wire":
        extra = cq.Workplane("XY").circle(1).val()
    else:
        extra = cq.Face.makePlane(1, 1)
    compound = cq.Compound.makeCompound([solid, extra])
    loaded = cq.Compound.makeCompound([compound]) if wrapped else compound

    result = measurements.measure_loaded_shape(loaded)

    assert result["status"] == "error"
    assert "free non-solid topology outside its solid bodies" in result["error"]
    assert extra.ShapeType() in result["error"]


def test_preserves_multiple_solid_workplane_roots():
    first = cq.Workplane("XY").box(2, 2, 2).val()
    second = cq.Workplane("XY").box(2, 2, 2).translate((5, 0, 0)).val()
    loaded = cq.Workplane("XY").newObject([first, second])

    result = measurements.measure_loaded_shape(loaded)

    assert result["status"] == "ok", result
    facts = result["facts"]
    assert facts["solid_count"] == 2
    assert facts["solid_policy"] == "all_relevant_solids"
    assert facts["volume_mm3"] == pytest.approx(16.0)
    assert facts["bounding_box_mm"]["x_size"] == pytest.approx(7.0)
    assert [solid["topology_path"] for solid in facts["solids"]] == [
        "root/0",
        "root/1",
    ]


def test_rejects_solid_plus_empty_aggregate_topology():
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    builder = BRep_Builder()
    empty_wrapped = TopoDS_Compound()
    builder.MakeCompound(empty_wrapped)
    empty = cq.Shape.cast(empty_wrapped)
    solid = cq.Workplane("XY").box(2, 3, 4).val()
    loaded = cq.Compound.makeCompound([solid, empty])

    result = measurements.measure_loaded_shape(loaded)

    assert result["status"] == "error"
    assert "EmptyAggregate" in result["error"]


def test_sub_tolerance_bbox_and_volume_are_rejected_as_degenerate():
    class TinyBounds:
        xmin = 0.0
        xmax = 1e-9
        ymin = 0.0
        ymax = 1.0
        zmin = 0.0
        zmax = 1.0

    class TinyExtentSolid:
        @staticmethod
        def BoundingBox():
            return TinyBounds()

    class VanishingVolumeSolid:
        @staticmethod
        def Volume():
            return 1e-30

    with pytest.raises(measurements.StepMeasurementError, match="no resolvable"):
        measurements.measure_bounding_box(TinyExtentSolid())
    with pytest.raises(measurements.StepMeasurementError, match="positive bounded"):
        measurements.measure_volume(VanishingVolumeSolid())


def test_volume_rejects_coercible_kernel_values_without_invoking_coercion():
    coercion_calls = []

    class FloatCoercible:
        def __float__(self):
            coercion_calls.append(True)
            return 24.0

    class VolumeSolid:
        def __init__(self, volume):
            self.volume = volume

        def Volume(self):
            return self.volume

    for invalid_volume in (True, "24.0", FloatCoercible()):
        with pytest.raises(
            measurements.StepMeasurementError,
            match="positive bounded finite volume",
        ):
            measurements.measure_volume(VolumeSolid(invalid_volume))

    assert coercion_calls == []
    assert measurements.measure_volume(VolumeSolid(24)) == 24.0
    assert measurements.measure_volume(VolumeSolid(24.5)) == 24.5


def test_kernel_vector_rejects_container_subclasses_without_dispatch():
    dispatches = []

    class DispatchList(list):
        def __bool__(self):
            dispatches.append("list-bool")
            return True

        def __len__(self):
            dispatches.append("list-len")
            return 3

        def __iter__(self):
            dispatches.append("list-iter")
            return super().__iter__()

    class DispatchTuple(tuple):
        def __bool__(self):
            dispatches.append("tuple-bool")
            return True

        def __len__(self):
            dispatches.append("tuple-len")
            return 3

        def __iter__(self):
            dispatches.append("tuple-iter")
            return super().__iter__()

    class FakeVector:
        def __init__(self, components):
            self.components = components

        def toTuple(self):
            return self.components

    for components in (DispatchList([1.0, 2.0, 3.0]), DispatchTuple((1.0, 2.0, 3.0))):
        with pytest.raises(
            measurements.StepMeasurementError,
            match="must contain exactly three numbers",
        ):
            measurements._point_tuple(FakeVector(components), field="kernel vector")

    assert dispatches == []


def test_kernel_valid_ultrathin_solid_keeps_wall_evidence_fail_closed():
    loaded = cq.Workplane("XY").box(1.0, 1.0, 5e-7)

    result = measurements.measure_loaded_shape(loaded)

    assert result["status"] == "ok", result
    assert result["facts"]["volume_mm3"] == pytest.approx(5e-7)
    assert result["facts"]["wall_thickness_evidence_complete"] is False
    assert result["facts"]["minimum_wall_thickness_mm"] is None


def test_off_surface_wall_probes_never_report_a_downstream_chord():
    solid = cq.Workplane("XY").box(
        10, 20, 30, centered=(False, False, False)
    ).val()

    results = measurements.measure_wall_thickness_probes(
        solid,
        [
            {
                "id": "crosses",
                "point_mm": [-5, 10, 15],
                "normal": [1, 0, 0],
                "max_distance_mm": 30,
            },
            {
                "id": "surface",
                "point_mm": [0, 10, 15],
                "normal": [-1, 0, 0],
                "max_distance_mm": 30,
            },
        ],
    )

    assert results[0]["status"] == "not_evaluable"
    assert "unambiguous solid boundary" in results[0]["error"]
    assert results[1]["status"] == "measured"
    assert results[1]["thickness_mm"] == pytest.approx(10.0, abs=1e-6)


@pytest.mark.parametrize(
    "membership_results",
    [
        pytest.param((1, False), id="numeric-one"),
        pytest.param((True, 0), id="numeric-zero"),
        pytest.param((True, None), id="none"),
        pytest.param((object(), False), id="truthy-object"),
    ],
)
def test_malformed_kernel_membership_cannot_authorize_wall_thickness(
    monkeypatch, membership_results
):
    class MalformedMembershipSolid:
        def __init__(self):
            self.results = iter(membership_results)

        def isInside(self, _point):
            return next(self.results)

    def forbidden_intersections(*_args, **_kwargs):
        raise AssertionError("malformed membership must stop before ray casting")

    monkeypatch.setattr(measurements, "_wall_intersections", forbidden_intersections)

    results = measurements.measure_wall_thickness_probes(
        MalformedMembershipSolid(),
        [
            {
                "id": "malformed-membership",
                "point_mm": [0.0, 10.0, 15.0],
                "normal": [-1.0, 0.0, 0.0],
                "max_distance_mm": 30.0,
            }
        ],
    )

    assert results == [
        {
            "coverage_fraction": None,
            "critical_zone_id": None,
            "error": "probe point is not on an unambiguous solid boundary",
            "id": "malformed-membership",
            "measurement_method": "exact BREP line/face intersections",
            "measurement_method_version": measurements.MEASUREMENT_METHOD_VERSION,
            "normal": [-1.0, 0.0, 0.0],
            "point_mm": [0.0, 10.0, 15.0],
            "required_coverage_fraction": 1.0,
            "sample_spacing_mm": None,
            "source": "run_config",
            "status": "not_evaluable",
            "uncertainty_mm": 1e-7,
        }
    ]


@pytest.mark.parametrize(
    ("parameters", "points", "expected_error"),
    [
        (
            (0.0, 10.0),
            ((0.0, 10.0, 15.0), (9.0, 10.0, 15.0)),
            "inconsistent with its line parameter",
        ),
        (
            (0.0, 31.0),
            ((0.0, 10.0, 15.0), (31.0, 10.0, 15.0)),
            "outside the requested interval",
        ),
    ],
)
def test_malformed_wall_intersections_cannot_create_false_thickness(
    monkeypatch,
    parameters,
    points,
    expected_error,
):
    import OCP.IntCurvesFace as intersection_module

    class FakePoint:
        def __init__(self, coordinates):
            self.coordinates = coordinates

        def X(self):
            return self.coordinates[0]

        def Y(self):
            return self.coordinates[1]

        def Z(self):
            return self.coordinates[2]

    class MalformedIntersector:
        def Load(self, _shape, _tolerance):
            pass

        def Perform(self, _line, _minimum, _maximum):
            pass

        def NbPnt(self):
            return len(parameters)

        def WParameter(self, index):
            return parameters[index - 1]

        def Pnt(self, index):
            return FakePoint(points[index - 1])

    monkeypatch.setattr(
        intersection_module,
        "IntCurvesFace_ShapeIntersector",
        MalformedIntersector,
    )
    loaded = cq.Workplane("XY").box(
        10.0, 20.0, 30.0, centered=(False, False, False)
    )

    result = measurements.measure_loaded_shape(
        loaded,
        wall_probes=[
            {
                "id": "malformed-kernel-ray",
                "point_mm": [0.0, 10.0, 15.0],
                "normal": [-1.0, 0.0, 0.0],
                "max_distance_mm": 30.0,
            }
        ],
    )

    assert result["status"] == "error"
    assert expected_error in result["error"]


def test_wall_parameter_rejects_coercible_values_without_coercion(monkeypatch):
    import OCP.IntCurvesFace as intersection_module

    coercion_calls = []

    class FloatSubclass(float):
        def __float__(self):
            coercion_calls.append(True)
            return 0.0

    class FloatCoercible:
        def __float__(self):
            coercion_calls.append(True)
            return 0.0

    class FakeIntersector:
        distance = 0.0

        def Load(self, _shape, _tolerance):
            pass

        def Perform(self, _line, _minimum, _maximum):
            pass

        def NbPnt(self):
            return 1

        def WParameter(self, _index):
            return self.distance

        def Pnt(self, _index):
            raise AssertionError("invalid line parameters must stop before point reads")

    class FakeSolid:
        wrapped = object()

    monkeypatch.setattr(
        intersection_module,
        "IntCurvesFace_ShapeIntersector",
        FakeIntersector,
    )

    for invalid_distance in (True, "0.0", FloatSubclass(0.0), FloatCoercible()):
        FakeIntersector.distance = invalid_distance
        with pytest.raises(
            measurements.StepMeasurementError,
            match="invalid line parameter",
        ):
            measurements._wall_intersections(
                FakeSolid(),
                point_mm=[0.0, 0.0, 0.0],
                direction=[1.0, 0.0, 0.0],
                max_distance_mm=1.0,
            )

    assert coercion_calls == []


def test_wall_intersection_count_rejects_int_subclass_without_dispatch(monkeypatch):
    import OCP.IntCurvesFace as intersection_module

    dispatches = []

    class IntSubclass(int):
        def __lt__(self, other):
            dispatches.append(("lt", other))
            return False

        def __gt__(self, other):
            dispatches.append(("gt", other))
            return False

        def __add__(self, other):
            dispatches.append(("add", other))
            return int(self) + other

    class FakeIntersector:
        def Load(self, _shape, _tolerance):
            pass

        def Perform(self, _line, _minimum, _maximum):
            pass

        def NbPnt(self):
            return IntSubclass(1)

        def WParameter(self, _index):
            raise AssertionError("invalid counts must stop before point iteration")

    class FakeSolid:
        wrapped = object()

    monkeypatch.setattr(
        intersection_module,
        "IntCurvesFace_ShapeIntersector",
        FakeIntersector,
    )

    with pytest.raises(
        measurements.StepMeasurementError,
        match="invalid intersection count",
    ):
        measurements._wall_intersections(
            FakeSolid(),
            point_mm=[0.0, 0.0, 0.0],
            direction=[1.0, 0.0, 0.0],
            max_distance_mm=1.0,
        )

    assert dispatches == []


def test_curved_tube_has_complete_prismatic_and_configured_zone_evidence():
    pipe = cq.Workplane("XY").circle(5.0).circle(4.0).extrude(10.0)

    automatic = measurements.measure_loaded_shape(pipe)
    explicit = measurements.measure_loaded_shape(
        pipe,
        wall_probes=[
            {
                "id": "outer-radial-wall",
                "point_mm": [5.0, 0.0, 5.0],
                "normal": [1.0, 0.0, 0.0],
                "max_distance_mm": 3.0,
                "critical_zone_id": "tube-wall",
                "sample_spacing_mm": 0.25,
                "coverage_fraction": 1.0,
                "required_coverage_fraction": 1.0,
            }
        ],
    )

    assert automatic["status"] == "ok", automatic
    assert automatic["facts"]["wall_thickness_evidence_complete"] is True
    assert automatic["facts"]["minimum_wall_thickness_mm"] == pytest.approx(
        1.0, abs=1e-6
    )
    assert (
        automatic["facts"]["wall_thickness_scope"]
        == "complete_axis_aligned_z_prismatic_boundary_pairs"
    )
    assert explicit["status"] == "ok", explicit
    assert explicit["facts"]["wall_thickness_evidence_complete"] is True
    assert explicit["facts"]["minimum_wall_thickness_mm"] == pytest.approx(
        1.0, abs=1e-6
    )
    assert explicit["facts"]["wall_thickness_scope"] == "configured_critical_zones"


def test_tapered_planar_solid_cannot_claim_complete_wall_evidence():
    tapered = (
        cq.Workplane("XY")
        .polyline([(0.0, 0.0), (10.0, 0.0), (8.0, 10.0), (2.0, 10.0)])
        .close()
        .extrude(20.0)
    )

    result = measurements.measure_loaded_shape(tapered)

    assert result["status"] == "ok", result
    facts = result["facts"]
    assert len(tapered.val().Faces()) == 6
    assert all(face.geomType() == "PLANE" for face in tapered.val().Faces())
    assert all(
        probe["status"] == "measured"
        for probe in facts["wall_thickness_probes"]
    )
    assert facts["wall_thickness_evidence_complete"] is False
    assert facts["minimum_wall_thickness_mm"] is None
    assert facts["minimum_wall_thickness_coordinate_mm"] is None
    assert facts["wall_thickness_scope"] == "incomplete_automatic_face_centers"


def test_measurement_complexity_limits_fail_closed(monkeypatch):
    box = cq.Workplane("XY").box(10.0, 10.0, 10.0)
    monkeypatch.setattr(measurements, "MAX_FACE_COUNT", 5)

    too_many_faces = measurements.measure_loaded_shape(box)

    assert too_many_faces["status"] == "error"
    assert "face-count limit" in too_many_faces["error"]


def test_automatic_wall_probe_limit_cannot_produce_a_partial_minimum(monkeypatch):
    box = cq.Workplane("XY").box(10.0, 10.0, 10.0)
    monkeypatch.setattr(measurements, "MAX_AUTOMATIC_WALL_PROBES", 5)

    result = measurements.measure_loaded_shape(box)

    assert result["status"] == "ok", result
    assert len(result["facts"]["wall_thickness_probes"]) == 5
    assert result["facts"]["wall_thickness_evidence_complete"] is False
    assert result["facts"]["minimum_wall_thickness_mm"] is None


def test_hole_feature_limit_aborts_before_coalescing(monkeypatch):
    loaded = (
        cq.Workplane("XY")
        .box(30.0, 20.0, 8.0, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .pushPoints([(-5.0, 0.0), (5.0, 0.0)])
        .hole(2.0)
    )
    monkeypatch.setattr(measurements, "MAX_HOLE_FEATURES", 1)

    result = measurements.measure_loaded_shape(loaded)

    assert result["status"] == "error"
    assert "hole-feature limit" in result["error"]


def test_hole_probe_matching_pair_limit_fails_closed(monkeypatch):
    hole = {
        "axis": [0.0, 0.0, 1.0],
        "center_mm": [0.0, 0.0, 4.0],
        "diameter_mm": 6.0,
        "length_mm": 8.0,
    }
    probe = {
        "center_mm": [0.0, 0.0, 4.0],
        "diameter_mm": 6.0,
    }
    monkeypatch.setattr(measurements, "MAX_HOLE_PROBE_PAIRS", 1)

    with pytest.raises(measurements.StepMeasurementError, match="pair limit"):
        measurements._hole_probe_results([hole, hole], [probe])


def test_corrupt_step_fails_safely(tmp_path):
    path = tmp_path / "corrupt.step"
    path.write_bytes(b"not an ISO-10303-21 document\n")

    result = measurements.measure_step_file(path)

    assert result["status"] == "error"
    assert isinstance(result["error_type"], str) and result["error_type"]
    assert isinstance(result["error"], str) and result["error"]
    assert "facts" not in result


def test_measurement_errors_bound_exact_message_and_type_bytes(monkeypatch):
    class OversizedMeasurementError(Exception):
        pass

    OversizedMeasurementError.__name__ = "T" * 4096

    def raise_oversized_error(_loaded):
        raise OversizedMeasurementError("M" * (4 * 1024 * 1024))

    monkeypatch.setattr(measurements, "select_solid_set", raise_oversized_error)

    result = measurements.measure_loaded_shape(object())

    assert result == {
        "status": "error",
        "error_type": "T" * 128,
        "error": "M" * 2048,
    }


def test_measurement_errors_do_not_invoke_broken_exception_string(monkeypatch):
    class BrokenStringError(Exception):
        def __str__(self):
            raise AssertionError("exception __str__ must not be invoked")

    def raise_broken_string_error(_loaded):
        raise BrokenStringError(b"bounded bytes message")

    monkeypatch.setattr(measurements, "select_solid_set", raise_broken_string_error)

    result = measurements.measure_loaded_shape(object())

    assert result == {
        "status": "error",
        "error_type": "BrokenStringError",
        "error": "bounded bytes message",
    }


def test_hash_mismatch_and_symlink_abort_before_cadquery_import(tmp_path, monkeypatch):
    source = tmp_path / "box.step"
    cq.exporters.export(cq.Workplane("XY").box(2, 3, 4), str(source))
    symlink = tmp_path / "linked.step"
    symlink.symlink_to(source)
    called = False

    def forbidden_import(_filename):
        nonlocal called
        called = True
        raise AssertionError("CadQuery importer must not run")

    monkeypatch.setattr(cq.importers, "importStep", forbidden_import)

    mismatched = measurements.measure_step_file(source, expected_sha256="0" * 64)
    linked = measurements.measure_step_file(symlink)

    assert mismatched["status"] == "error"
    assert "does not match expected provenance" in mismatched["error"]
    assert linked["status"] == "error"
    assert "securely opened" in linked["error"]
    assert called is False


def test_fifo_step_is_rejected_without_waiting_for_a_writer(tmp_path):
    fifo = tmp_path / "geometry.step"
    os.mkfifo(fifo)

    result = measurements.measure_step_file(fifo)

    assert result["status"] == "error"
    assert result["error_type"] == "StepMeasurementError"
    assert "bounded regular file" in result["error"]


@pytest.mark.parametrize(
    "probe",
    [
        {"point_mm": [0, 0], "normal": [1, 0, 0]},
        {"point_mm": [0, 0, 0], "normal": [0, 0, 0]},
        {"point_mm": [0, 0, 0], "normal": [float("nan"), 0, 1]},
        {
            "point_mm": [0, 0, 0],
            "normal": [1, 0, 0],
            "max_distance_mm": -1,
        },
    ],
)
def test_invalid_wall_probe_protocol_fails_safely(probe):
    loaded = cq.Workplane("XY").box(10, 10, 2)

    result = measurements.measure_loaded_shape(loaded, wall_probes=[probe])

    assert result["status"] == "error"
    assert result["error_type"] == "StepMeasurementError"
    assert isinstance(result["error"], str) and result["error"]


def test_file_measurement_imports_private_hashed_snapshot(tmp_path, monkeypatch):
    source = tmp_path / "victim.step"
    attacker = tmp_path / "attacker.step"
    cq.exporters.export(cq.Workplane("XY").box(10, 20, 30), str(source))
    cq.exporters.export(cq.Workplane("XY").box(1, 2, 3), str(attacker))
    victim_bytes = source.read_bytes()
    attacker_bytes = attacker.read_bytes()
    victim_sha256 = hashlib.sha256(victim_bytes).hexdigest()
    real_import = cq.importers.importStep
    imported_paths: list[Path] = []

    def swap_source_during_import(filename):
        imported_path = Path(filename)
        imported_paths.append(imported_path)
        source.write_bytes(attacker_bytes)
        try:
            return real_import(filename)
        finally:
            source.write_bytes(victim_bytes)

    monkeypatch.setattr(cq.importers, "importStep", swap_source_during_import)

    result = measurements.measure_step_file(source, expected_sha256=victim_sha256)

    assert result["status"] == "ok", result
    assert imported_paths and imported_paths[0] != source
    assert imported_paths[0].name == "raw_geometry.step"
    assert result["facts"]["bounding_box_mm"]["x_size"] == pytest.approx(10.0)
    assert result["facts"]["source_sha256"] == victim_sha256


def test_private_snapshot_mutation_is_detected(tmp_path, monkeypatch):
    source = tmp_path / "box.step"
    cq.exporters.export(cq.Workplane("XY").box(10, 20, 30), str(source))
    real_import = cq.importers.importStep

    def import_then_mutate(filename):
        loaded = real_import(filename)
        staged = Path(filename)
        staged.chmod(0o600)
        with staged.open("ab") as stream:
            stream.write(b"\n")
        return loaded

    monkeypatch.setattr(cq.importers, "importStep", import_then_mutate)

    result = measurements.measure_step_file(source)

    assert result["status"] == "error"
    assert result["error_type"] == "StepMeasurementError"
    assert "private STEP staging changed" in result["error"]
