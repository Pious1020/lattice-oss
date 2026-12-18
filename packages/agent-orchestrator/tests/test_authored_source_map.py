from __future__ import annotations

import json
from types import SimpleNamespace

from agent_orchestrator.generated_cad import (
    MAX_GENERATED_CAD_FAILURE_CHARS,
    _authored_source_map,
    _deterministic_repair_prompt,
    _deterministic_repair_prompt_kind,
    _fact_matches_parameter,
)
from engineering_workspaces import PromptKind

# A domain-neutral part: nothing here is an engine, so a location that resolves
# does so structurally rather than by recognising familiar mechanical nouns.
_ROBOT_GUSSET_SOURCE = '''
import cadquery as cq


def build(params):
    plate_thickness_mm = params["plate_thickness_mm"]
    bolt_hole_diameter_mm = params["bolt_hole_diameter_mm"]
    gusset_width_mm = params["gusset_width_mm"]

    plate = (
        cq.Workplane("XY")
        .rect(gusset_width_mm, gusset_width_mm)
        .extrude(plate_thickness_mm)
    )
    plate = plate.faces(">Z").workplane().hole(bolt_hole_diameter_mm)
    return plate
'''


def test_source_map_indexes_bindings_and_geometry_operations() -> None:
    source_map = _authored_source_map(_ROBOT_GUSSET_SOURCE)

    assert source_map.parameter_bindings["plate_thickness_mm"] == "6:4"
    assert source_map.parameter_bindings["bolt_hole_diameter_mm"] == "7:4"

    operations = {item["operation"] for item in source_map.geometry_operations}
    assert operations == {"rect", "extrude", "hole"}
    for item in source_map.geometry_operations:
        line, _, column = item["location"].partition(":")
        assert line.isdigit() and column.isdigit()


def test_each_method_in_a_fluent_chain_gets_its_own_column() -> None:
    source_map = _authored_source_map(
        "import cadquery as cq\n"
        "part = cq.Workplane('XY').rect(1.0, 2.0).extrude(3.0)\n"
    )

    located = {
        item["operation"]: item["location"] for item in source_map.geometry_operations
    }
    assert set(located) == {"rect", "extrude"}
    # Both live on line 2; reporting one shared column would make the anchor
    # useless for choosing which call to edit.
    assert located["rect"] != located["extrude"]
    assert located["rect"].startswith("2:")
    assert located["extrude"].startswith("2:")


def test_source_map_indexes_boolean_construction_operations() -> None:
    source_map = _authored_source_map(
        "import cadquery as cq\n"
        "body = cq.Workplane('XY').box(10, 10, 10)\n"
        "boss = cq.Workplane('XY').circle(2).extrude(4)\n"
        "part = body.union(boss).cut(cq.Workplane('XY').circle(1).extrude(12))\n"
    )

    located = {
        item["operation"]: item["location"] for item in source_map.geometry_operations
    }
    assert {"union", "cut"} <= set(located)
    assert located["union"].startswith("4:")
    assert located["cut"].startswith("4:")
    assert located["union"] != located["cut"]


def test_exact_parameter_match_resolves_a_location() -> None:
    source_map = _authored_source_map(_ROBOT_GUSSET_SOURCE)

    assert source_map.location_for("bolt_hole_diameter_mm") == "7:4"


def test_unmatched_fact_reports_no_location_rather_than_guessing() -> None:
    source_map = _authored_source_map(_ROBOT_GUSSET_SOURCE)

    # No binding encodes a bounding-box axis, so there is nothing honest to
    # report. A wrong line is worse than an absent one.
    assert source_map.location_for("bbox_size_z_mm") is None


def test_ambiguous_match_reports_no_location() -> None:
    source_map = _authored_source_map(
        "def build(params):\n"
        "    bore_diameter_mm = params['a']\n"
        "    diameter_bore_mm = params['b']\n"
    )

    assert source_map.location_for("bore_diameter_mm") is None


def test_unparsable_source_degrades_to_an_empty_map() -> None:
    source_map = _authored_source_map("def build(:\n  this is not python")

    assert source_map.parameter_bindings == {}
    assert source_map.geometry_operations == ()
    assert source_map.location_for("bbox_size_x_mm") is None


_MANY_OPERATION_SOURCE = "import cadquery as cq\n\n\ndef build(params):\n" + "".join(
    f"    part{index} = cq.Workplane('XY').rect(1.0, 1.0).extrude({index + 1}.0)\n"
    for index in range(8)
)


def _repair_record(
    *,
    reason_count: int,
    reason_length: int,
    source: str = _ROBOT_GUSSET_SOURCE,
) -> dict[str, object]:
    source_map = _authored_source_map(source)
    return {
        "assertion_failures": [
            {
                "name": f"bbox_size_{axis}_mm",
                "measured": 1.0,
                "expected": {"operator": "within", "tolerance": 0.1, "value": 2.0},
                "source_location": "6:4",
                "evidence_path": "/a/long/path/to/dimensional-assertions.json",
            }
            for axis in "xyz"
        ],
        "authored_source_map": {
            "geometry_operations": [
                dict(item) for item in source_map.geometry_operations
            ],
            "parameter_bindings": dict(source_map.parameter_bindings),
        },
        "failure_reasons": ["x" * reason_length] * reason_count,
        "improved_from_previous": False,
        "preserve_requirement_ids": ["requirement-" + "a" * 16] * 6,
        "prior_source": {"path": "/tmp/script.py", "sha256": "a" * 64},
        "repair_attempt": 2,
        "schema": "lattice.generated-cad-deterministic-repair/v1",
        "score": {"failure_count": 3, "normalized_assertion_violation": 0.5},
        "verdict": "fail",
    }


def test_prompt_carries_source_anchors_when_they_fit() -> None:
    payload = _deterministic_repair_prompt(
        _repair_record(reason_count=2, reason_length=80)
    )

    assert len(payload) <= MAX_GENERATED_CAD_FAILURE_CHARS
    operations = json.loads(payload)["deterministic_repair"][
        "authored_geometry_operations"
    ]
    assert {item["operation"] for item in operations} == {"rect", "extrude", "hole"}


def test_non_manifold_repair_uses_cad_kernel_topology_prompt() -> None:
    result = SimpleNamespace(
        failure_reasons=(
            "STL non-manifold edge from (10,0,0) to (10,0,20); "
            "Likely tangent or coincident Boolean contact.",
        )
    )

    assert _deterministic_repair_prompt_kind(result) is PromptKind.CAD_KERNEL_TOPOLOGY


def test_non_manifold_prompt_retains_boolean_source_anchor_first() -> None:
    source = _MANY_OPERATION_SOURCE + "    result = part0.union(part7)\n"
    record = _repair_record(reason_count=1, reason_length=1, source=source)
    record["failure_reasons"] = [
        "STL non-manifold edge from (10,0,0) to (10,0,20)"
    ]

    payload = _deterministic_repair_prompt(record)

    operations = json.loads(payload)["deterministic_repair"][
        "authored_geometry_operations"
    ]
    assert operations[0]["operation"] == "union"
    assert operations[0]["location"].startswith("13:")


def test_empty_boolean_prompt_retains_measured_call_location_first() -> None:
    source = _MANY_OPERATION_SOURCE + (
        "    empty = cq.Workplane('XY')\n"
        "    result = part0.union(empty)\n"
    )
    source_map = _authored_source_map(source)
    union = next(
        item
        for item in source_map.geometry_operations
        if item["operation"] == "union"
    )
    record = _repair_record(reason_count=1, reason_length=1, source=source)
    record["failure_reasons"] = [
        "CadQuery empty Boolean operand at script.py:"
        f"{union['location']}: call `.union(empty)` received a Workplane containing zero solids"
    ]

    payload = _deterministic_repair_prompt(record)

    operations = json.loads(payload)["deterministic_repair"][
        "authored_geometry_operations"
    ]
    assert operations[0] == union


def test_oversized_feedback_sheds_anchors_instead_of_becoming_nonrepairable() -> None:
    # The bound is enforced by raising a non-repairable error, so an aid that
    # cannot be shed would convert a fixable failure into a terminal one.
    record = _repair_record(
        reason_count=8,
        reason_length=2000,
        source=_MANY_OPERATION_SOURCE,
    )
    source_map = record["authored_source_map"]
    assert isinstance(source_map, dict)
    available = len(source_map["geometry_operations"])
    assert available >= 8, "fixture must have enough anchors to shed"

    payload = _deterministic_repair_prompt(record)

    assert len(payload) <= MAX_GENERATED_CAD_FAILURE_CHARS
    body = json.loads(payload)["deterministic_repair"]
    assert len(body["authored_geometry_operations"]) < available
    assert body["failure_reasons"], "the diagnosis itself must survive"


def test_fact_matching_requires_token_identity_not_substring() -> None:
    assert _fact_matches_parameter("bore_diameter_mm", "bore_diameter_mm")
    # "bore" appearing inside "counterbore" must not count as the same token.
    assert not _fact_matches_parameter("bore_diameter_mm", "counterbore_depth_mm")
    assert not _fact_matches_parameter("bbox_size_x_mm", "bbox_size_y_mm")


def test_failing_envelope_assertion_carries_the_measured_faces() -> None:
    """A size alone does not say WHICH face overran; the extents do."""

    from pathlib import Path

    from agent_orchestrator.generated_cad import _deterministic_repair_feedback_record
    from generation_loop.models import (
        DimensionalAssertion,
        PartBrief,
        PartResult,
        Verdict,
    )

    brief = PartBrief(
        brief_id="generated-envelope",
        title="Generated engineering CAD part",
        category="generated_cad",
        description="A part with a stated overall envelope.",
        parameters={"overall_x_mm": 90.0, "overall_y_mm": 90.0, "overall_z_mm": 120.0},
        assertions=(
            DimensionalAssertion("bbox_size_x_mm", "within", 90.0, 0.1),
            DimensionalAssertion("bbox_size_z_mm", "within", 120.0, 0.1),
        ),
        output_root=Path("runs"),
    )
    result = PartResult(
        brief_id=brief.brief_id,
        brief_hash=brief.brief_hash,
        model_id="test",
        source="def build(params):\n    return None\n",
        stl_path=None,
        step_path=None,
        measured_facts={
            "bbox_mm": {"min": [-47.5, -47.5, 0.0], "max": [47.5, 47.5, 120.0]},
            "bbox_size_x_mm": 95.0,
            "bbox_size_y_mm": 95.0,
            "bbox_size_z_mm": 120.0,
        },
        verdict=Verdict.REPAIRABLE,
        evidence={},
        attempt_count=1,
        failure_reasons=("bbox_size_x_mm measured 95.0; expected within 90.0",),
        run_dir=Path("runs"),
    )

    record, _score = _deterministic_repair_feedback_record(
        result,
        brief,
        repair_attempt=1,
        source_path="source/parts/generated_part.py",
        preserve_requirement_ids=(),
        previous_score=None,
    )

    failures = {item["name"]: item for item in record["assertion_failures"]}
    # Only the failing axis is reported, and it carries its real min/max faces.
    assert set(failures) == {"bbox_size_x_mm"}
    assert failures["bbox_size_x_mm"]["measured_extent_mm"] == [-47.5, 47.5]

    payload = json.loads(_deterministic_repair_prompt(record))
    carried = payload["deterministic_repair"]["assertion_failures"][0]
    assert carried["measured_extent_mm"] == [-47.5, 47.5]


def test_missing_bounding_box_measurement_reports_no_extent() -> None:
    """Never fabricate an extent when the measurement is absent."""

    from pathlib import Path

    from agent_orchestrator.generated_cad import _deterministic_repair_feedback_record
    from generation_loop.models import (
        DimensionalAssertion,
        PartBrief,
        PartResult,
        Verdict,
    )

    brief = PartBrief(
        brief_id="generated-envelope",
        title="Generated engineering CAD part",
        category="generated_cad",
        description="A part with a stated overall envelope.",
        parameters={"overall_x_mm": 90.0},
        assertions=(DimensionalAssertion("bbox_size_x_mm", "within", 90.0, 0.1),),
        output_root=Path("runs"),
    )
    result = PartResult(
        brief_id=brief.brief_id,
        brief_hash=brief.brief_hash,
        model_id="test",
        source="",
        stl_path=None,
        step_path=None,
        measured_facts={"bbox_size_x_mm": 95.0},
        verdict=Verdict.REPAIRABLE,
        evidence={},
        attempt_count=1,
        failure_reasons=("bbox_size_x_mm measured 95.0; expected within 90.0",),
        run_dir=Path("runs"),
    )

    record, _score = _deterministic_repair_feedback_record(
        result,
        brief,
        repair_attempt=1,
        source_path="source/parts/generated_part.py",
        preserve_requirement_ids=(),
        previous_score=None,
    )

    assert "measured_extent_mm" not in record["assertion_failures"][0]
