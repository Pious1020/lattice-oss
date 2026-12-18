from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

import evals.fixtures as fixture_module
from evals.contracts import LIFECYCLE_SEMANTICS, LIFECYCLE_STAGE_ORDER, LifecycleStage
from evals.mechanical_cases import (
    FAILURE_TAXONOMY_VERSION,
    FIXTURE_SCHEMA_VERSION,
    MECHANICAL_CASES,
    MECHANICAL_CASE_IDS,
    MECHANICAL_SUITE_ID,
    mechanical_case,
)
from evals.taxonomy import FailureCode


EXPECTED_CASE_IDS = (
    "clamp",
    "bracket",
    "standoff",
    "enclosure",
    "adapter",
    "shaft-hub",
    "manifold",
    "hinge",
    "threaded-cap",
    "multi-solid-reference-assembly",
)

EXPECTED_FAMILIES = (
    "clamp",
    "bracket",
    "standoff",
    "enclosure",
    "adapter",
    "shaft/hub",
    "manifold",
    "hinge",
    "threaded cap",
    "multi-solid reference assembly",
)


def test_registry_is_exactly_the_ten_goal5_cases():
    assert MECHANICAL_CASE_IDS == EXPECTED_CASE_IDS
    assert tuple(case.family for case in MECHANICAL_CASES) == EXPECTED_FAMILIES
    assert len(MECHANICAL_CASES) == 10
    assert len({case.id for case in MECHANICAL_CASES}) == 10
    assert all(case.enabled for case in MECHANICAL_CASES)
    assert all(case.disabled_reason is None for case in MECHANICAL_CASES)
    assert MECHANICAL_SUITE_ID == "goal5-mechanical-v1"


def test_cases_are_immutable_and_lookup_is_explicit():
    case = mechanical_case("clamp")
    with pytest.raises(FrozenInstanceError):
        case.title = "changed"  # type: ignore[misc]
    with pytest.raises(KeyError, match="unknown mechanical case"):
        mechanical_case("camera-mount")


def test_every_case_has_complete_lifecycle_and_one_negative_mutation():
    assert tuple(item.stage for item in LIFECYCLE_SEMANTICS) == LIFECYCLE_STAGE_ORDER
    assert "package-SHA receipt" in next(
        item.pass_definition
        for item in LIFECYCLE_SEMANTICS
        if item.stage is LifecycleStage.PACKAGED
    )
    assert "absent" in next(
        item.not_evaluated_definition
        for item in LIFECYCLE_SEMANTICS
        if item.stage is LifecycleStage.PHYSICAL
    )
    for case in MECHANICAL_CASES:
        assert tuple(item.stage for item in case.lifecycle) == LIFECYCLE_STAGE_ORDER
        assert case.is_applicable(LifecycleStage.EXECUTABLE)
        assert case.is_applicable(LifecycleStage.MEASURED)
        assert case.is_applicable(LifecycleStage.MECHANICAL)
        assert case.is_applicable(LifecycleStage.PACKAGED)
        assert case.is_applicable(LifecycleStage.PHYSICAL)
        assert case.is_applicable(LifecycleStage.RELEASED)
        assert len(case.mutations) == 1
        assert isinstance(case.mutations[0].expected_failure, FailureCode)

    assembly_cases = {
        case.id for case in MECHANICAL_CASES if case.is_applicable(LifecycleStage.ASSEMBLY)
    }
    assert assembly_cases == {"hinge", "multi-solid-reference-assembly"}


def test_fixture_contracts_have_stable_unique_source_digests():
    hashes = {case.spec_sha256 for case in MECHANICAL_CASES}
    assert len(hashes) == 10
    assert all(len(value) == 64 for value in hashes)
    assert all(case.fixture_schema_version == FIXTURE_SCHEMA_VERSION for case in MECHANICAL_CASES)
    assert all(case.taxonomy_version == FAILURE_TAXONOMY_VERSION for case in MECHANICAL_CASES)


def test_failure_taxonomy_is_versioned_and_has_unique_machine_codes():
    codes = [code.value for code in FailureCode]
    assert FAILURE_TAXONOMY_VERSION == "mechanical-failures.v1"
    assert len(codes) == len(set(codes))
    assert all("." in code and " " not in code for code in codes)
    with pytest.raises(ValueError):
        FailureCode("free-form message")


def test_cadquery_is_not_bound_at_fixture_module_import_time():
    assert "cadquery" not in fixture_module.__dict__
