"""The closed vocabulary and the 5-word bound exist to serve the vision gate.

Measured 2026-08-06 on the 311-piece V8. Every one of 30 designs reached the CAD author
under the same title, `"Generated engineering CAD part"`, and a description built from one
primitive shape word:

    valve spring    -> "hollow cylinder; material: 304 stainless steel; machined; ..."
    flywheel        -> "circular plate; ..."
    main cap bolt   -> "cylindrical shaft; ..."
    timing chain    -> "hollow box; ..."

and built exactly that. The three bolts came out at `bounding_box_fill_ratio` 0.785, which
is pi/4 -- a perfect cylinder inscribed in a square box. The bearing cap came out at 1.000
with 6 faces. The model was not underperforming; it was obeying a brief from which the part
had been deleted.

BOTH CONSTRAINTS ARE REAL AND BOTH ARE STATED. `GEOMETRY_VOCABULARY` is closed because the
host routes every word of a brief clause against `cad_verification._VISIBLE_GEOMETRY_TOKENS`
and an unroutable word becomes an unmet semantic obligation. `MAX_DESCRIPTION_WORDS` is 5
because every word becomes a feature the VISION INSPECTOR must confirm on a render, and a
connecting rod whose geometry verified correct was refused on four of them at once.

READ THAT REASON AGAIN. Both fences are downstream of vision. Neither is a claim about what
the author can build -- 306 CadQuery methods are permitted and none denied. They bound how
many ways a rendered image can refuse a part that is right.

So with `--no-vision` the fences are guarding a gate that is not there, and the run cannot
answer the only question worth asking: what does this system build when it is told what the
part IS? `LATTICE_UNGATED_GEOMETRY=1` answers it.

THIS IS A DIAGNOSTIC SWITCH AND THE COST IS STATED. The brief is the claim source: every
clause in it becomes a mandatory requirement. A rich description therefore manufactures
requirements that a vision-less run cannot settle, so PUBLICATION WILL FALL and the run
measures GEOMETRY, not publication. Default off. Nothing changes unless the variable is set.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from design_planner import dimensional_allocation as da

RICH = "hexagonal flanged bolt head with a threaded shank and a washer face"


def _part(description: str) -> dict[str, object]:
    return {
        "part_key": "main-cap-bolt-1",
        "part_name": "Main Cap Fastener Bolt 1",
        "geometric_description": description,
        "manufacturing_process": "machined",
        "manufacturing_process_basis": "assumed",
        "manufacturing_process_derivation": "a turned fastener is machined",
        "material": "grey cast iron",
        "material_basis": "assumed",
        "material_derivation": "cast iron suits the duty",
        "dimensions": [
            {
                "axis": axis,
                "value_mm": 16.0,
                "basis": "assumed",
                "derivation": "assumed for the diagnostic",
            }
            for axis in ("x", "y", "z")
        ],
    }


def test_the_closed_vocabulary_still_binds_by_default(monkeypatch):
    """The measured trade is the default and stays the default."""

    monkeypatch.delenv("LATTICE_UNGATED_GEOMETRY", raising=False)

    with pytest.raises(ValidationError, match="may use only these words"):
        da.AllocatedPart.model_validate(_part(RICH))


def test_the_word_bound_still_binds_by_default(monkeypatch):
    """Five words, because each one is an independent way to refuse a correct part."""

    monkeypatch.delenv("LATTICE_UNGATED_GEOMETRY", raising=False)

    with pytest.raises(ValidationError, match="every word becomes"):
        da.AllocatedPart.model_validate(_part("hollow rectangular block bore deck wall"))


def test_the_ungated_switch_lets_the_part_be_named(monkeypatch):
    """The whole point: say what the part IS, not which primitive it resembles."""

    monkeypatch.setenv("LATTICE_UNGATED_GEOMETRY", "1")

    allocation = da.AllocatedPart.model_validate(_part(RICH))

    assert allocation.geometric_description == RICH


def test_the_ungated_prompt_stops_handing_over_the_closed_list(monkeypatch):
    """A prompt that still prints the 47 words teaches the fence back in."""

    monkeypatch.setenv("LATTICE_UNGATED_GEOMETRY", "1")

    prompt = da.build_allocation_prompt("a V8 engine", [{"key": "b", "name": "Bolt"}], [])

    assert "may use only these words" not in prompt
    assert "AT MOST 5 words" not in prompt
    assert "chamfer, circular, crown" not in prompt, "the closed list is still being handed over"


def test_the_default_prompt_is_unchanged(monkeypatch):
    """The fence is only lifted when asked for."""

    monkeypatch.delenv("LATTICE_UNGATED_GEOMETRY", raising=False)

    prompt = da.build_allocation_prompt("a V8 engine", [{"key": "b", "name": "Bolt"}], [])

    assert "AT MOST 5 words" in prompt
    assert "chamfer, circular, crown" in prompt


def test_a_hex_bolt_still_earns_its_measured_constraint(monkeypatch):
    """The one gate that is NOT vision keeps working, and now it can finally fire.

    `_HEX_TERMS` reads feature words back out of the description and demands six planar
    faces -- a measurement, not a render. It has never fired on a real run, because the
    same module forbids the planner from putting a feature word there. Under the switch it
    can, and a 0.785 cylinder is refused by arithmetic rather than by opinion.
    """

    monkeypatch.setenv("LATTICE_UNGATED_GEOMETRY", "1")

    assert da._HEX_TERMS & da._description_words(RICH)
