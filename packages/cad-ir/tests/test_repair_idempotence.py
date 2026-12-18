from design_state.models import Component, FastenerSpec

from cad_ir.repair import apply_state_edit, parse_suggested_fix


def test_parse_suggested_fix_is_idempotent_for_fastener_repair():
    original = Component(
        id="cmp-1",
        type="component",
        name="bolt",
        kind="fastener",
        fastener=FastenerSpec(standard="ISO 7380", thread="M2", length_mm=6.0),
    )

    edits = parse_suggested_fix("use M2.5x8", {"fastener": "cmp-1"}, {"cmp-1": original})
    assert edits is not None

    repaired = original
    for edit in edits:
        repaired = apply_state_edit(repaired, edit)

    reparsed = parse_suggested_fix("use M2.5x8", {"fastener": "cmp-1"}, {"cmp-1": repaired})
    assert reparsed == []
