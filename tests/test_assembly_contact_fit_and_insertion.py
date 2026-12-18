"""Canonical assembly path classifies measured contact and proves or refuses insertion."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import make_assembly
from make_assembly import PartOutcome, verify_assembly

_STEP = Path(__file__).resolve().parent / "fixtures" / "refused_battery_tray_plate.step"


class _PlacementModel:
    structured_output_version = 1

    def __init__(self, second_x_mm: float = 100.0) -> None:
        self.second_x_mm = second_x_mm

    def complete_structured(
        self, prompt: str, schema: Any, max_tokens: int = 32_768
    ) -> str:
        return json.dumps(
            {
                "placements": [
                    {
                        "part_key": "part-a",
                        "part_name": "Part A",
                        "translation_mm": [0.0, 0.0, 0.0],
                        "datum": "part_min_corner",
                        "basis": "stated",
                        "derivation": "request places part A at the origin",
                    },
                    {
                        "part_key": "part-b",
                        "part_name": "Part B",
                        "translation_mm": [self.second_x_mm, 0.0, 0.0],
                        "datum": "part_min_corner",
                        "basis": "derived",
                        "derivation": (
                            f"measured x extent {self.second_x_mm} + 0 = "
                            f"{self.second_x_mm} mm"
                        ),
                    },
                ],
                "initially_installed": ["part-a"],
                "assembly_order": ["part-b"],
            }
        )


def _outcome(key: str) -> PartOutcome:
    outcome = PartOutcome(key=key, name=key.replace("-", " ").title(), brief="brief")
    outcome.geometry_verified = True
    outcome.bbox_mm = (100.0, 100.0, 100.0)
    outcome.bbox_min_mm = (0.0, 0.0, 0.0)
    outcome.step_path = str(_STEP)
    return outcome


def _measured_pair(*, common_volume_mm3: float, minimum_distance_mm: float) -> dict[str, Any]:
    return {
        "pair": ["cmp-part-a", "cmp-part-b"],
        "body_pair": ["body:part-a", "body:part-b"],
        "source_sha256_pair": ["a" * 64, "b" * 64],
        "length_unit": "mm",
        "coordinate_convention": "right-handed-z-up",
        "solid_policy": "all_relevant_solids",
        "solid_count_pair": [1, 1],
        "solid_ids_pair": [["solid-a"], ["solid-b"]],
        "common_volume_mm3": common_volume_mm3,
        "minimum_distance_mm": minimum_distance_mm,
    }


def _run(
    monkeypatch,
    *,
    common_volume_mm3: float,
    minimum_distance_mm: float,
    relationship: str | None,
):
    monkeypatch.setattr(
        make_assembly,
        "run_interference",
        lambda pairs, timeout_s: SimpleNamespace(
            ok=True,
            facts={
                "interference": [
                    _measured_pair(
                        common_volume_mm3=common_volume_mm3,
                        minimum_distance_mm=minimum_distance_mm,
                    )
                ]
            },
        ),
    )
    calls: list[tuple[dict[str, str], dict[str, Any]]] = []

    def _verify(step_paths, plan):
        calls.append((step_paths, plan))
        return {
            "contract_version": "lattice.assemblability/1",
            "verdict": "verified_correct",
            "reason": "at least one continuously certified insertion sequence exists",
            "assembly_sequence": [{"unit_id": "unit-001-part-b", "path_id": "path-from-x"}],
            "successful_sequence_count": 1,
            "artifact_bindings": {},
        }

    monkeypatch.setattr(make_assembly, "verify_assemblability_step_files", _verify, raising=False)
    interfaces = (
        []
        if relationship is None
        else [
            {
                "name": "interface",
                "a": "part-a",
                "b": "part-b",
                "relationship": relationship,
            }
        ]
    )
    verdict = verify_assembly(
        "two generic parts",
        [_outcome("part-a"), _outcome("part-b")],
        interfaces,
        model=_PlacementModel(),
    )
    return verdict, calls


def test_real_step_contact_produces_a_certified_insertion_order() -> None:
    from cad_runner.collision_inspector import load_step_shape

    bounds = load_step_shape(_STEP).BoundingBox()
    size = (float(bounds.xlen), float(bounds.ylen), float(bounds.zlen))
    minimum = (float(bounds.xmin), float(bounds.ymin), float(bounds.zmin))
    outcomes = [_outcome("part-a"), _outcome("part-b")]
    for outcome in outcomes:
        outcome.bbox_mm = size
        outcome.bbox_min_mm = minimum

    verdict = verify_assembly(
        "two generic parts with one stated surface contact",
        outcomes,
        [
            {
                "name": "contact",
                "a": "part-a",
                "b": "part-b",
                "relationship": "surface_contact",
            }
        ],
        model=_PlacementModel(second_x_mm=size[0]),
    )

    assert verdict["pair_gaps_mm"][0]["classification"] == "planned_zero_distance_contact"
    assert verdict["pair_gaps_mm"][0]["common_volume_mm3"] == 0.0
    assert verdict["pair_gaps_mm"][0]["minimum_distance_mm"] == 0.0
    assert verdict["assemblability_verification"] == "verified_correct"
    assert verdict["assembly_sequence"] is not None
    assert verdict["assembly_sequence"][0]["unit_id"] == "unit-001-part-b"


def test_planned_zero_distance_contact_reaches_real_insertion_order_call(monkeypatch) -> None:
    verdict, calls = _run(
        monkeypatch,
        common_volume_mm3=0.0,
        minimum_distance_mm=0.0,
        relationship="surface_contact",
    )

    assert verdict["pair_gaps_mm"] == [
        {
            "a": "cmp-part-a",
            "b": "cmp-part-b",
            "minimum_distance_mm": 0.0,
            "common_volume_mm3": 0.0,
            "classification": "planned_zero_distance_contact",
            "relationship": "surface_contact",
        }
    ]
    assert verdict["assembly_verification"] == "verified_correct"
    assert verdict["assemblability_verification"] == "verified_correct"
    assert verdict["assembly_sequence"] == [
        {"unit_id": "unit-001-part-b", "path_id": "path-from-x"}
    ]
    assert len(calls) == 1
    step_paths, plan = calls[0]
    assert set(step_paths) == {"part-a", "part-b"}
    assert plan["initially_installed"] == ["part-a"]
    assert [unit["part_ids"] for unit in plan["install_units"]] == [["part-b"]]


def test_stated_interference_fit_is_distinguished_but_not_excused(monkeypatch) -> None:
    verdict, calls = _run(
        monkeypatch,
        common_volume_mm3=12.5,
        minimum_distance_mm=0.0,
        relationship="interference_fit",
    )

    assert verdict["pair_gaps_mm"][0]["classification"] == "stated_interference_fit"
    assert verdict["assembly_verification"] == "not_attempted"
    assert "measured fit limits" in verdict["assembly_verification_reason"]
    assert verdict["assemblability_verification"] == "not_verifiable"
    assert verdict["assembly_sequence"] is None
    assert calls == []


def test_accidental_positive_volume_overlap_refuses_insertion(monkeypatch) -> None:
    verdict, calls = _run(
        monkeypatch,
        common_volume_mm3=12.5,
        minimum_distance_mm=0.0,
        relationship=None,
    )

    assert verdict["pair_gaps_mm"][0]["classification"] == "accidental_overlap"
    assert verdict["assembly_verification"] == "verified_wrong"
    assert verdict["interfering_pairs_unplanned"] == 1
    assert verdict["assemblability_verification"] == "not_verifiable"
    assert verdict["assembly_sequence"] is None
    assert calls == []


def test_live_success_consumer_refuses_an_unsolved_insertion_order() -> None:
    outcome = SimpleNamespace(
        part_count=2,
        authored=2,
        assembly_verdict={
            "assembly_verification": "verified_correct",
            "assemblability_verification": "not_verifiable",
        },
    )

    assert not make_assembly._assembly_succeeded(outcome)


def test_a_planned_interface_that_ends_up_separated_is_not_a_success(monkeypatch) -> None:
    """Required relations must gate, not only prohibited ones.

    An exploded assembly has no interference. Measuring only that nothing
    overlaps therefore certifies a pile of parts that never touch: every pair is
    `separated`, the collision verdict is clean, and the run reports success.

    `pair_gaps` already measures this. It classifies a pair the plan declared an
    interface for and whose parts came out apart, and it is serialised into the
    verdict as `pair_gaps_mm`. Nothing reads it. That is the same shape as the
    interference verdict before `_assembly_succeeded` existed -- measured,
    printed, serialised, consumed nowhere -- and the docstring of that function
    records how long that went unnoticed.

    Here the parts share no volume and stand 5 mm apart while the plan declares
    they are fastened together.
    """

    verdict, _calls = _run(
        monkeypatch,
        common_volume_mm3=0.0,
        minimum_distance_mm=5.0,
        relationship="fastened",
    )

    separated_planned = [
        item
        for item in verdict.get("pair_gaps_mm", ())
        if item["classification"] == "separated" and item["relationship"] is not None
    ]
    assert separated_planned, "fixture no longer produces a planned-but-separated pair"

    outcome = SimpleNamespace(part_count=2, authored=2, assembly_verdict=verdict)
    assert not make_assembly._assembly_succeeded(outcome), (
        "an assembly whose declared interface measured as separated was reported "
        "as a success; only prohibited relations are being gated, so a pile of "
        "parts that never touch passes"
    )


def test_a_part_stated_eight_times_becomes_eight_occurrences() -> None:
    """A decomposition names a design; an assembly is built from occurrences.

    Measured 2026-08-06: asked for a V8 short block the planner named a piston,
    a connecting rod, a wrist pin and a compression ring correctly and returned
    ONE of each, because the proposal carried no field in which eight could be
    written. A V8 needs eight, eight, eight and twenty-four.
    """

    piston = SimpleNamespace(
        id="node-piston",
        node_type="part",
        name="Forged Aluminum Piston",
        attributes={"quantity": 8},
        model_copy=None,
    )

    # SimpleNamespace has no model_copy; give it the pydantic-shaped one the real
    # DesignNode provides, so the expansion is exercised as written.
    def _copy(update):
        merged = {**piston.__dict__, **update}
        merged.pop("model_copy", None)
        clone = SimpleNamespace(**merged)
        clone.model_copy = _copy
        return clone

    piston.model_copy = _copy

    crankshaft = SimpleNamespace(
        id="node-crank",
        node_type="part",
        name="Forged Steel Crankshaft",
        attributes={},
    )

    expanded = make_assembly._expanded_part_occurrences([piston, crankshaft])

    names = [node.name for node in expanded]
    assert len(expanded) == 9, names
    assert names.count("Forged Steel Crankshaft") == 1
    assert [n for n in names if n.startswith("Forged Aluminum Piston")] == [
        f"Forged Aluminum Piston {i}" for i in range(1, 9)
    ]
    # Every occurrence is distinguishable downstream.
    assert len({node.id for node in expanded}) == 9


def test_a_refusal_reason_is_never_truncated_mid_word() -> None:
    """A refusal must state its reason, and a cap must say when it hid one.

    Measured 2026-08-06 on a live V8 run. A wrist pin reported:

        publication status is 'preliminary' ... gate limitations: requirement
        host-constraint-3423436ee1f0e1ec0

    and stopped. The stored limitation reads in full "requirement
    host-constraint-3423436ee1f0e1ec020cfcdd8a4a7d6a (minimum wall thickness)
    nominated a measurement this part cannot have, so it stays visible and
    uncredited rather than verified". The reason was computed, named and stored
    correctly; a 400-character cap cut the line mid-digest, immediately before
    the parenthesis that says what it was.

    A cap is right -- an unbounded field is refused elsewhere in this file. A
    SILENT cap is not, which is why the interference list now reports a total
    when it drops a pair.
    """

    outcome = SimpleNamespace(
        part_count=1,
        authored=1,
        solid_count=1,
        verification_status="pass",
        publication_status="preliminary",
        coverage_classes=[],
        passed_checks=[],
        published=False,
        publication_limitations=[
            "requirement host-constraint-3423436ee1f0e1ec020cfcdd8a4a7d6a "
            "(minimum wall thickness) nominated a measurement this part cannot "
            "have, so it stays visible and uncredited rather than verified",
            "requirement requirement-56ea5e2b905fcd0d: semantic property claims are "
            "not_verifiable from rendered geometry: material:steel:not_verifiable",
        ],
    )

    shown = make_assembly._console_detail(make_assembly._refusal_reason(outcome))

    assert "(minimum wall thickness)" in shown, (
        "the console cut the reason off; a reader learns only a hash"
    )
    # A cap is still right, and it must say when it hid something.
    assert len(shown) <= 400 or shown.endswith("...")



def test_pairs_that_cannot_touch_are_not_measured_exactly(monkeypatch) -> None:
    """Exact intersection runs where boxes overlap, and the skip is disclosed.

    A 94-part V8 enumerates 4,371 pairs and hands every one to the exact BREP
    runner under a 900 second budget -- 0.2 seconds per pair. The largest design
    in the retained fleet is 16 parts, or 120 pairs, so nothing had exercised
    this. The measured consequence is `interference run failed`, and from there
    `assembly_verification: not_attempted`: no assembly verdict at all.

    Two axis-aligned boxes that do not overlap contain solids that provably
    cannot intersect, and that overlap is ALREADY computed for every pair to
    build `proposed_overlaps`. So the exact test is owed only where the boxes
    overlap, plus every pair the plan declared an interface for -- those need a
    real distance even when far apart, because a declared interface measuring as
    separated is what the contact verdict gates on.

    The count that was skipped is reported. This repository's interference list
    already learned that a silent cap reads as coverage it did not have.
    """

    seen: list[int] = []

    def _runner(pairs, timeout_s):
        seen.append(len(pairs))
        return SimpleNamespace(ok=True, facts={"interference": []})

    monkeypatch.setattr(make_assembly, "run_interference", _runner)
    monkeypatch.setattr(
        make_assembly,
        "verify_assemblability_step_files",
        lambda step_paths, plan: {
            "contract_version": "lattice.assemblability/1",
            "verdict": "verified_correct",
            "reason": "ok",
            "assembly_sequence": [],
            "successful_sequence_count": 1,
            "artifact_bindings": {},
        },
        raising=False,
    )

    # Two parts placed far apart, with no declared interface between them.
    verdict = verify_assembly(
        "two distant parts",
        [_outcome("part-a"), _outcome("part-b")],
        [],
        model=_PlacementModel(second_x_mm=100000.0),
    )

    assert seen, "the interference runner was never called"
    assert verdict.get("pairs_skipped_no_overlap", 0) >= 1, (
        "a pair whose boxes cannot overlap was still measured exactly, and the "
        "skip was not disclosed"
    )
