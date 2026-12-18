#!/usr/bin/env python
"""Measure multi-part assembly across DIVERSE domains, so no one prompt drives design.

WHY THIS EXISTS
`bench_parts.py` is twelve briefs and every one of them is an engine component --
piston, rod, crankshaft, camshaft, valve, bearing cap. Tuning against it, or against
the single four-stroke prompt used all evening, is how a system quietly becomes an
engine generator: each fix raises the score on the thing in front of you and is never
checked anywhere else.

The goal is "any part or any object with an n number of parts". This suite spans
furniture, enclosures, fixtures, robotics, turbomachinery and engines, because a fix
that helps one domain and hurts another must be VISIBLE as such rather than showing up
weeks later as a mystery.

WHAT IT MEASURES, AND WHAT IT REFUSES TO CONFLATE
  parts_published      the strict count: authored AND passed the publication gate
  geometry_verified    produced a solid that measured correct, published or not
  assembly_verdict     every pair placed in one frame and measured for interference

Those are three different questions and are never summed. A run where geometry is
perfect and publication is zero means the gate is the problem; the reverse would mean
something far worse. Reporting one number hides which.

Cost fields have separate scopes too: ``total_cost_usd`` is the whole-run delta from
the durable model-budget ledger, while ``authoring_cost_usd`` is only the sum of
per-assembly part-authoring subtotals. The durable ledger is global, so overlapping
assembly work cannot be truthfully attributed to individual assemblies.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

# Imported rather than restated. The audit log owns the name of the variable it
# reads; spelling it again here would be a second copy of one fact.
from model_router.calllog import RUN_ID_ENV_VAR

try:
    # Reuse the budget script's authoritative path resolution and ledger validation.
    from scripts.budget_remaining import default_ledger_path, read_durable_ledger
except ModuleNotFoundError:
    # Direct execution puts scripts/ on sys.path rather than the repository root.
    from budget_remaining import default_ledger_path, read_durable_ledger

REPORT_VERSION = "lattice.assembly-bench/1"
RUN_MARKER_VERSION = "lattice.assembly-bench-run/1"
_NANOS_PER_USD = 1_000_000_000
_UNKNOWN_COST = "UNKNOWN"


def durable_spent_snapshot() -> tuple[int | None, str | None]:
    """Read cumulative durable spend without creating or modifying ledger state."""

    try:
        path = Path(default_ledger_path())
        _cap_nanos, spent_nanos = read_durable_ledger(path)
    except Exception as error:  # noqa: BLE001 - unreadable spend means unknown cost
        return None, f"durable model budget ledger unreadable: {error}"
    return spent_nanos, None


def total_cost_from_snapshots(
    before_spent_nanos: int | None,
    after_spent_nanos: int | None,
    *,
    error: str | None = None,
) -> tuple[float | str, dict[str, Any]]:
    """Compute run-level cost, refusing to turn an unreadable/reset ledger into zero."""

    if before_spent_nanos is None or after_spent_nanos is None:
        reason = error or "durable model budget ledger snapshot unavailable"
        return _UNKNOWN_COST, {
            "scope": "bench_run",
            "status": "unknown",
            "source": "durable model budget ledger",
            "before_spent_nanos": before_spent_nanos,
            "after_spent_nanos": after_spent_nanos,
            "delta_nanos": None,
            "reason": reason,
        }
    delta_nanos = after_spent_nanos - before_spent_nanos
    if delta_nanos < 0:
        return _UNKNOWN_COST, {
            "scope": "bench_run",
            "status": "unknown",
            "source": "durable model budget ledger",
            "before_spent_nanos": before_spent_nanos,
            "after_spent_nanos": after_spent_nanos,
            "delta_nanos": delta_nanos,
            "reason": "durable ledger spend decreased during bench run",
        }
    return round(delta_nanos / _NANOS_PER_USD, 4), {
        "scope": "bench_run",
        "status": "measured",
        "source": "durable model budget ledger",
        "before_spent_nanos": before_spent_nanos,
        "after_spent_nanos": after_spent_nanos,
        "delta_nanos": delta_nanos,
    }


def run_marker_path(report_path: Path) -> Path:
    """Return the marker overwritten at the start of every report run."""

    return report_path.with_suffix(".run.json")


def write_run_marker(
    report_path: Path,
    *,
    run_id: str,
    status: str,
    report_sha256: str | None = None,
) -> None:
    marker = {
        "schema_version": RUN_MARKER_VERSION,
        "run_id": run_id,
        "status": status,
    }
    if report_sha256 is not None:
        marker["report_sha256"] = report_sha256
    marker_path = run_marker_path(report_path)
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    # A literal backslash-n here, rather than a newline, makes the marker
    # unparseable and the freshness check rejects EVERY report with exit 2 -- a
    # gate that can never pass, which gets disabled just as fast as one that can
    # never fail. The hand-written fixtures in the tests could not catch it
    # because they never called this writer; the round-trip test below does.
    marker_path.write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")


# Deliberately spread across domains AND across scale. Two engine entries only, so the
# suite cannot be satisfied by an engine generator. Each names its parts loosely and
# states an overall envelope, which is the only host-authoritative input.
SUITE: tuple[tuple[str, str, str], ...] = (
    (
        "desk",
        "furniture",
        "a simple desk with a flat rectangular top, four straight legs, and a rear "
        "cross brace; overall 1400 x 700 x 750 mm",
    ),
    (
        "bookshelf",
        "furniture",
        "a bookshelf with two side panels, three horizontal shelves, and a back "
        "panel; overall 800 x 300 x 1200 mm",
    ),
    (
        "enclosure",
        "enclosure",
        "a sheet-metal electronics enclosure with a base tray, a removable lid, and "
        "a front panel with a rectangular display cutout; overall 250 x 180 x 90 mm",
    ),
    (
        "vise",
        "fixture",
        "a machinist's vise with a fixed jaw, a moving jaw, a lead screw, and a "
        "base; overall 300 x 150 x 120 mm",
    ),
    (
        "gearbox",
        "power transmission",
        "a two-stage spur gearbox with an input shaft, an output shaft, two pairs "
        "of spur gears, and a split housing; overall 260 x 180 x 160 mm",
    ),
    (
        "robot-arm",
        "robotics",
        "a two-axis robot arm with a base, a shoulder bracket, an upper link, a "
        "forearm link, and a gripper mount; overall 600 x 200 x 700 mm",
    ),
    (
        "quadcopter",
        "robotics",
        "a quadcopter frame with a centre plate, four arms, four motor mounts, and "
        "a battery tray; overall 450 x 450 x 120 mm",
    ),
    (
        "turbine",
        "turbomachinery",
        "an axial turbine stage with a hub disc, a ring of rotor blades, a shroud "
        "ring, and a shaft; overall 300 x 300 x 200 mm",
    ),
    (
        "pump",
        "fluid",
        "a centrifugal pump with a volute casing, a closed impeller, a back plate, "
        "and a shaft; overall 240 x 240 x 180 mm",
    ),
    (
        "four-stroke",
        "engine",
        "a single-cylinder four-stroke engine with piston, connecting rod, "
        "crankshaft, cylinder liner, wrist pin, cylinder head, and crankcase; "
        "86 mm bore, 40 mm stroke, 150 mm rod centres; overall 400 x 300 x 500 mm",
    ),
)


def result_from_payload(
    payload: dict[str, Any],
    *,
    name: str,
    domain: str,
    seconds: float,
) -> dict[str, Any]:
    """Project one `assembly.json` into the row the report aggregates.

    EXTRACTED SO IT CAN BE TESTED AGAINST A REAL ARTIFACT. This mapping lived inline in
    `run_one`, which needs a subprocess and a live model to reach, so every test of it
    hand-built the dict it was supposed to be producing -- and a test that constructs
    the producer's output cannot detect the producer breaking.

    Measured 2026-08-03: three tests of the publication funnel passed while the line
    that copies `publication_status_counts` out of the payload was deleted, because all
    three called `summarise` with dicts written by hand.
    """

    return {
        "name": name,
        "domain": domain,
        "status": "measured",
        "part_nodes": payload.get("part_nodes"),
        "parts_published": payload.get("parts_published"),
        # THE FUNNEL, NOT ONLY THE STRICT COUNT.
        #
        # `parts_published` counts VERIFIED_FOR_STATED_REQUIREMENTS alone, which is
        # correct and stays that way. But a part whose geometry is right and whose one
        # unsettleable clause forces PRELIMINARY is a different outcome from a part that
        # was refused, and reporting both as zero hides which one happened.
        #
        # Measured on `bench-75-20260803-033915`: 26 verified, 16 preliminary, 53 refused
        # across 95 parts. The headline read 27% published; 42 of 95 had published
        # something honest. Gearbox alone was 11 preliminary and 4 refused against
        # `parts_published = 0`, and reading that as "publication converts none of it"
        # was wrong twice in one session.
        #
        # `make_assembly` has emitted this since make_assembly.py:881. Nothing here
        # computed it; the extraction simply never copied it across.
        "publication_status_counts": payload.get("publication_status_counts") or {},
        "parts_geometry_verified": payload.get("parts_geometry_verified"),
        "assembly_verification": payload.get("assembly_verification"),
        # COVERAGE OF THE INTERFERENCE TEST, NOT ONLY ITS VERDICT.
        #
        # `make_assembly` measures pairs among the PLACED parts and its reason string
        # says so honestly ("all 1 pairs measured"). The verdict word does not, and
        # this aggregation counted any `verified_correct` as a collision-free
        # assembly. Measured on bench-e2: pump reported verified_correct on 1 of 78
        # possible pairs, bookshelf on 10 of 15, desk on 15 of 15. Only the last is
        # what the headline claimed for all three.
        "pairs_measured": payload.get("pairs_measured"),
        "pairs_possible": (
            (payload.get("part_nodes") or 0) * ((payload.get("part_nodes") or 0) - 1) // 2
        ),
        # make_assembly's value covers only per-part authoring. It is not the
        # run-level durable spend measured by summarise().
        "authoring_cost_usd": payload.get("total_cost_usd"),
        "seconds": seconds,
        # Kept so a regression can be attributed to a cause rather than guessed at.
        "refusals": [
            {"part": item.get("name"), "detail": (item.get("detail") or "")[:200]}
            for item in payload.get("parts", ())
            if not item.get("published")
        ],
    }


def run_one(
    name: str,
    domain: str,
    request: str,
    *,
    root: Path,
    concurrency: int,
    timeout_s: int,
) -> dict[str, Any]:
    out = root / name
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    completed = None
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-u",
                "make_assembly.py",
                request,
                "--out",
                str(out),
                "--concurrency",
                str(concurrency),
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "name": name,
            "domain": domain,
            # A timeout is NOT a product failure and must not be counted as one. It is
            # excluded from every rate below and reported on its own.
            "status": "not_attempted",
            "reason": f"exceeded {timeout_s}s",
            "seconds": round(time.monotonic() - started, 1),
        }
    # RETAIN THE CHILD'S OUTPUT. Without it a run that fails before writing any parts
    # is undiagnosable from the bench alone -- measured 2026-07-31, a turbine reported
    # 0/6 with zero refusals and zero cost, and nothing here could say why. Written
    # beside the run rather than printed, so a ten-request sweep stays readable.
    if completed is not None:
        try:
            (out / "child-output.log").write_text(
                (completed.stdout or "")[-40_000:]
                + "\n--- stderr ---\n"
                + (completed.stderr or "")[-40_000:]
            )
        except OSError:
            pass
    summaries = sorted(out.rglob("assembly.json"))
    if not summaries:
        return {
            "name": name,
            "domain": domain,
            "status": "not_attempted",
            "reason": "no assembly.json was written",
            "seconds": round(time.monotonic() - started, 1),
        }
    payload = json.loads(summaries[-1].read_text())
    return result_from_payload(
        payload,
        name=name,
        domain=domain,
        seconds=round(time.monotonic() - started, 1),
    )


def summarise(
    results: list[dict[str, Any]],
    *,
    run_id: str | None = None,
    requested_names: list[str] | None = None,
    total_cost_usd: float | str = _UNKNOWN_COST,
    cost_measurement: dict[str, Any] | None = None,
) -> dict[str, Any]:
    measured = [item for item in results if item["status"] == "measured"]
    parts = sum(item.get("part_nodes") or 0 for item in measured)
    published = sum(item.get("parts_published") or 0 for item in measured)
    geometry = sum(item.get("parts_geometry_verified") or 0 for item in measured)
    publication_statuses: dict[str, int] = {}
    for item in measured:
        for status, count in (item.get("publication_status_counts") or {}).items():
            publication_statuses[str(status)] = publication_statuses.get(str(status), 0) + int(count)
    assembly_verdicts: dict[str, int] = {}
    for item in results:
        verdict = item.get("assembly_verification")
        if not isinstance(verdict, str) or not verdict:
            verdict = "not_attempted"
        assembly_verdicts[verdict] = assembly_verdicts.get(verdict, 0) + 1
    # ABSENCE OF EVIDENCE IS SCOPED; EVIDENCE IS NOT.
    #
    # `verified_wrong` stays sound at any coverage: a collision found in one measured
    # pair is a collision, whatever went unmeasured. `verified_correct` does not --
    # "no pair shares volume" over 1 of 78 pairs says almost nothing, and counting it
    # as a collision-free assembly is the false green this layer exists to prevent.
    fully_measured_collision_free = sum(
        1
        for item in results
        if item.get("assembly_verification") == "verified_correct"
        and (item.get("pairs_possible") or 0) > 0
        and item.get("pairs_measured") == item.get("pairs_possible")
    )
    pairs_measured_total = sum(item.get("pairs_measured") or 0 for item in results)
    pairs_possible_total = sum(item.get("pairs_possible") or 0 for item in results)
    by_domain: dict[str, dict[str, int]] = {}
    for item in measured:
        bucket = by_domain.setdefault(
            item["domain"], {"parts": 0, "published": 0, "geometry": 0}
        )
        bucket["parts"] += item.get("part_nodes") or 0
        bucket["published"] += item.get("parts_published") or 0
        bucket["geometry"] += item.get("parts_geometry_verified") or 0
    return {
        "schema_version": REPORT_VERSION,
        "run_id": run_id,
        "requests_expected": list(requested_names or []),
        "requests_measured": len(measured),
        "requests_not_attempted": len(results) - len(measured),
        "parts_total": parts,
        "parts_published": published,
        # Beside the strict count, never replacing it: refused / preliminary / verified.
        "publication_status_counts": dict(sorted(publication_statuses.items())),
        "parts_geometry_verified": geometry,
        "assembly_verdict_counts": dict(sorted(assembly_verdicts.items())),
        # Only assemblies whose EVERY pair was measured and none collided. The bare
        # verdict count is kept alongside so a reader can see the gap rather than
        # having the old number silently redefined under them.
        "assemblies_collision_free": fully_measured_collision_free,
        "assemblies_verified_correct_any_coverage": assembly_verdicts.get(
            "verified_correct", 0
        ),
        "interference_pairs_measured": pairs_measured_total,
        "interference_pairs_possible": pairs_possible_total,
        # Never averaged into one score: publication and geometry answer different
        # questions, and a single number hides which one moved.
        "published_rate": round(published / parts, 3) if parts else None,
        "geometry_rate": round(geometry / parts, 3) if parts else None,
        "by_domain": by_domain,
        # TRUE total: durable spend delta across planner, allocation, placement,
        # and authoring. Global spend cannot be attributed to overlapping assemblies.
        "total_cost_usd": total_cost_usd,
        "total_cost_scope": "bench_run",
        "authoring_cost_usd": round(
            sum(item.get("authoring_cost_usd") or 0.0 for item in measured), 4
        ),
        "authoring_cost_scope": "per_assembly_part_authoring_subtotal",
        "cost_measurement": cost_measurement
        or {
            "scope": "bench_run",
            "status": "unknown",
            "source": "durable model budget ledger",
            "before_spent_nanos": None,
            "after_spent_nanos": None,
            "delta_nanos": None,
            "reason": "bench did not receive durable ledger snapshots",
        },
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--timeout-s", type=int, default=3600)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    chosen = [
        entry for entry in SUITE if not args.only or entry[0] in set(args.only)
    ]
    if not chosen:
        print(f"no such request; available: {', '.join(n for n, _, _ in SUITE)}")
        return 2
    root = Path(args.root).expanduser()
    run_id = uuid.uuid4().hex
    # Publish the run id to the whole process tree. Every request is a subprocess
    # and every part below that is another, so a value held only here would label
    # nothing. `subprocess.run` inherits this environment, which is why no call
    # site below has to pass it.
    #
    # Exported unconditionally, and deliberately not deferring to an inherited
    # value: the id written into the run marker a few lines down is the same id
    # the receipts carry, and that identity is the entire point -- it is what lets
    # a call be joined back to the run that made it, and to the marker's
    # wall-clock time, without storing that time twice.
    os.environ[RUN_ID_ENV_VAR] = run_id
    report_path = Path(args.out).expanduser() if args.out else None
    if report_path is not None:
        # Replace any completed marker before work starts. If this process crashes,
        # the checker sees status=running and rejects any prior report as stale.
        write_run_marker(report_path, run_id=run_id, status="running")
    before_spent_nanos, before_error = durable_spent_snapshot()
    results: list[dict[str, Any]] = []
    for index, (name, domain, request) in enumerate(chosen, start=1):
        print(f"[{index}/{len(chosen)}] {name} ({domain}) ...", flush=True)
        item = run_one(
            name,
            domain,
            request,
            root=root,
            concurrency=args.concurrency,
            timeout_s=args.timeout_s,
        )
        results.append(item)
        if item["status"] != "measured":
            print(f"    not_attempted: {item['reason']}", flush=True)
        else:
            print(
                f"    {item['parts_published']}/{item['part_nodes']} published · "
                f"{item['parts_geometry_verified']}/{item['part_nodes']} geometry · "
                f"{item['assembly_verification']} · {item['seconds']:.0f}s",
                flush=True,
            )
    after_spent_nanos, after_error = durable_spent_snapshot()
    total_cost_usd, cost_measurement = total_cost_from_snapshots(
        before_spent_nanos,
        after_spent_nanos,
        error=before_error or after_error,
    )
    report = summarise(
        results,
        run_id=run_id,
        requested_names=[name for name, _, _ in chosen],
        total_cost_usd=total_cost_usd,
        cost_measurement=cost_measurement,
    )
    print(
        f"    total_cost_usd={report['total_cost_usd']} "
        f"scope={report['total_cost_scope']} status={cost_measurement['status']}"
    )
    if cost_measurement["status"] == "unknown":
        print(f"    cost_measurement_unknown: {cost_measurement['reason']}")
    print(
        f"    authoring_cost_usd={report['authoring_cost_usd']} "
        "scope=per_assembly_part_authoring_subtotal"
    )

    print()
    print(
        f"=== {report['parts_published']}/{report['parts_total']} published "
        f"({report['published_rate']}) · "
        f"{report['parts_geometry_verified']}/{report['parts_total']} geometry "
        f"({report['geometry_rate']}) · "
        f"{report['assemblies_collision_free']} fully-measured collision-free "
        f"assemblies ({report['interference_pairs_measured']}/"
        f"{report['interference_pairs_possible']} pairs) · "
        f"verdicts {report['assembly_verdict_counts']} ==="
    )
    for domain, bucket in sorted(report["by_domain"].items()):
        print(
            f"    {domain:18} {bucket['published']:3}/{bucket['parts']:3} published   "
            f"{bucket['geometry']:3}/{bucket['parts']:3} geometry"
        )
    if report["requests_not_attempted"]:
        print(f"    {report['requests_not_attempted']} request(s) not_attempted")
    if report_path is not None:
        report_text = json.dumps(report, indent=2) + "\n"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(report_text, encoding="utf-8")
        write_run_marker(
            report_path,
            run_id=run_id,
            status="completed",
            report_sha256=hashlib.sha256(report_text.encode("utf-8")).hexdigest(),
        )
        print(f"written to {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
