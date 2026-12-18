import pytest

from cad_runner.driver import _run_cutout_open_probe, _run_vent_pattern_probe

cq = pytest.importorskip("cadquery")


SIZE_X_MM = 100.0
SIZE_Y_MM = 80.0
HEIGHT_MM = 40.0
WALL_MM = 2.5
FLOOR_MM = 2.5
CENTER_U_MM = 9.0
CENTER_Z_MM = 18.0
REQUIRED_WIDTH_MM = 8.0
REQUIRED_HEIGHT_MM = 6.0
ACTUAL_WIDTH_MM = REQUIRED_WIDTH_MM
ACTUAL_HEIGHT_MM = REQUIRED_HEIGHT_MM
MIN_MATERIAL_MARGIN_MM = 2.0
WALL_REF = {
    "size_x_mm": SIZE_X_MM,
    "size_y_mm": SIZE_Y_MM,
    "height_mm": HEIGHT_MM,
    "floor_mm": FLOOR_MM,
    "wall_mm": WALL_MM,
}


def _probe(wall: str) -> dict:
    return {
        "id": "cutout-probe",
        "kind": "cutout_open",
        "wall": wall,
        "center_u_mm": CENTER_U_MM,
        "center_z_mm": CENTER_Z_MM,
        "width_mm": REQUIRED_WIDTH_MM,
        "height_mm": REQUIRED_HEIGHT_MM,
        "actual_width_mm": ACTUAL_WIDTH_MM,
        "actual_height_mm": ACTUAL_HEIGHT_MM,
        "min_material_margin_mm": MIN_MATERIAL_MARGIN_MM,
        "wall_ref": dict(WALL_REF),
    }


def _executed_box(
    wall: str | None = None,
    *,
    cutout_width_mm: float = REQUIRED_WIDTH_MM,
    cutout_height_mm: float = REQUIRED_HEIGHT_MM,
):
    """Build the centered BaseBox and cutout geometry emitted by codegen."""
    outer = cq.Workplane("XY").box(
        SIZE_X_MM,
        SIZE_Y_MM,
        HEIGHT_MM,
        centered=(True, True, False),
    )
    inner = cq.Workplane("XY", origin=(0.0, 0.0, FLOOR_MM)).box(
        SIZE_X_MM - 2.0 * WALL_MM,
        SIZE_Y_MM - 2.0 * WALL_MM,
        HEIGHT_MM - FLOOR_MM,
        centered=(True, True, False),
    )
    part = outer.cut(inner)
    if wall is None:
        return part.val()

    cut_depth_mm = WALL_MM * 3.0
    if wall in ("+x", "-x"):
        face_x = SIZE_X_MM / 2.0 if wall == "+x" else -SIZE_X_MM / 2.0
        cutter = cq.Workplane(
            "XY",
            origin=(face_x, CENTER_U_MM, CENTER_Z_MM),
        ).box(cut_depth_mm, cutout_width_mm, cutout_height_mm)
    else:
        face_y = SIZE_Y_MM / 2.0 if wall == "+y" else -SIZE_Y_MM / 2.0
        cutter = cq.Workplane(
            "XY",
            origin=(CENTER_U_MM, face_y, CENTER_Z_MM),
        ).box(cutout_width_mm, cut_depth_mm, cutout_height_mm)
    return part.cut(cutter).val()


@pytest.mark.parametrize(
    ("wall", "expected_center"),
    [
        ("+x", [SIZE_X_MM / 2.0, CENTER_U_MM, CENTER_Z_MM]),
        ("-x", [-SIZE_X_MM / 2.0, CENTER_U_MM, CENTER_Z_MM]),
        ("+y", [CENTER_U_MM, SIZE_Y_MM / 2.0, CENTER_Z_MM]),
        ("-y", [CENTER_U_MM, -SIZE_Y_MM / 2.0, CENTER_Z_MM]),
    ],
)
def test_matching_through_wall_cutout_is_measured_clear(wall, expected_center):
    result = _run_cutout_open_probe(_executed_box(wall), _probe(wall))

    assert result["clear"] is True
    assert result["intersection_mm3"] == pytest.approx(0.0, abs=1e-6)
    assert result["required_width_mm"] == REQUIRED_WIDTH_MM
    assert result["required_height_mm"] == REQUIRED_HEIGHT_MM
    assert result["actual_width_mm"] == ACTUAL_WIDTH_MM
    assert result["actual_height_mm"] == ACTUAL_HEIGHT_MM
    assert result["min_material_margin_mm"] == MIN_MATERIAL_MARGIN_MM
    assert result["probe_volume_mm3"] > 0.0
    assert result["opening_clear"] is True
    assert result["within_wall_bounds"] is True
    assert result["surrounding_material_present"] is True
    assert set(result["surrounding_material_strips"]) == {
        "left",
        "right",
        "bottom",
        "top",
    }
    for strip in result["surrounding_material_strips"].values():
        assert strip["material_present"] is True
        assert strip["intersection_mm3"] == pytest.approx(
            strip["expected_material_mm3"], rel=0.01
        )
        assert strip["fill_ratio"] == pytest.approx(1.0, rel=0.01)
    assert result["wall"] == wall
    assert result["center"] == {
        "u_mm": CENTER_U_MM,
        "z_mm": CENTER_Z_MM,
        "xyz_mm": expected_center,
    }
    assert result["wall_ref"] == {
        **WALL_REF,
        "rim_bottom_z_mm": HEIGHT_MM,
    }


@pytest.mark.parametrize(
    "geometry",
    [
        pytest.param(_executed_box(), id="missing-cutout"),
        pytest.param(
            _executed_box(
                "+x",
                cutout_width_mm=REQUIRED_WIDTH_MM - 2.0,
                cutout_height_mm=REQUIRED_HEIGHT_MM - 2.0,
            ),
            id="undersized-cutout",
        ),
    ],
)
def test_missing_or_undersized_cutout_has_measured_obstruction(geometry):
    result = _run_cutout_open_probe(geometry, _probe("+x"))

    assert result["clear"] is False
    assert result["intersection_mm3"] > 1e-6
    assert result["probe_volume_mm3"] > result["intersection_mm3"]
    assert result["required_width_mm"] == REQUIRED_WIDTH_MM
    assert result["required_height_mm"] == REQUIRED_HEIGHT_MM
    assert result["opening_clear"] is False
    assert result["within_wall_bounds"] is True


def test_missing_wall_ref_is_a_structured_fail_closed_result():
    probe = _probe("+x")
    del probe["wall_ref"]

    result = _run_cutout_open_probe(_executed_box("+x"), probe)

    assert result["clear"] is False
    assert result["error_code"] == "missing_wall_ref"
    assert result["error"]
    assert result["intersection_mm3"] is None
    assert result["probe_volume_mm3"] is None


@pytest.mark.parametrize("wall", ["front", "back", "left", "right", None])
def test_unknown_wall_is_a_structured_fail_closed_result(wall):
    result = _run_cutout_open_probe(_executed_box(), _probe(wall))

    assert result["clear"] is False
    assert result["error_code"] == "invalid_wall"
    assert result["error"]
    assert result["intersection_mm3"] is None
    assert result["probe_volume_mm3"] is None


@pytest.mark.parametrize(
    "wall_ref",
    [
        {"size_x_mm": SIZE_X_MM, "size_y_mm": SIZE_Y_MM},
        {**WALL_REF, "size_x_mm": 0.0},
        {**WALL_REF, "size_y_mm": -1.0},
        {**WALL_REF, "height_mm": float("inf")},
        {**WALL_REF, "floor_mm": 0.0},
        {**WALL_REF, "wall_mm": float("nan")},
    ],
)
def test_wall_ref_must_be_complete_finite_and_positive(wall_ref):
    probe = _probe("+x")
    probe["wall_ref"] = wall_ref

    result = _run_cutout_open_probe(_executed_box(), probe)

    assert result["clear"] is False
    assert result["error_code"] in {"incomplete_wall_ref", "invalid_probe_geometry"}
    assert result["error"]
    assert result["intersection_mm3"] is None
    assert result["probe_volume_mm3"] is None


@pytest.mark.parametrize("missing_field", ["height_mm", "floor_mm"])
def test_wall_ref_requires_explicit_height_and_floor(missing_field):
    probe = _probe("+x")
    del probe["wall_ref"][missing_field]

    result = _run_cutout_open_probe(_executed_box("+x"), probe)

    assert result["clear"] is False
    assert result["error_code"] == "incomplete_wall_ref"
    assert missing_field in result["error"]
    assert result["within_wall_bounds"] is None
    assert result["opening_clear"] is None
    assert result["surrounding_material_present"] is None


def test_wall_ref_floor_must_be_below_enclosure_height():
    probe = _probe("+x")
    probe["wall_ref"]["floor_mm"] = HEIGHT_MM

    result = _run_cutout_open_probe(_executed_box("+x"), probe)

    assert result["clear"] is False
    assert result["error_code"] == "invalid_probe_geometry"
    assert "floor_mm must be less than" in result["error"]


@pytest.mark.parametrize(
    "missing_field",
    ["actual_width_mm", "actual_height_mm", "min_material_margin_mm"],
)
def test_actual_cutout_and_margin_metadata_are_required(missing_field):
    probe = _probe("+x")
    del probe[missing_field]

    result = _run_cutout_open_probe(_executed_box("+x"), probe)

    assert result["clear"] is False
    assert result["error_code"] == "incomplete_cutout_evidence"
    assert missing_field in result["error"]
    assert result["intersection_mm3"] is None
    assert result["within_wall_bounds"] is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("actual_width_mm", 0.0),
        ("actual_height_mm", -1.0),
        ("min_material_margin_mm", float("nan")),
    ],
)
def test_actual_cutout_and_margin_metadata_must_be_finite_and_positive(field, value):
    probe = _probe("+x")
    probe[field] = value

    result = _run_cutout_open_probe(_executed_box("+x"), probe)

    assert result["clear"] is False
    assert result["error_code"] == "invalid_probe_geometry"
    assert field in result["error"]
    assert result["intersection_mm3"] is None


@pytest.mark.parametrize(
    ("field", "value", "message_fragment"),
    [
        ("center_u_mm", SIZE_Y_MM / 2.0, "wall bound"),
        ("center_z_mm", FLOOR_MM, "below the enclosure floor"),
        ("center_z_mm", HEIGHT_MM, "above the enclosure top rim"),
    ],
)
def test_required_opening_outside_wall_bounds_fails_before_geometry_probe(
    field, value, message_fragment
):
    probe = _probe("+x")
    probe[field] = value

    result = _run_cutout_open_probe(_executed_box("+x"), probe)

    assert result["clear"] is False
    assert result["error_code"] == "cutout_out_of_wall_bounds"
    assert message_fragment in result["error"]
    assert result["within_wall_bounds"] is False
    assert result["opening_clear"] is None
    assert result["surrounding_material_present"] is None
    assert result["intersection_mm3"] is None
    assert result["bounds"]


def test_actual_cutout_plus_margin_must_fit_even_when_required_window_fits():
    probe = _probe("+x")
    probe["center_u_mm"] = 0.0
    probe["actual_width_mm"] = SIZE_Y_MM - 2.0 * MIN_MATERIAL_MARGIN_MM + 0.1

    result = _run_cutout_open_probe(_executed_box("+x"), probe)

    assert result["clear"] is False
    assert result["error_code"] == "cutout_out_of_wall_bounds"
    assert "actual cutout plus minimum material margin" in result["error"]
    assert result["within_wall_bounds"] is False
    assert result["bounds"]["required_opening"]["lateral_min_mm"] > (
        -SIZE_Y_MM / 2.0
    )


def test_oversized_executed_cutout_cannot_destroy_declared_wall_margin():
    geometry = _executed_box(
        "+x",
        cutout_width_mm=ACTUAL_WIDTH_MM + 2.0 * MIN_MATERIAL_MARGIN_MM,
    )

    result = _run_cutout_open_probe(geometry, _probe("+x"))

    assert result["clear"] is False
    assert result["opening_clear"] is True
    assert result["within_wall_bounds"] is True
    assert result["surrounding_material_present"] is False
    assert result["surrounding_material_strips"]["left"]["material_present"] is False
    assert result["surrounding_material_strips"]["right"]["material_present"] is False
    assert "left" in result["failure_message"]
    assert "right" in result["failure_message"]


def test_empty_space_cannot_pass_when_surrounding_wall_is_absent():
    unrelated_geometry = cq.Workplane("XY").box(1.0, 1.0, 1.0).val()

    result = _run_cutout_open_probe(unrelated_geometry, _probe("+x"))

    assert result["clear"] is False
    assert result["opening_clear"] is True
    assert result["within_wall_bounds"] is True
    assert result["surrounding_material_present"] is False
    assert all(
        strip["intersection_mm3"] == pytest.approx(0.0, abs=1e-9)
        for strip in result["surrounding_material_strips"].values()
    )
    assert all(
        strip["material_present"] is False
        for strip in result["surrounding_material_strips"].values()
    )


VENT_COUNT = 3
VENT_SLOT_WIDTH_MM = 8.0
VENT_SLOT_HEIGHT_MM = 4.0
VENT_SPACING_MM = 4.0
VENT_MIN_LIGAMENT_MM = 2.0
VENT_CENTER_U_MM = 0.0
VENT_CENTER_Z_MM = 20.0
VENT_SLOT_CENTERS = (-12.0, 0.0, 12.0)


def _vent_probe(*, center_u_mm=VENT_CENTER_U_MM, target_open_area_mm2=96.0):
    total_width = (
        VENT_COUNT * VENT_SLOT_WIDTH_MM
        + (VENT_COUNT - 1) * VENT_SPACING_MM
    )
    first_center = center_u_mm - total_width / 2.0 + VENT_SLOT_WIDTH_MM / 2.0
    slots = [
        {
            "id": f"vent-slot-ifc-vent-{i}",
            "center_u_mm": first_center
            + i * (VENT_SLOT_WIDTH_MM + VENT_SPACING_MM),
            "center_z_mm": VENT_CENTER_Z_MM,
            "width_mm": VENT_SLOT_WIDTH_MM,
            "height_mm": VENT_SLOT_HEIGHT_MM,
            "corner_radius_mm": 0.0,
        }
        for i in range(VENT_COUNT)
    ]
    return {
        "id": "ifc-vent-0",
        "kind": "vent_pattern",
        "feature": "vent-pattern-ifc-vent",
        "interface": "ifc-vent",
        "requirement": "req-ventilation",
        "wall": "+x",
        "count": VENT_COUNT,
        "slot_width_mm": VENT_SLOT_WIDTH_MM,
        "slot_height_mm": VENT_SLOT_HEIGHT_MM,
        "spacing_mm": VENT_SPACING_MM,
        "center_u_mm": center_u_mm,
        "center_z_mm": VENT_CENTER_Z_MM,
        "min_ligament_mm": VENT_MIN_LIGAMENT_MM,
        "target_open_area_mm2": target_open_area_mm2,
        "corner_radius_mm": 0.0,
        "slots": slots,
        "protected_zones": [
            {
                "id": "zone-connector-buffer",
                "center_u_mm": 30.0,
                "center_z_mm": 20.0,
                "width_mm": 4.0,
                "height_mm": 4.0,
                "require_material": True,
                "note": "connector separation",
            }
        ],
        "keepout_evidence": {
            "method": "test_fixture_projection",
            "selected_wall": "+x",
            "evaluated_zone_ids": ["zone-connector-buffer"],
            "zones_reaching_wall": ["zone-connector-buffer"],
            "collisions": [],
            "status": "pass",
        },
        "wall_ref": {**WALL_REF, "rim_bottom_z_mm": HEIGHT_MM - WALL_MM},
    }


def _executed_vent_box(*, slot_width_mm=VENT_SLOT_WIDTH_MM, one_wide_cut=False):
    part = cq.Workplane(obj=_executed_box())
    face_x = SIZE_X_MM / 2.0
    cut_depth = WALL_MM * 3.0
    if one_wide_cut:
        total_width = (
            VENT_COUNT * VENT_SLOT_WIDTH_MM
            + (VENT_COUNT - 1) * VENT_SPACING_MM
        )
        cutter = cq.Workplane(
            "XY", origin=(face_x, VENT_CENTER_U_MM, VENT_CENTER_Z_MM)
        ).box(cut_depth, total_width, VENT_SLOT_HEIGHT_MM)
        return part.cut(cutter).val()
    for center in VENT_SLOT_CENTERS:
        cutter = cq.Workplane(
            "XY", origin=(face_x, center, VENT_CENTER_Z_MM)
        ).box(cut_depth, slot_width_mm, VENT_SLOT_HEIGHT_MM)
        part = part.cut(cutter)
    return part.val()


def test_executed_vent_pattern_proves_slots_area_ligaments_and_protected_zones():
    result = _run_vent_pattern_probe(_executed_vent_box(), _vent_probe())

    assert result["clear"] is True
    assert result["expected_count"] == VENT_COUNT
    assert result["measured_count"] == VENT_COUNT
    assert result["count_verified"] is True
    assert result["expected_open_area_mm2"] == pytest.approx(96.0)
    assert result["measured_open_area_mm2"] == pytest.approx(96.0, abs=1e-6)
    assert result["open_area_pass"] is True
    assert len(result["slot_results"]) == VENT_COUNT
    assert all(slot["opening_clear"] for slot in result["slot_results"])
    assert result["ligament_pass"] is True
    assert result["ligament_lower_bound_mm"] == pytest.approx(VENT_SPACING_MM)
    assert all(item["material_present"] for item in result["ligament_results"])
    assert result["protected_zones_clear"] is True
    assert result["protected_zone_results"][0]["material_present"] is True


def test_undersized_executed_vents_fail_with_measured_open_area():
    result = _run_vent_pattern_probe(
        _executed_vent_box(slot_width_mm=VENT_SLOT_WIDTH_MM - 2.0),
        _vent_probe(),
    )

    assert result["clear"] is False
    assert result["measured_count"] == 0
    assert result["measured_open_area_mm2"] < result["target_open_area_mm2"]
    assert result["open_area_pass"] is False
    assert any(slot["intersection_mm3"] > 0 for slot in result["slot_results"])
    assert "open area" in result["failure_message"]


def test_impossible_open_area_target_fails_even_when_all_slots_are_clear():
    result = _run_vent_pattern_probe(
        _executed_vent_box(), _vent_probe(target_open_area_mm2=97.0)
    )

    assert result["clear"] is False
    assert result["measured_count"] == VENT_COUNT
    assert result["measured_open_area_mm2"] == pytest.approx(96.0, abs=1e-6)
    assert result["open_area_pass"] is False


def test_one_wide_opening_cannot_masquerade_as_independent_vent_slots():
    result = _run_vent_pattern_probe(
        _executed_vent_box(one_wide_cut=True), _vent_probe()
    )

    assert result["clear"] is False
    assert result["measured_count"] == VENT_COUNT
    assert result["count_verified"] is False
    assert result["ligament_pass"] is False
    assert result["ligament_lower_bound_mm"] == 0.0
    assert all(not item["material_present"] for item in result["ligament_results"])
    assert "intact ligaments" in result["failure_message"]


def test_out_of_bounds_vent_pattern_fails_closed_with_wall_evidence():
    result = _run_vent_pattern_probe(
        _executed_vent_box(), _vent_probe(center_u_mm=35.0)
    )

    assert result["clear"] is False
    assert result["measured_count"] < VENT_COUNT
    assert any(
        slot.get("error_code") == "cutout_out_of_wall_bounds"
        for slot in result["slot_results"]
    )
    assert result["wall_ref"] == {
        **WALL_REF,
        "rim_bottom_z_mm": HEIGHT_MM - WALL_MM,
    }


def test_protected_zone_collision_is_measured_as_missing_material():
    probe = _vent_probe()
    probe["protected_zones"][0].update(
        center_u_mm=VENT_SLOT_CENTERS[1],
        center_z_mm=VENT_CENTER_Z_MM,
    )

    result = _run_vent_pattern_probe(_executed_vent_box(), probe)

    assert result["clear"] is False
    assert result["protected_zones_clear"] is False
    zone = result["protected_zone_results"][0]
    assert zone["material_present"] is False
    assert zone["intersection_mm3"] < zone["expected_material_mm3"]
    assert "zone-connector-buffer" in result["failure_message"]


def test_even_small_protected_zone_breach_fails_full_material_proof():
    geometry = cq.Workplane(obj=_executed_vent_box())
    tiny_breach = cq.Workplane(
        "XY", origin=(SIZE_X_MM / 2.0, 30.0, VENT_CENTER_Z_MM)
    ).box(WALL_MM * 3.0, 0.1, 4.0)
    geometry = geometry.cut(tiny_breach).val()

    result = _run_vent_pattern_probe(geometry, _vent_probe())

    assert result["clear"] is False
    zone = result["protected_zone_results"][0]
    assert zone["fill_ratio"] > 0.95
    assert zone["material_present"] is False


@pytest.mark.parametrize(
    "missing_field", ["slots", "protected_zones", "keepout_evidence", "wall_ref"]
)
def test_vent_probe_missing_geometry_evidence_fails_closed(missing_field):
    probe = _vent_probe()
    del probe[missing_field]

    result = _run_vent_pattern_probe(_executed_vent_box(), probe)

    assert result["clear"] is False
    assert result["error_code"] == "incomplete_vent_evidence"
    assert missing_field in result["error"]


def test_declared_vent_spacing_below_minimum_ligament_fails_closed():
    probe = _vent_probe()
    probe["spacing_mm"] = VENT_MIN_LIGAMENT_MM - 0.1

    result = _run_vent_pattern_probe(_executed_vent_box(), probe)

    assert result["clear"] is False
    assert result["error_code"] == "insufficient_declared_ligament"
    assert "below the required ligament" in result["error"]
