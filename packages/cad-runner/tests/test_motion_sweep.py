from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import cadquery as cq
import pytest
from recipe_library.recipes.camshaft_lobe import parameterize_camshaft_lobe
from recipe_library.recipes.connecting_rod import (
    CONNECTING_ROD_RECIPE_SOURCE,
    parameterize_connecting_rod,
)
from recipe_library.recipes.crankshaft_throw import (
    CRANKSHAFT_THROW_RECIPE_SOURCE,
    parameterize_crankshaft_throw,
)
from recipe_library.recipes.cylinder_liner import (
    CYLINDER_LINER_RECIPE_SOURCE,
    parameterize_cylinder_liner,
)
from recipe_library.recipes.piston import PISTON_RECIPE_SOURCE, parameterize_piston
from recipe_library.recipes.wrist_pin import WRIST_PIN_RECIPE_SOURCE, parameterize_wrist_pin

import cad_runner.motion_sweep as motion_sweep
from cad_runner.motion_sweep import (
    SAMPLE_COUNT,
    STEP_DEGREES,
    VALVE_OVERLAP_STEP_DEGREES,
    WORST_CASE_ANGULAR_GAP_DEGREES,
    SliderCrankSweepConfig,
    ValveTrainSweepConfig,
    verify_slider_crank_step_files,
)


PISTON_PARAMS = {
    "crown_thickness_mm": 6.0,
    "dome_height_mm": 4.0,
    "outer_diameter_mm": 78.0,
    "overall_height_mm": 60.0,
    "ring_groove_count": 3,
    "ring_groove_depth_mm": 2.0,
    "ring_groove_spacing_mm": 2.0,
    "ring_groove_width_mm": 2.0,
    "skirt_wall_thickness_mm": 5.0,
    "wrist_pin_axis_height_mm": 22.0,
    "wrist_pin_bore_diameter_mm": 20.5,
}
ROD_PARAMS = {
    "big_end_bore_diameter_mm": 31.0,
    "big_end_outer_diameter_mm": 45.0,
    "centre_to_centre_mm": 120.0,
    "edge_flange_width_mm": 2.5,
    "end_thickness_mm": 14.0,
    "minimum_boss_wall_mm": 5.0,
    "minimum_web_thickness_mm": 4.0,
    "shank_big_end_width_mm": 20.0,
    "shank_small_end_width_mm": 14.0,
    "small_end_bore_diameter_mm": 20.5,
    "small_end_outer_diameter_mm": 32.0,
    "web_thickness_mm": 5.0,
}
CRANK_PARAMS = {
    "counterweight_diameter_mm": 70.0,
    "counterweight_offset_mm": 15.0,
    "main_journal_diameter_mm": 30.0,
    "main_journal_length_mm": 12.0,
    "minimum_web_radial_wall_mm": 5.0,
    "rod_journal_diameter_mm": 30.0,
    "rod_journal_length_mm": 18.0,
    "throw_offset_mm": 15.0,
    "web_thickness_mm": 8.0,
}
BAD_CRANK_PARAMS = {
    **CRANK_PARAMS,
    "counterweight_diameter_mm": 100.0,
    "counterweight_offset_mm": 20.0,
}
LINER_PARAMS = {
    "bore_diameter_mm": 80.0,
    "flange_outer_diameter_mm": 96.0,
    "flange_thickness_mm": 5.0,
    "length_mm": 120.0,
    "minimum_deck_land_mm": 4.0,
    "minimum_wall_thickness_mm": 3.0,
    "wall_thickness_mm": 4.0,
}
PIN_PARAMS = {
    "inner_diameter_mm": 12.0,
    "length_mm": 70.0,
    "minimum_wall_thickness_mm": 3.0,
    "outer_diameter_mm": 20.0,
}
CAM_PARAMS = {
    "base_circle_diameter_mm": 30.0,
    "valve_lift_mm": 4.0,
    "lobe_width_mm": 12.0,
    "shaft_bore_diameter_mm": 10.0,
    "opening_flank_angle_deg": 50.0,
    "closing_flank_angle_deg": 60.0,
    "nose_dwell_angle_deg": 20.0,
}
BAD_CAM_PARAMS = {**CAM_PARAMS, "valve_lift_mm": 8.0}
CONFIG = SliderCrankSweepConfig(
    crank_throw_mm=15.0,
    rod_length_mm=120.0,
    piston_pin_axis_height_mm=22.0,
    cylinder_deck_z_mm=174.0,
    minimum_deck_clearance_mm=1.0,
)
CORRECT_VALVE = ValveTrainSweepConfig(
    valve_lift_mm=CAM_PARAMS["valve_lift_mm"],
    opening_flank_angle_deg=CAM_PARAMS["opening_flank_angle_deg"],
    closing_flank_angle_deg=CAM_PARAMS["closing_flank_angle_deg"],
    nose_dwell_angle_deg=CAM_PARAMS["nose_dwell_angle_deg"],
    cam_phase_degrees=175.0,
    valve_head_diameter_mm=30.0,
    valve_head_thickness_mm=4.0,
    closed_valve_face_z_mm=180.0,
    valve_center_x_mm=0.0,
    valve_center_y_mm=0.0,
    minimum_valve_piston_clearance_mm=1.0,
    overlap_center_crank_degrees=0.0,
    overlap_window_degrees=80.0,
)
BAD_VALVE = ValveTrainSweepConfig(
    valve_lift_mm=BAD_CAM_PARAMS["valve_lift_mm"],
    opening_flank_angle_deg=BAD_CAM_PARAMS["opening_flank_angle_deg"],
    closing_flank_angle_deg=BAD_CAM_PARAMS["closing_flank_angle_deg"],
    nose_dwell_angle_deg=BAD_CAM_PARAMS["nose_dwell_angle_deg"],
    cam_phase_degrees=175.0,
    valve_head_diameter_mm=30.0,
    valve_head_thickness_mm=4.0,
    closed_valve_face_z_mm=180.0,
    valve_center_x_mm=0.0,
    valve_center_y_mm=0.0,
    minimum_valve_piston_clearance_mm=1.0,
    overlap_center_crank_degrees=0.0,
    overlap_window_degrees=80.0,
)
VALVE_CONFIG = SliderCrankSweepConfig(
    crank_throw_mm=CONFIG.crank_throw_mm,
    rod_length_mm=CONFIG.rod_length_mm,
    piston_pin_axis_height_mm=CONFIG.piston_pin_axis_height_mm,
    cylinder_deck_z_mm=CONFIG.cylinder_deck_z_mm,
    minimum_deck_clearance_mm=CONFIG.minimum_deck_clearance_mm,
    valve_train_present=True,
    valve_train=CORRECT_VALVE,
)
BAD_VALVE_CONFIG = SliderCrankSweepConfig(
    crank_throw_mm=CONFIG.crank_throw_mm,
    rod_length_mm=CONFIG.rod_length_mm,
    piston_pin_axis_height_mm=CONFIG.piston_pin_axis_height_mm,
    cylinder_deck_z_mm=CONFIG.cylinder_deck_z_mm,
    minimum_deck_clearance_mm=CONFIG.minimum_deck_clearance_mm,
    valve_train_present=True,
    valve_train=BAD_VALVE,
)


def _build_recipe_step(source: str, params: Mapping[str, float | int], path: Path) -> None:
    namespace: dict[str, object] = {}
    exec(source, namespace)
    build = namespace["build"]
    assert callable(build)
    shape = build(dict(params))
    cq.exporters.export(shape, str(path))


@pytest.fixture(scope="module")
def mechanism_steps(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    directory = tmp_path_factory.mktemp("slider-crank-real-recipes")

    # Host validation and generation both use the production, hash-bound recipe definitions.
    piston = parameterize_piston(PISTON_PARAMS)
    rod = parameterize_connecting_rod(ROD_PARAMS)
    crank = parameterize_crankshaft_throw(CRANK_PARAMS)
    liner = parameterize_cylinder_liner(LINER_PARAMS)
    pin = parameterize_wrist_pin(PIN_PARAMS)
    bad_crank = parameterize_crankshaft_throw(BAD_CRANK_PARAMS)
    parameterize_camshaft_lobe(CAM_PARAMS)
    parameterize_camshaft_lobe(BAD_CAM_PARAMS)

    records = {
        "piston": (PISTON_RECIPE_SOURCE, piston.runner_parameters()),
        "connecting_rod": (CONNECTING_ROD_RECIPE_SOURCE, rod.runner_parameters()),
        "crankshaft_throw": (CRANKSHAFT_THROW_RECIPE_SOURCE, crank.runner_parameters()),
        "cylinder_liner": (CYLINDER_LINER_RECIPE_SOURCE, liner.runner_parameters()),
        "wrist_pin": (WRIST_PIN_RECIPE_SOURCE, pin.runner_parameters()),
        "bad_crankshaft_throw": (
            CRANKSHAFT_THROW_RECIPE_SOURCE,
            bad_crank.runner_parameters(),
        ),
    }
    paths = {}
    for part_id, (source, params) in records.items():
        path = directory / f"{part_id}.step"
        _build_recipe_step(source, params, path)
        paths[part_id] = path
    return paths


def _required_paths(paths: Mapping[str, Path]) -> dict[str, Path]:
    return {
        part_id: paths[part_id]
        for part_id in (
            "piston",
            "connecting_rod",
            "crankshaft_throw",
            "cylinder_liner",
            "wrist_pin",
        )
    }


def test_real_proportioned_mechanism_is_verified_clear_for_720_degrees(
    mechanism_steps: Mapping[str, Path],
) -> None:
    report = verify_slider_crank_step_files(_required_paths(mechanism_steps), VALVE_CONFIG)

    assert report["verdict"] == "verified_correct"
    assert report["ok"] is True
    assert report["cycle_degrees"] == 720
    assert report["step_degrees"] == STEP_DEGREES == 5
    assert report["sample_count"] == report["evaluated_sample_count"] == SAMPLE_COUNT == 145
    assert report["worst_case_angular_gap_degrees"] == 2.5
    assert all(result["status"] == "verified_correct" for result in report["pair_results"])
    kinematics = next(
        check
        for check in report["checks"]
        if check["check_id"] == "slider_crank_kinematic_closure"
    )
    assert kinematics["status"] == "verified_correct"
    assert kinematics["crank_revolutions"] == 2.0
    assert kinematics["piston_stroke_mm"] == pytest.approx(30.0, abs=1e-9)
    deck = next(
        check
        for check in report["checks"]
        if check["check_id"] == "piston_crown_vs_cylinder_deck_at_tdc"
    )
    assert deck["status"] == "verified_correct"
    assert deck["tdc_angles_degrees"] == [0, 360, 720]
    assert deck["measured_deck_clearance_mm"] == pytest.approx(1.0, abs=1e-6)
    valve = next(
        check for check in report["checks"] if check["check_id"] == "valve_vs_piston_at_overlap"
    )
    assert valve["status"] == "verified_correct"
    assert valve["geometry_basis"] == "parametric_valve_head_envelope_not_poppet_valve_step"
    assert valve["adaptive_step_degrees"] == 0.5
    assert valve["worst_case_angular_gap_degrees"] == 0.25
    assert valve["minimum_continuous_margin_mm"] > 0.0


def test_deliberately_oversize_counterweight_is_verified_wrong(
    mechanism_steps: Mapping[str, Path],
) -> None:
    paths = _required_paths(mechanism_steps)
    paths["crankshaft_throw"] = mechanism_steps["bad_crankshaft_throw"]

    report = verify_slider_crank_step_files(paths, CONFIG)

    assert report["verdict"] == "verified_wrong"
    assert report["ok"] is False
    assert report["evaluated_sample_count"] == 145
    crank_skirt = next(
        result
        for result in report["pair_results"]
        if result["pair_id"] == "crankshaft_vs_cylinder_skirt"
    )
    assert crank_skirt["status"] == "verified_wrong"
    assert crank_skirt["sampled_collision_count"] > 0
    assert crank_skirt["maximum_intersection_volume_mm3"] > 0.0


def test_deliberately_over_lifted_valve_is_verified_wrong(
    mechanism_steps: Mapping[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exact_inspection = motion_sweep._inspect_pair

    def inspect_valve_exactly(
        left: object,
        right: object,
        *,
        right_id: str,
        certification_bound_mm: float,
    ) -> dict[str, object]:
        if right_id == "parametric_valve_head_envelope":
            return exact_inspection(
                left,
                right,
                right_id=right_id,
                certification_bound_mm=certification_bound_mm,
            )
        return {
            "collision": False,
            "contact_only": False,
            "intersection_volume_mm3": 0.0,
            "minimum_distance_mm": 1000.0,
            "distance_evidence": "mechanism_pairs_covered_by_dedicated_acceptance_tests",
        }

    monkeypatch.setattr(motion_sweep, "_inspect_pair", inspect_valve_exactly)
    report = verify_slider_crank_step_files(
        _required_paths(mechanism_steps),
        BAD_VALVE_CONFIG,
    )

    assert report["verdict"] == "verified_wrong"
    assert report["ok"] is False
    valve = next(
        check for check in report["checks"] if check["check_id"] == "valve_vs_piston_at_overlap"
    )
    assert valve["status"] == "verified_wrong"
    assert valve["geometry_basis"] == "parametric_valve_head_envelope_not_poppet_valve_step"
    assert valve["sampled_collision_count"] > 0
    assert valve["maximum_intersection_volume_mm3"] > 0.0


def test_unavailable_geometry_and_future_valves_fail_closed(
    mechanism_steps: Mapping[str, Path],
) -> None:
    paths = _required_paths(mechanism_steps)
    paths.pop("wrist_pin")
    report = verify_slider_crank_step_files(
        paths,
        SliderCrankSweepConfig(
            **{
                **{
                    "crank_throw_mm": CONFIG.crank_throw_mm,
                    "rod_length_mm": CONFIG.rod_length_mm,
                    "piston_pin_axis_height_mm": CONFIG.piston_pin_axis_height_mm,
                    "cylinder_deck_z_mm": CONFIG.cylinder_deck_z_mm,
                    "minimum_deck_clearance_mm": CONFIG.minimum_deck_clearance_mm,
                },
                "valve_train_present": True,
            }
        ),
    )

    assert report["verdict"] == "not_verifiable"
    assert report["ok"] is False
    assert report["evaluated_sample_count"] == 0
    valve = next(
        check for check in report["checks"] if check["check_id"] == "valve_vs_piston_at_overlap"
    )
    assert valve["required"] is True
    assert valve["status"] == "not_verifiable"


def test_near_clear_samples_do_not_silently_certify_between_sample_gap(
    mechanism_steps: Mapping[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unresolved_near_clear(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "collision": False,
            "contact_only": False,
            "intersection_volume_mm3": 0.0,
            "minimum_distance_mm": 0.01,
            "distance_evidence": "simulated_exact_near_clearance",
        }

    monkeypatch.setattr(motion_sweep, "_inspect_pair", unresolved_near_clear)
    report = verify_slider_crank_step_files(_required_paths(mechanism_steps), CONFIG)

    assert report["verdict"] == "not_verifiable"
    assert report["ok"] is False
    assert report["evaluated_sample_count"] == 145
    assert all(result["sampled_collision_count"] == 0 for result in report["pair_results"])
    assert all(result["status"] == "not_verifiable" for result in report["pair_results"])


def test_resolution_contract_states_interval_and_worst_case_gap() -> None:
    assert STEP_DEGREES == 5
    assert WORST_CASE_ANGULAR_GAP_DEGREES == STEP_DEGREES / 2
    assert SAMPLE_COUNT == 720 // STEP_DEGREES + 1
    assert VALVE_OVERLAP_STEP_DEGREES == 0.5
