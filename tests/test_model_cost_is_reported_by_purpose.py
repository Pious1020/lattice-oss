"""Spend must be visible under the name of the thing that spent it.

Measured 2026-08-05 across the three authorised variance runs. Every `ModelUsage` record
carries a `purpose`, so the lanes separate exactly:

    vision_inspection         33 calls   $0.4288
    generated_cad_authoring   33 calls   $0.3658
                                         -------
                                         $0.7947

`make_assembly` sums `model_usage` into `PartOutcome.cost_usd` without reading `purpose`, so
`total_cost_usd` is the mixture. The bench then carries that value across into a field named
`authoring_cost_usd`, scope `per_assembly_part_authoring_subtotal`. Its three run values --
0.2477 + 0.2290 + 0.3180 -- sum to exactly 0.7947, which is BOTH purposes.

So the vision spend is not missing from the bench output. It is present under a name saying
it is authoring, which is worse than absent: a reader who wants to know what vision cost
finds a number that looks like it answers a different question.

That matters beyond tidiness. Vision calls never pass through `Router.call` -- they are built
by `build_vision_model` as a raw provider client and invoked directly -- so they make no
budget reservation and `LATTICE_MAX_RUN_COST_USD` does not govern them. Making the cap govern
them is a change to the provider seam every part's verification depends on, and is not done
here. Making the number honest is, and it is additive: `total_cost_usd` keeps its meaning and
its value, so no existing consumer moves.

The key is emitted only when purposes were actually recorded. Content addressing is
load-bearing and an always-present field would re-identify every stored assembly artifact.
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


def _part(name: str, cost: float, by_purpose: dict[str, float] | None = None):
    part = make_assembly.PartOutcome(key=name, name=name, brief="")
    part.cost_usd = cost
    if by_purpose is not None:
        part.cost_by_purpose = dict(by_purpose)
    return part


def test_a_run_with_no_recorded_purposes_carries_no_split():
    outcome = make_assembly.AssemblyOutcome(request="a desk", part_count=1)
    outcome.parts = [_part("top", 0.10)]
    assert "model_cost_usd_by_purpose" not in outcome.as_json()


def test_the_split_names_each_lane():
    outcome = make_assembly.AssemblyOutcome(request="a gearbox", part_count=2)
    outcome.parts = [
        _part("shaft", 0.30, {"generated_cad_authoring": 0.20, "vision_inspection": 0.10}),
        _part("gear", 0.20, {"generated_cad_authoring": 0.05, "vision_inspection": 0.15}),
    ]
    split = outcome.as_json()["model_cost_usd_by_purpose"]
    assert split["generated_cad_authoring"] == pytest.approx(0.25, abs=1e-9)
    assert split["vision_inspection"] == pytest.approx(0.25, abs=1e-9)


def test_the_split_sums_to_the_total_it_came_from():
    """If these ever disagree the reader has two numbers for one fact, which is the
    defect this repository has found most often."""

    outcome = make_assembly.AssemblyOutcome(request="a gearbox", part_count=2)
    outcome.parts = [
        _part("shaft", 0.30, {"generated_cad_authoring": 0.20, "vision_inspection": 0.10}),
        _part("gear", 0.20, {"generated_cad_authoring": 0.05, "vision_inspection": 0.15}),
    ]
    payload = outcome.as_json()
    assert sum(payload["model_cost_usd_by_purpose"].values()) == pytest.approx(
        payload["total_cost_usd"], abs=1e-4
    )


def test_the_existing_total_is_unchanged():
    """Additive only. `total_cost_usd` keeps its meaning and its value so that no
    existing consumer of the bench output moves."""

    outcome = make_assembly.AssemblyOutcome(request="a gearbox", part_count=1)
    outcome.parts = [_part("shaft", 0.30, {"vision_inspection": 0.30})]
    assert outcome.as_json()["total_cost_usd"] == pytest.approx(0.30, abs=1e-4)


def test_the_split_is_computed_from_real_usage_records():
    """Exercises the POPULATION, not just the aggregation.

    The first version of this file set `cost_by_purpose` directly on the outcome, so
    mutating the code that builds it from `model_usage` left every test passing. This
    calls that code.
    """

    usage = [
        {"purpose": "generated_cad_authoring", "usd": 0.0087089, "model_id": "a"},
        {"purpose": "vision_inspection", "usd": 0.0147688, "model_id": "b"},
        {"purpose": "vision_inspection", "usd": 0.0100000, "model_id": "b"},
    ]
    split = make_assembly._model_cost_by_purpose(usage)
    assert split["generated_cad_authoring"] == pytest.approx(0.0087089, abs=1e-9)
    assert split["vision_inspection"] == pytest.approx(0.0247688, abs=1e-9)


def test_a_record_without_a_purpose_is_omitted_rather_than_bucketed():
    """Inventing a bucket would file spend under a lane that did not incur it."""

    split = make_assembly._model_cost_by_purpose([{"usd": 0.5}, {"purpose": "  ", "usd": 0.5}])
    assert split == {}


def test_a_boolean_is_not_an_amount():
    """`True == 1` in Python; a flag must never become half a dollar."""

    assert make_assembly._model_cost_by_purpose([{"purpose": "vision_inspection", "usd": True}]) == {}
