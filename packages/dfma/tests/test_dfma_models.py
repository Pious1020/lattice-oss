import pytest

from dfma import (
    DesignInput,
    FindingClassification,
    PartInput,
    Status,
    evaluate,
    source_metadata,
)


def test_mapping_input_and_source_metadata_are_serializable():
    result = evaluate({"parts": [{"id": "a", "material_standard": True}]})
    assert result.findings
    assert all(f.classification in FindingClassification for f in result.findings)
    refs = source_metadata()
    assert len(refs) == 16
    assert {r["page"] for r in refs if r["page"]} == set(range(1, 16))
    assert {f.classification.value for f in result.findings} <= {
        "deterministic", "measurement_backed", "heuristic", "human_process_evidence_required"
    }
    assert all(r["locator"] == f"p. {r['page']}" for r in refs if r["page"])
    assert "baseline piston example" in refs[8]["paraphrase"]
    assert "redesigned piston example" in refs[9]["paraphrase"]
    assert refs[-1]["page"] is None
    assert refs[-1]["locator"] == "owner-provided Goal requirements"


def test_empty_design_is_not_evaluated_not_error():
    result = evaluate(DesignInput())
    assert result.status == Status.NOT_EVALUATED
    assert result.theoretical_min_part_count is None


def test_part_quantity_must_be_positive():
    with pytest.raises(ValueError, match="positive integer"):
        PartInput("bad", quantity=0)
