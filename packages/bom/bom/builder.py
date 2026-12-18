"""Build BOM items from design-state components; export CSV/markdown."""

from __future__ import annotations

import csv
import io
import json
from typing import Any, Literal

from design_state import BOMItem, Component

SourceKind = Literal["buy", "print", "machine", "provided_by_user"]

SOURCE_BY_KIND: dict[str, SourceKind] = {
    "reference": "provided_by_user",
    "fastener": "buy",
    "standard": "buy",
    "generated": "print",
}


def _json_note(value: dict[str, Any]) -> str:
    """Serialize canonical source metadata deterministically for human output."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(", ", ": "))


def component_notes(
    component: Component,
    *,
    input_provenance: dict[str, Any] | None = None,
) -> str:
    """Keep source/reference provenance attached to the canonical BOM line."""
    notes: list[str] = []
    if component.source:
        notes.append(f"component source: {_json_note(component.source)}")

    geometry = component.geometry
    if geometry.kind == "step_ref":
        if geometry.input_artifact:
            notes.append(f"input artifact: {geometry.input_artifact}")
        if geometry.sha256:
            notes.append(f"input sha256: {geometry.sha256}")
        if input_provenance:
            notes.append(f"input provenance: {_json_note(input_provenance)}")

    return "; ".join(notes)


def build_bom(components: list[Component]) -> list[BOMItem]:
    items = []
    for i, c in enumerate(components):
        qty = float(c.fastener.qty) if c.fastener else 1.0
        desc = c.name
        if c.fastener:
            f = c.fastener
            desc = f"{f.thread}x{f.length_mm:g} {f.head} head screw, {f.standard}"
        items.append(
            BOMItem(
                id=f"bom-{i:03d}",
                component=c.id,
                qty=qty,
                description=desc,
                source_kind=SOURCE_BY_KIND[c.kind],
                mpn=c.source.get("mpn"),
                vendor=c.source.get("vendor"),
                notes=component_notes(c),
            )
        )
    return items


def to_csv(items: list[BOMItem]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        ["id", "qty", "unit", "description", "source", "mpn", "vendor", "component", "notes"]
    )
    for it in items:
        w.writerow(
            [
                it.id,
                it.qty,
                it.unit,
                it.description,
                it.source_kind,
                it.mpn or "",
                it.vendor or "",
                it.component,
                it.notes,
            ]
        )
    return buf.getvalue()


def _markdown_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def to_markdown(items: list[BOMItem]) -> str:
    lines = [
        "| qty | description | source | mpn | notes |",
        "|---|---|---|---|---|",
    ]
    for it in items:
        lines.append(
            f"| {it.qty:g} {it.unit} | {_markdown_cell(it.description)} | "
            f"{it.source_kind} | {_markdown_cell(it.mpn or '—')} | "
            f"{_markdown_cell(it.notes) or '—'} |"
        )
    return "\n".join(lines) + "\n"
