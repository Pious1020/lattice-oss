"""A field called `total_cost_usd` that is not the total, and five runs claiming $0.0000.

Measured 2026-08-07 across the 38 retained runs that carry parts, comparing the record's own
figure against the router's receipt ledger `model-calls-v1.jsonl` in the same directory:

    sum of `total_cost_usd` over all runs      $33.93
    sum of the ledger over the same runs       $27.35   817 calls, none attributed to a part

    run 191717   record $0.0000   ledger $0.7256
    run 193814   record $0.0000   ledger $0.4778
    run 223832   record $0.0000   ledger $0.2149
    run 225552   record $0.0000   ledger $0.2906
    run 233816   record $0.0000   ledger $0.2188

Five runs report **$0.0000 total** having demonstrably spent money.

The cause is not arithmetic. `make_assembly.py` builds the field as

    "total_cost_usd": round(sum(p.cost_usd for p in self.parts), 4)

and a part's `cost_usd` is summed from receipts priced against THAT PART. Planning,
allocation and placement are run-level calls attributed to no part, so they are absent by
construction -- 817 of them across the corpus, and the ledger tallies them at $27.35 against
the $33.93 the records claim. The figure is roughly 55% of what was actually spent.

THE NUMBER IS NOT WRONG. THE NAME IS. `sum(p.cost_usd)` is exactly the per-part cost and is
useful; calling it the total asserts a completeness it does not have, and a reader auditing a
run that says $0.0000 concludes nothing was spent.

This is the same defect as the axial position a derived pose assumed: a value presented as
complete when part of it was never included, with nothing in the record saying so. The fix
there was to state the assumption rather than invent a number, and it is the fix here.

It deliberately does NOT change the figure or rename the field. Renaming breaks every reader
of a persisted artifact, and folding in the run-level spend needs the ledger path threaded
into `AssemblyOutcome`, which does not carry it. Stating the scope is honest, is small, and
leaves the number every existing reader already parses exactly where it was.
"""

from __future__ import annotations

import make_assembly


def _record(costs: list[float]) -> dict:
    outcome = make_assembly.AssemblyOutcome(request="a four-slot geneva mechanism indexer")
    outcome.parts = [
        make_assembly.PartOutcome(key=f"p{i}", name=f"P{i}", brief="a part", cost_usd=c)
        for i, c in enumerate(costs)
    ]
    return outcome.as_json()


def test_the_record_says_what_the_total_covers():
    """The defect: five runs reported $0.0000 having spent real money."""

    record = _record([0.4, 0.6])

    assert record.get("total_cost_usd_scope") is not None, sorted(record)


def test_the_scope_names_what_is_excluded():
    """"Partial" without naming the missing spend is no more auditable than silence."""

    text = str(_record([0.4])["total_cost_usd_scope"]).lower()

    assert "planning" in text
    assert "placement" in text


def test_a_zero_cost_run_still_states_the_scope():
    """This is the case that misleads. A run spending nothing per part still ran a planner."""

    record = _record([0.0])

    assert record["total_cost_usd"] == 0.0
    assert record.get("total_cost_usd_scope") is not None


def test_the_figure_itself_is_unchanged():
    """Every existing reader parses this number; the fix states scope, it does not move it."""

    assert _record([0.4, 0.6])["total_cost_usd"] == 1.0


def test_a_run_with_no_parts_is_not_an_error():
    """This builds a durable record; raising would cost the record it describes."""

    assert _record([])["total_cost_usd"] == 0.0
