"""Contract tests for heat-set insert access and driver-clearance validation."""

from __future__ import annotations

from design_state.models import Component, FastenerSpec, Interface
from validator.checks import CheckContext
from validator.checks_fasteners import chk_screw_clearance


def test_driver_clearance_open_is_not_measured():
    """Open metadata alone cannot prove the manufactured driver approach."""
    fastener = Component(
        id="cmp-screw-1",
        name="screw 1",
        kind="fastener",
        fastener=FastenerSpec(
            standard="ISO 4762",
            thread="M3",
            length_mm=12.0,
            head_dia_mm=5.5,
            qty=1,
            through_interfaces=["ifc-1"],
        ),
    )
    iface = Interface(
        id="ifc-1",
        component="cmp-plate",
        kind="hole_pattern",
        frame="frm-plate",
        stable_key="plate/hole-1",
        spec={"hole_dia_mm": 3.4, "access": "open"},
    )
    results = chk_screw_clearance(
        CheckContext(fasteners=[fastener], interfaces={"ifc-1": iface})
    )
    access_results = [r for r in results if r.check == "chk-screw-clearance" and "access" in r.measured]
    assert access_results
    assert all(r.status == "not_evaluated" for r in access_results)


def test_driver_clearance_blocked_fail():
    """Verify that driver access fails when blocked."""
    fastener = Component(
        id="cmp-screw-2",
        name="screw 2",
        kind="fastener",
        fastener=FastenerSpec(
            standard="ISO 4762",
            thread="M3",
            length_mm=12.0,
            head_dia_mm=5.5,
            qty=1,
            through_interfaces=["ifc-2"],
        ),
    )
    iface = Interface(
        id="ifc-2",
        component="cmp-plate",
        kind="hole_pattern",
        frame="frm-plate",
        stable_key="plate/hole-2",
        spec={"hole_dia_mm": 3.4, "access": "blocked"},
    )
    results = chk_screw_clearance(
        CheckContext(fasteners=[fastener], interfaces={"ifc-2": iface})
    )
    fails = [r for r in results if r.status == "fail" and r.measured.get("access") == "blocked"]
    assert fails
    assert fails[0].target == {"fastener": "cmp-screw-2", "interface": "ifc-2"}


def test_heat_set_insert_access_open_is_not_measured():
    """Open insert metadata alone cannot prove the manufactured approach."""
    fastener = Component(
        id="cmp-screw-3",
        name="screw 3",
        kind="fastener",
        fastener=FastenerSpec(
            standard="ISO 4762",
            thread="M3",
            length_mm=12.0,
            head_dia_mm=5.5,
            qty=1,
            through_interfaces=["ifc-3"],
        ),
    )
    iface = Interface(
        id="ifc-3",
        component="cmp-plate",
        kind="boss_pattern",
        frame="frm-plate",
        stable_key="plate/insert-3",
        spec={"hole_dia_mm": 4.0, "insert": "M3 heat-set", "access": "open"},
    )
    results = chk_screw_clearance(
        CheckContext(fasteners=[fastener], interfaces={"ifc-3": iface})
    )
    access_results = [r for r in results if r.check == "chk-screw-clearance" and "access" in r.measured]
    assert access_results
    assert all(r.status == "not_evaluated" for r in access_results)


def test_heat_set_insert_access_blocked_fail():
    """Verify that heat-set insert access fails when blocked."""
    fastener = Component(
        id="cmp-screw-4",
        name="screw 4",
        kind="fastener",
        fastener=FastenerSpec(
            standard="ISO 4762",
            thread="M3",
            length_mm=12.0,
            head_dia_mm=5.5,
            qty=1,
            through_interfaces=["ifc-4"],
        ),
    )
    iface = Interface(
        id="ifc-4",
        component="cmp-plate",
        kind="boss_pattern",
        frame="frm-plate",
        stable_key="plate/insert-4",
        spec={"hole_dia_mm": 4.0, "insert": "M3 heat-set", "access": "blocked"},
    )
    results = chk_screw_clearance(
        CheckContext(fasteners=[fastener], interfaces={"ifc-4": iface})
    )
    fails = [r for r in results if r.status == "fail" and r.measured.get("access") == "blocked"]
    assert fails
    assert fails[0].target == {"fastener": "cmp-screw-4", "interface": "ifc-4"}
