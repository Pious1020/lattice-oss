"""Context packing: fit many file sections into a fixed character budget.

pack_context always emits a path+summary line for every section (so the model
knows what exists even when body text was cut), then fills as many full bodies
as fit under the budget, cheapest (shortest) bodies first — that maximizes the
number of sections included per char spent before falling back to omission.
"""

from __future__ import annotations

from typing import Any, TypedDict


class Section(TypedDict, total=False):
    path: str
    summary: str
    body: str | None


def _omitted_note(path: str) -> str:
    return f"(body omitted — read {path})"


def pack_context(sections: list[dict[str, Any]], budget_chars: int) -> str:
    """Pack section headers + as many bodies as fit into budget_chars.

    Every section contributes a "path: summary" line regardless of budget.
    Bodies are considered shortest-first (best information-per-char) and
    included whole if they fit in the remaining body budget; sections whose
    body is None or didn't fit get an omission note instead.
    """
    order = sorted(
        range(len(sections)),
        key=lambda i: len(sections[i].get("body") or ""),
    )

    include = [False] * len(sections)
    used = 0
    for i in order:
        body = sections[i].get("body")
        if not body:
            continue
        if used + len(body) <= budget_chars:
            include[i] = True
            used += len(body)

    lines: list[str] = []
    for i, sec in enumerate(sections):
        path = sec["path"]
        lines.append(f"{path}: {sec['summary']}")
        body = sec.get("body")
        if include[i] and body:
            lines.append(body)
        else:
            lines.append(_omitted_note(path))

    return "\n".join(lines)
