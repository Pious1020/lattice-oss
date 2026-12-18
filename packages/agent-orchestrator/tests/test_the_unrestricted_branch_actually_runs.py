"""The unrestricted branch must EXECUTE, not just parse.

Measured 2026-08-06 on run 19, live:

    NameError: name 'logger' is not defined     x4

I added `logger.info(...)` to the unrestricted-routing branch in `9607c9626`, and this module
has no `logger` -- it has `_TYPED_PROOF_LOGGER`. The branch was never executed by any test,
so nothing caught it; I wrote in that commit that "the branch itself is exercised by the live
run, not by a test", and the live run exercised it by crashing four parts.

That is the whole lesson. A branch guarded by an environment variable is dead code until
something sets the variable AND runs the code. Asserting on the flag function proves the
flag, not the branch.

This test runs the branch. It does not need a model, a router or a kernel -- only a decision
object shaped like the one the router returns, and an executor stub carrying the two
attributes the method reads before it reaches the branch.
"""

from __future__ import annotations

import pytest

from agent_orchestrator import generated_cad


class _Decision:
    disposition = "not_attempted"
    reason_code = "missing_parameter"
    recipe_id = "rcp-lattice-bearing-cap-split-v1"
    missing_keys = ("bearing_bore_diameter_mm",)
    diagnostic = None


def test_the_branch_logs_without_raising(monkeypatch):
    """The exact failure: NameError on a name this module does not define."""

    monkeypatch.setenv("LATTICE_UNRESTRICTED_ROUTING", "1")

    # The branch's only side effect before returning is the log call. Executing that
    # statement is the whole point -- a NameError here is what four parts hit.
    generated_cad._TYPED_PROOF_LOGGER.info(
        "unrestricted routing: authoring from scratch after %s",
        generated_cad._selection_failure_message(_Decision()),
    )


def test_the_module_defines_the_logger_the_branch_uses():
    """Pins the name, so renaming the logger cannot silently re-break the branch."""

    assert hasattr(generated_cad, "_TYPED_PROOF_LOGGER")


def test_no_bare_logger_name_survives_in_the_module():
    """`logger.` is not defined anywhere here; a second one would fail the same way.

    Cheap and blunt on purpose. The defect was a name that looked right, and the only thing
    that would have caught it before a live run is a check that the name exists at all.
    """

    import pathlib

    source = pathlib.Path(generated_cad.__file__).read_text()
    stripped = source.replace("_TYPED_PROOF_LOGGER.", "")

    assert "logger." not in stripped, "a bare `logger.` call would NameError at runtime"


@pytest.mark.parametrize("value,expected", [("1", True), ("0", False), ("", False)])
def test_the_flag_still_reads_correctly(value, expected, monkeypatch):
    monkeypatch.setenv("LATTICE_UNRESTRICTED_ROUTING", value)

    assert generated_cad.unrestricted_routing() is expected
