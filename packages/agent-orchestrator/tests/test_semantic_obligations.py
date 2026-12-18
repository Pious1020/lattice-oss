"""A word is not a claim.

`_semantic_property_obligations` decides which words of a brief assert something
that geometry cannot verify. It used to route EVERY word, including grammatical
tokens, which made an ordinary brief unsatisfiable by construction:

    '600 mm by 400 mm by 20 mm'  -> unverifiable: ['by']
    'overall 600 x 400 x 20 mm'  -> unverifiable: ['x']

`_OVERALL_DIMENSIONS` REQUIRES the form `N x M x K mm`, so every brief stating an
envelope produced an obligation it could never discharge -- the system rejected the
syntax it mandates. That is why varied prompts failed for weeks regardless of
content.

These tests pin BOTH directions. Removing grammar is a bug fix; removing content
words would be a weakening, so the second half asserts coverage is intact.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.generated_cad import _semantic_property_obligations as obligations


def _words(brief: str) -> set[str]:
    return {item.split(":")[1] for item in obligations(brief)}


# ---- the bug: syntax was being read as a claim ---------------------------


@pytest.mark.parametrize(
    "brief",
    [
        "600 mm by 400 mm by 20 mm",
        "overall 600 x 400 x 20 mm",
        "flat rectangular plate, 600 mm by 400 mm by 20 mm; overall 600 x 400 x 20 mm.",
    ],
)
def test_the_mandated_envelope_format_raises_no_obligation(brief):
    """The format the parser REQUIRES must not be unsatisfiable.

    `x` and `by` are dimension separators. An obligation on them can never be
    discharged, so it blocks every enveloped brief while proving nothing.
    """

    assert obligations(brief) == ()


@pytest.mark.parametrize(
    "token", ["the", "a", "is", "are", "shall", "be", "from", "of", "and", "no"]
)
def test_grammatical_tokens_assert_nothing(token):
    assert not _words(f"flat plate {token} square face")


def test_planner_rewritten_wording_is_satisfiable():
    """The planner rewrites requirements into "The component shall be ..." wording.

    Those words are its own output, so a brief could be perfectly authored and still
    be refused for language the host itself introduced.
    """

    assert obligations("The component shall be a flat rectangular plate") == ()


# ---- coverage that MUST survive: content words are real claims -----------


def test_a_material_is_still_an_obligation():
    """Geometry cannot show what a part is made of. That must keep failing closed."""

    assert "aluminium" in _words("machined from aluminium")


def test_a_treatment_is_still_an_obligation():
    assert "machined" in _words("machined from aluminium")


@pytest.mark.parametrize(
    ("brief", "expected"),
    [
        ("a sturdy oak leg", {"sturdy", "oak", "leg"}),
        ("anodised finish", {"anodised", "finish"}),
        ("the desktop surface", {"desktop", "surface"}),
        ("polished mirror finish", {"polished", "mirror", "finish"}),
        ("food safe coating", {"food", "safe", "coating"}),
    ],
)
def test_unverifiable_content_words_still_raise_obligations(brief, expected):
    """Removing grammar must not remove real claims.

    Every one of these asserts something a rendered solid cannot settle -- a
    material, a finish, a purpose, a fitness-for-use. If any stopped raising an
    obligation, the gate would have been weakened rather than corrected.
    """

    assert expected <= _words(brief)


def test_a_purely_geometric_description_raises_nothing():
    assert obligations("flat rectangular plate square faces") == ()


def test_geometry_words_are_not_treated_as_claims():
    for word in ("flat", "rectangular", "plate", "chamfer", "bore", "hole"):
        assert not _words(word)
