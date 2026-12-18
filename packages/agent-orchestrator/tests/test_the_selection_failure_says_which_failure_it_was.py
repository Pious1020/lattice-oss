"""`invalid_selection_output` must say which of the six things went wrong.

Measured 2026-08-06. Two consecutive V8 runs lost parts to this line, 16 in the first 25 of
one run and 13 of the first 28 of the next:

    generated-CAD recipe selection is not_attempted: invalid_selection_output;
    recipe_id=none; missing_keys=none

`recipe_library.selection` already knows that message is undiagnosable, says so in the
comment on the field it added to fix it, and names the six failures that reach one `except`
clause: a recipe-discovery failure, a UTF-8 decode failure, a JSON parse failure, a
duplicate JSON key, a non-object top level, and a schema violation.

    "Measured 2026-08-05: a bracket brief failed identically on four live runs with
     'invalid_selection_output; recipe_id=none; missing_keys=none', nobody could tell which
     of the six it was, and a fix built on a guess did not change the outcome."

THE FIELD WAS ADDED AND THE MESSAGE NEVER READ IT. `SelectionDecision.diagnostic` carries
the exception type, and the field paths when a schema violation. The one place that formats
this failure prints `reason_code`, `recipe_id` and `missing_keys` and stops. So the fix
landed, the drift stayed, and the identical unusable string was still being produced three
runs later -- including on runs where I was actively trying to diagnose it and reached for
a token budget instead, because the message pointed nowhere.

This repository's second named bug class, from CLAUDE.md: "measurement runs, nobody reads
the result. Check the consumer exists."

WHAT MUST NOT CROSS. `calllog.py` holds the line that only model identifiers, token and cost
metadata, exception types and SHA-256 digests are persisted, and that prompt and output
bodies never are. `diagnostic` is built to that rule -- a type and a field path are
diagnosis, a value is content -- so surfacing it verbatim carries nothing new. The test
below pins that too, because a message is exactly where someone would later append the
model's output "just to see it".
"""

from __future__ import annotations

import pytest

from agent_orchestrator.generated_cad import _selection_failure_message


class _Decision:
    """The shape the formatter reads. Only the fields it touches."""

    def __init__(self, diagnostic: str | None, missing: tuple[str, ...] = ()) -> None:
        self.reason_code = "invalid_selection_output"
        self.recipe_id = None
        self.missing_keys = missing
        self.diagnostic = diagnostic


def test_the_message_names_the_failure_that_actually_happened():
    """The whole point: six causes, one message, and it now says which."""

    message = _selection_failure_message(_Decision("JSONDecodeError"))

    assert "JSONDecodeError" in message, message


def test_a_schema_violation_carries_its_field_paths():
    """A field path is what turns 'schema violation' into a place to look."""

    message = _selection_failure_message(
        _Decision("ValidationError: selection.parameters.bore_diameter_mm")
    )

    assert "selection.parameters.bore_diameter_mm" in message


def test_the_existing_fields_are_not_disturbed():
    """Whatever was readable before stays readable."""

    message = _selection_failure_message(_Decision("ValueError", missing=("bore_mm",)))

    assert "invalid_selection_output" in message
    assert "recipe_id=none" in message
    assert "missing_keys=bore_mm" in message


def test_no_diagnosis_reads_as_absent_rather_than_as_a_blank():
    """An empty field printed as `diagnostic=` looks like a value that was measured empty."""

    message = _selection_failure_message(_Decision(None))

    assert "diagnostic=" not in message
    assert "invalid_selection_output" in message


@pytest.mark.parametrize("hostile", ["x" * 4_000, "line\nbreak", "\x00null"])
def test_a_hostile_diagnostic_is_bounded_and_single_line(hostile):
    """This string reaches a log line and an exception message.

    The diagnostic is built inside the selection package, but it is text that travelled
    near model output, and a formatter that trusts its length is how one part's failure
    becomes an unreadable wall.
    """

    message = _selection_failure_message(_Decision(hostile))

    assert len(message) < 600
    assert "\n" not in message
    assert "\x00" not in message
