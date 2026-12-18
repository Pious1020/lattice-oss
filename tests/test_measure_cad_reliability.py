from __future__ import annotations

import json
import urllib.request
from collections.abc import Mapping
from email.message import Message
from pathlib import Path

import pytest

from scripts import measure_cad_reliability as reliability


def _brief(brief_id: str = "plate-test") -> dict[str, object]:
    return {
        "id": brief_id,
        "archetype": "plate",
        "brief": "Create a 10 mm square plate 1 mm thick.",
        "exercises": ["extrusion"],
        "checkable": ["10 x 10 x 1 mm envelope"],
    }


def test_load_briefs_rejects_duplicate_ids(tmp_path: Path) -> None:
    path = tmp_path / "briefs.json"
    path.write_text(
        json.dumps({"schema_version": 1, "briefs": [_brief(), _brief()]}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate brief id"):
        reliability.load_briefs(path)


def test_provider_header_capture_records_success_headers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = Message()
    headers["x-ratelimit-limit-requests"] = "100"
    headers["x-ratelimit-remaining-requests"] = "42"
    headers["retry-after"] = "3"
    headers["server"] = "not-captured"

    class Response:
        status = 200

        def getcode(self) -> int:
            return self.status

    response = Response()
    response.headers = headers
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_args, **_kwargs: response)
    rate_log = tmp_path / "rate.jsonl"

    with reliability._trial_environment(rate_log, "trial-1"):
        with reliability._capture_provider_headers():
            assert urllib.request.urlopen("https://api.z.ai/example") is response

    records = reliability._read_jsonl(rate_log)
    assert records == [
        {
            "observed_at": records[0]["observed_at"],
            "provider": "zai",
            "rate_limit_headers": {
                "retry-after": ["3"],
                "x-ratelimit-limit-requests": ["100"],
                "x-ratelimit-remaining-requests": ["42"],
            },
            "response_observed": True,
            "status_code": 200,
            "trial_id": "trial-1",
        }
    ]


def test_provider_header_capture_records_rate_limited_response(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = Message()
    headers["retry-after"] = "9"
    headers["x-ratelimit-remaining-tokens"] = "0"

    def raise_rate_limit(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.HTTPError(
            "https://api.cerebras.ai/v1/chat/completions",
            429,
            "rate limited",
            headers,
            None,
        )

    monkeypatch.setattr(urllib.request, "urlopen", raise_rate_limit)
    rate_log = tmp_path / "rate.jsonl"

    with reliability._trial_environment(rate_log, "trial-429"):
        with reliability._capture_provider_headers():
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen("https://api.cerebras.ai/v1/chat/completions")

    [record] = reliability._read_jsonl(rate_log)
    assert record["provider"] == "cerebras"
    assert record["status_code"] == 429
    assert record["response_observed"] is True
    assert record["rate_limit_headers"] == {
        "retry-after": ["9"],
        "x-ratelimit-remaining-tokens": ["0"],
    }


def test_exception_details_retain_real_nested_messages() -> None:
    try:
        try:
            raise ValueError("provider returned malformed tool arguments")
        except ValueError as exc:
            raise RuntimeError("CAD authoring failed") from exc
    except RuntimeError as exc:
        details = reliability._exception_details(exc)

    assert details["message"] == "CAD authoring failed"
    assert details["chain"] == [
        {"type": "builtins.RuntimeError", "message": "CAD authoring failed"},
        {
            "type": "builtins.ValueError",
            "message": "provider returned malformed tool arguments",
        },
    ]
    assert "provider returned malformed tool arguments" in details["traceback"]


def test_run_suite_uses_a_fresh_store_root_for_every_trial(tmp_path: Path) -> None:
    observed: list[Path] = []

    def fake_executor(
        brief: Mapping[str, object],
        trial_index: int,
        trial_id: str,
        trial_root: Path,
    ) -> dict[str, object]:
        observed.append(trial_root)
        return {
            "trial_id": trial_id,
            "brief_id": brief["id"],
            "archetype": brief["archetype"],
            "trial_index": trial_index,
            "passed": True,
            "status": "completed",
            "wall_time_seconds": 1.0,
            "cost_usd": 0.25,
            "provider_rate_limit_telemetry_complete": True,
        }

    results = reliability.run_suite(
        [_brief("plate-one"), _brief("plate-two")],
        trials=2,
        work_root=tmp_path,
        executor=fake_executor,
    )

    assert len(results) == 4
    assert len(set(observed)) == 4
    assert all(path.is_dir() for path in observed)
    assert all(path.parent.parent == tmp_path for path in observed)


def test_summary_reports_archetype_rates_cost_and_missing_telemetry() -> None:
    results = [
        {
            "archetype": "plate",
            "passed": True,
            "wall_time_seconds": 2.0,
            "cost_usd": 0.3,
            "provider_rate_limit_telemetry_complete": True,
        },
        {
            "archetype": "plate",
            "passed": False,
            "wall_time_seconds": 4.0,
            "cost_usd": 0.2,
            "provider_rate_limit_telemetry_complete": False,
        },
        {
            "archetype": "tube",
            "passed": True,
            "wall_time_seconds": 3.0,
            "cost_usd": 0.4,
            "provider_rate_limit_telemetry_complete": True,
        },
    ]

    summary = reliability.summarize(results)

    assert summary["overall"] == {
        "trials": 3,
        "passes": 2,
        "failures": 1,
        "pass_rate": 0.666667,
        "wall_time_seconds": {"mean": 3.0, "p50": 3.0, "p95": 4.0},
        "cost_usd": 0.9,
        "missing_rate_limit_telemetry": 1,
    }
    assert summary["by_archetype"]["plate"]["pass_rate"] == 0.5


def test_summary_excludes_provider_rate_limits_from_product_failures() -> None:
    summary = reliability.summarize(
        [
            {
                "archetype": "plate",
                "passed": False,
                "wall_time_seconds": 1.0,
                "cost_usd": 0.0,
                "failure": {
                    "type": "provider_rate_limited",
                    "message": "retry budget exhausted",
                },
                "provider_rate_limit_telemetry_complete": True,
            }
        ]
    )
    assert summary["overall"]["failures"] == 0
    assert summary["overall"]["provider_rate_limited"] == 1
    assert summary["overall"]["product_failures"] == 0


def test_dry_run_needs_no_credentials(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    briefs = tmp_path / "briefs.json"
    briefs.write_text(
        json.dumps({"schema_version": 1, "briefs": [_brief()]}),
        encoding="utf-8",
    )

    exit_code = reliability.main(
        [
            "--briefs",
            str(briefs),
            "--trials",
            "3",
            "--output",
            str(tmp_path / "results.json"),
            "--dry-run",
        ]
    )

    assert exit_code == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["total_trials"] == 3
    assert plan["driver"] == "direct_production_coordinator"
    assert plan["replay_cache_defeat"] == "fresh production store root per trial"
    assert not (tmp_path / "results.json").exists()
