"""A placement call must be able to hold one pose for every part it is given.

Measured 2026-08-06. `place_parts` sends every part in ONE schema-constrained call
and rejects any response that does not cover all of them, but it never states a
token budget -- so it inherits the 32,768 default written at
`gemini_client.py:799` and `universal_planner.py:273`.

One placement record serialises to 298 bytes with a short derivation:

    {"part_key":...,"part_name":...,"translation_mm":[...],"datum":...,
     "rotation":{"axis":[...],"angle_deg":...},"basis":...,"derivation":...}

A V8 decomposed to 341 pieces therefore needs about 101,618 bytes of placements
plus the assembly order, which is 32,707 output tokens at 3.4 bytes per token
against a 32,768 budget -- a margin of 61 tokens, or 0.19%. And the margin is not
really there at all: `complete_structured` documents that "thinking tokens are
charged against the same budget", and a high-thinking call was measured at 1,145
thinking tokens before emitting any answer.

The failure this prevents was already paid for once at a different stage. Sending
185 pieces into a single allocation call returned

    GeminiTruncatedResponseError ... output_tokens=32753

which is that same 32,768 default, reached. Allocation was fixed by splitting the
work per definition. Placement cannot be split the same way, because where a part
goes is a statement about where the OTHER parts are -- so the budget has to fit
the whole assembly instead.

The remedy is the one the client itself names at `gemini_client.py:745`: "Raise
max_tokens". This is not a model limit. It is a default.
"""

from __future__ import annotations

import json

import pytest

from design_planner.spatial_placement import (
    PartPlacement,
    SpatialPlacement,
    place_parts,
    placement_token_budget,
)

# Measured, not guessed: `json.dumps` of a real PartPlacement with a 50-character
# derivation. Recorded here so a schema change that grows the record fails this
# test rather than silently eating the budget.
MEASURED_RECORD_BYTES = 298


def _part(index: int) -> dict[str, object]:
    return {
        "key": f"node-{index:016x}-{index:02d}",
        "name": f"Part {index}",
        "size": [10.0, 10.0, 10.0],
    }


def _placement(part: dict[str, object]) -> PartPlacement:
    return PartPlacement(
        part_key=str(part["key"]),
        part_name=str(part["name"]),
        translation_mm=[0.0, 0.0, 0.0],
        datum="part_centroid",
        basis="derived",
        derivation="origin 0.0 + offset 0.0 = 0.0 on every axis",
    )


class _RecordingModel:
    """Records the budget the caller asked for, and answers correctly.

    `max_tokens` deliberately defaults to None rather than to the real 32,768, so
    a caller that states no budget is distinguishable from one that states the
    default. The whole defect is that placement states nothing.
    """

    structured_output_version = 1

    def __init__(self, parts: list[dict[str, object]]) -> None:
        self.parts = parts
        self.requested_max_tokens: int | None = None

    def complete_structured(
        self,
        prompt: str,
        schema: dict[str, object],
        max_tokens: int | None = None,
    ) -> tuple[str, int, int]:
        self.requested_max_tokens = max_tokens
        placement = SpatialPlacement(
            placements=[_placement(part) for part in self.parts],
            initially_installed=[str(self.parts[0]["key"])],
            assembly_order=[str(part["key"]) for part in self.parts[1:]],
        )
        return placement.model_dump_json(), 0, 0


@pytest.mark.parametrize("part_count", [8, 341])
def test_placement_states_a_budget_instead_of_inheriting_the_default(part_count):
    """Stating nothing means 32,768 whatever the assembly turns out to be."""

    parts = [_part(index) for index in range(part_count)]
    model = _RecordingModel(parts)

    place_parts(model, "an engine", parts)

    assert model.requested_max_tokens is not None, (
        "placement inherited the default budget instead of asking for what the "
        "part count needs"
    )


def test_the_budget_fits_the_measured_size_of_a_341_piece_assembly():
    """341 pieces is the real V8 decomposition, not a hypothetical."""

    parts = [_part(index) for index in range(341)]
    model = _RecordingModel(parts)

    place_parts(model, "a complete V8 engine", parts)

    # The floor is the arithmetic from the docstring: every part needs a record,
    # and a record is 298 measured bytes at no better than 3.4 bytes per token.
    floor = int(341 * MEASURED_RECORD_BYTES / 3.4)
    assert model.requested_max_tokens is not None
    assert model.requested_max_tokens > floor, (
        f"asked for {model.requested_max_tokens} tokens, which cannot hold 341 "
        f"placements ({floor} tokens of records alone)"
    )
    assert model.requested_max_tokens > 32_768, (
        "a budget at or below the default cannot be the fix for the default"
    )


def test_a_small_assembly_is_not_charged_for_a_large_budget():
    """The budget follows the part count, so it is not one big constant.

    A two-part assembly asking for a V8-sized budget would be a fixed number
    wearing a function's clothes, and the next size that does not fit would be
    the same bug again.
    """

    small = [_part(index) for index in range(2)]
    small_model = _RecordingModel(small)
    place_parts(small_model, "two parts", small)

    large = [_part(index) for index in range(341)]
    large_model = _RecordingModel(large)
    place_parts(large_model, "a complete V8 engine", large)

    assert small_model.requested_max_tokens is not None
    assert large_model.requested_max_tokens is not None
    assert small_model.requested_max_tokens < large_model.requested_max_tokens


def test_the_budget_stays_inside_what_the_provider_will_accept():
    """A budget above the model's own output ceiling is refused, not granted.

    An assembly large enough to exceed it has to be a stated refusal rather than
    a call that fails at the transport, so the cap is asserted here.
    """

    from design_planner.spatial_placement import (
        PLACEMENT_MAX_OUTPUT_TOKENS,
        placement_token_budget,
    )

    # Asserted on the budget directly rather than through a call. `SpatialPlacement`
    # caps `assembly_order` at 512 entries, so an assembly big enough to reach the
    # token cap cannot produce a valid answer to record -- which is a separate limit
    # worth knowing about and NOT the one under test here.
    assert placement_token_budget(4096) <= PLACEMENT_MAX_OUTPUT_TOKENS
    assert placement_token_budget(1_000_000) == PLACEMENT_MAX_OUTPUT_TOKENS
    assert PLACEMENT_MAX_OUTPUT_TOKENS <= 65_536


def test_the_record_size_the_budget_is_built_on_is_still_true():
    """The budget is arithmetic over a measured record. Measure it again here.

    If a field is added to PartPlacement the record grows, the budget silently
    stops fitting, and the truncation returns. This fails instead.
    """

    example = PartPlacement(
        part_key="node-d1b89fcd033d9b42-05",
        part_name="Valve Keeper Collet",
        translation_mm=[123.456, -78.9, 210.0],
        datum="part_centroid",
        rotation={"axis": [0.0, 0.0, 1.0], "angle_deg": 90.0},
        basis="derived",
        derivation="deck z 420.0 / 2 = 210.0; bore 3 centre x = 123.456",
    )
    measured = len(json.dumps(example.model_dump(), separators=(",", ":")))

    assert measured <= MEASURED_RECORD_BYTES, (
        f"a placement record is now {measured} bytes, not {MEASURED_RECORD_BYTES}; "
        "the placement budget is arithmetic over that number and must be redone"
    )


# --- the fix must not shrink what it was meant to grow ------------------------

# The budget `complete_structured` uses when a caller states none. Raising the ask
# above this was the whole point; dropping BELOW it was never intended and is a
# regression this file now catches.
INHERITED_DEFAULT = 32_768


def test_a_small_assembly_is_never_given_less_than_the_old_default():
    """Measured 2026-08-06, and caused by the first version of this fix.

    A 9-piece enclosure asked for 4096 + 9*110 = 5,086 tokens and the placement
    call died:

        placement unavailable: Gemini output was truncated: the completion stopped
        on its token limit after 3643 characters of partial output
        (output_tokens=5067)

    Before this module stated a budget it inherited 32,768 and placed 9 parts
    without trouble. Scaling with the part count is right for 341 pieces and wrong
    for 9, because the cost that does not scale -- thinking -- dominates a small
    answer. `complete_structured` documents 1,145 thinking tokens before any output
    on a high-thinking call, which is a quarter of what that assembly was given for
    everything.

    So the budget only ever grows.
    """

    for part_count in (1, 2, 9, 13, 50):
        assert placement_token_budget(part_count) >= INHERITED_DEFAULT, (
            f"{part_count} parts were given less than the inherited default"
        )


def test_the_budget_still_grows_for_an_assembly_that_needs_more():
    """The floor must not flatten the scaling that this fix exists for."""

    assert placement_token_budget(341) > INHERITED_DEFAULT
    assert placement_token_budget(341) > placement_token_budget(9)


# --- the bytes-per-token figure, measured instead of assumed -------------------

# Measured 2026-08-06 from a real truncation, which reports both numbers:
#
#   "the completion stopped on its token limit after 43301 characters of partial
#    output (output_tokens=21898)"
#
# 43301 / 21898 = 1.977 bytes per token. The first version of this file assumed 3.4,
# which is a plausible figure for prose and wrong for dense JSON: structural
# characters tokenize far worse than words. Every per-part estimate built on 3.4 was
# therefore 1.7x too small.
MEASURED_BYTES_PER_TOKEN = 1.977


def test_the_budget_holds_a_341_piece_assembly_at_the_measured_density():
    """The V8 decomposition, costed with the ratio a truncation actually reported."""

    records = 341 * MEASURED_RECORD_BYTES / MEASURED_BYTES_PER_TOKEN
    assert placement_token_budget(341) > records, (
        f"341 placements need {records:.0f} tokens of records alone at the measured "
        f"density; the budget offers {placement_token_budget(341)}"
    )


def test_the_run_that_truncated_would_now_fit():
    """163 pieces asked for 22,026 tokens and died at output_tokens=21898."""

    needed = 163 * MEASURED_RECORD_BYTES / MEASURED_BYTES_PER_TOKEN
    assert placement_token_budget(163) > needed
    assert placement_token_budget(163) > 22_026
