"""Few-shot example selection against the real recipe corpus."""

from __future__ import annotations

from pathlib import Path

import pytest

from generation_loop.models import DimensionalAssertion, PartBrief
from generation_loop.prompting import (
    load_few_shot_recipes,
    select_few_shot_recipes,
)


def _brief(tmp_path: Path, *, title: str, description: str, category: str) -> PartBrief:
    return PartBrief(
        brief_id="test-selection",
        title=title,
        category=category,
        description=description,
        parameters={"width_mm": 10.0},
        assertions=(DimensionalAssertion("bbox_size_x_mm", "within", 10.0, 0.01),),
        output_root=tmp_path / "runs",
    )


def test_gear_brief_no_longer_receives_three_box_examples(tmp_path: Path) -> None:
    """The regression this selector exists for.

    Before selection, a cylindrical gear brief was handed `enclosure-ex017`,
    `block-ex003`, and `plate-ex004` -- three rectangular blocks -- and the model
    copied `box(...).faces(">Z").hole(...)` verbatim into a part that published as
    a gear.
    """

    brief = _brief(
        tmp_path,
        title="Pinion Gear",
        description="cylindrical ring bore, 40 mm by 30 mm by 40 mm; bore diameter 25 mm",
        category="gear",
    )
    chosen = {name for name, _ in select_few_shot_recipes(brief)}

    assert chosen.isdisjoint({name for name, _ in load_few_shot_recipes()})
    assert all("gear" in name for name in chosen), chosen


def test_selection_is_deterministic_for_one_brief(tmp_path: Path) -> None:
    """A retry must re-ask the same question it failed."""

    brief = _brief(
        tmp_path,
        title="Pinion Gear",
        description="cylindrical gear with a central bore",
        category="gear",
    )
    assert select_few_shot_recipes(brief) == select_few_shot_recipes(brief)


@pytest.mark.parametrize(
    "title, description, category",
    [
        ("Zzz", "qqqqq wwwww", "unknown"),  # no corpus overlap at all
        ("A", "the a of an in on at", "unknown"),  # stopwords only
    ],
)
def test_unmatched_brief_falls_back_to_the_fixed_set(
    tmp_path: Path, title: str, description: str, category: str
) -> None:
    brief = _brief(tmp_path, title=title, description=description, category=category)
    assert select_few_shot_recipes(brief) == load_few_shot_recipes()


@pytest.mark.parametrize("brief", [None, object(), "not a brief", 17])
def test_selection_never_raises_and_never_returns_a_short_set(brief: object) -> None:
    """Example selection must not be able to block a generation."""

    chosen = select_few_shot_recipes(brief)
    assert chosen == load_few_shot_recipes()
    assert len(chosen) == 3


def test_a_thin_match_is_topped_up_to_three_from_the_fixed_set(tmp_path: Path) -> None:
    """One real match must still be delivered as three examples.

    `coin` appears in exactly one sidecar, so scoring alone yields a single
    recipe. The result must still be three, must lead with the real match, and
    must fill the remainder from the fixed set rather than returning short.
    """

    brief = _brief(tmp_path, title="Coin", description="a coin shape", category="unknown")
    chosen = [name for name, _ in select_few_shot_recipes(brief)]
    fixed = [name for name, _ in load_few_shot_recipes()]

    assert len(chosen) == 3
    assert chosen[0] not in fixed
    assert sum(1 for name in chosen if name in fixed) == 2
    assert len(set(chosen)) == 3


def test_every_chosen_example_carries_real_source(tmp_path: Path) -> None:
    brief = _brief(
        tmp_path,
        title="Enclosure Lid",
        description="rectangular enclosure lid with vent slots",
        category="enclosure",
    )
    for name, source in select_few_shot_recipes(brief):
        assert name
        assert "cadquery" in source.lower() or "cq." in source
