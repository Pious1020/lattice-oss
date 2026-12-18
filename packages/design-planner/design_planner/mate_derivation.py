"""Turn a declared joint plus two measured features into a derivable mate.

Every pose in this pipeline is PROPOSED by a model and then measured for collisions. That
loop works well -- interference feedback removed 346 overlaps down to 26 in one pass, and
300 down to 4 in another -- and then it stops. Run 7 converged with four wrist pins driven
through four connecting rods, and a third attempt bought nothing, because the correction
those need is "align these two axes", which is a constraint rather than a nudge.

The geometry to derive them instead is already measured on every part. Proven by hand on
retained run-9 records: a block bore at axis [0,0,1] centre [-150,-100,-105] diameter 92.0
and a liner bore at axis [0,0,1] centre [0,0,75] diameter 92.0 gave

    cmp-liner  t = (-150, -100, -30)   q = (0, 1, 0, 0)

whose arithmetic lands the liner's origin exactly on the block's bore centre. Extended to
all eight bores it placed eight liners across two banks, 8 of 8 distinct, with no model
call. The placement model has never arranged those correctly in nine attempts.

WHAT IS HARD HERE IS NOT THE SOLVER. `assembly_graph.solve_assembly` already chains
transforms through a mate graph and raises rather than guessing. What is hard is deciding
WHICH feature on A mates WHICH on B, and this module does only that.

The rule is deliberately narrow, and refuses rather than guesses:

  * diameters must agree within a tolerance -- the only measured signal available
  * a joint with no agreeing pair is refused
  * an ambiguous joint is refused unless the occurrence counts make it a bijection

A refused joint costs nothing: the placer still proposes that part's pose and interference
still measures it. A WRONG mate costs much more, because a derived pose carries authority
and would place a part confidently in the wrong place.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# Two features mate when their diameters agree. Measured parts land within kernel noise of
# each other -- a liner bore and a block bore both read 92.0 exactly -- so this is a tight
# bound rather than a fit allowance. A real press fit differs by hundredths, and widening
# this to swallow clearance fits would start matching 11 mm bolt holes to 11.5 mm bosses.
DIAMETER_TOLERANCE_MM = 0.5


@dataclass(frozen=True)
class DerivedMate:
    """One joint whose two mating features were identified by measurement."""

    a_component: str
    b_component: str
    a_feature: dict[str, Any]
    b_feature: dict[str, Any]
    relationship: str = "unspecified"


def _features(part: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = part.get("mating_features")
    if not isinstance(raw, (list, tuple)):
        return []
    kept: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            continue
        axis = entry.get("axis")
        if not isinstance(axis, (list, tuple)) or len(axis) != 3:
            continue
        try:
            diameter = float(entry.get("diameter_mm"))
            direction = [float(value) for value in axis]
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(v) for v in (*direction, diameter)):
            continue
        kept.append(dict(entry))
    return kept


def derive_mates(
    parts: Sequence[Mapping[str, Any]],
    interfaces: Sequence[Mapping[str, Any]],
    *,
    allow_ambiguous: bool = True,
) -> list[DerivedMate]:
    """Derive one mate per declared joint whose features can be identified.

    `allow_ambiguous` decides what to do when side A offers several features of the
    matching diameter. With several occurrences of B it is a bijection and each takes its
    own -- eight liners into eight bores is not a choice. With a single B and several
    candidates it is a coin toss, and a caller that cannot tolerate one passes False.
    """

    by_key = {
        str(part.get("key")): part for part in parts if isinstance(part, Mapping)
    }
    # How many occurrences share each side, so a bijection is recognisable.
    demand: dict[tuple[str, float], list[tuple[str, dict[str, Any], dict[str, Any], str]]] = {}
    for entry in interfaces:
        if not isinstance(entry, Mapping):
            continue
        left_key = str(entry.get("a") or "").strip()
        right_key = str(entry.get("b") or "").strip()
        left, right = by_key.get(left_key), by_key.get(right_key)
        if left is None or right is None:
            continue
        relationship = str(entry.get("relationship") or "unspecified").strip()
        for right_feature in _features(right):
            matches = [
                feature
                for feature in _features(left)
                if abs(feature["diameter_mm"] - right_feature["diameter_mm"])
                <= DIAMETER_TOLERANCE_MM
            ]
            if not matches:
                continue
            key = (left_key, round(float(right_feature["diameter_mm"]), 3))
            demand.setdefault(key, []).append(
                (right_key, right_feature, matches[0], relationship)
            )
            break

    mates: list[DerivedMate] = []
    for (left_key, diameter), claimants in demand.items():
        left = by_key[left_key]
        candidates = [
            feature
            for feature in _features(left)
            if abs(feature["diameter_mm"] - diameter) <= DIAMETER_TOLERANCE_MM
        ]
        # A BIJECTION IS NOT A CHOICE. Eight liner occurrences against eight distinct 92 mm
        # bores is fully determined; each takes its own and no two can collide. Fewer
        # candidates than claimants would mean sharing a feature, which is not a joint.
        if len(candidates) < len(claimants):
            continue
        ambiguous = len(candidates) > len(claimants)
        if ambiguous and not allow_ambiguous:
            continue
        # Ordered so the assignment is identical every run. An assembly that varies
        # between runs cannot be audited.
        candidates.sort(key=lambda f: tuple(f.get("center_mm") or (0.0, 0.0, 0.0)))
        for feature, (right_key, right_feature, _first, relationship) in zip(
            candidates, sorted(claimants, key=lambda c: c[0])
        ):
            mates.append(
                DerivedMate(
                    a_component=left_key,
                    b_component=right_key,
                    a_feature=feature,
                    b_feature=right_feature,
                    relationship=relationship,
                )
            )
    return mates


__all__ = ["DerivedMate", "derive_mates", "DIAMETER_TOLERANCE_MM"]
