"""The hard wall gate must read the completed measurement, not the coarse sample.

WHY THIS FILE EXISTS
Two facts in one `cad-result.json` both mean "minimum wall", and they are produced
differently:

    facts.min_wall_mm_est
        `_estimate_min_wall` (driver.py:54). Thin probe boxes on a 12x12 axis-aligned
        grid; the shortest connected solid run. A sample.

    facts.measured_geometry.facts.scalar_measurements.minimum_wall_thickness_mm
        `measure_wall_thickness_summary` (step_measurements.py:2630). Face-pair probes,
        with `wall_thickness_evidence_complete` stating whether the scope was covered.
        A measurement.

`engine.py:857` assigns the SAMPLE to `measured_facts["minimum_wall_mm"]`, and that is
what the hard `design-intent-<process>-min-wall` rule compares against the process
baseline (checker.py:138). The measurement sits in the same object and is not consulted.

Measured 2026-08-03 over the 544 retained cad-results: on 416 the measurement is present
AND its evidence is complete, and the gate used the sample anyway. Against those 416 the
recorded sample read materially low on 98 and materially high on 64. Both directions are
wrong verdicts on a hard rule -- a false refusal on one side, an accepted thin wall on
the other.

The fixtures are real retained records, and the complete one deliberately carries its
PRE-FIX sample of 0.9938 against a measured 7.5. That value has since been corrected in
the estimator, and the fixture keeps it on purpose: the gate must prefer a completed
measurement over a sample no matter how good the sampler currently is. A fixture
refreshed to today's sample would stop testing the preference and start testing the
sampler.

Where the evidence is NOT complete -- 119 of the retained records, scope
`incomplete_automatic_face_centers` -- there is no measurement to prefer, and the sample
is the only fact available. The gate must keep using it rather than going blind.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from generation_loop.engine import _minimum_wall_fact

_FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def _facts(name: str) -> dict:
    return json.loads((_FIXTURES / f"{name}_wall_evidence_cad_result.json").read_text())["facts"]


def test_the_fixtures_are_the_real_disagreement() -> None:
    """Guard both fixtures. If they stop disagreeing, the tests below prove nothing."""

    complete = _facts("complete")
    measured = complete["measured_geometry"]["facts"]
    assert measured["wall_thickness_evidence_complete"] is True
    assert measured["scalar_measurements"]["minimum_wall_thickness_mm"] == 7.5
    assert complete["min_wall_mm_est"] == pytest.approx(0.9938, abs=1e-4)

    incomplete = _facts("incomplete")
    incomplete_measured = incomplete["measured_geometry"]["facts"]
    assert incomplete_measured["wall_thickness_evidence_complete"] is False
    assert "minimum_wall_thickness_mm" not in incomplete_measured["scalar_measurements"]
    assert incomplete["min_wall_mm_est"] == pytest.approx(13.584, abs=1e-3)


def test_a_completed_measurement_wins_over_the_sample() -> None:
    """The reproduction, on the Shaft Journal Bearing that exhausted its repair budget.

    Its wall is 7.5 mm by construction: a 35 mm ring with a 20 mm bore. The measurement
    says 7.5. The gate refused it three times on the sample.
    """

    assert _minimum_wall_fact(_facts("complete")) == 7.5


def test_the_sample_is_used_when_the_measurement_is_incomplete() -> None:
    """No measurement to prefer, so the sample is the only fact there is.

    119 of the 544 retained records are in this state. Dropping the sample here would
    turn a coarse answer into no answer, and `checker.py:130` would skip the hard rule
    entirely.
    """

    assert _minimum_wall_fact(_facts("incomplete")) == pytest.approx(13.584, abs=1e-3)


def test_an_incomplete_measurement_is_not_preferred_even_when_present() -> None:
    """Presence is not sufficient. `wall_thickness_evidence_complete` is the authority.

    A minimum taken over a scope that was not covered is a minimum of what happened to be
    probed, which is exactly the failure mode the sample already has.
    """

    facts = _facts("complete")
    measured = facts["measured_geometry"]["facts"]
    measured["wall_thickness_evidence_complete"] = False

    assert _minimum_wall_fact(facts) == pytest.approx(0.9938, abs=1e-4)


def test_neither_fact_present_is_not_an_invented_number() -> None:
    """8 retained records carry no wall fact at all. That must stay absent, not become 0.

    A zero here would fail every process baseline; any other invented value would pass
    one. `checker.py:130` skips the rule when the fact is missing, which is the honest
    outcome.
    """

    assert _minimum_wall_fact({}) is None
