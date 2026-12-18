from __future__ import annotations

import sys
from pathlib import Path

import pytest

import make_part
from agent_orchestrator.generated_cad import GeneratedCadExecutionError


class _AlwaysFailingExecutor:
    def __init__(self) -> None:
        self.calls = 0

    def execute(self, *_args, **_kwargs):
        self.calls += 1
        raise GeneratedCadExecutionError("fixture generation failed")


def test_no_vision_help_states_that_publication_is_unavailable(
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(sys, "argv", ["make_part.py", "--help"])

    with pytest.raises(SystemExit) as captured_exit:
        make_part.main()

    assert captured_exit.value.code == 0
    help_text = capsys.readouterr().out
    normalized_help = " ".join(help_text.split())
    assert "--no-vision is diagnostic-only" in normalized_help
    assert "cannot produce a publishable result" in normalized_help
    assert "keeps structural checks only" not in normalized_help


def test_make_part_returns_nonzero_after_all_attempts_fail(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    executor = _AlwaysFailingExecutor()
    monkeypatch.setattr(make_part, "build_executor", lambda *_args, **_kwargs: executor)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "make_part.py",
            "an engine piston with three ring grooves",
            "--out",
            str(tmp_path),
            "--no-vision",
        ],
    )

    exit_code = make_part.main()

    assert exit_code == 1
    # NOT MAX_ATTEMPTS. An identical failure message means the attempt produced no new
    # information, so `make_part` stops rather than retrying into the same wall -- the
    # source records the measurement that motivated it: "a planning capability limit
    # repeated five times in 2.3s, spending the whole repair budget on one verdict."
    #
    # This fixture always returns the same error, so it must stop early. Asserting
    # MAX_ATTEMPTS here would demand the wasteful behaviour back.
    assert 1 < executor.calls < make_part.MAX_ATTEMPTS
    captured = capsys.readouterr()
    assert "process: unresolved (not stated)" in captured.out
    assert "process-specific constraints will be reported as not evaluated" in (
        captured.out
    )
    # The message must report the attempts ACTUALLY made, not the ceiling. Saying
    # "FAILED after 5 attempts" when it stopped at 2 would misreport the run, and the
    # count is the reader's only signal that the loop gave up early on purpose.
    assert f"FAILED after {executor.calls} attempts" in captured.err
