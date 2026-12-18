from __future__ import annotations

import json
import math

import cadquery as cq
import pytest

from cad_runner.physical_checks import evaluate_physical_postconditions
from cad_runner.step_measurements import measure_loaded_shape
from cad_runner.verifier_validator import _physical_measurement_projection


def _box_and_measurements(*, size=(10.0, 8.0, 2.0)):
    shape = cq.Workplane("XY").box(*size)
    result = measure_loaded_shape(shape)
    assert result["status"] == "ok", result
    return shape, result["facts"]


def _plate_with_holes(points, *, diameter=3.0):
    shape = (
        cq.Workplane("XY")
        .box(20.0, 20.0, 2.0)
        .faces(">Z")
        .workplane()
        .pushPoints(points)
        .hole(diameter)
    )
    result = measure_loaded_shape(shape)
    assert result["status"] == "ok", result
    return shape, _physical_measurement_projection(result["facts"])


def _assert_finite_failure_coordinates(records):
    for record in records:
        coordinate = record["fail_coordinate_mm"]
        if coordinate is None:
            continue
        assert len(coordinate) == 3
        assert all(
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and math.isfinite(value)
            for value in coordinate
        )


def test_bbox_volume_wall_and_boundary_postconditions_pass_at_edges():
    shape, facts = _box_and_measurements()

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "bounding_box": {
                "z_size": {"min": 2.0, "max": 2.0},
                "x_size": {"min": 10.0, "max": 10.0},
            },
            "volume_mm3": {"min": 160.0, "max": 160.0},
            "minimum_wall_thickness_mm": 2.0,
            "boundary": {
                "min_mm": [-5.0, -4.0, -1.0],
                "max_mm": [5.0, 4.0, 1.0],
            },
        },
    )

    assert [record["id"] for record in records] == sorted(
        record["id"] for record in records
    )
    assert all(record["status"] == "pass" for record in records)
    assert all(record["fail_coordinate_mm"] is None for record in records)


def test_failed_dimensions_and_wall_include_finite_coordinates():
    shape, facts = _box_and_measurements()

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "bounding_box": {"x_size": {"max": 9.9}},
            "minimum_wall_thickness_mm": 2.1,
            "volume_mm3": {"max": 159.0},
        },
    )

    assert all(record["status"] == "fail" for record in records)
    _assert_finite_failure_coordinates(records)
    assert all(record["fail_coordinate_mm"] is not None for record in records)


def test_one_measured_hole_cannot_satisfy_two_expected_holes():
    shape, facts = _plate_with_holes([(0.05, 0.0)])

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "expected_holes": [
                {
                    "id": "b",
                    "center_mm": [0.1, 0.0, 0.0],
                    "diameter_mm": 3.0,
                    "center_tolerance_mm": 0.2,
                    "diameter_tolerance_mm": 0.1,
                },
                {
                    "id": "a",
                    "center_mm": [0.0, 0.0, 0.0],
                    "diameter_mm": 3.0,
                    "center_tolerance_mm": 0.2,
                    "diameter_tolerance_mm": 0.1,
                },
            ]
        },
    )

    assert [record["id"] for record in records] == ["hole-a", "hole-b"]
    assert [record["status"] for record in records] == ["pass", "fail"]
    assert records[1]["fail_coordinate_mm"] == pytest.approx([0.05, 0.0, 0.0])


def test_hole_matching_finds_non_greedy_one_to_one_assignment():
    shape, facts = _plate_with_holes([(0.0, 0.0), (4.0, 0.0)])

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "expected_holes": [
                {
                    "id": "b-scarce",
                    "center_mm": [0.1, 0.0, 0.0],
                    "diameter_mm": 3.0,
                    "center_tolerance_mm": 0.2,
                    "diameter_tolerance_mm": 0.1,
                },
                {
                    "id": "a-flexible",
                    "center_mm": [0.0, 0.0, 0.0],
                    "diameter_mm": 3.0,
                    "center_tolerance_mm": 5.0,
                    "diameter_tolerance_mm": 0.1,
                },
            ]
        },
    )

    assert [record["status"] for record in records] == ["pass", "pass"]
    assert records[0]["measured"]["nearest_hole"]["center_mm"] == [4.0, 0.0, 0.0]
    assert records[1]["measured"]["nearest_hole"]["center_mm"] == [0.0, 0.0, 0.0]


def test_hole_matching_is_axis_aware_and_axially_bounded():
    shape, facts = _plate_with_holes([(0.0, 0.0)])
    base = {
        "id": "h",
        "diameter_mm": 3.0,
        "center_tolerance_mm": 0.01,
        "diameter_tolerance_mm": 0.01,
        "axis_tolerance_degrees": 0.1,
        "minimum_length_mm": 2.0,
        "axial_tolerance_mm": 0.01,
    }

    on_opening = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "expected_holes": [
                {
                    **base,
                    "axis": [0.0, 0.0, 1.0],
                    "center_mm": [0.0, 0.0, 1.0],
                }
            ]
        },
    )
    axially_remote = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "expected_holes": [
                {
                    **base,
                    "axis": [0.0, 0.0, 1.0],
                    "center_mm": [0.0, 0.0, 100.0],
                }
            ]
        },
    )
    orthogonal = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "expected_holes": [
                {
                    **base,
                    "axis": [1.0, 0.0, 0.0],
                    "center_mm": [0.0, 0.0, 0.0],
                }
            ]
        },
    )

    assert on_opening[0]["status"] == "pass"
    assert axially_remote[0]["status"] == "fail"
    assert orthogonal[0]["status"] == "fail"


def test_symmetric_geometry_swap_cannot_reuse_stale_hole_evidence():
    _, x_axis_facts = _plate_with_holes([(-4.0, 0.0), (4.0, 0.0)])
    y_axis_plate, y_axis_facts = _plate_with_holes([(0.0, -4.0), (0.0, 4.0)])

    assert x_axis_facts["bounding_box_mm"] == pytest.approx(
        y_axis_facts["bounding_box_mm"]
    )
    assert x_axis_facts["volume_mm3"] == pytest.approx(y_axis_facts["volume_mm3"])
    assert x_axis_facts["center_of_mass_mm"] == pytest.approx(
        y_axis_facts["center_of_mass_mm"]
    )
    assert x_axis_facts["holes"] != y_axis_facts["holes"]

    records = evaluate_physical_postconditions(
        y_axis_plate,
        x_axis_facts,
        {
            "expected_holes": [
                {
                    "id": "left",
                    "axis": [0.0, 0.0, 1.0],
                    "center_mm": [-4.0, 0.0, 0.0],
                    "diameter_mm": 3.0,
                },
                {
                    "id": "right",
                    "axis": [0.0, 0.0, 1.0],
                    "center_mm": [4.0, 0.0, 0.0],
                    "diameter_mm": 3.0,
                },
            ]
        },
    )

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert "freshly measured selected-solid holes" in records[0]["measured"]["error"]


def test_forged_hole_and_wall_facts_cannot_authorize_a_solid_box():
    shape, facts = _box_and_measurements()
    forged = {
        **facts,
        "holes": [
            {
                "axis": [0.0, 0.0, 1.0],
                "center_mm": [0.0, 0.0, 0.0],
                "diameter_mm": 3.0,
                "length_mm": 2.0,
            }
        ],
        "minimum_wall_thickness_mm": 999.0,
        "wall_thickness_evidence_complete": True,
    }

    records = evaluate_physical_postconditions(
        shape,
        forged,
        {
            "expected_holes": [
                {"id": "fake", "center_mm": [0, 0, 0], "diameter_mm": 3.0}
            ],
            "minimum_wall_thickness_mm": 100.0,
        },
    )

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert "freshly measured" in records[0]["measured"]["error"]


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("minimum_wall_thickness_mm", 999.0),
        ("minimum_wall_thickness_coordinate_mm", [0.0, 0.0, 0.0]),
        ("wall_thickness_evidence_complete", False),
        ("wall_thickness_scope", "forged-summary"),
    ],
)
def test_each_forged_wall_summary_field_fails_before_wall_authorization(
    field, replacement
):
    shape, facts = _box_and_measurements()
    assert facts[field] != replacement
    forged = {**facts, field: replacement}

    records = evaluate_physical_postconditions(
        shape,
        forged,
        {"minimum_wall_thickness_mm": 1.0},
    )

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert f"measurements.{field}" in records[0]["measured"]["error"]
    assert "fresh wall evidence" in records[0]["measured"]["error"]


def test_boolean_alias_cannot_forge_complete_wall_evidence():
    shape, facts = _box_and_measurements(size=(10.0, 8.0, 1.0))
    assert facts["wall_thickness_evidence_complete"] is True
    assert facts["minimum_wall_thickness_mm"] == pytest.approx(1.0)
    forged = {**facts, "wall_thickness_evidence_complete": 1}

    records = evaluate_physical_postconditions(
        shape,
        forged,
        {"minimum_wall_thickness_mm": 1.0},
    )

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert "wall_thickness_evidence_complete" in records[0]["measured"]["error"]
    assert "fresh wall evidence" in records[0]["measured"]["error"]


def test_custom_equality_cannot_forge_fresh_wall_evidence():
    shape, facts = _box_and_measurements()
    equality_calls = []

    class ForgedMinimum:
        def __eq__(self, _other):
            equality_calls.append("called")
            return True

    forged = {**facts, "minimum_wall_thickness_mm": ForgedMinimum()}
    records = evaluate_physical_postconditions(
        shape,
        forged,
        {"minimum_wall_thickness_mm": 0.1},
    )

    assert equality_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert "measurements.minimum_wall_thickness_mm" in records[0]["measured"][
        "error"
    ]
    assert "fresh wall evidence" in records[0]["measured"]["error"]


def test_boolean_aliases_cannot_forge_fresh_hole_evidence():
    shape, facts = _plate_with_holes([(0.0, 0.0)])
    assert len(facts["holes"]) == 1
    live_hole = facts["holes"][0]

    def bool_alias_zeroes_and_ones(values):
        return [
            False if value == 0.0 else True if value == 1.0 else value
            for value in values
        ]

    forged_hole = {
        **live_hole,
        "axis": bool_alias_zeroes_and_ones(live_hole["axis"]),
        "center_mm": bool_alias_zeroes_and_ones(live_hole["center_mm"]),
    }
    assert forged_hole == live_hole
    assert any(
        type(component) is bool
        for field in ("axis", "center_mm")
        for component in forged_hole[field]
    )

    records = evaluate_physical_postconditions(
        shape,
        {**facts, "holes": [forged_hole]},
        {
            "expected_holes": [
                {
                    "id": "center",
                    "center_mm": live_hole["center_mm"],
                    "diameter_mm": live_hole["diameter_mm"],
                }
            ]
        },
    )

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert "freshly measured selected-solid holes" in records[0]["measured"]["error"]


def test_invalid_measured_hole_and_inverted_bbox_fail_closed():
    shape, facts = _box_and_measurements()
    invalid = {
        **facts,
        "bounding_box_mm": {**facts["bounding_box_mm"], "x_min": 6.0},
        "holes": [{"center_mm": [0, 0, 0], "diameter_mm": -3.0}],
    }

    records = evaluate_physical_postconditions(
        shape,
        invalid,
        {
            "expected_holes": [
                {"id": "h", "center_mm": [0, 0, 0], "diameter_mm": 3.0}
            ]
        },
    )

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("kind", "untrusted_measurements"),
        ("length_unit", "in"),
        ("coordinate_convention", "left-handed-y-up"),
        ("is_valid", 1),
        ("solid_count", 1.0),
        ("center_of_mass_mm", None),
    ],
)
def test_measurement_protocol_fields_are_exact(field, bad_value):
    shape, facts = _box_and_measurements()
    forged = {**facts, field: bad_value}

    records = evaluate_physical_postconditions(
        shape, forged, {"volume_mm3": {"min": 1.0}}
    )

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert field in records[0]["measured"]["error"]


@pytest.mark.parametrize(
    ("location", "expected_error"),
    [
        ("measurement-container", "measurements must be an object"),
        (
            "bounding-box-container",
            "measurements omit complete bounding_box_mm evidence",
        ),
        (
            "center-sequence",
            "measurements.center_of_mass_mm must contain exactly three numbers",
        ),
        ("measurement-key", "measurement keys must be exact strings"),
        (
            "bounding-box-key",
            "measurements.bounding_box_mm keys must be exact strings",
        ),
    ],
)
def test_measurement_containers_reject_custom_dispatch(location, expected_error):
    shape, facts = _box_and_measurements()
    dispatch_calls = []

    class HostileDict(dict):
        def get(self, *args, **kwargs):
            dispatch_calls.append("get")
            return super().get(*args, **kwargs)

        def __iter__(self):
            dispatch_calls.append("iterate")
            return super().__iter__()

        def __len__(self):
            dispatch_calls.append("length")
            return super().__len__()

    class HostileList(list):
        def __iter__(self):
            dispatch_calls.append("iterate")
            return super().__iter__()

        def __len__(self):
            dispatch_calls.append("length")
            return super().__len__()

    class HostileKey:
        def __hash__(self):
            dispatch_calls.append("hash")
            return hash("volume_mm3")

        def __eq__(self, _other):
            dispatch_calls.append("equality")
            return False

        def __str__(self):
            dispatch_calls.append("string")
            return "hostile-key"

    hostile_key = HostileKey()
    if location == "measurement-container":
        evidence = HostileDict(facts)
    elif location == "bounding-box-container":
        evidence = {
            **facts,
            "bounding_box_mm": HostileDict(facts["bounding_box_mm"]),
        }
    elif location == "center-sequence":
        evidence = {
            **facts,
            "center_of_mass_mm": HostileList(facts["center_of_mass_mm"]),
        }
    elif location == "measurement-key":
        evidence = {**facts, hostile_key: True}
    else:
        evidence = {
            **facts,
            "bounding_box_mm": {
                **facts["bounding_box_mm"],
                hostile_key: True,
            },
        }
    dispatch_calls.clear()

    records = evaluate_physical_postconditions(
        shape,
        evidence,
        {"volume_mm3": {"min": 1.0}},
    )

    assert dispatch_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == expected_error


@pytest.mark.parametrize(
    ("field", "expected_fragment"),
    [
        ("bounding_box_mm", "bounding_box_mm.x_max"),
        ("volume_mm3", "volume_mm3"),
        ("center_of_mass_mm", "center_of_mass_mm[x]"),
    ],
)
def test_forged_core_measurements_are_rejected(field, expected_fragment):
    shape, facts = _box_and_measurements()
    forged = dict(facts)
    if field == "bounding_box_mm":
        forged[field] = {
            **facts[field],
            "x_max": facts[field]["x_max"] + 0.01,
            "x_size": facts[field]["x_size"] + 0.01,
        }
    elif field == "volume_mm3":
        forged[field] = facts[field] + 0.01
    else:
        forged[field] = [facts[field][0] + 0.01, *facts[field][1:]]

    records = evaluate_physical_postconditions(
        shape, forged, {"volume_mm3": {"min": 1.0}}
    )

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert expected_fragment in records[0]["measured"]["error"]


def test_measurements_from_a_different_solid_are_rejected():
    shape, _ = _box_and_measurements(size=(10.0, 8.0, 2.0))
    _, stale_facts = _box_and_measurements(size=(9.0, 8.0, 2.0))

    records = evaluate_physical_postconditions(
        shape, stale_facts, {"volume_mm3": {"min": 1.0}}
    )

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert "does not match the selected solid" in records[0]["measured"]["error"]


def test_live_shape_binding_allows_only_kernel_scale_noise():
    shape, facts = _box_and_measurements()
    noisy = {
        **facts,
        "bounding_box_mm": {
            **facts["bounding_box_mm"],
            "x_max": facts["bounding_box_mm"]["x_max"] + 5e-8,
            "x_size": facts["bounding_box_mm"]["x_size"] + 5e-8,
        },
        "center_of_mass_mm": [
            facts["center_of_mass_mm"][0] + 5e-8,
            *facts["center_of_mass_mm"][1:],
        ],
        "volume_mm3": facts["volume_mm3"] + 5e-7,
    }

    records = evaluate_physical_postconditions(
        shape, noisy, {"volume_mm3": {"min": 150.0, "max": 170.0}}
    )

    assert records[0]["id"] == "volume"
    assert records[0]["status"] == "pass"


def test_volume_authorization_does_not_stack_evidence_tolerance():
    shape, facts = _box_and_measurements()
    live_volume = facts["volume_mm3"]
    imported_volume = live_volume + 5e-7
    required_volume = live_volume + 1.4e-6
    noisy = {**facts, "volume_mm3": imported_volume}

    records = evaluate_physical_postconditions(
        shape,
        noisy,
        {"volume_mm3": {"min": required_volume}},
    )

    assert len(records) == 1
    assert records[0]["id"] == "volume"
    assert records[0]["status"] == "fail"
    assert math.isclose(
        records[0]["measured"]["volume_mm3"],
        live_volume,
        rel_tol=0.0,
        abs_tol=1e-12,
    )


@pytest.mark.parametrize(
    ("result_kind", "expected_error"),
    [
        ("bounding-box", "selected solid returned an invalid bounding box"),
        ("center", "selected solid returned an invalid center"),
    ],
)
def test_live_kernel_results_require_exact_types_before_attribute_dispatch(
    monkeypatch, result_kind, expected_error
):
    shape, facts = _box_and_measurements()
    dispatch_calls = []

    class MalformedBoundingBox:
        @property
        def xmin(self):
            dispatch_calls.append("xmin")
            return facts["bounding_box_mm"]["x_min"]

    class MalformedCenter:
        @property
        def x(self):
            dispatch_calls.append("x")
            return facts["center_of_mass_mm"][0]

    if result_kind == "bounding-box":
        monkeypatch.setattr(
            cq.Shape,
            "BoundingBox",
            lambda _self: MalformedBoundingBox(),
        )
    else:
        monkeypatch.setattr(cq.Shape, "Center", lambda _self: MalformedCenter())

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {"volume_mm3": {"min": 1.0}},
    )

    assert dispatch_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == expected_error


def test_cadquery_subclass_is_rejected_without_shape_protocol_dispatch():
    shape, facts = _box_and_measurements()
    dispatch_calls = []

    class HostileWorkplane(cq.Workplane):
        def val(self):
            dispatch_calls.append("val")
            return super().val()

        def solids(self, *args, **kwargs):
            dispatch_calls.append("solids")
            return super().solids(*args, **kwargs)

        def faces(self, *args, **kwargs):
            dispatch_calls.append("faces")
            return super().faces(*args, **kwargs)

    hostile = HostileWorkplane("XY")
    hostile.objects = [shape.val()]
    dispatch_calls.clear()

    records = evaluate_physical_postconditions(
        hostile,
        facts,
        {"volume_mm3": {"min": 1.0}},
    )

    assert dispatch_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == (
        "physical geometry must be an exact CadQuery workplane or shape"
    )


def test_compound_with_one_solid_and_free_topology_is_rejected():
    shape, facts = _box_and_measurements()
    free_edge = cq.Edge.makeLine(cq.Vector(-20.0, 0.0, 0.0), cq.Vector(-19.0, 0.0, 0.0))
    compound = cq.Compound.makeCompound([shape.val(), free_edge])

    records = evaluate_physical_postconditions(
        compound, facts, {"volume_mm3": {"min": 1.0}}
    )

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert "free non-solid topology" in records[0]["measured"]["error"]


def test_single_solid_compound_wrapper_has_consistent_physical_results():
    shape, facts = _box_and_measurements()
    wrapped = cq.Compound.makeCompound([shape.val()])
    constraints = {
        "bounding_box": {"x_size": {"min": 10.0, "max": 10.0}},
        "minimum_wall_thickness_mm": 2.0,
        "volume_mm3": {"min": 160.0, "max": 160.0},
    }

    direct = evaluate_physical_postconditions(shape, facts, constraints)
    through_wrapper = evaluate_physical_postconditions(wrapped, facts, constraints)

    assert through_wrapper == direct
    assert all(record["status"] == "pass" for record in through_wrapper)


def test_keepout_and_clash_use_real_intersection_and_clearance():
    shape, facts = _box_and_measurements()

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "far",
                    "kind": "box",
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 5.0,
                }
            ],
            "clashes": [
                {
                    "id": "boss",
                    "kind": "cylinder",
                    "center_mm": [0.0, 0.0, 0.0],
                    "diameter_mm": 2.0,
                    "height_mm": 2.0,
                    "minimum_clearance_mm": 0.0,
                }
            ],
        },
    )

    by_id = {record["id"]: record for record in records}
    assert by_id["keepout-far"]["status"] == "pass"
    assert by_id["keepout-far"]["measured"]["clearance_mm"] == pytest.approx(6.0)
    assert by_id["clash-boss"]["status"] == "fail"
    assert by_id["clash-boss"]["measured"]["common_volume_mm3"] > 0.0
    _assert_finite_failure_coordinates(records)


def test_custom_reference_kind_equality_cannot_construct_geometry():
    shape, facts = _box_and_measurements()
    equality_calls = []

    class ForgedKind(str):
        def __eq__(self, _other):
            equality_calls.append("called")
            return True

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "forged-kind",
                    "kind": ForgedKind("not-a-box"),
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                }
            ]
        },
    )

    assert equality_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "keepout-forged-kind"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == (
        "reference kind must be box or cylinder"
    )
    assert records[0]["fail_coordinate_mm"] == [12.0, 0.0, 0.0]


def test_malformed_reference_factory_stage_cannot_dispatch_or_authorize(
    monkeypatch,
):
    shape, facts = _box_and_measurements()
    trusted_reference = (
        cq.Workplane("XY")
        .box(2.0, 2.0, 2.0)
        .translate((12.0, 0.0, 0.0))
        .val()
    )
    dispatch_calls = []

    class MalformedWorkplaneStage:
        def translate(self, _center):
            dispatch_calls.append("translate")
            return self

        def val(self):
            dispatch_calls.append("val")
            return trusted_reference

    monkeypatch.setattr(
        cq.Workplane,
        "box",
        lambda _self, *_size: MalformedWorkplaneStage(),
    )
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "malformed-factory",
                    "kind": "box",
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 5.0,
                }
            ]
        },
    )

    assert dispatch_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "keepout-malformed-factory"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == (
        "reference construction returned an invalid CadQuery workplane"
    )
    assert records[0]["fail_coordinate_mm"] == [12.0, 0.0, 0.0]


def test_reference_factory_final_result_must_be_an_exact_solid(monkeypatch):
    shape, facts = _box_and_measurements()
    solid = shape.val()
    forged_vertex = cq.Vertex.makeVertex(12.0, 0.0, 0.0)

    monkeypatch.setattr(cq.Workplane, "val", lambda _self: forged_vertex)
    records = evaluate_physical_postconditions(
        solid,
        facts,
        {
            "keepouts": [
                {
                    "id": "vertex-reference",
                    "kind": "box",
                    "center_mm": [0.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 0.0,
                }
            ]
        },
    )

    assert len(records) == 1
    assert records[0]["id"] == "keepout-vertex-reference"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == (
        "reference construction returned an invalid CadQuery shape"
    )
    assert records[0]["fail_coordinate_mm"] == [0.0, 0.0, 0.0]


def test_missing_boolean_intersection_result_cannot_authorize_keepout(monkeypatch):
    shape, facts = _box_and_measurements()

    monkeypatch.setattr(cq.Shape, "intersect", lambda _self, _other: None)
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "overlap",
                    "kind": "box",
                    "center_mm": [0.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 0.0,
                }
            ]
        },
    )

    assert len(records) == 1
    assert records[0]["id"] == "keepout-overlap"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == "intersection returned no result"
    assert records[0]["fail_coordinate_mm"] == [0.0, 0.0, 0.0]


def test_intersection_volume_rejects_nonexact_numbers_without_coercion(monkeypatch):
    shape, facts = _box_and_measurements()
    coercion_calls = []

    class Coercible:
        def __float__(self):
            coercion_calls.append("object")
            return 0.0

    class CoercibleFloat(float):
        def __float__(self):
            coercion_calls.append("float-subclass")
            return 0.0

    volume_results = iter(
        [True, "0.0", Coercible(), CoercibleFloat(0.0)]
    )
    real_volume = cq.Shape.Volume
    volume_call_count = 0

    def kernel_volume(candidate):
        nonlocal volume_call_count
        volume_call_count += 1
        if volume_call_count == 1:
            return real_volume(candidate)
        return next(volume_results)

    monkeypatch.setattr(cq.Shape, "Volume", kernel_volume)
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": identifier,
                    "kind": "box",
                    "center_mm": [20.0 + index * 4.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                }
                for index, identifier in enumerate(
                    ["a-bool", "b-string", "c-object", "d-float-subclass"]
                )
            ]
        },
    )

    assert coercion_calls == []
    assert [record["id"] for record in records] == [
        "keepout-a-bool",
        "keepout-b-string",
        "keepout-c-object",
        "keepout-d-float-subclass",
    ]
    assert all(record["status"] == "fail" for record in records)
    assert all(
        record["measured"]["error"]
        == "intersection returned an invalid common volume"
        for record in records
    )


def test_intersection_center_rejects_custom_scalar_coercion(monkeypatch):
    shape, facts = _box_and_measurements()
    coercion_calls = []

    class CoercibleFloat(float):
        def __float__(self):
            coercion_calls.append("bounding-box")
            return super().__float__()

    class BoundingBox:
        xmin = CoercibleFloat(-1.0)
        xmax = 1.0
        ymin = -1.0
        ymax = 1.0
        zmin = -1.0
        zmax = 1.0

    real_bounding_box = cq.Shape.BoundingBox
    bounding_box_call_count = 0

    def kernel_bounding_box(candidate):
        nonlocal bounding_box_call_count
        bounding_box_call_count += 1
        if bounding_box_call_count == 1:
            return real_bounding_box(candidate)
        return BoundingBox()

    monkeypatch.setattr(cq.Shape, "BoundingBox", kernel_bounding_box)
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "clashes": [
                {
                    "id": "custom-center",
                    "kind": "box",
                    "center_mm": [0.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                }
            ]
        },
    )

    assert coercion_calls == []
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["common_volume_mm3"] == pytest.approx(8.0)
    assert records[0]["fail_coordinate_mm"] == [0.0, 0.0, 0.0]


def test_malformed_intersection_shape_cannot_authorize_clearance(monkeypatch):
    shape, facts = _box_and_measurements()
    dispatch_calls = []

    class MalformedIntersection:
        def Volume(self):
            dispatch_calls.append("volume")
            return 0.0

    monkeypatch.setattr(
        cq.Shape,
        "intersect",
        lambda _self, _other: MalformedIntersection(),
    )
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "malformed-result",
                    "kind": "box",
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 5.0,
                }
            ]
        },
    )

    assert dispatch_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "keepout-malformed-result"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == (
        "intersection returned an invalid CadQuery shape"
    )
    assert records[0]["fail_coordinate_mm"] == [12.0, 0.0, 0.0]


def test_reference_kernel_errors_are_bounded_without_stringifying_exceptions(
    monkeypatch,
):
    shape, facts = _box_and_measurements()
    huge_message = "kernel boolean failed: " + ("x" * 100_000) + "unbounded-tail"

    class UnprintableKernelError(RuntimeError):
        def __str__(self):
            raise AssertionError("exception __str__ must not be invoked")

    errors = iter([RuntimeError(huge_message), UnprintableKernelError()])

    def fail_intersection(_solid, _reference):
        raise next(errors)

    monkeypatch.setattr(cq.Shape, "intersect", fail_intersection)
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "a-huge",
                    "kind": "box",
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                },
                {
                    "id": "b-unprintable",
                    "kind": "box",
                    "center_mm": [16.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                },
            ]
        },
    )

    assert [record["id"] for record in records] == [
        "keepout-a-huge",
        "keepout-b-unprintable",
    ]
    assert all(record["status"] == "fail" for record in records)
    huge_error = records[0]["measured"]["error"]
    assert huge_error.startswith("kernel boolean failed: ")
    assert len(huge_error.encode("utf-8")) <= 1024
    assert "unbounded-tail" not in huge_error
    assert records[1]["measured"]["error"] == (
        "UnprintableKernelError: message unavailable"
    )
    assert records[0]["fail_coordinate_mm"] == [12.0, 0.0, 0.0]
    assert records[1]["fail_coordinate_mm"] == [16.0, 0.0, 0.0]
    json.dumps(records, allow_nan=False)


def test_malformed_clearance_solver_cannot_authorize_keepout(monkeypatch):
    from OCP import BRepExtrema

    shape, facts = _box_and_measurements()
    dispatch_calls = []

    class Point:
        def __init__(self, x, y, z):
            self._coordinates = (x, y, z)

        def X(self):
            return self._coordinates[0]

        def Y(self):
            return self._coordinates[1]

        def Z(self):
            return self._coordinates[2]

    class ForgedDistance:
        def __init__(self, _solid, _reference):
            pass

        def Perform(self):
            dispatch_calls.append("perform")

        def IsDone(self):
            dispatch_calls.append("is-done")
            return True

        def NbSolution(self):
            dispatch_calls.append("solution-count")
            return 1

        def Value(self):
            dispatch_calls.append("value")
            return 6.0

        def PointOnShape1(self, _solution):
            dispatch_calls.append("point-1")
            return Point(5.0, -1.0, -1.0)

        def PointOnShape2(self, _solution):
            dispatch_calls.append("point-2")
            return Point(11.0, -1.0, -1.0)

    monkeypatch.setattr(
        BRepExtrema, "BRepExtrema_DistShapeShape", ForgedDistance
    )
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "forged-distance",
                    "kind": "box",
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 5.0,
                }
            ]
        },
    )

    assert dispatch_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "keepout-forged-distance"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == (
        "clearance solver returned an invalid result object"
    )
    assert records[0]["fail_coordinate_mm"] == [12.0, 0.0, 0.0]


def test_malformed_solver_execution_result_stops_without_custom_dispatch(
    monkeypatch,
):
    from OCP import BRepExtrema
    from OCP.gp import gp_Pnt

    from cad_runner import physical_checks

    shape, facts = _box_and_measurements()
    solver_calls = []
    result_dispatch_calls = []

    class HostileExecutionResult:
        def __bool__(self):
            result_dispatch_calls.append("truth")
            return False

        def __eq__(self, _other):
            result_dispatch_calls.append("equality")
            return True

    class MalformedSolver:
        def __init__(self, _solid, _reference):
            pass

        def Perform(self):
            solver_calls.append("perform")
            return HostileExecutionResult()

        def IsDone(self):
            solver_calls.append("is-done")
            return True

        def NbSolution(self):
            solver_calls.append("solution-count")
            return 1

        def Value(self):
            solver_calls.append("value")
            return 6.0

        def PointOnShape1(self, _solution):
            solver_calls.append("point-1")
            return gp_Pnt(5.0, -1.0, -1.0)

        def PointOnShape2(self, _solution):
            solver_calls.append("point-2")
            return gp_Pnt(11.0, -1.0, -1.0)

    monkeypatch.setattr(
        BRepExtrema,
        "BRepExtrema_DistShapeShape",
        MalformedSolver,
    )
    monkeypatch.setattr(
        physical_checks,
        "_EXPECTED_DISTANCE_SOLVER_TYPE",
        MalformedSolver,
    )
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "execution-result",
                    "kind": "box",
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 5.0,
                }
            ]
        },
    )

    assert solver_calls == ["perform"]
    assert result_dispatch_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "keepout-execution-result"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == (
        "clearance solver returned an invalid execution result"
    )
    assert records[0]["fail_coordinate_mm"] == [12.0, 0.0, 0.0]


def test_every_clearance_solution_must_match_the_reported_distance(monkeypatch):
    from OCP import BRepExtrema
    from OCP.gp import gp_Pnt

    from cad_runner import physical_checks

    shape, facts = _box_and_measurements()
    solver_calls = []

    class InconsistentSolver:
        def __init__(self, _solid, _reference):
            pass

        def Perform(self):
            solver_calls.append("perform")
            return True

        def IsDone(self):
            solver_calls.append("is-done")
            return True

        def NbSolution(self):
            solver_calls.append("solution-count")
            return 2

        def Value(self):
            solver_calls.append("value")
            return 6.0

        def PointOnShape1(self, solution):
            solver_calls.append(f"solid-{solution}")
            return gp_Pnt(5.0, -1.0 if solution == 1 else 1.0, 1.0)

        def PointOnShape2(self, solution):
            solver_calls.append(f"reference-{solution}")
            return gp_Pnt(
                11.0 if solution == 1 else 10.0,
                -1.0 if solution == 1 else 1.0,
                1.0,
            )

    monkeypatch.setattr(
        BRepExtrema,
        "BRepExtrema_DistShapeShape",
        InconsistentSolver,
    )
    monkeypatch.setattr(
        physical_checks,
        "_EXPECTED_DISTANCE_SOLVER_TYPE",
        InconsistentSolver,
    )
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "inconsistent-solutions",
                    "kind": "box",
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 5.0,
                }
            ]
        },
    )

    assert solver_calls == [
        "perform",
        "is-done",
        "solution-count",
        "value",
        "solid-1",
        "reference-1",
        "solid-2",
        "reference-2",
    ]
    assert len(records) == 1
    assert records[0]["id"] == "keepout-inconsistent-solutions"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == (
        "clearance solver distance does not match its closest points"
    )
    assert records[0]["fail_coordinate_mm"] == [12.0, 0.0, 0.0]


def test_clearance_uses_conservative_consistent_point_distance(monkeypatch):
    from OCP import BRepExtrema
    from OCP.gp import gp_Pnt

    from cad_runner import physical_checks

    shape, facts = _box_and_measurements()
    point_distance = 6.0 - 2e-8

    class SlightlyOverstatedSolver:
        def __init__(self, _solid, _reference):
            pass

        def Perform(self):
            return True

        def IsDone(self):
            return True

        def NbSolution(self):
            return 1

        def Value(self):
            return 6.0

        def PointOnShape1(self, _solution):
            return gp_Pnt(5.0, -1.0, -1.0)

        def PointOnShape2(self, _solution):
            return gp_Pnt(5.0 + point_distance, -1.0, -1.0)

    monkeypatch.setattr(
        BRepExtrema,
        "BRepExtrema_DistShapeShape",
        SlightlyOverstatedSolver,
    )
    monkeypatch.setattr(
        physical_checks,
        "_EXPECTED_DISTANCE_SOLVER_TYPE",
        SlightlyOverstatedSolver,
    )
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "conservative-distance",
                    "kind": "box",
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 6.0,
                }
            ]
        },
    )

    assert len(records) == 1
    assert records[0]["id"] == "keepout-conservative-distance"
    assert records[0]["status"] == "fail"
    assert math.isclose(
        records[0]["measured"]["clearance_mm"],
        point_distance,
        rel_tol=0.0,
        abs_tol=1e-12,
    )
    assert records[0]["fail_coordinate_mm"] == [5.0, -1.0, -1.0]


def test_conservative_clearance_coordinate_uses_the_closest_point_pair(
    monkeypatch,
):
    from OCP import BRepExtrema
    from OCP.gp import gp_Pnt

    from cad_runner import physical_checks

    shape, facts = _box_and_measurements()
    closest_distance = 6.0 - 2e-8

    class MultipleConsistentSolutions:
        def __init__(self, _solid, _reference):
            pass

        def Perform(self):
            return True

        def IsDone(self):
            return True

        def NbSolution(self):
            return 2

        def Value(self):
            return 6.0

        def PointOnShape1(self, solution):
            if solution == 1:
                return gp_Pnt(5.0, -1.0, -1.0)
            return gp_Pnt(5.0, 1.0, 1.0)

        def PointOnShape2(self, solution):
            if solution == 1:
                return gp_Pnt(11.0, -1.0, -1.0)
            return gp_Pnt(5.0 + closest_distance, 1.0, 1.0)

    monkeypatch.setattr(
        BRepExtrema,
        "BRepExtrema_DistShapeShape",
        MultipleConsistentSolutions,
    )
    monkeypatch.setattr(
        physical_checks,
        "_EXPECTED_DISTANCE_SOLVER_TYPE",
        MultipleConsistentSolutions,
    )
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "closest-coordinate",
                    "kind": "box",
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 6.0,
                }
            ]
        },
    )

    assert len(records) == 1
    assert records[0]["status"] == "fail"
    assert math.isclose(
        records[0]["measured"]["clearance_mm"],
        closest_distance,
        rel_tol=0.0,
        abs_tol=1e-12,
    )
    assert records[0]["fail_coordinate_mm"] == [5.0, 1.0, 1.0]


def test_boundary_touching_declared_tolerance_passes_and_failure_is_canonical():
    shape, facts = _box_and_measurements()

    touching = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "boundary": {
                "min_mm": [-4.5, -3.5, -0.5],
                "max_mm": [4.5, 3.5, 0.5],
                "tolerance_mm": 0.5,
            }
        },
    )
    failing = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "boundary": {
                "max_mm": [4.0, 3.0, 0.5],
                "min_mm": [-4.0, -3.0, -0.5],
            }
        },
    )

    assert touching[0]["status"] == "pass"
    assert touching[0]["fail_coordinate_mm"] is None
    assert failing[0]["status"] == "fail"
    assert failing[0]["fail_coordinate_mm"] == [-5.0, 0.0, 0.0]


def test_reference_touching_and_clearance_threshold_edges_are_inclusive():
    shape, facts = _box_and_measurements()
    references = [
        {
            "id": "touching",
            "kind": "box",
            "center_mm": [6.0, 0.0, 0.0],
            "size_mm": [2.0, 2.0, 2.0],
            "minimum_clearance_mm": 0.0,
        },
        {
            "id": "exact-clearance",
            "kind": "box",
            "center_mm": [12.0, 0.0, 0.0],
            "size_mm": [2.0, 2.0, 2.0],
            "minimum_clearance_mm": 6.0,
        },
        {
            "id": "outside-comparison-tolerance",
            "kind": "box",
            "center_mm": [12.0, 0.0, 0.0],
            "size_mm": [2.0, 2.0, 2.0],
            "minimum_clearance_mm": 6.0 + 2e-9,
        },
    ]

    first = evaluate_physical_postconditions(shape, facts, {"keepouts": references})
    second = evaluate_physical_postconditions(
        shape, facts, {"keepouts": list(reversed(references))}
    )

    assert first == second
    by_id = {record["id"]: record for record in first}
    assert by_id["keepout-touching"]["status"] == "pass"
    assert by_id["keepout-touching"]["measured"]["clearance_mm"] == pytest.approx(0.0)
    assert by_id["keepout-exact-clearance"]["status"] == "pass"
    assert by_id["keepout-exact-clearance"]["measured"][
        "clearance_mm"
    ] == pytest.approx(6.0)
    failed = by_id["keepout-outside-comparison-tolerance"]
    assert failed["status"] == "fail"
    assert failed["requirement"]["clearance_comparison_tolerance_mm"] == 1e-9
    assert failed["fail_coordinate_mm"] == [5.0, -1.0, -1.0]


def test_positive_overlap_below_legacy_volume_tolerance_fails():
    shape, facts = _box_and_measurements()

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "tiny-contained",
                    "kind": "box",
                    "center_mm": [0.0, 0.0, 0.0],
                    "size_mm": [0.0005, 0.0005, 0.0005],
                    "minimum_clearance_mm": 0.0,
                }
            ]
        },
    )

    assert len(records) == 1
    record = records[0]
    assert record["id"] == "keepout-tiny-contained"
    assert record["status"] == "fail"
    assert record["measured"]["clearance_mm"] == 0.0
    common_volume = record["measured"]["common_volume_mm3"]
    assert common_volume == pytest.approx(0.0005**3)
    assert 0.0 < common_volume < 1e-9
    assert record["requirement"]["maximum_common_volume_mm3"] == 0.0


def test_smallest_positive_common_volume_never_aliases_zero(monkeypatch):
    shape, facts = _box_and_measurements()
    smallest_positive = math.nextafter(0.0, 1.0)
    real_volume = cq.Shape.Volume
    volume_call_count = 0

    def kernel_volume(candidate):
        nonlocal volume_call_count
        volume_call_count += 1
        if volume_call_count == 1:
            return real_volume(candidate)
        return smallest_positive

    monkeypatch.setattr(cq.Shape, "Volume", kernel_volume)
    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "subnormal-overlap",
                    "kind": "box",
                    "center_mm": [12.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 0.0,
                }
            ]
        },
    )

    assert smallest_positive > 0.0
    assert len(records) == 1
    assert records[0]["id"] == "keepout-subnormal-overlap"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["common_volume_mm3"] == smallest_positive
    assert records[0]["measured"]["clearance_mm"] == 0.0
    json.dumps(records, allow_nan=False)


def test_large_finite_reference_lengths_and_boundary_tolerance_are_supported():
    shape, facts = _box_and_measurements()

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "boundary": {
                "min_mm": [-5.0, -4.0, -1.0],
                "max_mm": [5.0, 4.0, 1.0],
                "tolerance_mm": 1_500_000.0,
            },
            "clashes": [
                {
                    "id": "large-box",
                    "kind": "box",
                    "center_mm": [0.0, 0.0, 0.0],
                    "size_mm": [1_500_000.0, 2.0, 2.0],
                }
            ],
            "keepouts": [
                {
                    "id": "large-clearance",
                    "kind": "box",
                    "center_mm": [1_000_000.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    "minimum_clearance_mm": 1_500_000.0,
                }
            ],
        },
    )

    by_id = {record["id"]: record for record in records}
    assert "physical-validation-config" not in by_id
    assert by_id["boundary-envelope"]["status"] == "pass"
    assert by_id["clash-large-box"]["status"] == "fail"
    assert by_id["clash-large-box"]["measured"]["common_volume_mm3"] > 0.0
    assert by_id["keepout-large-clearance"]["status"] == "fail"
    assert by_id["keepout-large-clearance"]["measured"][
        "clearance_mm"
    ] == pytest.approx(999_994.0)


@pytest.mark.parametrize(
    "bad_value",
    [2_000_000.1, 10**10_000],
    ids=["over-limit-float", "unrepresentable-integer"],
)
def test_reference_lengths_beyond_finite_kernel_bound_fail_safely(bad_value):
    shape, facts = _box_and_measurements()

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "bad",
                    "kind": "box",
                    "center_mm": [20.0, 0.0, 0.0],
                    "size_mm": [bad_value, 2.0, 2.0],
                    "minimum_clearance_mm": bad_value,
                }
            ]
        },
    )

    assert len(records) == 1
    assert records[0]["id"] == "keepout-bad"
    assert records[0]["status"] == "fail"
    assert records[0]["fail_coordinate_mm"] == [20.0, 0.0, 0.0]
    json.dumps(records, allow_nan=False)


def test_invalid_reference_does_not_hide_valid_sibling_and_order_is_canonical():
    shape, facts = _box_and_measurements()
    references = [
        {
            "id": "valid",
            "kind": "box",
            "center_mm": [20.0, 0.0, 0.0],
            "size_mm": [2.0, 2.0, 2.0],
        },
        {
            "id": "invalid",
            "kind": "cylinder",
            "center_mm": [20.0, 0.0, 0.0],
            "diameter_mm": 2.0,
        },
    ]

    first = evaluate_physical_postconditions(shape, facts, {"keepouts": references})
    second = evaluate_physical_postconditions(
        shape, facts, {"keepouts": list(reversed(references))}
    )

    assert first == second
    assert [record["id"] for record in first] == [
        "keepout-invalid",
        "keepout-valid",
    ]
    assert [record["status"] for record in first] == ["fail", "pass"]
    assert first[0]["fail_coordinate_mm"] == [20.0, 0.0, 0.0]


def test_duplicate_reference_ids_fail_once_without_ambiguous_coordinates():
    shape, facts = _box_and_measurements()
    references = [
        {
            "id": "same",
            "kind": "box",
            "center_mm": [20.0, 0.0, 0.0],
            "size_mm": [2.0, 2.0, 2.0],
        },
        {
            "id": "same",
            "kind": "cylinder",
            "center_mm": [30.0, 0.0, 0.0],
            "diameter_mm": 2.0,
            "height_mm": 2.0,
        },
    ]

    first = evaluate_physical_postconditions(shape, facts, {"clashes": references})
    second = evaluate_physical_postconditions(
        shape, facts, {"clashes": list(reversed(references))}
    )

    assert first == second
    assert len(first) == 1
    assert first[0]["id"] == "physical-validation-config"
    assert first[0]["status"] == "fail"
    assert "unique" in first[0]["measured"]["error"]
    assert first[0]["fail_coordinate_mm"] is None


def test_large_valid_volume_is_not_limited_by_coordinate_bound():
    shape, facts = _box_and_measurements(size=(200.0, 200.0, 200.0))

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {"volume_mm3": {"min": 7_000_000.0, "max": 9_000_000.0}},
    )

    assert records[0]["id"] == "volume"
    assert records[0]["status"] == "pass"


def test_missing_wall_measurement_conflicts_with_fresh_evidence():
    shape, facts = _box_and_measurements()
    facts = {
        **facts,
        "minimum_wall_thickness_coordinate_mm": None,
        "minimum_wall_thickness_mm": None,
    }

    records = evaluate_physical_postconditions(
        shape, facts, {"minimum_wall_thickness_mm": 1.0}
    )

    assert records[0]["status"] == "fail"
    assert records[0]["id"] == "physical-validation-config"
    assert "fresh wall evidence" in records[0]["measured"]["error"]
    assert records[0]["fail_coordinate_mm"] is None


def test_reference_order_is_canonical_and_nonfinite_center_fails_safely():
    shape, facts = _box_and_measurements()
    references = [
        {
            "id": "z",
            "kind": "box",
            "center_mm": [20.0, 0.0, 0.0],
            "size_mm": [2.0, 2.0, 2.0],
            "minimum_clearance_mm": 0.0,
        },
        {
            "id": "a",
            "kind": "box",
            "center_mm": [30.0, 0.0, 0.0],
            "size_mm": [2.0, 2.0, 2.0],
            "minimum_clearance_mm": 0.0,
        },
    ]

    first = evaluate_physical_postconditions(
        shape, facts, {"keepouts": references}
    )
    second = evaluate_physical_postconditions(
        shape, facts, {"keepouts": list(reversed(references))}
    )
    invalid = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "keepouts": [
                {
                    "id": "bad",
                    "kind": "box",
                    "center_mm": [float("nan"), 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                }
            ]
        },
    )

    assert first == second
    assert [record["id"] for record in first] == ["keepout-a", "keepout-z"]
    assert invalid[0]["id"] == "physical-validation-config"
    assert invalid[0]["kind"] == "validation_error"
    assert invalid[0]["status"] == "fail"
    assert invalid[0]["fail_coordinate_mm"] is None
    assert invalid[0]["measured"]["error"] == (
        "physical check keepout-bad lacks a finite failure coordinate"
    )
    json.dumps(invalid, allow_nan=False)


@pytest.mark.parametrize(
    ("location", "expected_error"),
    [
        ("constraints", "constraint keys must be exact strings"),
        ("reference", "keepouts[0] keys must be exact strings"),
        ("bounding-box", "bounding_box keys must be exact strings"),
        ("volume-range", "volume_mm3 keys must be exact strings"),
        ("boundary", "boundary keys must be exact strings"),
        ("expected-hole", "expected_holes[0] keys must be exact strings"),
    ],
)
def test_hostile_constraint_keys_are_rejected_without_custom_dispatch(
    location, expected_error
):
    shape, facts = _box_and_measurements()
    dispatch_calls = []

    class HostileKey:
        def __hash__(self):
            dispatch_calls.append("hash")
            return hash("volume_mm3")

        def __eq__(self, _other):
            dispatch_calls.append("equality")
            return False

        def __str__(self):
            dispatch_calls.append("string")
            return "hostile-key"

    hostile_key = HostileKey()
    if location == "constraints":
        constraints = {hostile_key: {"min": 1.0}}
    elif location == "reference":
        constraints = {
            "keepouts": [
                {
                    "id": "bad-key",
                    "kind": "box",
                    "center_mm": [20.0, 0.0, 0.0],
                    "size_mm": [2.0, 2.0, 2.0],
                    hostile_key: True,
                }
            ]
        }
    elif location == "bounding-box":
        constraints = {"bounding_box": {hostile_key: {"min": 1.0}}}
    elif location == "volume-range":
        constraints = {"volume_mm3": {hostile_key: 1.0}}
    elif location == "boundary":
        constraints = {
            "boundary": {
                "min_mm": [-5.0, -4.0, -1.0],
                "max_mm": [5.0, 4.0, 1.0],
                hostile_key: 0.0,
            }
        }
    else:
        constraints = {
            "expected_holes": [
                {
                    "id": "bad-key",
                    "center_mm": [0.0, 0.0, 0.0],
                    "diameter_mm": 1.0,
                    hostile_key: True,
                }
            ]
        }
    dispatch_calls.clear()

    records = evaluate_physical_postconditions(shape, facts, constraints)

    assert dispatch_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == expected_error


def test_expected_hole_id_requires_exact_string_without_hash_dispatch():
    shape, facts = _box_and_measurements()
    dispatch_calls = []

    class HostileIdentifier(str):
        def __hash__(self):
            dispatch_calls.append("hash")
            return super().__hash__()

        def __eq__(self, _other):
            dispatch_calls.append("equality")
            return True

    records = evaluate_physical_postconditions(
        shape,
        facts,
        {
            "expected_holes": [
                {
                    "id": HostileIdentifier("forged-id"),
                    "center_mm": [0.0, 0.0, 0.0],
                    "diameter_mm": 1.0,
                }
            ]
        },
    )

    assert dispatch_calls == []
    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert records[0]["measured"]["error"] == (
        "expected hole IDs must be unique and non-empty"
    )


@pytest.mark.parametrize(
    "constraints",
    [
        {"bounding_box": {"x_size": {"min": float("nan")}}},
        {"volume_mm3": {"max": float("inf")}},
        {"minimum_wall_thickness_mm": float("nan")},
        {
            "boundary": {
                "min_mm": [-5, -4, -1],
                "max_mm": [5, 4, 1],
                "tolerance_mm": float("nan"),
            }
        },
    ],
)
def test_nonfinite_constraints_fail_closed_with_serializable_record(constraints):
    shape, facts = _box_and_measurements()

    records = evaluate_physical_postconditions(shape, facts, constraints)

    assert len(records) == 1
    assert records[0]["id"] == "physical-validation-config"
    assert records[0]["status"] == "fail"
    assert records[0]["fail_coordinate_mm"] is None
    json.dumps(records, allow_nan=False)
