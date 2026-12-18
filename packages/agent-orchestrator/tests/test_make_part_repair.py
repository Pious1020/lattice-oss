from __future__ import annotations

import sys
from pathlib import Path

import make_part
from agent_orchestrator.generated_cad import GeneratedCadExecutionError
from model_router.clients.zai_client import ZAIRateLimitError


class _RecordingExecutor:
    def __init__(self, failures: list[GeneratedCadExecutionError]) -> None:
        self.calls: list[dict[str, object]] = []
        self._failures = failures

    def execute(self, *_args, **kwargs):
        self.calls.append(kwargs)
        raise self._failures.pop(0)


def _run_cli(
    executor: _RecordingExecutor,
    *,
    tmp_path: Path,
    monkeypatch,
) -> int:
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
    return make_part.main()


def test_make_part_passes_observed_report_findings_to_next_repair_prompt(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    report = {
        "feature_inspections": [
            {
                "feature_id": "requested-02-3-ring-grooves",
                "status": "fail",
                "note": "outer surface completely smooth; no ring grooves",
            }
        ],
        "measured_checks": [
            {
                "check_id": "piston_domed_crown",
                "tool_id": "piston_domed_crown",
                "status": "verified_wrong",
                "message": "top surface perfectly flat rather than domed",
                "expected": {"domed": True, "minimum_extension_mm": 4.0},
                "actual": {"domed": False, "extension_mm": 0.0},
                "method": "opencascade_convex_axial_end_profile",
                "failure_location_mm": [0.0, 0.0, 70.0],
            }
        ],
    }
    executor = _RecordingExecutor(
        [
            GeneratedCadExecutionError("feature:requested-02-3-ring-grooves:fail", verification_report=report),
            GeneratedCadExecutionError("no metrology exists", repairable=False),
        ]
    )

    assert _run_cli(executor, tmp_path=tmp_path, monkeypatch=monkeypatch) == 1
    assert len(executor.calls) == 2
    feedback = executor.calls[1]["prior_failure"]
    assert "Independent CAD verification gaps:" in feedback
    assert "outer surface completely smooth; no ring grooves" in feedback
    assert "source location=not reported by verifier" in feedback
    assert "top surface perfectly flat rather than domed" in feedback
    assert 'actual={"domed":false,"extension_mm":0.0}' in feedback
    assert 'expected={"domed":true,"minimum_extension_mm":4.0}' in feedback
    assert "geometry location mm=[0.0,0.0,70.0]" in feedback
    assert "opencascade_convex_axial_end_profile" in feedback
    assert executor.calls[0]["generation"] == executor.calls[1]["generation"]
    assert executor.calls[0]["execution_id"] != executor.calls[1]["execution_id"]
    assert "next repair feedback:" in capsys.readouterr().out


def test_make_part_stops_immediately_on_nonrepairable_failure(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    executor = _RecordingExecutor(
        [GeneratedCadExecutionError("required check is not_verifiable", repairable=False)]
    )

    assert _run_cli(executor, tmp_path=tmp_path, monkeypatch=monkeypatch) == 1
    assert len(executor.calls) == 1
    captured = capsys.readouterr()
    assert "non-repairable; required verification remains failed" in captured.out
    assert "retries stopped because the executor marked this failure non-repairable" in captured.err


def test_make_part_keeps_provider_transport_failure_out_of_authoring_feedback(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    rate_limited = ZAIRateLimitError(429, retry_after_s=0.0)
    first = GeneratedCadExecutionError("vision inspection failed with ZAIRateLimitError")
    first.__cause__ = rate_limited
    executor = _RecordingExecutor(
        [
            first,
            GeneratedCadExecutionError("required check is not_verifiable", repairable=False),
        ]
    )

    assert _run_cli(executor, tmp_path=tmp_path, monkeypatch=monkeypatch) == 1
    assert len(executor.calls) == 2
    assert executor.calls[1]["prior_failure"] == ""
    assert executor.calls[0]["generation"] == executor.calls[1]["generation"]
    captured = capsys.readouterr()
    assert "attempt 1/5 not_attempted" in captured.out
    assert "0 repair attempts consumed" in captured.out
    assert "FAILED after 2 attempts" not in captured.err


def test_make_part_treats_containment_setup_as_not_attempted(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    executor = _RecordingExecutor(
        [
            GeneratedCadExecutionError(
                "generated part did not pass deterministic generation checks: "
                "contained CAD execution failed "
                "(setup_error/ContainmentSetupError): sandbox unavailable"
            ),
            GeneratedCadExecutionError(
                "required check is not_verifiable", repairable=False
            ),
        ]
    )

    assert _run_cli(executor, tmp_path=tmp_path, monkeypatch=monkeypatch) == 1
    assert len(executor.calls) == 2
    assert executor.calls[1]["prior_failure"] == ""
    captured = capsys.readouterr()
    assert "attempt 1/5 not_attempted" in captured.out
    assert "0 repair attempts consumed" in captured.out


def test_make_part_bounds_infrastructure_retries_without_consuming_repairs(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    failures: list[GeneratedCadExecutionError] = []
    for _ in range(make_part.MAX_INFRASTRUCTURE_FAILURES):
        rate_limited = ZAIRateLimitError(429, retry_after_s=0.0)
        failure = GeneratedCadExecutionError("vision provider returned HTTP 429")
        failure.__cause__ = rate_limited
        failures.append(failure)
    executor = _RecordingExecutor(failures)

    assert _run_cli(executor, tmp_path=tmp_path, monkeypatch=monkeypatch) == 1
    assert len(executor.calls) == make_part.MAX_INFRASTRUCTURE_FAILURES
    assert {call["generation"] for call in executor.calls} == {
        executor.calls[0]["generation"]
    }
    assert len({call["execution_id"] for call in executor.calls}) == len(executor.calls)
    assert all(call["prior_failure"] == "" for call in executor.calls)
    captured = capsys.readouterr()
    assert f"infrastructure failure {make_part.MAX_INFRASTRUCTURE_FAILURES}/" in captured.out
    assert "0 repair attempts consumed" in captured.out
    assert "NOT_ATTEMPTED after 3 infrastructure failures" in captured.err
    assert "FAILED after" not in captured.err
