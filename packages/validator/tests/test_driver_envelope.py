"""Focused driver-envelope validation test using interface metadata."""

from __future__ import annotations

from design_state.models import Component, FastenerSpec, Interface
from validator.checks import CheckContext
from validator.checks_fasteners import chk_screw_clearance


def test_driver_envelope_blocks_access_from_interface_metadata():
    fastener = Component(
        id="cmp-driver-envelope",
        name="driver-envelope screw",
        kind="fastener",
        fastener=FastenerSpec(
            standard="ISO 4762",
            thread="M3",
            length_mm=12.0,
            head_dia_mm=5.5,
            qty=1,
            through_interfaces=["ifc-driver-envelope"],
        ),
    )
    iface = Interface(
        id="ifc-driver-envelope",
        component="cmp-plate",
        kind="hole_pattern",
        frame="frm-plate",
        stable_key="plate/driver-envelope",
        spec={"hole_dia_mm": 3.4, "access": "blocked"},
    )

    results = chk_screw_clearance(
        CheckContext(fasteners=[fastener], interfaces={"ifc-driver-envelope": iface})
    )

    blocked = [
        result
        for result in results
        if result.status == "fail" and result.measured.get("access") == "blocked"
    ]
    assert blocked
    assert blocked[0].target == {"fastener": "cmp-driver-envelope", "interface": "ifc-driver-envelope"}
    assert "driver access is blocked" in blocked[0].message
