"""`JSONDecodeError` alone cannot tell a fenced answer from a truncated one.

Measured 2026-08-06. Once the selection failure started printing the cause it already
carried, three runs of the same defect resolved to one word:

    invalid_selection_output; recipe_id=none; missing_keys=none; cause=JSONDecodeError

That is a large step -- it ruled out the token budget I had spent an hour on -- and it is
still not a diagnosis. A `JSONDecodeError` at character 0 means the answer never started as
JSON: a markdown fence, or prose in front of it, and the remedy is to strip or to constrain
the decoding. A `JSONDecodeError` a thousand characters in means the answer STARTED as JSON
and stopped, which is truncation wearing a different exception, and the remedy is the
opposite one. The two are indistinguishable from the type alone, and guessing between them
is what produced the wrong fix the first time.

`json.JSONDecodeError` carries `.pos` and `.msg` -- an integer offset and one of a fixed set
of parser strings ("Expecting value", "Unterminated string starting at", "Expecting ','
delimiter"). Neither is model output. `calllog.py` holds the line that exception types,
token and cost metadata and SHA-256 digests are persisted and that prompt and output bodies
never are; an offset and a parser's own message are on the diagnosis side of it, exactly as
the field paths already taken from a `ValidationError` are.

WHAT MUST NOT CROSS is the text the parser was looking at. `.doc` holds the whole model
answer and is never read here.
"""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel

from recipe_library.selection import _decode_diagnostic


def _decode_error(payload: str) -> json.JSONDecodeError:
    try:
        json.loads(payload)
    except json.JSONDecodeError as error:
        return error
    raise AssertionError(f"{payload!r} parsed successfully")


def test_a_fenced_answer_is_distinguishable_from_a_truncated_one():
    """The whole point. Two failures, one exception type, opposite remedies."""

    fenced = _decode_diagnostic(_decode_error("```json\n{\"a\": 1}\n```"))
    truncated = _decode_diagnostic(_decode_error('{"recipe_id": "rcp-abc", "para'))

    assert fenced != truncated, (
        "a fence and a truncation produced the identical diagnostic; the type alone "
        f"cannot separate them: {fenced}"
    )


def test_the_offset_is_reported():
    """Character 0 is 'never started'. Character 900 is 'stopped'."""

    diagnostic = _decode_diagnostic(_decode_error("not json at all"))

    assert "0" in diagnostic
    assert "JSONDecodeError" in diagnostic


def test_the_parser_message_is_reported():
    """One of a fixed set of parser strings, and it names the shape of the failure."""

    diagnostic = _decode_diagnostic(_decode_error('{"a": "unterminated'))

    assert "Unterminated string" in diagnostic


def test_the_model_output_never_crosses():
    """`.doc` is the entire answer the parser was reading. It must not appear."""

    secret = "rcp-secret-recipe-name-that-is-content"
    diagnostic = _decode_diagnostic(_decode_error(f'{{"id": "{secret}"'))

    assert secret not in diagnostic


def test_a_validation_error_still_reports_its_field_paths():
    """The behaviour that already existed must be untouched."""

    class _Model(BaseModel):
        recipe_id: str

    with pytest.raises(Exception) as excinfo:
        _Model.model_validate({})

    diagnostic = _decode_diagnostic(excinfo.value)

    assert "ValidationError" in diagnostic
    assert "recipe_id" in diagnostic


def test_the_diagnostic_stays_bounded():
    """It is content-addressed into the routing payload and printed into a log line."""

    diagnostic = _decode_diagnostic(_decode_error('{"a": ' + '"x"' * 5_000))

    assert len(diagnostic) <= 300
