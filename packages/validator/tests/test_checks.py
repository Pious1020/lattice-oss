from bom import JointStack
from design_state import Component, FastenerSpec, Interface, PartSpec
from validator import CheckContext, hard_failures, run_suite
from validator.checks import chk_edge_distance
from validator.suite import requires_geometry_evidence


def make_spec():
    return PartSpec(
        id="spec-plate", component="cmp-plate", description="plate",
        must_satisfy_interfaces=["ifc-plate-holes"],
        parameters={"thickness_mm": 4.0}, process="FDM",
    )


def make_ifc(dia=2.9):
    return Interface(
        id="ifc-plate-holes", component="cmp-plate", kind="hole_pattern",
        frame="frm-plate", stable_key="plate/holes",
        spec={"hole_dia_mm": dia, "clearance_fit": "normal",
              "nx": 2, "ny": 2, "dx_mm": 30, "dy_mm": 30},
    )


def good_facts(tmp_path):
    step = tmp_path / "p.step"
    stl = tmp_path / "p.stl"
    step.write_text("x")
    stl.write_text("x")
    return {
        "solid_count": 1, "is_valid": True, "volume_mm3": 6100.0,
        # 50x50 plate: holes at +-15,+-15 clear the edge-distance rule for a 2.9mm hole (>=5.8mm net)
        "bbox_mm": {"min": [-25, -25, 0], "max": [25, 25, 4]},
        "hole_probes": [
            {"id": "ifc-plate-holes-0", "clear": True, "has_wall": True},
            {"id": "ifc-plate-holes-1", "clear": True, "has_wall": True},
        ],
        "exports": {"step": str(step), "stl": str(stl)},
    }


def test_per_part_suite_passes_on_good_part(tmp_path):
    ctx = CheckContext(spec=make_spec(), interfaces={"ifc-plate-holes": make_ifc()},
                       facts=good_facts(tmp_path))
    results = run_suite("per_part", ctx)
    assert not hard_failures(results)


def test_obstructed_hole_fails_intent_despite_valid_solid(tmp_path):
    """Kernel success != design intent: solid is valid but a hole probe is blocked."""
    facts = good_facts(tmp_path)
    facts["hole_probes"][1] = {"id": "ifc-plate-holes-1", "clear": False,
                               "has_wall": True, "bore_obstruction_mm3": 12.0}
    ctx = CheckContext(spec=make_spec(), interfaces={"ifc-plate-holes": make_ifc()}, facts=facts)
    fails = hard_failures(run_suite("per_part", ctx))
    assert [f.check for f in fails] == ["chk-interfaces-realized"]


def test_thin_wall_fails(tmp_path):
    spec = make_spec().model_copy(update={"parameters": {"wall_mm": 0.8}})
    ctx = CheckContext(spec=spec, facts=good_facts(tmp_path))
    fails = hard_failures(run_suite("per_part", ctx))
    assert any(f.check == "chk-wall-thickness" for f in fails)


def test_measured_thin_wall_fails(tmp_path):
    spec = make_spec()  # FDM -> min_wall 1.6
    facts = good_facts(tmp_path)
    facts["min_wall_mm_est"] = 0.8  # < 1.6 * 0.9 (1.44)
    ctx = CheckContext(spec=spec, facts=facts)
    fails = hard_failures(run_suite("per_part", ctx))
    assert any(f.check == "chk-wall-thickness" and "min_wall_mm_est" in f.measured for f in fails)


def test_legacy_thick_wall_estimate_cannot_create_a_measured_pass(tmp_path):
    spec = make_spec()
    facts = good_facts(tmp_path)
    facts["min_wall_mm_est"] = 3.5
    ctx = CheckContext(spec=spec, facts=facts)
    results = run_suite("per_part", ctx)
    wall_results = [r for r in results if r.check == "chk-wall-thickness"]
    assert len(wall_results) == 1
    assert wall_results[0].status == "not_evaluated"
    assert wall_results[0].measured["min_wall_mm_est"] == 3.5


def test_wall_thickness_no_est_only_param_result(tmp_path):
    spec = make_spec()
    facts = good_facts(tmp_path)
    ctx = CheckContext(spec=spec, facts=facts)
    results = run_suite("per_part", ctx)
    wall_results = [r for r in results if r.check == "chk-wall-thickness"]
    assert len(wall_results) == 1
    assert "min_wall_mm_est" not in wall_results[0].measured


def screw(length=8.0):
    return Component(
        id="cmp-screw-m2p5", name="cam screws", kind="fastener",
        fastener=FastenerSpec(standard="ISO 4762", thread="M2.5", length_mm=length,
                              head="cap", qty=4,
                              through_interfaces=["ifc-plate-holes"]),
    )


def test_screw_length_check_with_suggested_fix():
    stack = JointStack(layers_mm=[4.0, 1.6], thread_engagement_target_mm=3.4)
    ctx = CheckContext(fasteners=[screw(4.0)], joint_stacks={"cmp-screw-m2p5": stack},
                       interfaces={"ifc-plate-holes": make_ifc()})
    fails = hard_failures(run_suite("assembly", ctx))
    # a 4mm screw on a 5.6mm stack fails both length and thread engagement
    assert {f.check for f in fails} == {"chk-screw-length", "chk-thread-engagement"}
    length_fail = next(f for f in fails if f.check == "chk-screw-length")
    assert length_fail.suggested_fix == "use M2.5x8"
    ok_ctx = CheckContext(fasteners=[screw(8.0)], joint_stacks={"cmp-screw-m2p5": stack},
                          interfaces={"ifc-plate-holes": make_ifc()})
    assert not hard_failures(run_suite("assembly", ok_ctx))


def test_hole_dia_must_match_fastener_fit():
    ctx = CheckContext(fasteners=[screw(8.0)],
                       joint_stacks={"cmp-screw-m2p5": JointStack([4.0], 3.4)},
                       interfaces={"ifc-plate-holes": make_ifc(dia=2.5)})  # tap size, not clearance
    fails = hard_failures(run_suite("assembly", ctx))
    assert any(f.check == "chk-hole-dia" and f.suggested_fix == "set hole_dia_mm to 2.9"
               for f in fails)


def test_edge_distance_passes_for_well_clear_holes():
    spec = make_spec()  # ifc-plate-holes: 2.9mm dia, 2x2 pattern, 30mm spacing -> +-15,+-15
    ifc = make_ifc(dia=2.9)
    facts = {"bbox_mm": {"min": [-25, -25, 0], "max": [25, 25, 4]}}
    ctx = CheckContext(spec=spec, interfaces={"ifc-plate-holes": ifc}, facts=facts)
    results = chk_edge_distance(ctx)
    assert results and all(r.status == "not_evaluated" for r in results)


def test_edge_distance_fails_when_holes_too_close_to_edge():
    spec = make_spec()
    ifc = make_ifc(dia=2.9)
    # same hole positions (+-15,+-15) but a tight 40mm plate -> only 5mm to edge, minus radius
    facts = {"bbox_mm": {"min": [-20, -20, 0], "max": [20, 20, 4]}}
    ctx = CheckContext(spec=spec, interfaces={"ifc-plate-holes": ifc}, facts=facts)
    fails = [r for r in chk_edge_distance(ctx) if r.status == "fail"]
    assert len(fails) == 1
    assert fails[0].check == "chk-edge-distance"
    assert len(fails[0].measured["violations"]) == 4


def test_interference_check_flags_overlapping_parts_only():
    ctx = CheckContext(facts={"interference": [
        {
            "pair": ["cmp-a", "cmp-b"],
            "body_pair": ["body:cmp-a:solid:0", "body:cmp-b:solid:0"],
            "source_sha256_pair": ["a" * 64, "b" * 64],
            "length_unit": "mm",
            "coordinate_convention": "right-handed-z-up",
            "common_volume_mm3": 0.0,
        },
        {
            "pair": ["cmp-a", "cmp-c"],
            "body_pair": ["body:cmp-a:solid:0", "body:cmp-c:solid:0"],
            "source_sha256_pair": ["a" * 64, "c" * 64],
            "length_unit": "mm",
            "coordinate_convention": "right-handed-z-up",
            "common_volume_mm3": 42.0,
        },
    ]})
    fails = hard_failures(run_suite("assembly", ctx))
    assert [f.check for f in fails] == ["chk-interference"]
    assert fails[0].target == {
        "body_a": "body:cmp-a:solid:0",
        "body_b": "body:cmp-c:solid:0",
    }


def test_interference_check_fails_closed_on_malformed_or_unitless_evidence():
    ctx = CheckContext(
        facts={
            "interference": [
                {
                    "pair": ["cmp-a", "cmp-b"],
                    "body_pair": ["body:cmp-a:solid:0", "body:cmp-b:solid:0"],
                    "source_sha256_pair": ["a" * 64, "b" * 64],
                    "common_volume_mm3": 0.0,
                }
            ]
        }
    )

    failures = hard_failures(run_suite("assembly", ctx))

    assert [failure.check for failure in failures] == ["chk-interference"]
    assert "malformed" in failures[0].message


def test_suite_registry_types_geometry_evidence_requirements():
    assert requires_geometry_evidence("chk-interference") is True
    assert requires_geometry_evidence("chk-solid") is True
    assert requires_geometry_evidence("chk-screw-length") is False
    part_results = run_suite("per_part", CheckContext())
    release_results = run_suite("release", CheckContext())
    assert next(
        result for result in part_results if result.check == "chk-solid"
    ).requires_geometry_evidence is True
    assert next(
        result for result in release_results if result.check == "chk-dirty-clean"
    ).requires_geometry_evidence is False


def test_dirty_upstream_blocks_release():
    ctx = CheckContext(dirty_upstream=True, pending_dirty={"req-standoff"})
    fails = hard_failures(run_suite("release", ctx))
    assert [f.check for f in fails] == ["chk-dirty-clean"]
