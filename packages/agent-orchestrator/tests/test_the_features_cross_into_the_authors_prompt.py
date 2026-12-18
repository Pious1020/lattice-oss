"""End to end: an allocated feature must appear in the text the author reads.

The field on `PartBrief` and the call site that fills it are two separate facts, and this
repository's most-found bug is exactly the pair that agrees in one place and not the other.
`test_the_author_is_told_the_internal_features` pins the field. This pins the WIRE.

Measured 2026-08-06: the 311-piece V8's cylinder block carried

    cylinder bore count   hole_count             equals  8
    cylinder bore size    largest_hole_diameter  equals  96

in `assembly.json`, and its authoring prompt contained neither string.
"""

from __future__ import annotations

import json

from agent_orchestrator.generated_cad import (
    GeneratedCadRequest,
    _briefed_internal_features,
)
from generation_loop.prompting import build_generation_prompt

PROVENANCE = {
    "features": [
        {
            "name": "cylinder bore count",
            "measurement": "hole_count",
            "value": 8,
            "comparison": "equals",
            "basis": "derived",
            "derivation": "4 cylinders * 2 banks = 8",
        },
        {
            "name": "cylinder bore size",
            "measurement": "largest_hole_diameter",
            "value": 96.0,
            "comparison": "equals",
            "basis": "stated",
            "derivation": "stated bore 92 plus liner wall",
        },
    ]
}

BRIEF = (
    "Experimental generated CAD: hollow block; material: aluminium; machined; "
    "overall 450 x 420 x 380 mm."
)


def _prompt(features) -> str:
    from pathlib import Path

    request = GeneratedCadRequest.from_text(BRIEF)
    brief = request.to_part_brief(output_root=Path("runs"), internal_features=features)
    return build_generation_prompt(brief, ())


def test_the_allocated_features_reach_the_prompt_text():
    """The block must be able to read its own eight bores."""

    features = _briefed_internal_features([PROVENANCE])
    assert features, "the provenance reader dropped the features"

    prompt = _prompt(features)

    assert "hole_count" in prompt
    assert "largest_hole_diameter" in prompt
    assert "cylinder bore count" in prompt


def test_the_values_survive_the_crossing():
    """A feature whose number is lost is worse than one that never arrived."""

    prompt = _prompt(_briefed_internal_features([PROVENANCE]))
    marker = prompt.find("internal_features")
    assert marker > 0
    body = prompt[marker : marker + 900]

    assert "8" in body
    assert "96" in body


def test_a_part_with_no_allocation_gets_no_feature_block():
    """A plain shaft carries no feature entries in its brief.

    The standing instruction still names the key -- it costs one paragraph and reads as
    conditional -- so this checks the BRIEF JSON, which is the part that must stay silent.
    """

    prompt = _prompt(())
    start = prompt.find("PART BRIEF:")
    brief_json = prompt[start : prompt.find("The PART BRIEF's", start)]

    assert '"internal_features"' not in brief_json


def test_the_description_still_carries_no_feature():
    """The claim source is untouched; two copies of one fact drift."""

    prompt = _prompt(_briefed_internal_features([PROVENANCE]))
    description_line = next(
        line for line in prompt.splitlines() if '"description"' in line
    )

    assert "hole_count" not in description_line
    assert "96" not in description_line
