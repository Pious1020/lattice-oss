"""Runlog timeline and summarization module."""

from __future__ import annotations

import json
from pathlib import Path


def load_events(run_dir: Path) -> list[dict]:
    """Parse events.jsonl under run_dir, tolerating blank lines and missing file."""
    run_dir = Path(run_dir)
    events_file = run_dir / "events.jsonl"
    if not events_file.exists():
        return []

    events = []
    with events_file.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                events.append(json.loads(stripped))
            except json.JSONDecodeError:
                continue
    return events


def timeline(events: list[dict]) -> list[dict]:
    """Returns a timeline of stage events, repairs, part success, and run failures.

    Each item is:
    {
        "state": str | None,
        "t_rel": float,
        "detail": dict
    }
    """
    if not events:
        return []

    # Find the timestamp of the first event (overall) that has 't'
    first_t = None
    for e in events:
        if "t" in e:
            first_t = e["t"]
            break

    if first_t is None:
        first_t = 0.0

    filtered_events = []
    allowed_kinds = {"stage", "repair", "part_ok", "run_failed"}

    for event in events:
        kind = event.get("kind")
        if kind not in allowed_kinds:
            continue

        t = event.get("t", first_t)
        t_rel = round(t - first_t, 3)
        state = event.get("state")

        # Detail includes all keys except t, kind, and state
        detail = {k: v for k, v in event.items() if k not in ("t", "kind", "state")}

        filtered_events.append({
            "state": state,
            "t_rel": t_rel,
            "detail": detail,
        })

    return filtered_events


def summarize_run(run_dir: Path) -> dict:
    """Summarize a run from the events.jsonl file.

    Returns:
    {
        "stages": [names in order],
        "parts": {part_id: {"attempts": int, "repaired": bool}},
        "duration_s": float,
        "failed": bool
    }
    """
    events = load_events(run_dir)
    if not events:
        return {
            "stages": [],
            "parts": {},
            "duration_s": 0.0,
            "failed": False,
        }

    # Stages in order of first appearance
    stages = []
    for event in events:
        if event.get("kind") == "stage":
            st = event.get("state")
            if st and st not in stages:
                stages.append(st)

    # Track part attempts and whether they succeeded
    parts = {}
    for event in events:
        part_id = event.get("part")
        if part_id:
            if part_id not in parts:
                parts[part_id] = {"attempts": 0, "ok": False}

            attempt = event.get("attempt")
            if attempt is not None:
                parts[part_id]["attempts"] = max(parts[part_id]["attempts"], int(attempt))

            if event.get("kind") == "part_ok":
                parts[part_id]["ok"] = True

    final_parts = {}
    for part_id, info in parts.items():
        final_parts[part_id] = {
            "attempts": info["attempts"],
            "repaired": info["ok"] and info["attempts"] > 1,
        }

    # Calculate duration
    ts = [e.get("t") for e in events if e.get("t") is not None]
    duration_s = round(max(ts) - min(ts), 3) if len(ts) >= 2 else 0.0

    # Check if run failed
    failed = any(e.get("kind") == "run_failed" for e in events) or any(
        e.get("state") == "FAILED" for e in events
    )

    return {
        "stages": stages,
        "parts": final_parts,
        "duration_s": duration_s,
        "failed": failed,
    }


def to_markdown(summary: dict) -> str:
    """Format a run summary as a short human timeline/report in Markdown."""
    if not summary or (not summary.get("stages") and not summary.get("parts") and not summary.get("duration_s")):
        return "No run data available."

    status = "FAILED" if summary.get("failed") else "PASSED"
    duration = summary.get("duration_s", 0.0)

    lines = [
        "# Design Run Summary",
        "",
        f"- **Status**: {status}",
        f"- **Duration**: {duration:.3f}s",
        "",
        "### Stages",
    ]

    stages = summary.get("stages", [])
    if stages:
        for stage in stages:
            lines.append(f"- {stage}")
    else:
        lines.append("- No stages recorded")

    lines.append("")
    lines.append("### Parts")

    parts = summary.get("parts", {})
    if parts:
        for part_id, info in parts.items():
            attempts = info.get("attempts", 0)
            repaired = info.get("repaired", False)
            repair_str = " (repaired)" if repaired else ""
            lines.append(f"- **{part_id}**: {attempts} attempt{'s' if attempts != 1 else ''}{repair_str}")
    else:
        lines.append("- No parts processed")

    return "\n".join(lines)
