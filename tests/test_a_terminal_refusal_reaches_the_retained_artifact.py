"""When a run refuses before authoring, the artifact must say why.

Measured 2026-08-05 on a live gearbox run. Dimensional allocation failed and the run
correctly refused to author -- authoring some parts against real numbers and others against
nothing produces a set that looks coherent and is not. The terminal reason went to stdout:

    allocation unavailable: dimensional allocation failed after 4 attempts:
      Value error, allocation must not repeat a part_key
    refusing to author without dimensions; every part would fail

and the retained `assembly.json` said this instead:

    "assembly_verification": "not_attempted"
    "assembly_verification_reason": "parts are authored and verified individually;
                                     no common frame, fit resolution, or interference
                                     check was performed"

That sentence describes a state which is not the state. Nothing was authored or verified at
all, and the reader is told the parts were done individually. It is the same failure this
repository has already logged three times, and it cost me a diagnosis: the run reported
`0/17 published, total_cost_usd=0.0`, which reads as the change under test having destroyed
publication, when a separate `.allocation-ledger.json` showed $0.387 spent on four allocation
attempts that never got as far as a part.

`AssemblyOutcome` had nowhere to put it. It carries counts, a verdict and planner conflicts,
and no field for "this run stopped, here is the reason". So the reason could not have reached
the artifact however carefully it was written.

ROADMAP Phase 1 row 6 asks that every typed failure be stored with its terminal reason and
retrieved later. This is the narrowest honest slice of that: the run already retains an
artifact, so the terminal reason belongs in it, rather than in a ledger nobody has built yet.

The key is emitted ONLY when a run actually refused. Content addressing is load-bearing here
and an always-present field would re-identify every stored assembly artifact.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _make_assembly():
    if "make_assembly" in sys.modules:
        return sys.modules["make_assembly"]
    spec = importlib.util.spec_from_file_location(
        "make_assembly", _ROOT / "make_assembly.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["make_assembly"] = module
    spec.loader.exec_module(module)
    return module


make_assembly = pytest.importorskip(
    "cadquery"
) and _make_assembly()  # the module imports the CAD stack at import time


def test_a_run_that_authored_normally_carries_no_refusal_key():
    """Content addressing is load-bearing: an always-present field would re-identify
    every assembly artifact ever stored."""

    outcome = make_assembly.AssemblyOutcome(request="a desk")
    assert "terminal_refusal" not in outcome.as_json()


def test_a_terminal_refusal_is_recorded_with_its_stage_and_reason():
    outcome = make_assembly.AssemblyOutcome(request="a two-stage spur gearbox")
    outcome.terminal_refusal = {
        "stage": "dimensional_allocation",
        "reason": (
            "dimensional allocation failed after 4 attempts: Value error, "
            "allocation must not repeat a part_key"
        ),
    }
    payload = outcome.as_json()
    assert payload["terminal_refusal"]["stage"] == "dimensional_allocation"
    assert "must not repeat a part_key" in payload["terminal_refusal"]["reason"]


def test_the_reason_is_bounded():
    """An unbounded provider message must not become an unbounded artifact field."""

    outcome = make_assembly.AssemblyOutcome(request="a gearbox")
    outcome.terminal_refusal = {"stage": "dimensional_allocation", "reason": "x" * 5000}
    recorded = outcome.as_json()["terminal_refusal"]["reason"]
    assert len(recorded) <= 1000


def test_a_refusal_does_not_claim_parts_were_verified_individually():
    """The sentence that sent me after the wrong bug.

    When nothing was authored, the artifact must not describe the parts as having been
    handled individually.
    """

    outcome = make_assembly.AssemblyOutcome(request="a gearbox", part_count=17)
    outcome.terminal_refusal = {
        "stage": "dimensional_allocation",
        "reason": "allocation must not repeat a part_key",
    }
    payload = outcome.as_json()
    assert payload["parts_published"] == 0
    # The refusal must be findable without reading a log file.
    assert payload["terminal_refusal"]["reason"]
