"""The overlap pre-check must place a part where the kernel places it.

WHY THIS FILE EXISTS
`verify_assembly` runs a cheap axis-aligned pre-check on the proposed poses before the
kernel measures anything. Its contract is ONE-SIDED and that is the whole point: boxes
that do not overlap bound solids that do not touch, so a pre-check overlap is only a
warning, while the ABSENCE of one is supposed to be a guarantee.

Measured on `bench-65-20260802-164918`, enclosure: `proposed_overlaps` is empty and the
kernel measured `common_volume_mm3 = 11199.999999999998` on a pair whose minimum distance
is 0.0. Under one consistent transform that is impossible. It means the two paths do not
agree on where a part's box sits.

They do not, and the difference is RELATIVE, which is why it survived every earlier test:

  * the kernel pose is `PartPlacement.source_origin_translation_mm(...)`
    (make_assembly.py:456), which returns the translation `T` for the part's SOURCE
    ORIGIN. The solid then occupies `[T + bbox_min, T + bbox_min + size]`.
  * the pre-check calls `axis_aligned_overlap_mm3(poses[key]["translation_mm"], bbox_mm)`
    and that function takes its first argument as the box's MINIMUM CORNER
    (spatial_placement.py:386, `a_lo = origin`), so it tests `[T, T + size]`.

Each part's pre-check box is therefore its true box shifted by `-bbox_min`. When two
parts share the same `bbox_min` the shift is common, the relative geometry survives, and
the overlap comes out right by accident. The first version of this file compared two
identical blocks and passed against the unfixed source, proving nothing.

The defect appears when two parts are modelled about DIFFERENT local origins, which is
the normal case when a model authors each part independently. Worked in millimetres, one
part about its centre and one from its own origin:

    A: bbox_min -50  kernel box [  0, 100]   pre-check box [ 50, 150]
    B: bbox_min   0  kernel box [-60,  40]   pre-check box [-60,  40]
    kernel overlap 40 mm  --  pre-check overlap 0 mm

The pre-check calls an interpenetrating pair clear. That is the one answer its contract
forbids.

This is the repository's most-found bug class: one fact -- where is this part's box in
world space -- computed twice and drifted.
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

# Two 100 mm cubes with DIFFERENT local origins: A is modelled about its centre, B from
# its own corner. Identical origins would cancel the drift and the test would pass
# against the unfixed source.
_SIZE = (100.0, 100.0, 100.0)
_MIN_CENTRED = (-50.0, -50.0, -50.0)
_MIN_CORNER = (0.0, 0.0, 0.0)
# A occupies [0,100] on x, B occupies [-60,40]: a 40 mm slab across the full 100 mm face.
_EXPECTED_OVERLAP_MM3 = 40.0 * 100.0 * 100.0


class _PlacementModel:
    """Returns a fixed, valid placement. The poses are the input under test."""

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


def _outcome(key: str, bbox_min: tuple[float, float, float]) -> PartOutcome:
    outcome = PartOutcome(key=key, name=key.replace("-", " ").title(), brief="brief")
    outcome.geometry_verified = True
    outcome.bbox_mm = _SIZE
    outcome.bbox_min_mm = bbox_min
    outcome.step_path = str(_STEP)
    outcome.refused_artifact = str(_STEP)
    return outcome


def _verdict_for(translations: dict[str, list[float]]) -> dict[str, Any]:
    """`block-a` is modelled about its centre, `block-b` from its own corner."""

    origins = {"block-a": _MIN_CENTRED, "block-b": _MIN_CORNER}
    return verify_assembly(
        "two blocks",
        [_outcome(key, origins[key]) for key in translations],
        [],
        model=_PlacementModel(translations),
    )


def test_the_two_parts_are_modelled_about_different_origins() -> None:
    """Guard the fixture. Equal origins cancel the drift and the tests below prove nothing."""

    assert _MIN_CENTRED != _MIN_CORNER
    assert any(value != 0.0 for value in _MIN_CENTRED)
    assert all(value == 0.0 for value in _MIN_CORNER)
    assert _STEP.is_file()


def test_two_deeply_overlapping_parts_are_flagged_by_the_pre_check() -> None:
    """The reproduction. Solids at [0,100] and [-60,40] interpenetrate by 40 mm.

    The pre-check is allowed to be pessimistic and flag pairs that turn out clear. It is
    never allowed to call an overlapping pair clear, because the assembly-level guarantee
    reads the absence of a flag as proof.
    """

    verdict = _verdict_for(
        {"block-a": [0.0, 0.0, 0.0], "block-b": [-60.0, 0.0, 0.0]},
    )

    overlaps = verdict.get("proposed_overlaps") or []
    assert overlaps, verdict.get("assembly_verification_reason")
    assert overlaps[0]["overlap_mm3"] == _EXPECTED_OVERLAP_MM3, overlaps


def test_two_clearly_separated_parts_are_not_flagged() -> None:
    """The other direction, so the fix cannot be "flag everything".

    Minimum corners 500 mm apart on 100 mm parts share nothing.
    """

    verdict = _verdict_for(
        {"block-a": [0.0, 0.0, 0.0], "block-b": [500.0, 0.0, 0.0]},
    )

    assert not (verdict.get("proposed_overlaps") or []), verdict["proposed_overlaps"]


def test_parts_touching_exactly_at_a_face_are_not_flagged() -> None:
    """A shared face is contact, not overlap, and every planned interface produces one.

    Flagging it would make the pre-check fire on every correctly mated assembly.
    """

    verdict = _verdict_for(
        {"block-a": [0.0, 0.0, 0.0], "block-b": [100.0, 0.0, 0.0]},
    )

    assert not (verdict.get("proposed_overlaps") or []), verdict["proposed_overlaps"]


def test_the_flagged_pair_is_the_pair_the_kernel_would_measure() -> None:
    """Naming matters: the pre-check must report the same part keys as the measurement.

    A pre-check that flags the right count under the wrong names cannot be reconciled
    against the kernel's pairs, which is how this defect stayed invisible.
    """

    verdict = _verdict_for(
        {"block-a": [0.0, 0.0, 0.0], "block-b": [-60.0, 0.0, 0.0]},
    )

    flagged = {(item["a"], item["b"]) for item in verdict["proposed_overlaps"]}
    assert flagged == {("block-a", "block-b")}, flagged
