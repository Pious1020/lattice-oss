"""The assembly verdict must record which parts were PLANNED to touch.

WHY THIS FILE EXISTS
Every colliding pair falls into one of two very different cases, and they point at
different stages:

  * the pair shares a planned interface, so they are SUPPOSED to meet, and an overlap
    means the two parts were dimensioned or datumed so they cannot meet cleanly;
  * the pair shares no interface, so they were never meant to touch at all, and an
    overlap means the poses put them through each other.

`verify_assembly` is handed exactly the list needed to tell those apart -- it takes
`interfaces` and passes it straight to `place_parts` -- and then drops it. The verdict it
returns carries `interfering_pairs`, `pair_gaps_mm` and `proposed_overlaps`, and nothing
about which pairs were planned. So the record cannot answer the one question the numbers
exist to answer.

Measured on the retained runs, 35 colliding pairs across six designs. Overlap as a
fraction of the smaller part's own bounding box: 34 of 35 exceed 2 percent, with outliers
at 47.9 percent (turbine), 40.0 percent (enclosure) and 80.8 percent (pump). These are
parts substantially inside one another, not surfaces touching at a rounded coordinate.
Splitting them by planned-interface is the next measurement and it is impossible from
`assembly.json` as written.

This is the repository's second-most-found defect: a measurement runs and its result is
not recorded, so nothing can consume it. Here the input was not recorded rather than the
output, which is the same hole from the other side.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from make_assembly import PartOutcome, verify_assembly  # noqa: E402

_STEP = Path(__file__).resolve().parent / "fixtures" / "refused_battery_tray_plate.step"

_INTERFACES = [
    {
        "name": "Shaft to bore fit",
        "a": "block-a",
        "b": "block-b",
        "relationship": "clearance_fit",
    }
]


class _PlacementModel:
    structured_output_version = 1

    def __init__(self, translations: dict[str, list[float]]) -> None:
        self._translations = translations

    def complete_structured(
        self, prompt: str, schema: Any, max_tokens: int = 32_768
    ) -> str:
        return json.dumps(
            {
                "placements": [
                    {
                        "part_key": key,
                        "part_name": key.replace("-", " ").title(),
                        "translation_mm": translation,
                        "datum": "part_min_corner",
                        "basis": "stated",
                        "derivation": "placed by the test at a known minimum corner",
                    }
                    for key, translation in self._translations.items()
                ],
                "assembly_order": list(self._translations),
            }
        )


def _outcome(key: str) -> PartOutcome:
    outcome = PartOutcome(key=key, name=key.replace("-", " ").title(), brief="brief")
    outcome.geometry_verified = True
    outcome.bbox_mm = (100.0, 100.0, 100.0)
    outcome.bbox_min_mm = (0.0, 0.0, 0.0)
    outcome.step_path = str(_STEP)
    outcome.refused_artifact = str(_STEP)
    return outcome


def _verdict(translations: dict[str, list[float]], interfaces: list[dict[str, str]]):
    return verify_assembly(
        "two blocks",
        [_outcome(key) for key in translations],
        interfaces,
        model=_PlacementModel(translations),
    )


def test_the_planned_interfaces_survive_into_the_verdict() -> None:
    """The reproduction. The list handed in must come back out.

    Without it, a reader of `assembly.json` cannot tell a pair that was meant to mate
    from a pair that was never meant to touch, which is the difference between an
    allocation defect and a placement defect.
    """

    verdict = _verdict(
        {"block-a": [0.0, 0.0, 0.0], "block-b": [500.0, 0.0, 0.0]},
        _INTERFACES,
    )

    assert "planned_interface_pairs" in verdict, sorted(verdict)
    planned = verdict["planned_interface_pairs"]
    assert planned == [["block-a", "block-b"]], planned


def test_an_assembly_with_no_planned_interfaces_records_an_empty_list() -> None:
    """Empty must be recorded as empty, never omitted.

    A missing key and a genuinely interface-free plan are different facts, and a reader
    that cannot distinguish them will read one as the other.
    """

    verdict = _verdict(
        {"block-a": [0.0, 0.0, 0.0], "block-b": [500.0, 0.0, 0.0]},
        [],
    )

    assert verdict.get("planned_interface_pairs") == []


def test_the_pairs_are_recorded_even_when_placement_is_refused() -> None:
    """An early refusal is exactly when a reader most needs to know what was planned.

    A run that never placed anything still has a plan, and the record of it is what says
    whether the parts that failed were supposed to relate at all.
    """

    outcome = _outcome("block-a")
    outcome.step_path = None
    outcome.refused_artifact = None

    verdict = verify_assembly(
        "one block",
        [outcome],
        _INTERFACES,
        model=_PlacementModel({"block-a": [0.0, 0.0, 0.0]}),
    )

    assert verdict["assembly_verification"] == "not_attempted"
    assert verdict.get("planned_interface_pairs") == [["block-a", "block-b"]]
    assert verdict["assemblability_verification"] == "not_verifiable"
    assert verdict["assembly_sequence"] is None


def test_the_recorded_pairs_are_ordered_so_they_can_be_joined() -> None:
    """Each pair is sorted, so a reader can match it against a measured pair either way.

    `interfering_pairs` names its two sides in whatever order the combination walk
    produced. An unsorted planned list would make the join direction-sensitive and
    silently miss half the matches.
    """

    verdict = _verdict(
        {"block-a": [0.0, 0.0, 0.0], "block-b": [500.0, 0.0, 0.0]},
        [
            {
                "name": "Reversed",
                "a": "block-b",
                "b": "block-a",
                "relationship": "clearance_fit",
            }
        ],
    )

    assert verdict["planned_interface_pairs"] == [["block-a", "block-b"]]
