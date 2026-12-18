from __future__ import annotations

import pytest

from evals.fixtures import build_mechanical_fixture
from evals.mechanical_cases import MECHANICAL_CASES


@pytest.mark.parametrize("case", MECHANICAL_CASES, ids=lambda case: case.id)
def test_baseline_fixture_exports_and_reimports_real_step(case, tmp_path):
    fixture = build_mechanical_fixture(case.id, tmp_path / case.id / "baseline")

    assert fixture.case_id == case.id
    assert fixture.source_spec_sha256 == case.spec_sha256
    assert fixture.mutation_id is None
    assert fixture.expected_failure is None
    assert tuple(part.name for part in fixture.parts) == case.expected_part_names
    assert fixture.solid_count == case.expected_solid_count
    assert all(part.step_path.is_file() for part in fixture.parts)
    assert all(part.step_path.stat().st_size > 0 for part in fixture.parts)
    assert all(part.all_solids_valid for part in fixture.parts)
    assert all(all(dimension > 0 for dimension in part.aabb_mm) for part in fixture.parts)


@pytest.mark.parametrize("case", MECHANICAL_CASES, ids=lambda case: case.id)
def test_declared_mutation_has_real_build_and_expected_failure(case, tmp_path):
    mutation = case.mutations[0]
    fixture = build_mechanical_fixture(
        case.id,
        tmp_path / case.id / "mutation",
        mutation_id=mutation.id,
    )

    assert fixture.mutation_id == mutation.id
    assert fixture.expected_failure is mutation.expected_failure
    assert fixture.source_spec_sha256 == case.spec_sha256
    assert all(part.all_solids_valid for part in fixture.parts)


def test_unknown_mutation_is_rejected_before_cad_build(tmp_path):
    with pytest.raises(KeyError, match="unknown mutation"):
        build_mechanical_fixture("clamp", tmp_path, mutation_id="unknown")


def test_existing_output_is_not_silently_overwritten(tmp_path):
    output_dir = tmp_path / "clamp"
    build_mechanical_fixture("clamp", output_dir)
    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        build_mechanical_fixture("clamp", output_dir)
