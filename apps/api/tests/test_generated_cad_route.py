"""The API must reach the real pipeline, and must not reroute anyone onto it silently.

Measured 2026-07-31: no file under `apps/` referenced `GeneratedCadExecutor`,
`allocate_dimensions` or `run_assembly`. The API planned with `use_model=False` and
dispatched to the legacy composer at mockup tier, keyed by product family -- so the
surface a person can actually open ran a different and older path than the one that
works. These tests exist so that cannot silently return.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def test_the_opt_in_predicate_is_the_cli_s_own():
    """One definition of the opt-in, not two. A second copy is a second thing to
    drift, and this codebase has been bitten by exactly that repeatedly."""

    from agent_orchestrator.generated_cad import is_generated_cad_opt_in

    from api.main import _wants_generated_cad

    for text in (
        "Experimental generated CAD: a bracket; overall 10 x 10 x 10 mm",
        "a bracket; overall 10 x 10 x 10 mm",
        "",
    ):
        assert _wants_generated_cad(text) == bool(is_generated_cad_opt_in(text))


def test_a_plain_brief_is_not_rerouted_onto_an_experimental_path():
    """Generated CAD is explicitly experimental. Silently moving every existing caller
    onto it would be a change nobody asked for."""

    from api.main import _wants_generated_cad

    assert not _wants_generated_cad("a desk with four legs; overall 1400 x 700 x 750 mm")


def test_the_api_calls_run_assembly_rather_than_reimplementing_it():
    """Extracted, not copied. If this ever stops importing the shared entry point,
    the API has grown a second pipeline that will drift from the CLI."""

    import inspect

    from api.main import _execute_generated

    source = inspect.getsource(_execute_generated)
    assert "from make_assembly import _assembly_succeeded, run_assembly" in source
    assert "run_assembly(" in source


def test_a_partial_result_is_never_reported_as_passed():
    """`passed` delegates to the shared strict assembly-success contract."""

    import inspect

    from api.main import _execute_generated

    source = inspect.getsource(_execute_generated)
    assert "passed=_assembly_succeeded(outcome)" in source
    assert "partial=outcome.authored != outcome.part_count" in source


def test_the_pipeline_entry_point_is_importable_and_returns_an_outcome():
    """A route that cannot import its own pipeline is not wired to anything."""

    from make_assembly import AssemblyOutcome, run_assembly

    signature = inspect_signature(run_assembly)
    assert signature.return_annotation in {"AssemblyOutcome", AssemblyOutcome}
    for required in ("request", "out_root", "report"):
        assert required in signature.parameters


def inspect_signature(func):
    import inspect

    return inspect.signature(func)


@pytest.mark.parametrize(
    "field", ["run_dir", "parts", "passed", "partial", "state", "tier"]
)
def test_the_route_reports_every_field_the_job_contract_expects(field):
    """The legacy composer's `job_fields()` defines what a finished run carries. A new
    executor that omits one leaves the run record incomplete in a way only a reader
    would notice."""

    import inspect

    from api.main import _execute_generated

    assert f'{field}=' in inspect.getsource(_execute_generated)
