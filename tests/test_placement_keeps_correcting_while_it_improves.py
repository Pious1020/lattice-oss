"""Re-placement stops at one retry, and the reason it stops does not apply here.

Measured 2026-08-06 on the V8 that first reached an assembly verdict:

    placement_overlaps_before_retry   346
    interfering pairs after retry      26

One re-placement carrying measured interference removed 92% of the overlaps. That is
not a marginal correction, and the loop then stopped because
`_MAX_PLACEMENT_ATTEMPTS` is 2.

THE BOUND'S STATED REASON IS AN ALTERNATIVE THAT IS NOT WIRED HERE:

    Bounded at two attempts. This is a model proposing poses, not a solver converging on
    them -- `assembly_graph/mates.py:98-131 solve_assembly` is the real answer and is
    wired on the controller path, not here.

That is true and it argues for a solver, not for the number 2. `solve_assembly` derives
poses by chaining transforms through a mate graph, and it requires `Mate` objects naming
geometric interface FRAMES on each component. This path has decomposition interfaces --
a name, two part keys and a relationship word -- and no frames at all, so the solver
cannot be called until parts publish where they mate. Until then the bound is justified
by something unavailable.

WHY RAISING IT IS SAFE RATHER THAN HOPEFUL. The loop is monotone: it adopts a retry only
when `_overlap_count` strictly decreases, keeps the verdict already measured when a retry
raises, and treats `not_attempted` as infinitely worse than any real measurement. So an
extra attempt cannot make the reported verdict worse. It can only cost a placement call
and an interference sweep.

What it CANNOT claim is that attempt three helps. 346 -> 26 is one data point on one
assembly. This raises a bound whose only justification was a solver that is not here, and
leaves the measurement to the next run.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import make_assembly  # noqa: E402
from make_assembly import _overlap_count  # noqa: E402


def _verdict(overlaps: int | None, *, status: str = "verified_wrong") -> dict:
    body: dict = {"assembly_verification": status}
    if overlaps is not None:
        body["interfering_pairs"] = [
            {"pair": [f"cmp-a{index}", f"cmp-b{index}"]} for index in range(overlaps)
        ]
    return body


def test_the_loop_allows_more_than_one_correction():
    """The measured retry removed 92% of overlaps; one is not obviously enough."""

    assert make_assembly._MAX_PLACEMENT_ATTEMPTS > 2


def test_a_retry_that_improves_is_adopted():
    assert _overlap_count(_verdict(26)) < _overlap_count(_verdict(346))


def test_a_retry_that_regresses_is_not_adopted():
    """The verdict already measured must survive a worse attempt."""

    assert _overlap_count(_verdict(400)) > _overlap_count(_verdict(26))


def test_a_verdict_that_measured_nothing_never_beats_one_that_did():
    """`not_attempted` is the absence of a measurement, not a good result."""

    measured = _overlap_count(_verdict(346))
    unmeasured = _overlap_count(_verdict(None, status="not_attempted"))

    assert unmeasured > measured


def test_a_clean_assembly_is_the_best_possible_count():
    assert _overlap_count(_verdict(None, status="verified_correct")) == 0


@pytest.mark.parametrize("overlaps", [0, 1, 26, 346])
def test_the_count_reads_the_total_when_the_list_is_bounded(overlaps):
    """`interfering_pairs` is truncated for the artifact, so the total wins when present.

    Counting the truncated list would make a worse assembly look equal to a better one
    as soon as both exceed the cap, which is how a regression gets adopted.
    """

    verdict = _verdict(3)
    verdict["interfering_pairs_total"] = overlaps

    assert _overlap_count(verdict) == overlaps


# --- the attempt accounting must survive more than one retry -------------------


class _Placer:
    """Returns a scripted sequence of verdicts, one per verify_assembly call."""

    def __init__(self, counts):
        self.counts = list(counts)
        self.calls = 0

    def __call__(self, request, outcomes, interfaces, *, model=None, feedback=""):
        index = min(self.calls, len(self.counts) - 1)
        self.calls += 1
        return _verdict(self.counts[index])


def _run(monkeypatch, counts):
    placer = _Placer(counts)
    monkeypatch.setattr(make_assembly, "verify_assembly", placer)
    verdict = make_assembly._placed_and_measured(
        "a request", [], [], model=object()
    )
    return placer, verdict


def test_the_reported_attempt_count_is_the_number_actually_run(monkeypatch):
    """A hardcoded 2 was true only while the bound was 2.

    Measured: the block emitted `"placement_attempts": 2` literally, so raising the bound
    would have made every artifact report two attempts however many ran. That is a message
    describing a state which is not the state, in the block whose own comment says to log
    the branch actually taken.
    """

    placer, verdict = _run(monkeypatch, [346, 120, 40, 26])

    assert verdict["placement_attempts"] == placer.calls
    assert placer.calls > 2


def test_the_recorded_starting_overlap_is_the_first_measurement(monkeypatch):
    """`placement_overlaps_before_retry` answers 'what did re-placing buy'.

    Overwriting it each pass would report the LAST attempt's starting point, which makes a
    large total improvement read as a small one.
    """

    _, verdict = _run(monkeypatch, [346, 120, 40, 26])

    assert verdict["placement_overlaps_before_retry"] == 346


def test_the_loop_stops_as_soon_as_an_attempt_stops_improving(monkeypatch):
    """A retry that does not improve ends the loop rather than spending the budget."""

    placer, verdict = _run(monkeypatch, [346, 346, 346, 346])

    assert placer.calls == 2
    assert _overlap_count(verdict) == 346


def test_a_clean_placement_never_retries(monkeypatch):
    placer = _Placer([0])
    monkeypatch.setattr(
        make_assembly,
        "verify_assembly",
        lambda *a, **k: _verdict(None, status="verified_correct"),
    )
    verdict = make_assembly._placed_and_measured(
        "a request", [], [], model=object()
    )

    assert "placement_attempts" not in verdict
