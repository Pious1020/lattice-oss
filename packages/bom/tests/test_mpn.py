from design_state.models import BOMItem, Component, FastenerSpec
from bom.mpn import mpn_for, enrich_bom


def test_mpn_for_known_combo():
    # known combo returns a string starting with 9
    spec = FastenerSpec(standard="ISO 4762", thread="M3", length_mm=10.0, head="cap")
    mpn = mpn_for(spec)
    assert mpn is not None
    assert mpn.startswith("9")
    assert mpn == "91290A115"

    spec_button = FastenerSpec(standard="ISO 7380", thread="M3", length_mm=8.0, head="button")
    mpn_button = mpn_for(spec_button)
    assert mpn_button is not None
    assert mpn_button.startswith("9")
    assert mpn_button == "92095A181"


def test_mpn_for_unknown_or_lookup_needed():
    # unknown -> None
    spec_unknown = FastenerSpec(standard="ISO 4762", thread="M99", length_mm=10.0, head="cap")
    assert mpn_for(spec_unknown) is None

    # M2.5 button is in grid but marked as None (lookup needed)
    spec_lookup = FastenerSpec(standard="ISO 7380", thread="M2.5", length_mm=8.0, head="button")
    assert mpn_for(spec_lookup) is None


def test_enrich_bom_fills_only_empty_mpns():
    # Create some mock entities
    c1 = Component(
        id="cmp-001",
        name="Fastener 1",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 4762", thread="M3", length_mm=10.0, head="cap"),
    )
    c2 = Component(
        id="cmp-002",
        name="Fastener 2",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 7380", thread="M3", length_mm=8.0, head="button"),
    )
    c3 = Component(
        id="cmp-003",
        name="Custom Part",
        kind="standard",
        source={"mpn": "CUSTOM-123", "vendor": "ACME"},
    )
    c4 = Component(
        id="cmp-004",
        name="Fastener 4 (unknown)",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 4762", thread="M99", length_mm=10.0, head="cap"),
    )

    entities = [c1, c2, c3, c4]

    # Create BOM items
    bom_items = [
        # Should be enriched with McMaster MPN
        BOMItem(
            id="bom-001",
            component="cmp-001",
            qty=1.0,
            description="M3x10 Cap",
            source_kind="buy",
        ),
        # Already has an MPN - should NOT be overwritten (enrich fills only empty mpns)
        BOMItem(
            id="bom-002",
            component="cmp-002",
            qty=1.0,
            description="M3x8 Button",
            source_kind="buy",
            mpn="PRE-EXISTING-MPN",
            vendor="Other-Vendor",
        ),
        # Standard component, should get MPN from source
        BOMItem(
            id="bom-003",
            component="cmp-003",
            qty=1.0,
            description="Custom Part",
            source_kind="buy",
        ),
        # Unknown fastener, should remain None
        BOMItem(
            id="bom-004",
            component="cmp-004",
            qty=1.0,
            description="M99x10 Cap",
            source_kind="buy",
        ),
    ]

    enriched = enrich_bom(bom_items, entities)

    # Assertions
    assert enriched[0].mpn == "91290A115"
    assert enriched[0].vendor == "McMaster-Carr"

    assert enriched[1].mpn == "PRE-EXISTING-MPN"
    assert enriched[1].vendor == "Other-Vendor"

    assert enriched[2].mpn == "CUSTOM-123"
    # vendor wasn't set, but it's not a McMaster part (doesn't start with 9), so vendor should remain unset or whatever it was
    assert enriched[2].vendor is None

    assert enriched[3].mpn is None
    assert enriched[3].vendor is None


def test_enrich_bom_with_merged_components():
    c1 = Component(
        id="cmp-001",
        name="Fastener 1",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 4762", thread="M3", length_mm=10.0, head="cap"),
    )
    c2 = Component(
        id="cmp-002",
        name="Fastener 2",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 4762", thread="M3", length_mm=10.0, head="cap"),
    )

    entities = [c1, c2]

    # BOM item with merged components (comma-separated)
    bom_items = [
        BOMItem(
            id="bom-001",
            component="cmp-001, cmp-002",
            qty=2.0,
            description="M3x10 Cap merged",
            source_kind="buy",
        )
    ]

    enriched = enrich_bom(bom_items, entities)
    assert enriched[0].mpn == "91290A115"
    assert enriched[0].vendor == "McMaster-Carr"
