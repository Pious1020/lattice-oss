"""Tests for validator.checks_fasteners (T01).

Each check has at least one passing and one failing fixture.
No CAD, no filesystem — pure state/data construction.
"""

from __future__ import annotations


from bom.fasteners import JointStack
from design_state.models import BOMItem, Component, FastenerSpec, Interface
from validator.checks import CheckContext
from validator.checks_fasteners import (
    chk_bom_vs_used,
    chk_screw_clearance,
    chk_thread_engagement,
)


# ------------------------------------------------------------------ shared fixtures


def _make_fastener(
    cmp_id: str = "cmp-screw-m3",
    thread: str = "M3",
    length_mm: float = 12.0,
    head_dia_mm: float | None = 5.5,
    standard: str = "ISO 4762",
    qty: int = 4,
    through_interfaces: list[str] | None = None,
) -> Component:
    return Component(
        id=cmp_id,
        name="test screw",
        kind="fastener",
        fastener=FastenerSpec(
            standard=standard,
            thread=thread,
            length_mm=length_mm,
            head_dia_mm=head_dia_mm,
            qty=qty,
            through_interfaces=through_interfaces or ["ifc-hole-a"],
        ),
    )


def _make_interface(
    ifc_id: str = "ifc-hole-a",
    hole_dia_mm: float = 3.4,
    head_land_dia_mm: float | None = None,
    access: str | None = None,
) -> Interface:
    spec: dict = {"hole_dia_mm": hole_dia_mm}
    if head_land_dia_mm is not None:
        spec["head_land_dia_mm"] = head_land_dia_mm
    if access is not None:
        spec["access"] = access
    return Interface(
        id=ifc_id,
        component="cmp-plate",
        kind="hole_pattern",
        frame="frm-plate",
        stable_key="plate/hole-a",
        spec=spec,
    )


def _make_bom_item(
    bom_id: str = "bom-screw-m3",
    component: str = "cmp-screw-m3",
    qty: float = 4.0,
    source_kind: str = "buy",
) -> BOMItem:
    return BOMItem(
        id=bom_id,
        component=component,
        qty=qty,
        description="M3 cap screw",
        source_kind=source_kind,
    )


# ================================================================== chk_screw_clearance


class TestChkScrewClearance:
    """check 1: head clearance + driver access."""

    # ---- head_land_dia_mm present ----

    def test_head_fits_declared_land_is_not_measured(self):
        """A compatible declared land cannot prove the manufactured land."""
        f = _make_fastener(head_dia_mm=5.5)
        ifc = _make_interface(head_land_dia_mm=7.0)
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": ifc})
        results = chk_screw_clearance(ctx)
        # access + head-land checks
        clearance_r = [r for r in results if "head_land_dia_mm" in r.measured]
        assert clearance_r and all(r.status == "not_evaluated" for r in clearance_r)

    def test_head_exceeds_land_fail(self):
        """The selected M3 cap head exceeds a 5.0mm declared land."""
        f = _make_fastener(head_dia_mm=5.5)
        ifc = _make_interface(head_land_dia_mm=5.0)
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": ifc})
        results = chk_screw_clearance(ctx)
        fails = [r for r in results if r.status == "fail"]
        assert fails
        assert fails[0].check == "chk-screw-clearance"
        assert "head_land_dia_mm" in fails[0].measured

    # ---- no head_land_dia_mm: pull-through fallback ----

    def test_head_cannot_pull_through_declaration_is_not_measured(self):
        """A compatible hole declaration remains not_evaluated."""
        f = _make_fastener(head_dia_mm=5.5)
        ifc = _make_interface(hole_dia_mm=3.4)  # no head_land_dia_mm
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": ifc})
        results = chk_screw_clearance(ctx)
        pull_checks = [r for r in results if "hole_dia_mm" in r.measured]
        assert pull_checks and all(r.status == "not_evaluated" for r in pull_checks)

    def test_head_pull_through_fail_suggests_washer(self):
        """The selected 5.5mm head can pull through a 5.0mm hole."""
        f = _make_fastener(head_dia_mm=5.5)
        ifc = _make_interface(hole_dia_mm=5.0)
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": ifc})
        results = chk_screw_clearance(ctx)
        fails = [r for r in results if r.status == "fail"]
        assert fails
        assert fails[0].suggested_fix == "add washer"

    # ---- driver access ----

    def test_access_open_declaration_is_not_measured(self):
        f = _make_fastener()
        ifc = _make_interface(access="open")
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": ifc})
        results = chk_screw_clearance(ctx)
        access_r = [r for r in results if r.measured.get("access") in ("open", "blocked")]
        assert access_r
        assert all(r.status == "not_evaluated" for r in access_r)

    def test_access_blocked_fail(self):
        f = _make_fastener()
        ifc = _make_interface(access="blocked")
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": ifc})
        results = chk_screw_clearance(ctx)
        fails = [r for r in results if r.status == "fail" and r.measured.get("access") == "blocked"]
        assert fails

    def test_missing_interface_not_evaluated(self):
        """Interface not in ctx.interfaces -> not_evaluated."""
        f = _make_fastener(through_interfaces=["ifc-ghost"])
        ctx = CheckContext(fasteners=[f], interfaces={})
        results = chk_screw_clearance(ctx)
        assert results and results[0].status == "not_evaluated"

    def test_no_fastener_spec_ignored(self):
        """Non-fastener component produces no results."""
        c = Component(id="cmp-plate-a", name="plate", kind="reference")
        ctx = CheckContext(fasteners=[c], interfaces={})
        results = chk_screw_clearance(ctx)
        assert results == []

    def test_head_dia_resolved_from_heads_table(self):
        """The exact catalog record supplies the head diameter."""
        f = _make_fastener(head_dia_mm=None, standard="ISO 4762", thread="M3")
        ifc = _make_interface(hole_dia_mm=3.4)
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": ifc})
        results = chk_screw_clearance(ctx)
        pull_checks = [r for r in results if "hole_dia_mm" in r.measured]
        assert pull_checks and all(r.status == "not_evaluated" for r in pull_checks)
        assert pull_checks[0].measured["product_standard"] == "ISO 4762"

    def test_incomplete_product_standard_is_unsupported(self):
        f = _make_fastener(
            head_dia_mm=None,
            standard="ISO 7380",
            thread="M3",
        )
        f.fastener.head = "button"
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": _make_interface()})

        results = chk_screw_clearance(ctx)

        assert results and results[0].status == "unsupported"
        assert "incomplete" in results[0].message

    def test_different_product_standard_is_not_substituted(self):
        f = _make_fastener(head_dia_mm=None, standard="DIN 912", thread="M3")
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": _make_interface()})

        results = chk_screw_clearance(ctx)

        assert results and results[0].status == "unsupported"
        assert "DIN 912" in results[0].message

    def test_declared_head_diameter_must_match_selected_product(self):
        f = _make_fastener(head_dia_mm=5.0, standard="ISO 4762", thread="M3")
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": _make_interface()})

        results = chk_screw_clearance(ctx)

        mismatch = [r for r in results if "declared_head_dia_mm" in r.measured]
        assert mismatch and mismatch[0].status == "fail"

    def test_declared_tool_envelope_smaller_than_policy_fails(self):
        f = _make_fastener()
        ifc = _make_interface()
        ifc.spec["tool_access_dia_mm"] = 5.0
        ifc.spec["tool_access_depth_mm"] = 2.0
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": ifc})

        results = chk_screw_clearance(ctx)

        access = [r for r in results if "required_tool_access_dia_mm" in r.measured]
        assert access and access[0].status == "fail"

    def test_malformed_tool_envelope_is_execution_error(self):
        f = _make_fastener()
        ifc = _make_interface()
        ifc.spec["tool_access_dia_mm"] = "wide"
        ctx = CheckContext(fasteners=[f], interfaces={"ifc-hole-a": ifc})

        results = chk_screw_clearance(ctx)

        assert results and results[0].status == "execution_error"


# ================================================================== chk_thread_engagement


class TestChkThreadEngagement:
    """check 2: engagement = length_mm - grip_mm."""

    def _stack(self, grip_mm: float = 5.6, target_mm: float = 3.8) -> JointStack:
        return JointStack(layers_mm=[grip_mm], thread_engagement_target_mm=target_mm)

    def test_engagement_in_range_pass(self):
        """length=12, grip=5.6 -> engagement=6.4; M3 pitch=0.5 -> min=1.5; target=3.8+0.5=4.3.
        6.4 > 1.5 but 6.4 > 4.3 -> would fail. Use target=6.5 -> 4.3+0.5 nope.
        Let's pick target_mm=6.5 so max=7.0. 6.4 <= 7.0 and 6.4 >= 1.5 -> pass.
        """
        f = _make_fastener(thread="M3", length_mm=12.0)
        stack = JointStack(layers_mm=[5.6], thread_engagement_target_mm=6.5)
        ctx = CheckContext(fasteners=[f], joint_stacks={"cmp-screw-m3": stack})
        results = chk_thread_engagement(ctx)
        assert results and results[0].status == "pass"

    def test_engagement_too_short_fail(self):
        """Engagement below 3*pitch -> fail with suggested_fix."""
        # M3: pitch=0.5, min_engagement=1.5mm
        # length=6.0, grip=5.6 -> engagement=0.4 < 1.5 -> fail
        f = _make_fastener(thread="M3", length_mm=6.0)
        stack = JointStack(layers_mm=[5.6], thread_engagement_target_mm=3.8)
        ctx = CheckContext(fasteners=[f], joint_stacks={"cmp-screw-m3": stack})
        results = chk_thread_engagement(ctx)
        assert results and results[0].status == "fail"
        assert "min_required_mm" in results[0].measured
        assert "engagement_mm" in results[0].measured
        assert results[0].suggested_fix is not None

    def test_engagement_too_long_fail(self):
        """Engagement above target + 0.5 -> fail (screw bottoms out)."""
        # M3: pitch=0.5, min=1.5. target=2.0, max=2.5.
        # length=12, grip=5.6 -> engagement=6.4 > 2.5 -> fail
        f = _make_fastener(thread="M3", length_mm=12.0)
        stack = JointStack(layers_mm=[5.6], thread_engagement_target_mm=2.0)
        ctx = CheckContext(fasteners=[f], joint_stacks={"cmp-screw-m3": stack})
        results = chk_thread_engagement(ctx)
        assert results and results[0].status == "fail"

    def test_missing_stack_not_evaluated(self):
        """No joint stack in ctx -> not_evaluated."""
        f = _make_fastener()
        ctx = CheckContext(fasteners=[f], joint_stacks={})
        results = chk_thread_engagement(ctx)
        assert results and results[0].status == "not_evaluated"

    def test_unknown_thread_is_unsupported(self):
        """An unknown thread is rejected without selecting a nearby size."""
        f = _make_fastener(thread="M99")
        # Bypass FastenerSpec validation by patching post-construction
        f.fastener.thread  # sanity
        # M99 isn't in the catalog, but FastenerSpec
        # doesn't validate thread values, so construction is fine.
        stack = JointStack(layers_mm=[4.0], thread_engagement_target_mm=3.0)
        ctx = CheckContext(fasteners=[f], joint_stacks={"cmp-screw-m3": stack})
        results = chk_thread_engagement(ctx)
        assert results and results[0].status == "unsupported"
        assert "no fastener was substituted" in results[0].message

    def test_imperial_engagement_uses_normalized_catalog_pitch(self):
        f = _make_fastener(
            thread="1/4-20",
            standard="LATTICE-FASTENER-POLICY",
            length_mm=12.7,
            head_dia_mm=None,
        )
        stack = JointStack(layers_mm=[6.35], thread_engagement_target_mm=7.0)
        ctx = CheckContext(fasteners=[f], joint_stacks={"cmp-screw-m3": stack})

        results = chk_thread_engagement(ctx)

        assert results and results[0].status == "pass"
        assert results[0].measured["pitch_mm"] == 1.27
        assert results[0].measured["thread_standard"] == "ASME B1.1"

    def test_no_fastener_spec_ignored(self):
        """Non-fastener component produces no results."""
        c = Component(id="cmp-plate-b", name="plate", kind="reference")
        ctx = CheckContext(fasteners=[c], joint_stacks={})
        results = chk_thread_engagement(ctx)
        assert results == []

    def test_measured_keys_present(self):
        """Pass case includes all required measured keys."""
        f = _make_fastener(thread="M3", length_mm=12.0)
        stack = JointStack(layers_mm=[5.6], thread_engagement_target_mm=6.5)
        ctx = CheckContext(fasteners=[f], joint_stacks={"cmp-screw-m3": stack})
        results = chk_thread_engagement(ctx)
        r = results[0]
        assert "engagement_mm" in r.measured
        assert "min_required_mm" in r.measured
        assert "max_allowed_mm" in r.measured

    def test_engagement_at_min_boundary_pass(self):
        """engagement == 3 * pitch exactly -> pass."""
        # M3: pitch=0.5, min=1.5. grip=3.0, length=4.5 -> engagement=1.5.
        # target=2.0 -> max=2.5. 1.5 >= 1.5 and 1.5 <= 2.5 -> pass.
        f = _make_fastener(thread="M3", length_mm=4.5)
        stack = JointStack(layers_mm=[3.0], thread_engagement_target_mm=2.0)
        ctx = CheckContext(fasteners=[f], joint_stacks={"cmp-screw-m3": stack})
        results = chk_thread_engagement(ctx)
        assert results and results[0].status == "pass"


# ================================================================== chk_bom_vs_used


class TestChkBomVsUsed:
    """check 3: BOM completeness and qty consistency."""

    def test_all_present_correct_qty_pass(self):
        """All fasteners in BOM with correct qty -> pass."""
        f = _make_fastener(qty=4)
        item = _make_bom_item(qty=4.0)
        ctx = CheckContext(fasteners=[f])
        results = chk_bom_vs_used(ctx, [item])
        assert results and results[0].status == "pass"

    def test_fastener_missing_from_bom_fail(self):
        """Fastener component not in BOM -> fail listing missing id."""
        f = _make_fastener()
        ctx = CheckContext(fasteners=[f])
        results = chk_bom_vs_used(ctx, [])  # empty BOM
        fails = [r for r in results if r.status == "fail"]
        assert fails
        assert "cmp-screw-m3" in fails[0].measured["missing_in_bom"]

    def test_qty_mismatch_buy_item_fail(self):
        """BOM buy item has qty != fastener.qty -> fail."""
        f = _make_fastener(qty=4)
        item = _make_bom_item(qty=2.0, source_kind="buy")  # wrong qty
        ctx = CheckContext(fasteners=[f])
        results = chk_bom_vs_used(ctx, [item])
        fails = [r for r in results if r.status == "fail"]
        assert fails
        assert fails[0].measured["bom_qty"] == 2.0
        assert fails[0].measured["fastener_qty"] == 4.0
        assert "cmp-screw-m3" in fails[0].target.get("fastener", "")

    def test_qty_mismatch_print_item_ignored(self):
        """source_kind != 'buy' qty mismatch is not checked."""
        f = _make_fastener(qty=4)
        item = _make_bom_item(qty=99.0, source_kind="print")
        ctx = CheckContext(fasteners=[f])
        results = chk_bom_vs_used(ctx, [item])
        assert results and results[0].status == "pass"

    def test_multiple_fasteners_one_missing(self):
        """Two fasteners, one in BOM, one not -> single fail with missing list."""
        f1 = _make_fastener(cmp_id="cmp-screw-m3", qty=4)
        f2 = _make_fastener(
            cmp_id="cmp-screw-m4",
            thread="M4",
            through_interfaces=["ifc-hole-b"],
            qty=2,
        )
        item1 = _make_bom_item(bom_id="bom-screw-m3", component="cmp-screw-m3", qty=4.0)
        ctx = CheckContext(fasteners=[f1, f2])
        results = chk_bom_vs_used(ctx, [item1])
        fails = [r for r in results if r.status == "fail"]
        assert fails
        assert "cmp-screw-m4" in fails[0].measured["missing_in_bom"]

    def test_non_fastener_components_ignored(self):
        """Non-fastener components in ctx.fasteners are ignored."""
        plate = Component(id="cmp-plate-c", name="plate", kind="reference")
        f = _make_fastener(qty=2)
        item = _make_bom_item(qty=2.0)
        ctx = CheckContext(fasteners=[plate, f])
        results = chk_bom_vs_used(ctx, [item])
        assert results and results[0].status == "pass"

    def test_empty_fasteners_empty_bom_pass(self):
        """No fasteners, no BOM -> trivial pass."""
        ctx = CheckContext(fasteners=[])
        results = chk_bom_vs_used(ctx, [])
        assert results and results[0].status == "pass"

    def test_bom_extra_items_not_fasteners_ignored(self):
        """BOM items for non-fastener components are not flagged."""
        f = _make_fastener(qty=4)
        item_screw = _make_bom_item(component="cmp-screw-m3", qty=4.0)
        item_plate = _make_bom_item(
            bom_id="bom-plate-a", component="cmp-plate-d", qty=1.0, source_kind="print"
        )
        ctx = CheckContext(fasteners=[f])
        results = chk_bom_vs_used(ctx, [item_screw, item_plate])
        assert results and results[0].status == "pass"

    def test_correct_qty_suggested_fix_mentions_qty(self):
        """suggested_fix for qty mismatch mentions the correct qty."""
        f = _make_fastener(qty=6)
        item = _make_bom_item(qty=3.0, source_kind="buy")
        ctx = CheckContext(fasteners=[f])
        results = chk_bom_vs_used(ctx, [item])
        fails = [r for r in results if r.status == "fail"]
        assert fails and "6" in (fails[0].suggested_fix or "")
