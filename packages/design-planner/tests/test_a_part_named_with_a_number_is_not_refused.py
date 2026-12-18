"""A part whose name starts with a digit cost an entire run its geometry.

Measured 2026-08-06 on the unseen Geneva indexer, run 12, verbatim:

    allocation unavailable: dimensional allocation failed after 4 attempts:
      parts.4: Value error, part_key must be a lowercase-hyphen identifier;
      got '4-slot-geneva-star-wheel'
    refusing to author without dimensions; every part would fail

    0/10 parts PUBLISHED · 0/10 geometry verified · $0.0000

Ten parts, none built. The plan named the central component "4-Slot Geneva Star Wheel" --
which is what it is called -- and the key rule requires a LEADING LETTER:

    _IDENTIFIER = re.compile(r"^[a-z][a-z0-9-]{0,63}$")

so a slug beginning with a digit is rejected, allocation fails, and the run refuses to author
anything at all because no part has dimensions.

THIS IS NOT A NAMING CONVENTION QUESTION. Engineering names begin with numbers constantly: a
4-slot Geneva wheel, a 6-bolt flange, a 90-degree elbow, an 8-32 screw. Refusing them is
refusing the domain's own vocabulary, and the cost is not one part -- allocation is
all-or-nothing, so a single bad key takes the whole assembly.

WHAT THE RULE IS ACTUALLY FOR is that a key be a stable, lowercase, hyphen-separated
identifier with no spaces, no case to normalise and no punctuation to escape. A leading digit
breaks none of that. It is only a problem for a language that needs identifiers to be valid
variable names, and nothing here uses these as variable names.

The rest of the rule stays exactly as it was: lowercase, digits and hyphens only, bounded
length, non-empty.
"""

from __future__ import annotations

import pytest

from design_planner import dimensional_allocation, spatial_placement, typed_requirements

MODULES = (dimensional_allocation, spatial_placement, typed_requirements)


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_a_leading_digit_is_accepted(module):
    """The exact key that cost run 12 its ten parts."""

    assert module._IDENTIFIER.fullmatch("4-slot-geneva-star-wheel"), (
        f"{module.__name__} still refuses a part named for its own geometry"
    )


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
@pytest.mark.parametrize(
    "key", ["6-bolt-flange", "90-degree-elbow", "8-32-screw", "2mm-shim"]
)
def test_engineering_names_that_start_with_numbers(module, key):
    """A domain where this is ordinary, not exotic."""

    assert module._IDENTIFIER.fullmatch(key)


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_an_ordinary_key_still_matches(module):
    """The common case is untouched."""

    assert module._IDENTIFIER.fullmatch("driver-crank-arm")


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
@pytest.mark.parametrize(
    "bad", ["Driver-Crank", "driver crank", "driver_crank", "", "driver.crank", "-lead"]
)
def test_what_the_rule_is_actually_for_still_holds(module, bad):
    """Lowercase, hyphen-separated, no spaces, no punctuation, non-empty, no leading hyphen."""

    assert not module._IDENTIFIER.fullmatch(bad)


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_the_length_bound_survives(module):
    """A key is an identifier in a durable record, not a sentence."""

    assert not module._IDENTIFIER.fullmatch("a" * 200)
