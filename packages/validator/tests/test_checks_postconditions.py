"""Tests for checks_postconditions.py and context.py.

Uses synthetic attempt directories written under tmp_path to avoid any real CAD runner.
All imports use full module paths as required.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from design_state import Component, FastenerSpec, Interface, PartSpec
from validator.checks import CheckContext
from validator.checks_postconditions import chk_postconditions
from validator.context import build_check_context, load_postconditions


# ------------------------------------------------------------------ helpers


def _make_attempt_dir(
    tmp_path: Path,
    part_id: str,
    n: int,
    facts: dict | None = None,
    postconditions: list | None = None,
) -> Path:
    """Write facts.json and/or postconditions.json under attempts/<part_id>/attempt-<n>/."""
    adir = tmp_path / "attempts" / part_id / f"attempt-{n}"
    adir.mkdir(parents=True, exist_ok=True)
    if facts is not None:
        (adir / "facts.json").write_text(json.dumps(facts))
    if postconditions is not None:
        (adir / "postconditions.json").write_text(json.dumps(postconditions))
    return adir


def _make_spec(part_id: str = "cmp-plate") -> PartSpec:
    return PartSpec(
        id="spec-plate", component=part_id, description="test plate",
        must_satisfy_interfaces=["ifc-holes"],
        parameters={"thickness_mm": 4.0}, process="FDM",
    )


def _make_ifc() -> Interface:
    return Interface(
        id="ifc-holes", component="cmp-plate", kind="hole_pattern",
        frame="frm-plate", stable_key="test/holes",
        spec={"hole_dia_mm": 3.0, "n": 2, "pitch_mm": 20.0},
    )


def _make_component(part_id: str = "cmp-plate") -> Component:
    return Component(id=part_id, name="plate", kind="generated")


def _make_fastener() -> Component:
    return Component(
        id="cmp-screw", name="screw", kind="fastener",
        fastener=FastenerSpec(standard="ISO 7380", thread="M3", length_mm=8.0, qty=2,
                              through_interfaces=["ifc-holes"]),
    )


def _good_facts(tmp_path: Path) -> dict:
    step = tmp_path / "part.step"
    stl = tmp_path / "part.stl"
    step.write_text("x")
    stl.write_text("x")
    return {
        "solid_count": 1, "is_valid": True, "volume_mm3": 5000.0,
        "bbox_mm": {"min": [-25, -25, 0], "max": [25, 25, 4]},
        "hole_probes": [
            {"id": "ifc-holes-0", "clear": True, "has_wall": True},
            {"id": "ifc-holes-1", "clear": True, "has_wall": True},
        ],
        "exports": {"step": str(step), "stl": str(stl)},
    }


# ================================================================== context tests


class TestBuildCheckContext:
    def test_loads_facts_from_last_attempt(self, tmp_path):
        part_id = "cmp-plate"
        facts = _good_facts(tmp_path)
        _make_attempt_dir(tmp_path, part_id, 1, facts={"solid_count": 0, "is_valid": False})
        _make_attempt_dir(tmp_path, part_id, 2, facts=facts)
        entities = [_make_spec(part_id), _make_ifc(), _make_component(part_id)]

        ctx = build_check_context(tmp_path, part_id, entities)

        assert ctx.facts["solid_count"] == 1
        assert ctx.facts["is_valid"] is True
        assert ctx.cad_status == "ok"
        assert ctx.spec is not None
        assert ctx.spec.component == part_id

    def test_no_attempts_yields_exec_error(self, tmp_path):
        part_id = "cmp-plate"
        entities = [_make_spec(part_id), _make_component(part_id)]

        ctx = build_check_context(tmp_path, part_id, entities)

        assert ctx.cad_status == "exec_error"
        assert ctx.facts == {}

    def test_missing_facts_json_yields_exec_error(self, tmp_path):
        part_id = "cmp-plate"
        # Attempt dir exists but has no facts.json
        _make_attempt_dir(tmp_path, part_id, 1)
        entities = [_make_spec(part_id), _make_component(part_id)]

        ctx = build_check_context(tmp_path, part_id, entities)

        assert ctx.cad_status == "exec_error"
        assert ctx.facts == {}

    def test_interfaces_and_fasteners_collected(self, tmp_path):
        part_id = "cmp-plate"
        facts = _good_facts(tmp_path)
        _make_attempt_dir(tmp_path, part_id, 1, facts=facts)
        entities = [_make_spec(part_id), _make_ifc(), _make_component(part_id), _make_fastener()]

        ctx = build_check_context(tmp_path, part_id, entities)

        assert "ifc-holes" in ctx.interfaces
        assert len(ctx.fasteners) == 1
        assert ctx.fasteners[0].id == "cmp-screw"

    def test_uses_last_attempt_not_first(self, tmp_path):
        """If attempt-1 has bad facts and attempt-2 has good facts, context uses attempt-2."""
        part_id = "cmp-plate"
        _make_attempt_dir(tmp_path, part_id, 1, facts={"solid_count": 0, "is_valid": False})
        good = _good_facts(tmp_path)
        _make_attempt_dir(tmp_path, part_id, 2, facts=good)
        entities = [_make_spec(part_id), _make_component(part_id)]

        ctx = build_check_context(tmp_path, part_id, entities)

        assert ctx.facts["solid_count"] == 1

    def test_no_spec_yields_none_spec(self, tmp_path):
        part_id = "cmp-plate"
        _make_attempt_dir(tmp_path, part_id, 1, facts=_good_facts(tmp_path))
        # Only pass the component, no PartSpec for this component
        entities = [_make_component(part_id)]

        ctx = build_check_context(tmp_path, part_id, entities)

        assert ctx.spec is None


class TestLoadPostconditions:
    def test_loads_postconditions_from_last_attempt(self, tmp_path):
        part_id = "cmp-plate"
        pcs = [{"kind": "bore_clear", "feature": "feat-hole-0", "interface": "ifc-holes"}]
        _make_attempt_dir(tmp_path, part_id, 1)
        _make_attempt_dir(tmp_path, part_id, 2, postconditions=pcs)

        result = load_postconditions(tmp_path, part_id)

        assert result == pcs

    def test_no_attempts_returns_empty(self, tmp_path):
        result = load_postconditions(tmp_path, "cmp-plate")
        assert result == []

    def test_missing_file_returns_empty(self, tmp_path):
        _make_attempt_dir(tmp_path, "cmp-plate", 1)  # no postconditions.json
        result = load_postconditions(tmp_path, "cmp-plate")
        assert result == []


# ================================================================== chk_postconditions tests


class TestChkPostconditions:
    # ---- bore_clear ---------------------------------------------------

    def test_bore_clear_pass(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-holes-0", "clear": True, "has_wall": True}],
        })
        pcs = [{"kind": "bore_clear", "feature": "feat-h0", "interface": "ifc-holes"}]
        results = chk_postconditions(ctx, pcs)
        assert len(results) == 1
        assert results[0].status == "pass"
        assert results[0].severity == "hard"
        assert results[0].check == "chk-postconditions"

    def test_bore_clear_fail_when_not_clear(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-holes-0", "clear": False, "has_wall": True}],
        })
        pcs = [{"kind": "bore_clear", "feature": "feat-h0", "interface": "ifc-holes"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"
        assert "obstructed" in results[0].message

    def test_bore_clear_fail_when_no_probe(self):
        ctx = CheckContext(facts={"hole_probes": []})
        pcs = [{"kind": "bore_clear", "feature": "feat-h0", "interface": "ifc-holes"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"
        assert "no probe" in results[0].message

    def test_bore_clear_matches_by_feature_id_when_no_interface(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "feat-boss-bore", "clear": True, "has_wall": True}],
        })
        # No interface key — should match by feature id
        pcs = [{"kind": "bore_clear", "feature": "feat-boss-bore"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "pass"

    def test_bore_clear_error_probe_counts_as_fail(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-holes-0", "clear": True, "has_wall": True,
                             "error": "kernel crash"}],
        })
        pcs = [{"kind": "bore_clear", "feature": "feat-h0", "interface": "ifc-holes"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"

    # ---- hole_wall ---------------------------------------------------

    def test_hole_wall_pass(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-holes-0", "clear": True, "has_wall": True}],
        })
        pcs = [{"kind": "hole_wall", "feature": "feat-h0", "interface": "ifc-holes"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "pass"

    def test_hole_wall_fail_when_no_wall(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-holes-0", "clear": True, "has_wall": False}],
        })
        pcs = [{"kind": "hole_wall", "feature": "feat-h0", "interface": "ifc-holes"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"
        assert "wall missing" in results[0].message

    def test_hole_wall_fail_when_no_probe(self):
        ctx = CheckContext(facts={"hole_probes": []})
        pcs = [{"kind": "hole_wall", "feature": "feat-h0", "interface": "ifc-holes"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"

    # ---- solid_valid -------------------------------------------------

    def test_solid_valid_pass(self):
        ctx = CheckContext(facts={"solid_count": 1, "is_valid": True})
        pcs = [{"kind": "solid_valid", "feature": "feat-base", "expected_solids": 1}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "pass"

    def test_solid_valid_fail_wrong_count(self):
        ctx = CheckContext(facts={"solid_count": 2, "is_valid": True})
        pcs = [{"kind": "solid_valid", "feature": "feat-base", "expected_solids": 1}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"
        assert "expected 1" in results[0].message

    def test_solid_valid_fail_not_valid(self):
        ctx = CheckContext(facts={"solid_count": 1, "is_valid": False})
        pcs = [{"kind": "solid_valid", "feature": "feat-base", "expected_solids": 1}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"

    def test_solid_valid_measured_contains_expected(self):
        ctx = CheckContext(facts={"solid_count": 1, "is_valid": True})
        pcs = [{"kind": "solid_valid", "feature": "feat-base", "expected_solids": 1}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].measured["expected_solids"] == 1
        assert results[0].measured["solid_count"] == 1

    # ---- zone_clear --------------------------------------------------

    def test_zone_clear_pass(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-x-0", "kind": "zone_clear", "clear": True}],
        })
        pcs = [{"kind": "zone_clear", "feature": "feat-x", "interface": "ifc-x"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "pass"

    def test_zone_clear_fail(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-x-0", "kind": "zone_clear", "clear": False}],
        })
        pcs = [{"kind": "zone_clear", "feature": "feat-x", "interface": "ifc-x"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"

    # ---- cutout_open -------------------------------------------------

    def test_cutout_open_pass(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-x-0", "kind": "cutout_open", "clear": True}],
        })
        pcs = [{"kind": "cutout_open", "feature": "feat-x", "interface": "ifc-x"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "pass"

    def test_cutout_open_fail(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-x-0", "kind": "cutout_open", "clear": False}],
        })
        pcs = [{"kind": "cutout_open", "feature": "feat-x", "interface": "ifc-x"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"

    # ---- vent_pattern_open -------------------------------------------

    def test_vent_pattern_open_pass_persists_full_measured_probe(self):
        probe = {
            "id": "ifc-vent-0",
            "kind": "vent_pattern",
            "clear": True,
            "expected_count": 3,
            "measured_count": 3,
            "measured_open_area_mm2": 48.0,
            "target_open_area_mm2": 48.0,
            "ligament_lower_bound_mm": 2.0,
            "protected_zone_results": [
                {"id": "zone-usb", "material_present": True}
            ],
            "slot_results": [
                {"id": f"vent-{i}", "opening_clear": True} for i in range(3)
            ],
        }
        ctx = CheckContext(facts={"hole_probes": [probe]})
        pcs = [{
            "kind": "vent_pattern_open",
            "feature": "vent-pattern-ifc-vent",
            "interface": "ifc-vent",
        }]

        results = chk_postconditions(ctx, pcs)

        assert results[0].status == "pass"
        assert results[0].severity == "hard"
        assert results[0].measured["probe_results"] == [probe]

    def test_vent_pattern_open_geometry_failure_is_hard_fail(self):
        probe = {
            "id": "ifc-vent-0",
            "kind": "vent_pattern",
            "clear": False,
            "measured_count": 2,
            "expected_count": 3,
            "failure_message": "inter-slot ligament missing",
        }
        ctx = CheckContext(facts={"hole_probes": [probe]})
        pcs = [{
            "kind": "vent_pattern_open",
            "feature": "vent-pattern-ifc-vent",
            "interface": "ifc-vent",
        }]

        results = chk_postconditions(ctx, pcs)

        assert results[0].status == "fail"
        assert results[0].measured["failing"] == [probe]

    def test_vent_pattern_open_missing_probe_is_hard_fail(self):
        ctx = CheckContext(facts={"hole_probes": []})
        pcs = [{
            "kind": "vent_pattern_open",
            "feature": "vent-pattern-ifc-vent",
            "interface": "ifc-vent",
        }]

        results = chk_postconditions(ctx, pcs)

        assert results[0].status == "fail"
        assert results[0].severity == "hard"
        assert results[0].measured["probes_found"] == 0
        assert "no geometry probe result found" in results[0].message

    # ---- material_present --------------------------------------------

    def test_material_present_pass_present(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-x-0", "kind": "material_present", "present": True}],
        })
        pcs = [{"kind": "material_present", "feature": "feat-x", "interface": "ifc-x"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "pass"

    def test_material_present_pass_has_wall(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-x-0", "kind": "material_present", "has_wall": True}],
        })
        pcs = [{"kind": "material_present", "feature": "feat-x", "interface": "ifc-x"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "pass"

    def test_material_present_fail(self):
        ctx = CheckContext(facts={
            "hole_probes": [{"id": "ifc-x-0", "kind": "material_present", "present": False, "has_wall": False}],
        })
        pcs = [{"kind": "material_present", "feature": "feat-x", "interface": "ifc-x"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"

    # ---- fail-closed geometry kinds ---------------------------------

    @pytest.mark.parametrize("kind", ["zone_clear", "material_present"])
    def test_missing_geometry_probe_is_hard_fail(self, kind):
        ctx = CheckContext()
        pcs = [{"kind": kind, "feature": "feat-x", "interface": "ifc-x"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"
        assert results[0].severity == "hard"
        assert "no geometry probe result found" in results[0].message
        assert results[0].measured["probes_found"] == 0

    def test_cutout_without_geometry_probe_fails_closed(self):
        ctx = CheckContext()
        pcs = [{"kind": "cutout_open", "feature": "feat-x", "interface": "ifc-x"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "fail"
        assert results[0].severity == "hard"
        assert "no geometry probe result found" in results[0].message

    # ---- unknown kind ------------------------------------------------

    def test_unknown_kind_skips(self):
        ctx = CheckContext()
        pcs = [{"kind": "future_kind", "feature": "feat-x"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].status == "skip"

    # ---- empty input -------------------------------------------------

    def test_empty_postconditions_returns_empty(self):
        ctx = CheckContext()
        results = chk_postconditions(ctx, [])
        assert results == []

    # ---- one result per postcondition --------------------------------

    def test_one_result_per_postcondition(self):
        ctx = CheckContext(facts={
            "solid_count": 1, "is_valid": True,
            "hole_probes": [
                {"id": "ifc-holes-0", "clear": True, "has_wall": True},
                {"id": "ifc-holes-1", "clear": True, "has_wall": True},
            ],
        })
        pcs = [
            {"kind": "bore_clear", "feature": "feat-h0", "interface": "ifc-holes"},
            {"kind": "hole_wall", "feature": "feat-h1", "interface": "ifc-holes"},
            {"kind": "solid_valid", "feature": "feat-base", "expected_solids": 1},
            {"kind": "zone_clear", "feature": "feat-z", "interface": "ifc-x"},
        ]
        results = chk_postconditions(ctx, pcs)
        assert len(results) == 4

    # ---- measured includes kind + feature ----------------------------

    def test_measured_includes_kind_and_feature(self):
        ctx = CheckContext(facts={"hole_probes": []})
        pcs = [{"kind": "bore_clear", "feature": "feat-abc", "interface": "ifc-q"}]
        results = chk_postconditions(ctx, pcs)
        assert results[0].measured["kind"] == "bore_clear"
        assert results[0].measured["feature"] == "feat-abc"

    # ---- integration: context + postconditions -----------------------

    def test_full_round_trip_from_attempt_dir(self, tmp_path):
        """Build context + load postconditions from synthetic attempt dir; verify pass."""
        part_id = "cmp-plate"
        facts = _good_facts(tmp_path)
        pcs = [
            {"kind": "bore_clear", "feature": "feat-h0", "interface": "ifc-holes"},
            {"kind": "hole_wall", "feature": "feat-h1", "interface": "ifc-holes"},
            {"kind": "solid_valid", "feature": "feat-base", "expected_solids": 1},
            {"kind": "zone_clear", "feature": "feat-z", "interface": "ifc-x"},
        ]
        _make_attempt_dir(tmp_path, part_id, 1, facts=facts, postconditions=pcs)
        entities = [_make_spec(part_id), _make_ifc(), _make_component(part_id)]

        ctx = build_check_context(tmp_path, part_id, entities)
        loaded_pcs = load_postconditions(tmp_path, part_id)
        results = chk_postconditions(ctx, loaded_pcs)

        assert len(results) == 4
        statuses = {r.measured["kind"]: r.status for r in results}
        assert statuses["bore_clear"] == "pass"
        assert statuses["hole_wall"] == "pass"
        assert statuses["solid_valid"] == "pass"
        assert statuses["zone_clear"] == "fail"

    def test_full_round_trip_bore_fail(self, tmp_path):
        """Obstructed bore in facts yields a fail result."""
        part_id = "cmp-plate"
        facts = _good_facts(tmp_path)
        facts["hole_probes"][0] = {"id": "ifc-holes-0", "clear": False, "has_wall": True,
                                   "bore_obstruction_mm3": 5.0}
        pcs = [{"kind": "bore_clear", "feature": "feat-h0", "interface": "ifc-holes"}]
        _make_attempt_dir(tmp_path, part_id, 1, facts=facts, postconditions=pcs)
        entities = [_make_spec(part_id), _make_ifc(), _make_component(part_id)]

        ctx = build_check_context(tmp_path, part_id, entities)
        loaded_pcs = load_postconditions(tmp_path, part_id)
        results = chk_postconditions(ctx, loaded_pcs)

        fails = [r for r in results if r.status == "fail"]
        assert len(fails) == 1
        assert fails[0].check == "chk-postconditions"
        assert "obstructed" in fails[0].message
