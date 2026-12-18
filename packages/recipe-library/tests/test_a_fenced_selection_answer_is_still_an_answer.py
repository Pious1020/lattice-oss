"""A correct selection wrapped in a markdown fence was being thrown away.

Measured 2026-08-06 by calling the live selection path directly, after the diagnostic was
extended to report a JSON failure's offset:

    prompt bytes: 25221 catalog: 17
    output tokens: 1936 chars: 141
    first 70 repr: '```json\\n{\\n  "action": "raw_authoring",\\n  "reason_code": "no_covered_re'
    DIAGNOSTIC: JSONDecodeError: Expecting value at char 0

CHARACTER 0. Not truncation -- the answer never started as JSON because three backticks
came first. And the object inside the fence is CORRECT: `raw_authoring` with
`no_covered_recipe` is the selector doing its job and reporting that no catalogued family
covers a tri-metal journal bearing.

WHAT THIS COST. Three consecutive V8 runs lost parts to it: 16 of the first 25, then 13 of
the first 28, then 7 of the first 11. Every one of those was recorded as
`invalid_selection_output` -- a phrase that says the model answered badly. The model
answered correctly and the host discarded it over punctuation.

WHY IT STARTED. Fencing appeared when every router tier moved to thinking=high on
2026-08-06. This call cannot be schema-constrained the way `complete_structured` calls are:
it goes through `call_with_usage_bounded`, which carries no `response_schema` down the
bounded transport. So the decoder tolerates the wrapper instead.

NOT A NEW IDEA IN THIS REPOSITORY. `generation_loop.prompting.normalize_model_output`
already strips exactly this wrapper off authored CAD source, for exactly this reason. It is
reimplemented here rather than imported because recipe-library sits BELOW generation-loop
and must not depend upward; the duplication is six lines of punctuation handling, not a
duplicated fact about the domain.

BOUNDED TOLERANCE. Only a leading fence and a trailing fence are removed. Prose around the
JSON is still a failure, and still says so -- a model that explains itself instead of
answering has not answered, and quietly digging an object out of a paragraph would hide
that.
"""

from __future__ import annotations

import pytest

from recipe_library.selection import _decode_proposal

CLEAN = (
    '{"schema_version": "lattice.recipe-selection-proposal.v1", "action": "raw_authoring", '
    '"reason_code": "no_covered_recipe"}'
)


def test_the_fenced_answer_measured_on_the_live_path_decodes():
    """The exact shape the provider returned, backticks and language tag."""

    proposal = _decode_proposal(f"```json\n{CLEAN}\n```")

    assert proposal is not None


def test_a_bare_fence_without_a_language_tag_decodes():
    """The other form providers emit."""

    assert _decode_proposal(f"```\n{CLEAN}\n```") is not None


def test_an_unfenced_answer_is_unaffected():
    """The path that already worked must not change."""

    assert _decode_proposal(CLEAN) is not None


def test_surrounding_whitespace_is_tolerated():
    assert _decode_proposal(f"\n\n{CLEAN}\n\n") is not None


@pytest.mark.parametrize(
    "prose",
    [
        f"Here is my selection:\n{CLEAN}",
        f"{CLEAN}\nI chose raw authoring because no family matched.",
    ],
)
def test_prose_around_the_answer_is_still_a_failure(prose):
    """A model that explains instead of answering has not answered.

    Digging the object out of a paragraph would hide that, and the next thing it explains
    might be why it ignored the schema.
    """

    with pytest.raises(Exception):
        _decode_proposal(prose)


def test_a_fence_around_nothing_is_still_a_failure():
    """An empty answer must not become a silent success."""

    with pytest.raises(Exception):
        _decode_proposal("```json\n\n```")
