from __future__ import annotations

from pathlib import Path

from generation_loop.cli import load_briefs, write_scoreboard
from generation_loop.models import PartResult, Verdict
from generation_loop.prompting import normalize_model_output


PACKAGE_ROOT = Path(__file__).parents[1]


def test_brief_bank_contains_50_varied_mechanical_briefs(tmp_path: Path) -> None:
    briefs = load_briefs(
        PACKAGE_ROOT / "briefs",
        output_root=tmp_path / "runs",
        recipe_db_path=tmp_path / "recipes.db",
    )

    assert len(briefs) == 50
    assert len({brief.brief_id for brief in briefs}) == 50
    assert {brief.category for brief in briefs} == {
        "adapter_plate",
        "bracket",
        "clamp",
        "enclosure",
        "gear_mount",
        "standoff",
    }
    assert all(len(brief.assertions) >= 3 for brief in briefs)
    assert {fastener.size for brief in briefs for fastener in brief.fasteners} >= {
        "M2",
        "M2.5",
        "M3",
        "M4",
        "M5",
        "M6",
        "M8",
    }


def _result(tmp_path: Path, brief_id: str, verdict: Verdict) -> PartResult:
    step = tmp_path / f"{brief_id}.step"
    stl = tmp_path / f"{brief_id}.stl"
    if verdict is Verdict.PASS:
        step.write_text("STEP", encoding="utf-8")
        stl.write_text("STL", encoding="utf-8")
    return PartResult(
        brief_id=brief_id,
        brief_hash="a" * 64,
        model_id="fake",
        source="source",
        stl_path=stl if verdict is Verdict.PASS else None,
        step_path=step if verdict is Verdict.PASS else None,
        measured_facts={},
        verdict=verdict,
        evidence={},
        attempt_count=2,
        failure_reasons=() if verdict is Verdict.PASS else ("dimension miss",),
        run_dir=tmp_path,
    )


def test_scoreboard_reports_each_brief_and_aggregate_rate(tmp_path: Path) -> None:
    scoreboard = write_scoreboard(
        (
            _result(tmp_path, "pass-part", Verdict.PASS),
            _result(tmp_path, "repair-part", Verdict.REPAIRABLE),
            _result(tmp_path, "fail-part", Verdict.FAIL),
        ),
        tmp_path,
    )

    text = scoreboard.read_text(encoding="utf-8")
    assert "Aggregate pass rate: 33.3%" in text
    assert "| pass-part | PASS | 2 |" in text
    assert "| repair-part | REPAIRABLE | 2 | dimension miss |" in text
    assert "| fail-part | FAIL | 2 | dimension miss |" in text


def test_normalizer_accepts_raw_fenced_and_json_wrapped_source() -> None:
    source = "import cadquery as cq\n\n\ndef build(params):\n    return cq.Workplane()\n"

    assert normalize_model_output(source) == source
    assert normalize_model_output(f"```python\n{source}```") == source
    assert normalize_model_output('{"source": "' + source.replace("\n", "\\n") + '"}') == source
