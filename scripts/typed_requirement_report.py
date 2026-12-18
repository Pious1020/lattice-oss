#!/usr/bin/env python
"""Report what the TYPED requirement layer decides about parts already produced.

The typed layer is proven against fixtures. Before it is allowed to gate
publication it has to be measured against real artifacts, because a verification
layer that works on constructed inputs and not on production output is worse than
none -- it would move the false-green from the old regexes into the new schema.

So this reads a produced part directory (`part_ir.json`, plus the verification
report if one was retained), extracts typed requirements from the brief that made
it, binds each to a real measurement, and prints the verdicts.

It changes nothing. It is a measurement of the new layer against work the old layer
already judged, so the two can be compared on the same evidence.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from design_planner.typed_requirements import (
    ExtractionUnavailable,
    evaluate,
    extract_requirements,
    facts_view,
)
from design_planner.universal_planner import _RouterModel
from model_router.router import Router


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def _brief_from(part_dir: Path, ir: dict[str, Any]) -> str | None:
    """Return the EXACT brief that produced this part, or None.

    Never reconstructs one. An earlier version fell back to the directory slug and
    produced a false `verified_wrong`: the slug for a 600 x 400 x 20 plate truncated
    to "...square-faces-600", the model saw one number and typed BOTH x and y as
    600 mm, and a correct part was reported as measuring 400 against 600.

    A reconstructed request is not the request. Scoring against one manufactures
    exactly the false verdict this layer exists to prevent, so a part whose brief was
    not retained is skipped and said to be skipped.
    """

    for key in ("brief", "request", "original_user_request"):
        value = ir.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    sidecar = part_dir / "brief.txt"
    if sidecar.is_file():
        text = sidecar.read_text().strip()
        if text:
            return text
    return None


def _verification_report(part_dir: Path) -> dict[str, Any] | None:
    for name in ("verification_report.json", "verification.json"):
        candidate = part_dir / name
        if candidate.is_file():
            try:
                return _load(candidate)
            except Exception:  # noqa: BLE001 - a bad report must not stop the report
                return None
    return None


def report_for(part_dir: Path, *, model: Any) -> dict[str, Any]:
    ir_path = part_dir / "part_ir.json"
    if not ir_path.is_file():
        return {"part": part_dir.name, "error": "no part_ir.json"}
    ir = _load(ir_path)
    facts = ir.get("measured_facts")
    if not isinstance(facts, dict):
        return {"part": part_dir.name, "error": "no measured_facts"}
    brief = _brief_from(part_dir, ir)
    if brief is None:
        return {
            "part": part_dir.name,
            "error": (
                "the exact brief was not retained (part_ir.json keeps only "
                "brief_hash), and a reconstructed request is not the request"
            ),
        }
    try:
        requirements = extract_requirements(model, brief)
    except ExtractionUnavailable as exc:
        return {"part": part_dir.name, "error": f"extraction unavailable: {exc}"}
    view = facts_view(facts, _verification_report(part_dir))
    evaluation = evaluate(requirements, view)
    payload = evaluation.as_json()
    return {
        "part": part_dir.name,
        "brief": brief,
        "brief_source": "exact, as retained with the artifact",
        "publication_status_old_layer": ir.get("publication_status"),
        "requirements": len(requirements.requirements),
        "nominated": len(requirements.bindable()),
        "proven": payload["proven"],
        "verified_wrong": payload["verified_wrong"],
        "not_verifiable": payload["not_verifiable"],
        "typed_publishable": payload["publishable"],
        "bindings": [
            {
                "kind": item["kind"],
                "verdict": item["verdict"],
                "measurement": item["measurement_path"],
                "reason": item["reason"],
            }
            for item in payload["bindings"]
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+", help="directories to search for part_ir.json")
    parser.add_argument("--out", default=None, help="write the full report as JSON here")
    parser.add_argument("--limit", type=int, default=0, help="0 = no limit")
    args = parser.parse_args()

    part_dirs: list[Path] = []
    for root in args.roots:
        base = Path(root).expanduser()
        if (base / "part_ir.json").is_file():
            part_dirs.append(base)
        else:
            part_dirs.extend(sorted(p.parent for p in base.rglob("part_ir.json")))
    # Same part directory can appear under several roots.
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in part_dirs:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    if args.limit:
        unique = unique[: args.limit]
    if not unique:
        print("no produced parts found")
        return 1

    model = _RouterModel(Router())
    reports = []
    print(f"{len(unique)} produced part(s)\n")
    for path in unique:
        entry = report_for(path, model=model)
        reports.append(entry)
        if entry.get("error"):
            print(f"  [skip] {entry['part'][:52]:54} {entry['error']}")
            continue
        print(
            f"  {entry['part'][:52]:54} "
            f"typed {entry['proven']}/{entry['nominated']} proven, "
            f"{entry['verified_wrong']} wrong, "
            f"publishable={entry['typed_publishable']} "
            f"(old layer: {entry['publication_status_old_layer']})"
        )
        for binding in entry["bindings"]:
            if binding["verdict"] != "not_verifiable":
                mark = "ok  " if binding["verdict"] == "verified_correct" else "WRONG"
                print(f"      [{mark}] {binding['measurement']}: {binding['reason']}")

    skipped = [r for r in reports if r.get("error")]
    proven = sum(r.get("proven", 0) for r in reports)
    wrong = sum(r.get("verified_wrong", 0) for r in reports)
    publishable = sum(1 for r in reports if r.get("typed_publishable"))
    scored = [r for r in reports if not r.get("error")]
    print(
        f"\n=== {publishable}/{len(scored)} parts typed-publishable · "
        f"{proven} requirements proven · {wrong} measured wrong ==="
    )
    if skipped:
        # Distinguish the causes. Reporting an extraction failure as "no brief" sends
        # the reader to the wrong problem, which is its own small false claim.
        missing_brief = [r for r in skipped if "was not retained" in str(r.get("error"))]
        other = [r for r in skipped if r not in missing_brief]
        if missing_brief:
            print(
                f"{len(missing_brief)} part(s) skipped for want of the exact brief. A "
                "part whose request was not retained cannot be re-verified against "
                "it, and guessing the request produces false verdicts."
            )
        for entry in other:
            print(f"{entry['part']}: {entry['error']}")
    if args.out:
        Path(args.out).write_text(json.dumps(reports, indent=2))
        print(f"written to {args.out}")
    # Non-zero when any requirement is measurably wrong: that is a real defect in a
    # produced part, not a reporting nicety.
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
