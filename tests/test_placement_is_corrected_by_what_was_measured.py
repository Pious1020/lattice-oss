"""A measured overlap must reach the placer that caused it.

Measured 2026-08-05 on `asm3-20260805/*/assembly.json`, a bolted flange joint built on current
code:

    parts 8, geometry verified 8, published 4, parts with an assumed axis 1
    planned interfaces 6, pairs measured 28
    verified_wrong, 14 of 28 share solid volume, worst 11309.7 mm^3
    of those 14 overlaps, 3 are on a PLANNED interface and 11 are UNPLANNED

Eleven pairs that were never meant to touch are passing through each other, while only one axis
in the whole assembly is assumed. Dimensions are not the problem. Placement is.

    N=2, all dimensions stated      0/2 assumed   verified_correct   1 pair
    N=2, envelope only              1/2 assumed   verified_correct   1 pair
    N=8, bolted flange              1/8 assumed   verified_wrong     14 of 28

WHY THIS IS THE CHEAP FIX AND NOT A NEW SOLVER
----------------------------------------------
`make_assembly` measures the overlaps exactly -- `interference.py:280-301` unions BREP common
volumes from hash-frozen STEP bodies -- and then stops. There is no assembly-level repair: the
verdict is written to the artifact and the run returns.

The part lane already solves this shape. Vision renders, inspects, and feeds the defect back to
the author until the views confirm it. Placement measures and never feeds back.

`place_parts` ALREADY has the retry idiom this needs. On a schema or coverage error it appends

    REJECTED -- fix exactly this: {error}

to the prompt and asks again (`spatial_placement.py:379-398`). Measured interference is the same
kind of evidence, and re-placing costs no CAD: the parts are already authored and only their
poses change.

This does not replace deriving poses from mates. `solve_assembly` exists
(`assembly_graph/mates.py:98-131`) and is live on the controller path, and wiring it here is
separate, larger work. This closes the loop that is already half-built.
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
    spec = importlib.util.spec_from_file_location("make_assembly", _ROOT / "make_assembly.py")
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    sys.modules["make_assembly"] = module
    spec.loader.exec_module(module)
    return module


make_assembly = pytest.importorskip("cadquery") and _load()

_OVERLAPS = [
    {"pair": ["node-a", "node-b"], "common_volume_mm3": 11309.7},
    {"pair": ["node-c", "node-d"], "common_volume_mm3": 42.5},
]


def test_the_feedback_names_the_pairs_that_overlapped() -> None:
    """A placer cannot fix what it is not told."""

    text = make_assembly._placement_feedback(_OVERLAPS)
    assert "node-a" in text and "node-b" in text, f"the overlapping pair is not named: {text!r}"
    assert "node-c" in text and "node-d" in text


def test_the_feedback_carries_the_measured_volume() -> None:
    """The magnitude is the difference between a graze and a part buried in another."""

    text = make_assembly._placement_feedback(_OVERLAPS)
    assert "11309.7" in text or "11309.70" in text, (
        f"the measured common volume is absent, so the placer cannot tell a 42 mm^3 graze from "
        f"an 11309.7 mm^3 burial: {text!r}"
    )


def test_no_overlap_produces_no_feedback() -> None:
    """THE NARROWNESS GUARD. Correct placement must not be told to change."""

    assert make_assembly._placement_feedback([]) == ""


def test_the_feedback_is_bounded() -> None:
    """A large assembly can interfere in hundreds of pairs. An unbounded prompt appendix is an
    unbounded artifact, and this repository caps such lists elsewhere for that reason."""

    many = [
        {"pair": [f"node-{index}", f"node-{index + 1}"], "common_volume_mm3": float(index)}
        for index in range(500)
    ]
    text = make_assembly._placement_feedback(many)
    assert len(text) <= 4000, f"feedback grew to {len(text)} characters"
    assert "500" in text or "more" in text.lower(), (
        "a truncated list must say it was truncated; a cap that does not announce itself reads "
        "as a discrepancy"
    )


def test_the_worst_overlap_survives_truncation() -> None:
    """If only some pairs fit, they must be the ones that matter most."""

    many = [
        {"pair": [f"node-{index}", f"node-{index + 1}"], "common_volume_mm3": float(index)}
        for index in range(500)
    ]
    text = make_assembly._placement_feedback(many)
    assert "499" in text, "the largest overlap was dropped in favour of trivial ones"


def test_the_placer_receives_the_feedback() -> None:
    """THE WIRING. A helper that nothing passes to the model changes nothing.

    Drives the real `place_parts` with a model that records the prompt it was given.
    """

    from design_planner.spatial_placement import place_parts

    seen: list[str] = []

    class _Model:
        structured_output_version = 1

        def complete_structured(
            self, prompt: str, schema: dict, max_tokens: int = 32_768
        ) -> str:
            seen.append(prompt)
            return (
                '{"placements": [{"part_key": "node-a", "part_name": "A", '
                '"translation_mm": [0,0,0], "datum": "part_min_corner", '
                '"basis": "assumed", "derivation": "fixture"}], '
                '"initially_installed": ["node-a"], "assembly_order": ["node-a"]}'
            )

    place_parts(
        _Model(),
        "a bolted flange joint",
        [{"key": "node-a", "name": "A", "size": (10.0, 10.0, 10.0)}],
        (),
        feedback="MEASURED INTERFERENCE: node-a and node-b share 11309.7 mm^3",
    )

    assert seen, "the model was never called"
    assert "11309.7" in seen[0], (
        "the measured interference never reached the placement prompt, so the placer is asked "
        f"the identical question that produced the overlap: {seen[0][-300:]!r}"
    )


def _verdict(kind: str, overlaps: int = 0):
    return {
        "assembly_verification": kind,
        "assembly_verification_reason": f"{overlaps} pairs share solid volume",
        "interfering_pairs": [
            {"pair": [f"node-{i}", f"node-{i+1}"], "common_volume_mm3": float(i + 1)}
            for i in range(overlaps)
        ],
    }


def test_a_wrong_verdict_is_placed_again_with_the_measurement(monkeypatch) -> None:
    """THE LOOP. A measured overlap must produce a second attempt that knows about it."""

    calls: list[str] = []

    def _fake(request, outcomes, interfaces, *, model, timeout_s=900, feedback=""):
        calls.append(feedback)
        return _verdict("verified_wrong", 5) if not feedback else _verdict("verified_correct")

    monkeypatch.setattr(make_assembly, "verify_assembly", _fake)
    verdict = make_assembly._placed_and_measured("a flange", [], [], model=object())

    assert len(calls) == 2, f"expected a retry after a wrong verdict; calls={len(calls)}"
    assert "MEASURED INTERFERENCE" in calls[1], (
        f"the retry was placed without the measurement: {calls[1]!r}"
    )
    assert verdict["assembly_verification"] == "verified_correct"


def test_a_correct_verdict_is_not_placed_again(monkeypatch) -> None:
    """NARROWNESS. Correct work must not be redone, and a retry costs a model call."""

    calls: list[str] = []

    def _fake(request, outcomes, interfaces, *, model, timeout_s=900, feedback=""):
        calls.append(feedback)
        return _verdict("verified_correct")

    monkeypatch.setattr(make_assembly, "verify_assembly", _fake)
    make_assembly._placed_and_measured("a flange", [], [], model=object())
    assert len(calls) == 1


def test_a_worse_retry_is_discarded(monkeypatch) -> None:
    """A retry that makes it worse must not be adopted."""

    def _fake(request, outcomes, interfaces, *, model, timeout_s=900, feedback=""):
        return _verdict("verified_wrong", 3) if not feedback else _verdict("verified_wrong", 9)

    monkeypatch.setattr(make_assembly, "verify_assembly", _fake)
    verdict = make_assembly._placed_and_measured("a flange", [], [], model=object())
    assert len(verdict["interfering_pairs"]) == 3, "the worse placement was kept"


def test_a_raising_retry_keeps_the_verdict_already_measured(monkeypatch) -> None:
    """Losing a real measurement to a bug in the retry is the worse outcome."""

    def _fake(request, outcomes, interfaces, *, model, timeout_s=900, feedback=""):
        if feedback:
            raise RuntimeError("placement provider fell over")
        return _verdict("verified_wrong", 4)

    monkeypatch.setattr(make_assembly, "verify_assembly", _fake)
    verdict = make_assembly._placed_and_measured("a flange", [], [], model=object())
    assert verdict["assembly_verification"] == "verified_wrong"
    assert len(verdict["interfering_pairs"]) == 4


def test_a_retry_records_that_it_happened(monkeypatch) -> None:
    """LOG THE BRANCH ACTUALLY TAKEN.

    Measured on the flange re-run: 4 placement model calls proved a retry fired, but the
    artifact recorded only the final verdict, so nobody could tell whether the retry improved
    anything or which attempt produced the number. A verdict that hides how it was reached
    cannot be audited.

    Emitted ONLY when a retry actually ran. Content addressing is load-bearing and an
    always-present key would re-identify every stored assembly.
    """

    def _fake(request, outcomes, interfaces, *, model, timeout_s=900, feedback=""):
        return _verdict("verified_wrong", 9) if not feedback else _verdict("verified_wrong", 2)

    monkeypatch.setattr(make_assembly, "verify_assembly", _fake)
    verdict = make_assembly._placed_and_measured("a flange", [], [], model=object())

    # THREE, because the bound is no longer two. This fake improves once (9 -> 2) and
    # then returns the same count, so the loop makes a third placement, sees no further
    # improvement and stops. Three calls ran and the artifact says three.
    #
    # The assertion was 2 while `_MAX_PLACEMENT_ATTEMPTS` was 2, which made it a
    # restatement of the bound rather than a check on the record. What this test is FOR
    # -- that the artifact records how the verdict was reached -- is unchanged, and the
    # first attempt's overlap count below is the part that makes it auditable.
    assert verdict.get("placement_attempts") == 3, (
        f"the artifact does not record how many placements ran: {verdict.get('placement_attempts')!r}"
    )
    assert verdict.get("placement_overlaps_before_retry") == 9, (
        "the first attempt's overlap count is absent, so nobody can tell whether re-placing "
        f"helped: {verdict.get('placement_overlaps_before_retry')!r}"
    )
    assert len(verdict["interfering_pairs"]) == 2, "the better verdict was not kept"


def test_no_retry_records_nothing_extra(monkeypatch) -> None:
    """An always-present key would re-identify every stored assembly artifact."""

    def _fake(request, outcomes, interfaces, *, model, timeout_s=900, feedback=""):
        return _verdict("verified_correct")

    monkeypatch.setattr(make_assembly, "verify_assembly", _fake)
    verdict = make_assembly._placed_and_measured("a flange", [], [], model=object())
    assert "placement_attempts" not in verdict
    assert "placement_overlaps_before_retry" not in verdict
