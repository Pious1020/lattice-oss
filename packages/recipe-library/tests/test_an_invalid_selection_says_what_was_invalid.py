"""`invalid_selection_output` must say WHAT was invalid.

Measured 2026-08-05. A right-angle bracket brief failed identically on four separate live runs:

    attempt 1/5 failed (7.5s, non-repairable): generated-CAD recipe selection is
    not_attempted: invalid_selection_output; recipe_id=none; missing_keys=none

Nobody can act on that. `invalid_selection_output` is raised from a single `except` clause that
catches five unrelated failures and discards the exception:

    except (RecipeDiscoveryError, UnicodeError, ValueError, ValidationError,
            json.JSONDecodeError):
        return _not_attempted("invalid_selection_output")

So a recipe-discovery failure, a UTF-8 decode failure, a JSON parse failure, a duplicate JSON
key, a non-object top level, and a schema violation all report the same three words. A previous
investigation could not settle which one occurred, because the raw response body is not
retained, and a fix built on its inference was measured NOT to change the outcome: the bracket
brief still fails with the same message.

The repository's own rule is that a message describing a state which is not the state is worse
than no message. This message describes no state at all.

WHAT THIS PINS, AND THE LIMIT IT RESPECTS
-----------------------------------------
The decision must carry a bounded diagnostic naming the exception TYPE and, for a schema
violation, the FIELD PATHS that failed. It must NOT carry the model's output body or the
offending values. `calllog.py` states the standing constraint: "Only model identifiers,
token/cost metadata, exception types, and SHA-256 content digests are persisted. Prompt/output
bodies and credentials never are." An exception type and a field path are diagnosis; a value is
content.

The field is optional and emitted only when a diagnosis exists, because the routing payload is
content-addressed by `_selection_payload_sha256` and an always-present key would re-identify
every stored selection.
"""

from __future__ import annotations

from recipe_library.selection import route_brief_selection


def _route(model_output):
    return route_brief_selection(
        "a right-angle bracket with a 60 x 40 mm base and a 40 mm tall flange",
        model_output,
    )


def test_a_json_parse_failure_says_so() -> None:
    decision = _route("{not json at all")
    assert decision.reason_code == "invalid_selection_output"
    assert decision.diagnostic, (
        "the routing decision carries no diagnostic, so a JSON parse failure and a schema "
        "violation are indistinguishable to every reader"
    )
    assert "JSONDecodeError" in decision.diagnostic or "ValueError" in decision.diagnostic


def test_a_schema_violation_names_the_field() -> None:
    """A field path is diagnosis. A field VALUE would be content and must not appear."""

    decision = _route(
        '{"schema_version": "lattice.recipe-selection-proposal.v1",'
        ' "action": "not_attempted", "reason_code": "not_a_real_reason"}'
    )
    assert decision.reason_code == "invalid_selection_output"
    assert decision.diagnostic
    assert "reason_code" in decision.diagnostic, (
        f"the diagnostic does not name the offending field: {decision.diagnostic!r}"
    )


def test_the_diagnostic_never_carries_the_output_body() -> None:
    """THE PRIVACY GUARD. Diagnosis is a type and a field path, never the content."""

    secret = "zzsecretpayloadzz"
    decision = _route(
        '{"schema_version": "lattice.recipe-selection-proposal.v1",'
        f' "action": "not_attempted", "reason_code": "{secret}"}}'
    )
    assert decision.diagnostic
    assert secret not in decision.diagnostic, (
        "the diagnostic echoed the model's output value back into a persisted field; "
        "exception types and field paths are permitted, bodies are not"
    )


def test_the_diagnostic_is_bounded() -> None:
    """An unbounded field in a content-addressed payload is an unbounded artifact."""

    decision = _route('{"action": ' + '"x"' * 500 + "}")
    assert decision.diagnostic is None or len(decision.diagnostic) <= 300


def test_a_successful_route_carries_no_diagnostic() -> None:
    """Emitted only when non-empty. An always-present key re-identifies every stored
    selection, and the routing payload is content-addressed."""

    decision = _route(
        '{"schema_version": "lattice.recipe-selection-proposal.v1",'
        ' "action": "not_attempted", "reason_code": "unknown_parameter",'
        ' "recipe_id": "rcp-lattice-bracket-l-fillet-v1"}'
    )
    assert decision.reason_code != "invalid_selection_output"
    assert decision.diagnostic is None, (
        f"a decision that is not an invalid-output failure carries {decision.diagnostic!r}"
    )
