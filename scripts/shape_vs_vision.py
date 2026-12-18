#!/usr/bin/env python
"""Does the convexity measurement agree with what vision refused?

WHY THIS EXISTS
Vision refused 7 of 10 parts that passed every dimensional check -- correct bounding
box, correct volume, watertight -- three of them on `whole_artifact`, "does this look
like the thing at all". `convex_hull_fill_ratio` was built to make that judgement
measurable instead of asking a model to look at a picture.

Built is not verified. This holds the measurement against the verdicts vision actually
gave, on real produced parts, and reports the agreement rather than asserting it.

WHAT AGREEMENT WOULD LOOK LIKE
A part refused as a shapeless blob should measure near 1.0 -- convex, featureless. A
part vision accepted should generally measure lower, because real engineered parts have
concave features. If the refused parts do NOT cluster high, the measurement does not
capture what vision was seeing, and saying so is the point of running this.

It reports and never gates. A measurement that has not been shown to agree with the
thing it replaces must not start refusing parts.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

BLOB_THRESHOLD = 0.995


def _convexity(step: Path) -> float | None:
    import cadquery as cq

    from cad_runner.step_measurements import measure_convex_hull_fill_ratio

    try:
        shape = cq.importers.importStep(str(step)).val()
    except Exception:  # noqa: BLE001 - an unreadable STEP yields no measurement
        return None
    return measure_convex_hull_fill_ratio([shape])


def _verdict(detail: str, published: bool) -> str:
    if published:
        return "published"
    if "visual verification" in detail:
        return "vision-refused"
    return "other-refusal"


def collect(root: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for summary in sorted(root.rglob("assembly.json")):
        payload = json.loads(summary.read_text())
        for part in payload.get("parts", ()):
            verdict = _verdict(part.get("detail") or "", bool(part.get("published")))
            # A published part writes `step`; a refused one writes `refused_artifact`.
            # Both are geometry that was actually produced.
            path = part.get("step") or part.get("refused_artifact")
            if not path or not Path(path).is_file():
                continue
            rows.append(
                {
                    "part": part.get("name"),
                    "verdict": verdict,
                    "convexity": _convexity(Path(path)),
                }
            )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    rows: list[dict[str, Any]] = []
    for root in args.roots:
        rows.extend(collect(Path(root).expanduser()))
    measured = [row for row in rows if row["convexity"] is not None]
    if not measured:
        print("no produced geometry with a convexity measurement was found")
        return 1

    print(f"{'part':34} {'vision verdict':16} convexity")
    for row in sorted(measured, key=lambda item: item["convexity"]):
        flag = "  <-- blob" if row["convexity"] > BLOB_THRESHOLD else ""
        print(f"  {str(row['part'])[:32]:34} {row['verdict']:16} {row['convexity']:.4f}{flag}")

    refused = [r["convexity"] for r in measured if r["verdict"] == "vision-refused"]
    published = [r["convexity"] for r in measured if r["verdict"] == "published"]
    print()
    for label, values in (("vision-refused", refused), ("published", published)):
        if not values:
            print(f"  {label:16} none in this sample")
            continue
        blobs = sum(1 for value in values if value > BLOB_THRESHOLD)
        print(
            f"  {label:16} n={len(values):2}  median={sorted(values)[len(values)//2]:.4f}  "
            f"near-convex={blobs}/{len(values)}"
        )
    # Stated, not implied: a difference in these two lines is evidence the measurement
    # captures what vision was seeing. No difference is evidence it does not, and that
    # is a result worth having rather than a failure to hide.
    print(
        "\n  Agreement is the question. If the refused parts do not sit higher than the "
        "published ones,\n  this measurement does not capture what vision was refusing, "
        "and it must not start gating."
    )
    if args.out:
        Path(args.out).write_text(json.dumps(rows, indent=2))
        print(f"  written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
