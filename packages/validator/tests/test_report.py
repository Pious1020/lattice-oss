import pytest
from design_state import ValidationResult
from validator.suite import summarize
from validator.report import results_to_markdown, results_to_json, failures_only


@pytest.fixture
def mixed_results():
    # Construct results in out-of-order sequence to test sorting
    return [
        ValidationResult(
            id="vr-0003",
            check="chk-b",
            severity="soft",
            status="warn",
            target={"component": "cmp-b"},
            message="soft warn message",
            suggested_fix="do soft fix",
        ),
        ValidationResult(
            id="vr-0001",
            check="chk-a",
            severity="hard",
            status="fail",
            target={"component": "cmp-a"},
            message="hard fail message A1",
            suggested_fix="do hard fix A1",
        ),
        ValidationResult(
            id="vr-0002",
            check="chk-a",
            severity="hard",
            status="fail",
            target={"component": "cmp-a"},
            message="hard fail message A2",
            suggested_fix="do hard fix A2",
        ),
        ValidationResult(
            id="vr-0004",
            check="chk-c",
            severity="hard",
            status="pass",
            message="pass message",
        ),
        ValidationResult(
            id="vr-0005",
            check="chk-d",
            severity="soft",
            status="skip",
            message="skip message",
        ),
        ValidationResult(
            id="vr-0006",
            check="chk-b",
            severity="hard",
            status="fail",
            target={"interface": "ifc-b"},
            message="hard fail message B",
            suggested_fix="do hard fix B",
        ),
    ]


def test_failures_only(mixed_results):
    fails = failures_only(mixed_results)
    assert len(fails) == 3
    # fails should contain only the fail status results (vr-0001, vr-0002, vr-0006)
    ids = {f.id for f in fails}
    assert ids == {"vr-0001", "vr-0002", "vr-0006"}


def test_results_to_json(mixed_results):
    res_dict = results_to_json(mixed_results)

    # Check that summary matches validator.suite.summarize
    assert res_dict["summary"] == summarize(mixed_results)
    assert res_dict["summary"] == {"pass": 1, "fail": 3, "warn": 1, "skip": 1}

    # Check deterministic ordering of results: hard failures, soft warns, passes, skips
    results_list = res_dict["results"]
    assert len(results_list) == 6
    assert results_list[0]["id"] == "vr-0001"
    assert results_list[1]["id"] == "vr-0002"
    assert results_list[2]["id"] == "vr-0006"
    assert results_list[3]["id"] == "vr-0003"
    assert results_list[4]["id"] == "vr-0004"
    assert results_list[5]["id"] == "vr-0005"

    # Check hard_failures list (should only contain hard failures: vr-0001, vr-0002, vr-0006)
    hf_list = res_dict["hard_failures"]
    assert len(hf_list) == 3
    assert hf_list[0]["id"] == "vr-0001"
    assert hf_list[1]["id"] == "vr-0002"
    assert hf_list[2]["id"] == "vr-0006"


def test_results_to_markdown(mixed_results):
    md = results_to_markdown(mixed_results, title="Test Report")

    # Assert title and summary counts line are present
    assert "# Test Report" in md
    assert "Summary: 3 fail, 1 warn, 1 pass, 1 skip" in md

    # Assert table structure and column headers
    assert "| check | target | status | message | suggested_fix |" in md

    # Split lines and extract table rows
    lines = [line.strip() for line in md.split("\n") if line.strip()]
    # Expected table lines in order
    expected_rows = [
        "| chk-a | component: cmp-a | fail | hard fail message A1 | do hard fix A1 |",
        "| chk-a | component: cmp-a | fail | hard fail message A2 | do hard fix A2 |",
        "| chk-b | interface: ifc-b | fail | hard fail message B | do hard fix B |",
        "| chk-b | component: cmp-b | warn | soft warn message | do soft fix |",
        "| chk-c |  | pass | pass message |  |",
        "| chk-d |  | skip | skip message |  |",
    ]

    for expected_row in expected_rows:
        assert expected_row in lines
        # Check relative ordering
        assert lines.index(expected_row) > lines.index(
            "| check | target | status | message | suggested_fix |"
        )

    # Let's check exact sequence of rows in lines
    header_idx = lines.index("| check | target | status | message | suggested_fix |")
    table_rows = lines[header_idx + 2 :]  # skip header and divider line
    for i, expected_row in enumerate(expected_rows):
        assert table_rows[i] == expected_row
