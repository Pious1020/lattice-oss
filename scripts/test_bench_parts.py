from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace


_SPEC = importlib.util.spec_from_file_location(
    "bench_parts", Path(__file__).with_name("bench_parts.py")
)
assert _SPEC is not None and _SPEC.loader is not None
bench_parts = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bench_parts)


def test_normal_cadquery_banner_is_not_a_cadquery_execution_failure() -> None:
    failure_class, evidence = bench_parts._classify_failure(
        "writing its own CadQuery, running contained, verifying...\n"
        "FAILED: generated CAD planning reached a truthful capability limit: unsupported"
    )

    assert failure_class == "planning-capability-limit"
    assert evidence == ["planning reached a truthful capability limit:"]


def test_positive_watertight_text_is_not_a_watertight_failure() -> None:
    failure_class, evidence = bench_parts._classify_failure(
        "[PASS] check artifact-integrity: STL watertightness verified"
    )

    assert failure_class == "other"
    assert evidence == []


def test_terminal_stderr_wins_over_earlier_attempt_output() -> None:
    stdout = "  attempt 1/5 failed: driver reported an error\n"
    stderr = "FAILED after 5 attempts: planning reached a truthful capability limit:\n"
    terminal = bench_parts._terminal_failure_output(stdout, stderr)

    assert bench_parts._classify_failure(terminal)[0] == "planning-capability-limit"
    assert bench_parts._attempt_failure_classes(stdout) == {"cadquery-exec": 1}


def test_no_generator_is_excluded_from_probability_denominator() -> None:
    summary = bench_parts._summary(
        [
            {"brief_id": "piston", "passed": True, "outcome": "pass", "failure_class": None},
            {
                "brief_id": "bearing-cap",
                "passed": None,
                "outcome": "no_generator",
                "failure_class": "no_generator",
            },
        ]
    )

    assert summary["aggregate"]["successes"] == 1
    assert summary["aggregate"]["runs"] == 1
    assert summary["aggregate"]["no_generator"] == 1
    assert summary["aggregate"]["p"] == 1.0


def test_structured_recipe_report_beats_incidental_bbox_text() -> None:
    failure_class, evidence = bench_parts._classify_recipe_report(
        {
            "missing_or_failed": [
                "feature:requested-03-20-degree-pressure-angle:not_verifiable",
                "feature:requested-06-billet:not_verifiable",
            ],
            "measured_checks": [{"check_id": "overall_envelope", "status": "pass"}],
        }
    )

    assert failure_class == "publication-evidence-unavailable"
    assert evidence == ["feature:requested-06-billet:not_verifiable"]


def test_provider_transport_is_excluded_from_every_probability() -> None:
    summary = bench_parts._summary(
        [
            {"brief_id": "piston", "passed": True, "outcome": "pass", "failure_class": None},
            {
                "brief_id": "connecting-rod",
                "passed": None,
                "outcome": "not_attempted",
                "failure_class": "provider-rate-limit",
            },
            {
                "brief_id": "crankshaft-throw",
                "passed": False,
                "outcome": "fail",
                "failure_class": "bbox-envelope",
                "brief_revision": bench_parts.BRIEF_REVISION,
            },
        ]
    )

    assert summary["aggregate"]["p"] == 1 / 2
    assert summary["aggregate"]["p_provider_available"] == 1 / 2
    assert summary["aggregate"]["p_geometry"] == 1 / 2
    assert summary["aggregate"]["provider_rate_limit_failures"] == 1
    assert summary["aggregate"]["excluded_classes"] == {"provider-rate-limit": 1}


def test_empty_vision_contract_response_is_provider_protocol() -> None:
    failure_class, _evidence = bench_parts._classify_failure(
        "recipe verification failed: ZAIResponseContentError: empty content"
    )

    assert failure_class == "vision-provider-protocol"


def test_vision_scope_failure_is_not_classified_as_geometry_failure() -> None:
    failure_class, _evidence = bench_parts._classify_recipe_report(
        {"missing_or_failed": ["feature:requested-06-billet:not_verifiable"]}
    )

    assert failure_class == "publication-evidence-unavailable"


def test_all_provider_rate_limits_leave_provider_available_probability_unset() -> None:
    summary = bench_parts._summary(
        [
            {
                "brief_id": "piston",
                "passed": None,
                "outcome": "not_attempted",
                "failure_class": "provider-rate-limit",
            }
        ]
    )

    assert summary["aggregate"]["runs"] == 0
    assert summary["aggregate"]["not_attempted"] == 1
    assert summary["aggregate"]["p"] is None
    assert summary["aggregate"]["p_geometry"] is None
    assert summary["aggregate"]["provider_available_runs"] == 0
    assert summary["aggregate"]["p_provider_available"] is None


def test_containment_and_hardlink_preflight_are_auditable_not_attempted() -> None:
    results = [
        {"brief_id": "piston", "passed": True, "outcome": "pass", "failure_class": None},
        {
            "brief_id": "connecting-rod",
            "passed": None,
            "outcome": "not_attempted",
            "failure_class": "containment-unavailable",
        },
        {
            "brief_id": "crankshaft-throw",
            "passed": None,
            "outcome": "not_attempted",
            "failure_class": "containment-hardlink-preflight",
        },
        {
            "brief_id": "camshaft-lobe",
            "passed": False,
            "outcome": "fail",
            "failure_class": "bbox-envelope",
            "brief_revision": bench_parts.BRIEF_REVISION,
        },
    ]

    summary = bench_parts._summary(results)["aggregate"]

    assert summary["scheduled_runs"] == 4
    assert summary["runs"] == 2
    assert summary["successes"] == 1
    assert summary["failures"] == 1
    assert summary["not_attempted"] == 2
    assert summary["p"] == 0.5
    assert summary["p_geometry"] == 0.5
    assert summary["failure_classes"] == {"bbox-envelope": 1}
    assert summary["excluded_classes"] == {
        "containment-hardlink-preflight": 1,
        "containment-unavailable": 1,
    }
    assert summary["geometry_excluded_classes"] == summary["excluded_classes"]


def test_hardlink_preflight_signature_wins_over_general_containment() -> None:
    failure_class, evidence = bench_parts._classify_failure(
        "ContainmentUnavailable: Darwin untrusted hardlink preflight failed"
    )

    assert failure_class == "containment-hardlink-preflight"
    assert evidence == ["hardlink preflight failed", "untrusted hardlink preflight"]
    assert bench_parts._classified_outcome(
        exit_code=1,
        failure_class=failure_class,
    ) == (None, "not_attempted")


def test_nonzero_containment_exit_is_not_a_part_failure(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        bench_parts.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="containment_error: ContainmentUnavailable\n",
        ),
    )

    result = bench_parts._run_one(
        "piston",
        "fixture brief",
        1,
        repo_root=tmp_path,
        artifacts_root=tmp_path / "artifacts",
    )

    assert result["exit_code"] == 1
    assert result["failure_class"] == "containment-unavailable"
    assert result["passed"] is None
    assert result["outcome"] == "not_attempted"


def test_ambiguous_nonzero_exit_stays_scored_against_p() -> None:
    failure_class, evidence = bench_parts._classify_failure(
        "generated part failed for a cause with no governed signature"
    )
    passed, outcome = bench_parts._classified_outcome(
        exit_code=1,
        failure_class=failure_class,
    )
    summary = bench_parts._summary(
        [
            {
                "brief_id": "piston",
                "passed": passed,
                "outcome": outcome,
                "failure_class": failure_class,
            }
        ]
    )["aggregate"]

    assert failure_class == "other"
    assert evidence == []
    assert (passed, outcome) == (False, "fail")
    assert summary["runs"] == 1
    assert summary["failures"] == 1
    assert summary["ambiguous_failures_counted"] == 1
    assert summary["p"] == 0.0
    assert summary["p_geometry"] == 0.0


def test_publication_evidence_blocker_is_product_failure_not_geometry_failure() -> None:
    failure_class, evidence = bench_parts._classify_recipe_report(
        {
            "missing_or_failed": [
                "feature:material:aluminium:not_attempted",
                "feature:treatment:anodized:not_verifiable",
            ]
        }
    )
    passed, outcome = bench_parts._classified_outcome(
        exit_code=1,
        failure_class=failure_class,
    )
    summary = bench_parts._summary(
        [
            {
                "brief_id": "piston",
                "passed": passed,
                "outcome": outcome,
                "failure_class": failure_class,
            }
        ]
    )["aggregate"]

    assert failure_class == "publication-evidence-unavailable"
    assert evidence == [
        "feature:material:aluminium:not_attempted",
        "feature:treatment:anodized:not_verifiable",
    ]
    assert (passed, outcome) == (False, "fail")
    assert summary["p"] == 0.0
    assert summary["p_geometry"] is None
    assert summary["geometry_excluded_classes"] == {"publication-evidence-unavailable": 1}


def test_provider_connection_error_is_not_attempted() -> None:
    failure_class, evidence = bench_parts._classify_failure(
        "ZAI request failed: ConnectionError: connection reset by peer"
    )

    assert failure_class == "provider-transport"
    assert evidence == ["connectionerror:", "connection reset by peer"]
    assert bench_parts._classified_outcome(
        exit_code=1,
        failure_class=failure_class,
    ) == (None, "not_attempted")


def test_generic_http_500_is_not_laundered_as_provider_transport() -> None:
    generic_class, _evidence = bench_parts._classify_failure(
        "local publication service returned HTTP 500 after a product exception"
    )
    provider_class, evidence = bench_parts._classify_failure("ZAIHTTPError: HTTP 500")

    assert generic_class == "other"
    assert bench_parts._classified_outcome(
        exit_code=1,
        failure_class=generic_class,
    ) == (False, "fail")
    assert provider_class == "provider-transport"
    assert evidence == ["zaihttperror: http 500"]
