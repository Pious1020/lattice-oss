from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bench = _load("bench_assemblies", ROOT / "scripts" / "bench_assemblies.py")
checker = _load(
    "check_bench_regression", ROOT / "scripts" / "check_bench_regression.py"
)
make_assembly = _load("make_assembly", ROOT / "make_assembly.py")


def _report(tmp_path: Path, **updates: object) -> Path:
    payload = {
        "schema_version": checker._SCHEMA,
        "run_id": "run-test",
        "requests_expected": ["desk"],
        "requests_measured": 1,
        "requests_not_attempted": 0,
        "published_rate": 1.0,
        "geometry_rate": 1.0,
        "results": [
            {
                "name": "desk",
                "status": "measured",
                "part_nodes": 2,
                "assembly_verification": "verified_correct",
            }
        ],
    }
    payload.update(updates)
    path = tmp_path / "bench-latest.json"
    text = json.dumps(payload, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")
    marker = checker._run_marker_path(path)
    marker.write_text(
        json.dumps(
            {
                "schema_version": checker._RUN_MARKER_SCHEMA,
                "run_id": payload["run_id"],
                "status": "completed",
                "report_sha256": hashlib.sha256(text.encode()).hexdigest(),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def test_real_marker_writer_round_trip_and_hash_binding(tmp_path: Path) -> None:
    """Run the real producer into the real consumer, then bind the hash."""

    run_id = "real-writer-round-trip"
    report_payload = bench.summarise(
        [
            {
                "name": "desk",
                "domain": "furniture",
                "status": "measured",
                "part_nodes": 2,
                "parts_published": 2,
                "parts_geometry_verified": 2,
                "assembly_verification": "verified_correct",
            }
        ],
        run_id=run_id,
        requested_names=["desk"],
    )
    report = tmp_path / "bench-latest.json"
    original = (json.dumps(report_payload, indent=2) + "\n").encode("utf-8")
    report.write_bytes(original)
    bench.write_run_marker(
        report,
        run_id=run_id,
        status="completed",
        report_sha256=hashlib.sha256(original).hexdigest(),
    )

    assert checker._read_report(str(report)) == report_payload

    mutated = original.replace(b'"published_rate": 1.0', b'"published_rate": 1.1', 1)
    assert mutated != original
    report.write_bytes(mutated)
    with pytest.raises(checker.BenchReportError, match="hash"):
        checker._read_report(str(report))

    report.write_bytes(original)
    assert checker._read_report(str(report)) == report_payload


def test_preliminary_failed_part_is_not_published() -> None:
    assert not make_assembly._is_published(1, "preliminary", "fail")
    assert make_assembly._is_published(
        1, "verified_for_stated_requirements", "pass"
    )


def test_colliding_assembly_fails_checker(tmp_path: Path) -> None:
    report = _report(
        tmp_path,
        results=[
            {
                "name": "desk",
                "status": "measured",
                "part_nodes": 2,
                "assembly_verification": "verified_wrong",
            }
        ],
    )
    assert checker.main(
        [str(report), "--baseline-published", "0", "--baseline-geometry", "0"]
    ) == 1


def test_stale_report_is_refused(tmp_path: Path) -> None:
    report = _report(tmp_path)
    marker = checker._run_marker_path(report)
    marker.write_text(
        json.dumps(
            {
                "schema_version": checker._RUN_MARKER_SCHEMA,
                "run_id": "newer-run-that-crashed",
                "status": "running",
            }
        ),
        encoding="utf-8",
    )
    assert checker.main(
        [str(report), "--baseline-published", "0", "--baseline-geometry", "0"]
    ) == 2


def test_not_attempted_requests_fail_checker(tmp_path: Path) -> None:
    report = _report(
        tmp_path,
        requests_expected=["desk", "gearbox"],
        requests_measured=1,
        requests_not_attempted=1,
    )
    assert checker.main(
        [str(report), "--baseline-published", "0", "--baseline-geometry", "0"]
    ) == 1


def test_verdict_breakdown_distinguishes_wrong_and_unattempted() -> None:
    summary = bench.summarise(
        [
            {
                "name": "desk",
                "domain": "furniture",
                "status": "measured",
                "part_nodes": 2,
                "parts_published": 0,
                "parts_geometry_verified": 2,
                "assembly_verification": "verified_wrong",
            },
            {
                "name": "gearbox",
                "domain": "power transmission",
                "status": "not_attempted",
            },
        ],
        run_id="run-test",
        requested_names=["desk", "gearbox"],
    )
    assert summary["assembly_verdict_counts"] == {
        "not_attempted": 1,
        "verified_wrong": 1,
    }
    assert summary["assemblies_collision_free"] == 0


def test_total_cost_uses_durable_run_delta_and_keeps_authoring_subtotal() -> None:
    total, measurement = bench.total_cost_from_snapshots(
        156_330_000_000, 161_790_000_000
    )
    summary = bench.summarise(
        [
            {
                "name": "desk",
                "domain": "furniture",
                "status": "measured",
                "part_nodes": 2,
                "parts_published": 2,
                "parts_geometry_verified": 2,
                "assembly_verification": "verified_correct",
                "authoring_cost_usd": 0.4424,
            }
        ],
        run_id="cost-test",
        requested_names=["desk"],
        total_cost_usd=total,
        cost_measurement=measurement,
    )
    assert total == 5.46
    assert measurement["delta_nanos"] == 5_460_000_000
    assert summary["total_cost_usd"] == 5.46
    assert summary["total_cost_scope"] == "bench_run"
    assert summary["authoring_cost_usd"] == 0.4424
    assert summary["authoring_cost_scope"] == "per_assembly_part_authoring_subtotal"


def test_unreadable_durable_ledger_reports_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LATTICE_MODEL_LEDGER_PATH", "/nonexistent/bench-ledger.json")
    spent, error = bench.durable_spent_snapshot()
    total, measurement = bench.total_cost_from_snapshots(spent, spent, error=error)
    summary = bench.summarise([], total_cost_usd=total, cost_measurement=measurement)
    assert spent is None
    assert error == "durable model budget ledger unreadable: durable ledger is not a regular file"
    assert summary["total_cost_usd"] == "UNKNOWN"
    assert summary["cost_measurement"]["status"] == "unknown"
    assert summary["cost_measurement"]["delta_nanos"] is None


def test_report_with_new_cost_fields_still_passes_checker(tmp_path: Path) -> None:
    report = _report(
        tmp_path,
        total_cost_usd=5.46,
        total_cost_scope="bench_run",
        authoring_cost_usd=0.4424,
        authoring_cost_scope="per_assembly_part_authoring_subtotal",
        cost_measurement=bench.total_cost_from_snapshots(10, 20)[1],
    )
    assert checker.main(
        [str(report), "--baseline-published", "1", "--baseline-geometry", "1"]
    ) == 0


def test_negative_durable_delta_is_unknown() -> None:
    total, measurement = bench.total_cost_from_snapshots(20, 10)
    assert total == "UNKNOWN"
    assert measurement["status"] == "unknown"
    assert measurement["delta_nanos"] == -10


def test_collision_free_requires_every_pair_measured():
    """Absence of evidence is scoped; evidence is not.

    `make_assembly` measures pairs among the PLACED parts, and its reason string says so
    honestly ("all 1 pairs measured in one frame"). The verdict word does not, and this
    aggregation counted any `verified_correct` as a collision-free assembly.

    Measured on bench-e2, 2026-08-02:
        desk       verified_correct  15/15 pairs   <- genuinely collision-free
        bookshelf  verified_correct  10/15 pairs
        pump       verified_correct   1/78 pairs   <- 1.3% of the assembly
        enclosure  verified_wrong      6/10 pairs
    The headline said "3 collision-free assemblies". One was.

    `verified_wrong` deliberately still counts at any coverage: a collision found in one
    measured pair is a collision whatever went unmeasured. Only the absence claim needs
    full coverage.
    """

    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "bench_assemblies", str(Path(__file__).resolve().parent / "bench_assemblies.py")
    )
    module = importlib.util.module_from_spec(spec)
    saved = sys.argv
    sys.argv = ["bench_assemblies"]
    try:
        spec.loader.exec_module(module)
    finally:
        sys.argv = saved

    def item(name, parts, verdict, measured):
        return {
            "status": "measured",
            "name": name,
            "domain": "d",
            "part_nodes": parts,
            "parts_published": parts,
            "parts_geometry_verified": parts,
            "assembly_verification": verdict,
            "pairs_measured": measured,
            "pairs_possible": parts * (parts - 1) // 2,
        }

    report = module.summarise(
        [
            item("full", 6, "verified_correct", 15),
            item("partial", 6, "verified_correct", 10),
            item("token", 13, "verified_correct", 1),
            item("collided", 5, "verified_wrong", 6),
            # A FULLY measured assembly that DID collide. It must never be counted as
            # collision-free -- without this case, widening the filter to accept any
            # fully-measured verdict passes unnoticed.
            item("collided_full", 4, "verified_wrong", 6),
        ]
    )

    assert report["assemblies_collision_free"] == 1
    assert report["assemblies_verified_correct_any_coverage"] == 3
    assert report["interference_pairs_measured"] == 38
    assert report["interference_pairs_possible"] == 15 + 15 + 78 + 10 + 6


def test_the_report_carries_the_publication_funnel() -> None:
    """The strict count alone hides parts that published truthfully.

    `parts_published` counts only VERIFIED_FOR_STATED_REQUIREMENTS, which is correct and
    must stay that way -- it is the number that cannot be inflated. But a part whose
    geometry is right and whose one unsettleable clause forces PRELIMINARY is not the
    same outcome as a part that was refused, and the report rendered both as zero.

    Measured on `bench-75-20260803-033915`: 26 verified, 16 preliminary, 53 refused
    across 95 parts. The headline said 27% published; 42 of 95 had in fact published
    something honest. On gearbox alone the split was 11 preliminary and 4 refused
    against `parts_published = 0`, and reading that as "publication converts none of it"
    was wrong twice in one session.

    `make_assembly` already emits `publication_status_counts` into every `assembly.json`
    (make_assembly.py:881). The bench's extraction simply never copied it. This is the
    repository's second-most-found defect -- a measurement runs and nobody reads the
    result -- so the fix is to read the number that already exists, not to compute a new
    one.
    """

    results = [
        {
            "status": "measured",
            "name": "gearbox",
            "domain": "power transmission",
            "part_nodes": 15,
            "parts_published": 0,
            "parts_geometry_verified": 14,
            "publication_status_counts": {"preliminary": 11, "missing": 4},
        },
        {
            "status": "measured",
            "name": "quadcopter",
            "domain": "robotics",
            "part_nodes": 13,
            "parts_published": 11,
            "parts_geometry_verified": 13,
            "publication_status_counts": {
                "verified_for_stated_requirements": 11,
                "preliminary": 2,
            },
        },
    ]

    report = bench.summarise(results)

    counts = report["publication_status_counts"]
    assert counts["preliminary"] == 13
    assert counts["verified_for_stated_requirements"] == 11
    assert counts["missing"] == 4
    # The strict count is untouched by the addition. A change that surfaced the funnel
    # AND moved this number would be the silent weakening this file exists to catch.
    assert report["parts_published"] == 11


def test_the_funnel_accounts_for_every_part() -> None:
    """Every part lands in exactly one bucket, so the funnel cannot quietly lose one."""

    results = [
        {
            "status": "measured",
            "name": "desk",
            "domain": "furniture",
            "part_nodes": 6,
            "parts_published": 1,
            "parts_geometry_verified": 6,
            "publication_status_counts": {
                "verified_for_stated_requirements": 1,
                "preliminary": 2,
                "missing": 3,
            },
        }
    ]

    report = bench.summarise(results)

    assert sum(report["publication_status_counts"].values()) == report["parts_total"]


def test_a_design_that_reports_no_statuses_does_not_break_the_funnel() -> None:
    """A design lost before authoring has no statuses at all.

    It must contribute nothing rather than raising, because that is exactly the case the
    funnel exists to distinguish from a design whose parts were refused.
    """

    results = [
        {
            "status": "measured",
            "name": "bookshelf",
            "domain": "furniture",
            "part_nodes": 6,
            "parts_published": 0,
            "parts_geometry_verified": 0,
        }
    ]

    report = bench.summarise(results)

    assert report["publication_status_counts"] == {}
    assert report["parts_published"] == 0


_REAL_SUMMARY = ROOT / "scripts" / "fixtures" / "gearbox_assembly_summary.json"


def test_the_extraction_reads_a_real_assembly_summary() -> None:
    """Drive the projection with the file production wrote, not a dict written here.

    The three funnel tests above call `summarise` with hand-built rows, so deleting the
    line that copies `publication_status_counts` out of the payload left all of them
    green. Measured 2026-08-03 by mutation. A test that constructs the producer's output
    cannot detect the producer breaking; this one reads
    `gearbox/<run>/assembly.json` from bench-75 verbatim.
    """

    payload = json.loads(_REAL_SUMMARY.read_text())

    row = bench.result_from_payload(
        payload, name="gearbox", domain="power transmission", seconds=877.0
    )

    assert row["publication_status_counts"] == {"missing": 4, "preliminary": 11}
    assert row["part_nodes"] == 15
    assert row["parts_published"] == 0
    assert row["parts_geometry_verified"] == 14
    assert row["status"] == "measured"


def test_the_fixture_is_the_case_the_funnel_exists_for() -> None:
    """Guard the fixture. Without preliminaries it stops testing the distinction."""

    payload = json.loads(_REAL_SUMMARY.read_text())

    counts = payload["publication_status_counts"]
    assert counts.get("preliminary", 0) > 0
    assert payload["parts_published"] == 0
    # The whole point: eleven parts published truthfully and the strict count says zero.
    assert counts["preliminary"] > payload["parts_published"]


def test_the_real_row_aggregates_into_the_report() -> None:
    """End to end on real data: payload -> row -> report, no hand-built dict anywhere."""

    payload = json.loads(_REAL_SUMMARY.read_text())
    row = bench.result_from_payload(
        payload, name="gearbox", domain="power transmission", seconds=877.0
    )

    report = bench.summarise([row])

    assert report["publication_status_counts"] == {"missing": 4, "preliminary": 11}
    assert report["parts_published"] == 0
    assert report["parts_total"] == 15
