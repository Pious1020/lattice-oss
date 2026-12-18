from __future__ import annotations

import pytest

from generation_loop.construction_witness import (
    ConstructionWitnessDeclarationError,
    construction_source_without_witnesses,
    extract_construction_witnesses,
)


SOURCE_WITH_RUNNER = '''"""LATTICE_CONSTRUCTION_WITNESSES_V1
{"witnesses":[{"id":"runner-01","kind":"swept_centerline","curve":{"family":"polyline","points_mm":[[0,0,0],[10,0,0]]},"merge_point_mm":[10,0,0],"premerge_end_fraction":0.9}]}
"""
import cadquery as cq

def build(params):
    return cq.Workplane("XY").box(10, 10, 10)
'''


def test_extracts_marked_locator_data_without_executing_source() -> None:
    witnesses = extract_construction_witnesses(SOURCE_WITH_RUNNER)

    assert witnesses == (
        {
            "id": "runner-01",
            "kind": "swept_centerline",
            "curve": {
                "family": "polyline",
                "points_mm": [[0, 0, 0], [10, 0, 0]],
            },
            "merge_point_mm": [10, 0, 0],
            "premerge_end_fraction": 0.9,
        },
    )


def test_strips_locator_from_replay_source_without_changing_build() -> None:
    stripped = construction_source_without_witnesses(SOURCE_WITH_RUNNER)

    assert "LATTICE_CONSTRUCTION_WITNESSES_V1" not in stripped
    assert stripped.startswith('""')
    assert stripped.endswith(
        "import cadquery as cq\n\ndef build(params):\n"
        '    return cq.Workplane("XY").box(10, 10, 10)\n'
    )
    assert construction_source_without_witnesses(stripped) == stripped


def test_ordinary_or_missing_docstring_emits_no_witness() -> None:
    assert extract_construction_witnesses("def build(params):\n    return params\n") == ()
    assert (
        extract_construction_witnesses(
            '"""ordinary recipe documentation"""\ndef build(params):\n    return params\n'
        )
        == ()
    )


@pytest.mark.parametrize(
    "docstring",
    (
        "LATTICE_CONSTRUCTION_WITNESSES_V1",
        "LATTICE_CONSTRUCTION_WITNESSES_V1\nnot-json",
        "LATTICE_CONSTRUCTION_WITNESSES_V1\n{}",
        'LATTICE_CONSTRUCTION_WITNESSES_V1\n{"witnesses":[]}',
        'LATTICE_CONSTRUCTION_WITNESSES_V1\n{"witnesses":[42]}',
    ),
)
def test_marked_malformed_declarations_fail_closed(docstring: str) -> None:
    source = f'"""{docstring}"""\ndef build(params):\n    return params\n'

    with pytest.raises(ConstructionWitnessDeclarationError):
        extract_construction_witnesses(source)


def test_empty_marked_collection_names_the_valid_no_witness_shape() -> None:
    source = (
        '\"\"\"LATTICE_CONSTRUCTION_WITNESSES_V1\n{"witnesses":[]}\"\"\"\n'
        "def build(params):\n    return params\n"
    )

    with pytest.raises(
        ConstructionWitnessDeclarationError,
        match="array is empty; omit the marked docstring",
    ):
        extract_construction_witnesses(source)
