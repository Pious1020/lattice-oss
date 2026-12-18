"""Tests for BOM costing estimation logic."""

from __future__ import annotations

import pytest

from bom.costing import estimate_bom, estimate_item_cost, print_estimate
from design_state.models import BOMItem, Component, FastenerSpec, GeometryRef


def test_print_estimate_6100mm3():
    # PETG
    res_petg = print_estimate(6100.0, material="PETG")
    assert pytest.approx(res_petg["mass_g"]) == 6.1 * 1.27
    assert pytest.approx(res_petg["material_usd"]) == 6.1 * 1.27 * 0.025
    assert pytest.approx(res_petg["time_h_rough"]) == 6.1 / 30.0

    # PLA
    res_pla = print_estimate(6100.0, material="PLA")
    assert pytest.approx(res_pla["mass_g"]) == 6.1 * 1.24
    assert pytest.approx(res_pla["material_usd"]) == 6.1 * 1.24 * 0.025
    assert pytest.approx(res_pla["time_h_rough"]) == 6.1 / 30.0


def test_estimate_item_cost_fasteners():
    # M3 fastener with FastenerSpec
    comp_m3 = Component(
        id="cmp-m3",
        name="M3 Screw",
        kind="fastener",
        fastener=FastenerSpec(
            standard="ISO 7380",
            thread="M3",
            length_mm=10.0,
            qty=4,
        ),
    )
    bom_m3 = BOMItem(
        id="bom-001",
        component="cmp-m3",
        qty=4.0,
        description="M3 screw",
        source_kind="buy",
    )

    entities = {"cmp-m3": comp_m3}
    assert estimate_item_cost(bom_m3, entities) == 0.07

    # M5 fastener with FastenerSpec
    comp_m5 = Component(
        id="cmp-m5",
        name="M5 Screw",
        kind="fastener",
        fastener=FastenerSpec(
            standard="ISO 7380",
            thread="M5",
            length_mm=12.0,
            qty=2,
        ),
    )
    bom_m5 = BOMItem(
        id="bom-002",
        component="cmp-m5",
        qty=2.0,
        description="M5 screw",
        source_kind="buy",
    )
    assert estimate_item_cost(bom_m5, {"cmp-m5": comp_m5}) == 0.12


def test_estimate_item_cost_inserts_and_tnuts():
    # Heat-set insert by description
    bom_insert = BOMItem(
        id="bom-003",
        component="cmp-insert",
        qty=10.0,
        description="Threaded insert M3",
        source_kind="buy",
    )
    assert estimate_item_cost(bom_insert, {}) == 0.18

    # T-nut by description
    bom_tnut = BOMItem(
        id="bom-004",
        component="cmp-tnut",
        qty=8.0,
        description="M5 T-Nut",
        source_kind="buy",
    )
    assert estimate_item_cost(bom_tnut, {}) == 0.25


def test_estimate_item_cost_printed_parts():
    # Printed part with mass_g
    comp_print_mass = Component(
        id="cmp-print-1",
        name="Custom Plate",
        kind="generated",
        mass_g=20.0,
        material="PETG",
    )
    bom_print_mass = BOMItem(
        id="bom-005",
        component="cmp-print-1",
        qty=1.0,
        description="Printed Plate",
        source_kind="print",
    )
    assert estimate_item_cost(bom_print_mass, {"cmp-print-1": comp_print_mass}) == 20.0 * 0.025

    # Printed part with bbox estimation (6100 mm3)
    comp_print_bbox = Component(
        id="cmp-print-2",
        name="Small Box",
        kind="generated",
        geometry=GeometryRef(kind="generated", bbox_mm=(10.0, 10.0, 61.0)),
        material="PETG",
    )
    bom_print_bbox = BOMItem(
        id="bom-006",
        component="cmp-print-2",
        qty=2.0,
        description="Small Box",
        source_kind="print",
    )
    expected_mass = 6.1 * 1.27
    expected_cost = expected_mass * 0.025
    assert pytest.approx(estimate_item_cost(bom_print_bbox, {"cmp-print-2": comp_print_bbox})) == expected_cost


def test_estimate_bom():
    comp_m3 = Component(
        id="cmp-m3",
        name="M3 Screw",
        kind="fastener",
        fastener=FastenerSpec(
            standard="ISO 7380",
            thread="M3",
            length_mm=10.0,
            qty=4,
        ),
    )
    bom_m3 = BOMItem(
        id="bom-001",
        component="cmp-m3",
        qty=4.0,
        description="M3 screw",
        source_kind="buy",
    )

    bom_insert = BOMItem(
        id="bom-002",
        component="cmp-insert",
        qty=10.0,
        description="Threaded insert M3",
        source_kind="buy",
    )

    bom_items = [bom_m3, bom_insert]
    entities = {"cmp-m3": comp_m3}

    res = estimate_bom(bom_items, entities)
    assert len(res["lines"]) == 2
    assert res["lines"][0]["id"] == "bom-001"
    assert res["lines"][0]["unit_usd"] == 0.07
    assert res["lines"][0]["ext_usd"] == 0.07 * 4.0

    assert res["lines"][1]["id"] == "bom-002"
    assert res["lines"][1]["unit_usd"] == 0.18
    assert res["lines"][1]["ext_usd"] == 0.18 * 10.0

    expected_total = (0.07 * 4.0) + (0.18 * 10.0)
    assert pytest.approx(res["total_usd"]) == expected_total
