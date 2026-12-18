"""Behaviour lives in the predicate, not the modal verb.

`_NON_INSPECTION_REQUIREMENT_PATTERNS` decides which requirement wording asserts
behaviour a static solid cannot prove. It used to match:

  - bare `must` / `shall` / `should`, the canonical requirement verbs of every
    ISO/IEEE specification, and
  - bare `that` / `which`, and `for` / `to` followed by any word at all.

Measured 2026-07-30, the planner emits "The plate shall have a length of 600 mm."
-- the most measurable claim possible -- and it was classified behavioural purely
for containing `shall`. Every requirement the planner writes contains `shall`, so
every requirement was behavioural and no part could publish. That is the root cause
of the owner's "no matter what prompt I put, it fails, for weeks".

These tests pin BOTH directions. The first half is the bug. The second half is the
coverage that must survive, so this correction cannot decay into a weakening.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.generated_cad import _NON_INSPECTION_REQUIREMENT_PATTERNS


def is_behavioral(wording: str) -> bool:
    return any(pattern.search(wording) for pattern in _NON_INSPECTION_REQUIREMENT_PATTERNS)


# ---- the bug: normative modality is not behaviour ------------------------


@pytest.mark.parametrize(
    "wording",
    [
        "The plate shall have a length of 600 mm.",
        "The plate shall have a width of 400 mm.",
        "The plate shall have a thickness of 20 mm.",
        "Overall dimensions shall be 600 mm x 400 mm x 20 mm.",
        "The bore shall be 62 mm in diameter.",
        "The component must have six 9 mm holes on a 92 mm bolt circle.",
        "The flange should be 100 mm across.",
    ],
)
def test_a_dimensional_requirement_is_not_behavioural(wording):
    """`shall have a length of 600 mm` is measurable, not behavioural.

    These are exactly the wordings the planner produces. If any is classified
    behavioural, no part can publish.
    """

    assert not is_behavioral(wording)


@pytest.mark.parametrize(
    "wording",
    [
        "the plate that is 600 mm long",
        "a bore for the shaft",
        "dimensions to the outer face",
    ],
)
def test_grammar_alone_is_not_behaviour(wording):
    """Bare `that` / `which` / `for a` / `to the` matched almost every sentence.

    They are the imprecise duplicates of the relative-clause and purpose-clause
    patterns, which detect an ACTION VERB. Keeping only the precise forms preserves
    detection; the broad forms refused everything and so detected nothing.
    """

    assert not is_behavioral(wording)


# ---- coverage that MUST survive -----------------------------------------


@pytest.mark.parametrize(
    "wording",
    [
        # load and duty: the predicate carries the claim, not the modal verb
        "The bracket shall withstand 500 N.",
        "The housing must resist corrosion in service.",
        "shall operate for 10000 cycles",
        "The gear shall sustain full torque.",
        "rated for 3000 rpm",
        # capability and purpose
        "capable of 3000 rpm",
        "intended to prevent rotation",
        "sized so that the belt clears",
        "in order to seal the joint",
        "able to carry the axle",
        # relative clause with an action verb
        "a plate that carries the bearing load",
        "a collar which retains the pin",
        # purpose clause with an action verb
        "designed to support the shaft",
        "a slot for mounting the motor",
        # fitness and quality adjectives
        "a durable water-proof housing",
        "the cover shall be air-tight",
        "a self-locking nut",
        "an ergonomic grip",
        "a corrosion-resistant finish",
    ],
)
def test_genuine_behavioural_wording_still_fails_closed(wording):
    """Each asserts something a rendered solid cannot show.

    Load capacity, duty life, capability, purpose, and fitness for service are all
    real claims. If any stopped matching, the gate would have been weakened rather
    than corrected -- which is the whole distinction this change rests on.
    """

    assert is_behavioral(wording)


def test_dropping_modality_did_not_drop_load_claims():
    """The specific risk of removing `shall`: "shall withstand" must still match.

    Bare modality is gone, so a load claim has to be caught on its predicate. This
    is the pair that proves it is.
    """

    assert not is_behavioral("The plate shall have a length of 600 mm.")
    assert is_behavioral("The plate shall withstand 500 N.")
