from design_state import ValidationResult
from validator.report import results_to_markdown, results_to_json


def test_results_to_markdown_ignores_evidence_fields():
    result = ValidationResult.model_construct(
        id="vr-evidence-1",
        check="chk-evidence",
        severity="hard",
        status="fail",
        target={"component": "cmp-e"},
        message="evidence fail",
        suggested_fix="apply fix",
        evidence=[
            {"kind": "log", "path": "evidence.log"},
            {"kind": "screenshot", "path": "evidence.png"},
        ],
    )

    md = results_to_markdown([result], title="Evidence Report")

    assert "# Evidence Report" in md
    assert "Summary: 1 fail, 0 warn, 0 pass, 0 skip" in md
    assert "| chk-evidence | component: cmp-e | fail | evidence fail | apply fix |" in md
    assert "evidence.log" not in md
    assert "evidence.png" not in md


def test_results_to_json_preserves_evidence_fields():
    result = ValidationResult.model_construct(
        id="vr-evidence-2",
        check="chk-evidence",
        severity="hard",
        status="fail",
        target={"component": "cmp-e"},
        message="evidence fail",
        suggested_fix="apply fix",
        evidence=[
            {"kind": "log", "path": "evidence.log"},
            {"kind": "screenshot", "path": "evidence.png"},
        ],
    )

    payload = results_to_json([result])

    assert payload["summary"] == {"pass": 0, "fail": 1, "warn": 0, "skip": 0}
    assert payload["results"][0]["evidence"] == [
        {"kind": "log", "path": "evidence.log"},
        {"kind": "screenshot", "path": "evidence.png"},
    ]
