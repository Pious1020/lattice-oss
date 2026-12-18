from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from recipe_library.ast_extract import extract_parameter_schema
from recipe_library.database import RecipeDatabase
from recipe_library.ingest import (
    MAX_JSON_DEPTH,
    MAX_JSONL_ROW_BYTES,
    MAX_JSON_VALUES,
    MAX_REJECTION_REASON_BYTES,
    DatasetRow,
    RejectedRow,
    ingest_dataset,
    iter_dataset_events,
)


_VALID_SOURCE = (
    "import cadquery as cq\n\n"
    "def build(params):\n"
    '    return cq.Workplane("XY").box(1, 2, 3)\n'
)


def _json_line(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def _adversarial_lines() -> list[bytes]:
    duplicate_key = (
        b'{"description":"Duplicate key","code":"def build(params):\\n'
        b'    return 1","extra":1,"extra":2}'
    )
    nonstandard_constant = (
        b'{"description":"Nonstandard constant","code":"def build(params):\\n'
        b'    return 1","extra":NaN}'
    )
    malformed_utf8 = (
        b'{"description":"Malformed \xff","code":"def build(params):\\n    return 1"}'
    )
    overlong_physical_line = b"x" * (MAX_JSONL_ROW_BYTES + 1)
    deep_json = (
        b'{"description":"Deep JSON","code":"def build(params):\\n'
        b'    return 1","extra":'
        + (b"[" * 1_100)
        + b"0"
        + (b"]" * 1_100)
        + b"}"
    )
    excessive_json = (
        b'{"description":"Excessive JSON","code":"def build(params):\\n'
        b'    return 1","extra":['
        + (b"0," * MAX_JSON_VALUES)
        + b"0]}"
    )
    syntax_error = _json_line(
        {"description": "Syntax error", "code": "def build(:\n    pass"}
    )
    prohibited_fence = _json_line(
        {
            "description": "Prohibited source fence",
            "code": "```javascript\nresult = 1\n```",
        }
    )
    ambiguous_results = _json_line(
        {
            "description": "Ambiguous result variables",
            "code": "result = 1\nshape = 2",
        }
    )
    valid = _json_line({"description": "Final valid row", "code": _VALID_SOURCE})
    return [
        duplicate_key,
        nonstandard_constant,
        malformed_utf8,
        overlong_physical_line,
        deep_json,
        excessive_json,
        syntax_error,
        prohibited_fence,
        ambiguous_results,
        valid,
    ]


@dataclass(frozen=True)
class _Accepted:
    accepted: bool = True
    status: str = "accepted"
    error: str | None = None
    error_type: str | None = None


class _ExplicitTestValidator:
    def __init__(self) -> None:
        self.candidate_ids: list[str | None] = []

    def validate(
        self,
        source_code: str,
        parameters: object = None,
        candidate_id: str | None = None,
    ) -> _Accepted:
        del source_code, parameters
        self.candidate_ids.append(candidate_id)
        return _Accepted()


def test_adversarial_jsonl_rejects_each_bad_row_and_persists_final_valid_row(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "adversarial.jsonl"
    dataset.write_bytes(b"\n".join(_adversarial_lines()) + b"\n")

    events = list(iter_dataset_events(dataset))

    assert len(events) == 10
    parse_rejections = {
        event.line_number: event.reason
        for event in events
        if isinstance(event, RejectedRow)
    }
    assert [event.line_number for event in events if isinstance(event, DatasetRow)] == [7, 10]
    assert set(parse_rejections) == {1, 2, 3, 4, 5, 6, 8, 9}
    assert "duplicate JSON key" in parse_rejections[1]
    assert "non-standard JSON constant" in parse_rejections[2]
    assert "valid UTF-8" in parse_rejections[3]
    assert f"exceeds {MAX_JSONL_ROW_BYTES}" in parse_rejections[4]
    assert f"exceeds {MAX_JSON_DEPTH} nested JSON depth" in parse_rejections[5]
    assert f"exceeds {MAX_JSON_VALUES} nested JSON values" in parse_rejections[6]
    assert "unsupported Markdown" in parse_rejections[8]
    assert "multiple result variables" in parse_rejections[9]

    database = RecipeDatabase(tmp_path / "recipes.db")
    validator = _ExplicitTestValidator()
    try:
        report = ingest_dataset(
            dataset,
            database=database,
            validator=validator,
            parameter_extractor=extract_parameter_schema,
            max_reported_rejections=3,
            _allow_test_validator=True,
        )

        assert report.stats.rows_seen == 10
        assert report.stats.parsed == 2
        assert report.stats.rejected_parse == 8
        assert report.stats.rejected_analysis == 1
        assert report.stats.rejected_validation == 0
        assert report.stats.rejected == 9
        assert report.stats.validated == 1
        assert report.stats.attempted == 1
        assert report.stats.inserted == 1
        assert report.stats.existing == 0
        assert report.stats.batches == 1

        assert len(report.rejections) == 3
        assert report.as_dict()["omitted_rejections"] == 6
        assert all(
            len(rejection.reason.encode("utf-8")) <= MAX_REJECTION_REASON_BYTES
            for rejection in report.rejections
        )

        assert len(validator.candidate_ids) == 1
        assert validator.candidate_ids[0] is not None
        assert database.count() == 1
        stored = database.list_recipes(limit=2)
        assert len(stored) == 1
        assert stored[0].intent_description == "Final valid row"
        assert stored[0].id == validator.candidate_ids[0]
        scripts = tuple((tmp_path / "scripts").glob("recipe_*.py"))
        assert len(scripts) == 1
        assert scripts[0].read_text(encoding="utf-8") == stored[0].source_code
    finally:
        database.close()
