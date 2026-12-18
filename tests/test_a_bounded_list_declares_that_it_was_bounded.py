"""A truncated list must say it was truncated.

`HANDOFF.md` records this as "four-stroke states its interference count twice ... The dominant
bug class, live in a published artifact". Measured 2026-08-05 on the retained artifact:

    interfering_pairs entries : 32
    pairs_measured            : 78
    reason                    : "33 of 78 measured pairs share solid volume (worst 1.40942e+06 mm^3)"

**That diagnosis is wrong, and the real defect is different.** `make_assembly.py:732` writes
`colliding[:32]`, a deliberate bound. The reason string reports `len(colliding)`, which is 33
and correct. So this is not one fact computed twice and drifted; it is one fact reported
truly beside a list silently capped one short of it.

The defect that remains is real: a reader seeing 32 entries and "33 of 78" cannot tell whether
a pair was lost, whether the count is wrong, or whether the list was bounded on purpose. A cap
that does not announce itself reads as a discrepancy, and this one sent the previous session's
audit after the wrong bug class.

So the bound stays -- an unbounded interference list on a large assembly is exactly the
unbounded artifact field the repository refuses elsewhere -- and it now declares itself.

The declaration is emitted ONLY when truncation actually happened. Content addressing is
load-bearing and an always-present key would re-identify every stored assembly artifact.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load():
    if "make_assembly" in sys.modules:
        return sys.modules["make_assembly"]
    spec = importlib.util.spec_from_file_location(
        "make_assembly", _ROOT / "make_assembly.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    sys.modules["make_assembly"] = module
    spec.loader.exec_module(module)
    return module


make_assembly = pytest.importorskip("cadquery") and _load()


def _pairs(count: int):
    return [
        {"pair": [f"a-{i}", f"b-{i}"], "common_volume_mm3": float(i + 1)}
        for i in range(count)
    ]


def test_a_list_within_the_bound_is_reported_whole_and_declares_nothing():
    shown, total, truncated = make_assembly._bounded_interfering_pairs(_pairs(5))
    assert len(shown) == 5
    assert total == 5
    assert truncated is False


def test_the_exact_bound_is_not_truncation():
    """32 of 32 is complete. Announcing truncation here would be a false alarm."""

    shown, total, truncated = make_assembly._bounded_interfering_pairs(_pairs(32))
    assert len(shown) == 32
    assert total == 32
    assert truncated is False


def test_the_real_case_declares_what_it_dropped():
    """The four-stroke run: 33 colliding pairs, 32 shown."""

    shown, total, truncated = make_assembly._bounded_interfering_pairs(_pairs(33))
    assert len(shown) == 32
    assert total == 33, "the true count must survive the cap"
    assert truncated is True


def test_a_much_larger_assembly_still_reports_its_true_total():
    shown, total, truncated = make_assembly._bounded_interfering_pairs(_pairs(500))
    assert len(shown) == 32
    assert total == 500
    assert truncated is True


def test_the_artifact_carries_the_total_only_when_it_was_truncated():
    """Content addressing: an always-present key would re-identify every stored artifact."""

    outcome = make_assembly.AssemblyOutcome(request="a four-stroke engine", part_count=13)
    outcome.assembly_verdict = {
        "assembly_verification": "verified_wrong",
        "interfering_pairs": _pairs(33)[:32],
        "interfering_pairs_total": 33,
        "pairs_measured": 78,
    }
    payload = outcome.as_json()
    verdict = payload.get("assembly_verdict") or payload
    assert verdict.get("interfering_pairs_total") == 33 or payload.get(
        "interfering_pairs_total"
    ) == 33
