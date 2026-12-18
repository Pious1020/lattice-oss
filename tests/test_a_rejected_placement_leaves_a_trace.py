"""The system discards the only evidence that would settle whether to redraw.

Measured 2026-08-07 across all 18 retained runs carrying a retry record. Eight of them ended
with their overlap count unchanged after exactly one retry:

    geneva 20260806-215409   27 -> 27      geneva 20260806-201147   27 -> 27
    geneva 20260806-193814   20 -> 20      geneva 20260806-191717   27 -> 27
    geneva 20260806-184751   27 -> 27      geneva 20260806-173652   17 -> 17
    geneva 20260807-050640   25 -> 25      enclosure                16 -> 16

`_MAX_PLACEMENT_ATTEMPTS` is 12, so the bound is not what stopped them. The loop returns on
the first draw that fails to beat the verdict in hand, which is a deliberate cost policy --
`test_the_loop_stops_as_soon_as_an_attempt_stops_improving` pins it with the stated reason
"rather than spending the budget".

WHETHER THAT POLICY IS RIGHT CANNOT BE ANSWERED FROM THE RUNS ON DISK, and the reason is
structural rather than accidental. Under a stop-on-first-loss rule a losing draw always ends
the run, so "a loss followed by a win" is not merely absent from the eighteen records -- it
is unobservable by construction. Every multi-attempt run in the corpus is therefore a pure
improving streak, including one that improved four times consecutively, which says the loop
keeps paying while it wins but says nothing about what a second draw after a loss would do.

Worse, the rejected draw's own measurement is thrown away. It is compared in memory and only
the surviving verdict is written, so a run recording 27 -> 27 cannot tell a reader whether
the discarded attempt missed by one pair or by two hundred. A near miss and a catastrophe
leave identical artifacts.

Recording it costs nothing, changes no behaviour, and makes the question answerable from the
next runs instead of from an argument. That is the honest way out of a circle where the
policy change needs evidence the policy itself prevents anyone from collecting.
"""

from __future__ import annotations

import make_assembly


def _run(monkeypatch, overlap_sequence):
    calls = {"n": 0}

    def _fake_verify(request, outcomes, interfaces, model=None, feedback=""):
        index = min(calls["n"], len(overlap_sequence) - 1)
        count = overlap_sequence[index]
        calls["n"] += 1
        return {
            "assembly_verification": "verified_wrong",
            "applied_poses": {},
            "interfering_pairs": [
                {"pair": [f"a{i}", f"b{i}"], "common_volume_mm3": 10.0}
                for i in range(count)
            ],
        }

    monkeypatch.setattr(make_assembly, "verify_assembly", _fake_verify)
    return make_assembly._placed_and_measured("x", [], [], model=object())


def test_a_rejected_draw_records_what_it_measured(monkeypatch):
    """The defect: 27 -> 27 could not be told from a near miss or a catastrophe."""

    verdict = _run(monkeypatch, [27, 28])

    assert verdict["placement_rejected_overlaps"] == 28


def test_a_near_miss_and_a_catastrophe_are_distinguishable(monkeypatch):
    """Which is the entire point of recording it."""

    near = _run(monkeypatch, [27, 28])
    far = _run(monkeypatch, [27, 400])

    assert near["placement_rejected_overlaps"] != far["placement_rejected_overlaps"]


def test_the_surviving_verdict_is_still_the_better_one(monkeypatch):
    """Recording the loser must not adopt it."""

    verdict = _run(monkeypatch, [27, 400])

    assert make_assembly._overlap_count(verdict) == 27


def test_an_improving_run_records_no_rejection(monkeypatch):
    """A field that appears when nothing was rejected would be a false statement."""

    verdict = _run(monkeypatch, [30, 10, 10])

    assert verdict.get("placement_rejected_overlaps") == 10
    assert make_assembly._overlap_count(verdict) == 10
