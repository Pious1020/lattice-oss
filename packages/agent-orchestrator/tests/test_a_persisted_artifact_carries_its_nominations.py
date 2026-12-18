"""Nominations must survive into the artifact, or the verifier re-derives a different set.

WHY THIS FILE EXISTS
`derive_generated_verification_requirements` already accepts `nominated_measurements`
(cad_verification.py:2253) so that a measurement a requirement depends on gets scheduled
whether or not the request text happens to name it. Nothing in production passes it,
because passing it breaks verification.

`validate_artifact_verification_model` (verification_adapters.py:3338) re-derives the
expected check set from `original_brief` ALONE at line 3394, then demands set equality
with the checks the artifact carries. A part that nominated a measurement would persist a
check set containing `hole_pattern_metrology`; the verifier, re-deriving from a brief with
no hole words, would produce a set without it and reject the artifact. That is what broke
all 11 quadcopter parts when nominations were wired at the producer first, and why that
change was reverted.

The brief is a plain `str` (`_artifact_brief`, verification_adapters.py:3540), so the
nominations cannot ride inside it without being encoded as prose and parsed back out --
which is precisely the string-classifier architecture this work removes. They have to be
their own field on the model.

`declared_manufacturing_evidence` and `declared_output_structure` are the precedent: both
are facts the re-derivation needs, both ride as optional model keys, and both are absent
from older artifacts without breaking them. Measured 2026-08-03 across the repository,
537 persisted production artifacts carry an `artifact_model`, 532 of them with that exact
key set. An absent `nominated_measurements` must therefore mean "nominated nothing" and
reproduce today's derivation byte for byte.

The fixture is a real persisted production artifact, copied verbatim from the retained
gearbox run together with the STEP, STL and construction record it hashes. Only the three
absolute paths are rebound to the fixture directory: they are machine-specific by
construction, which is why `workspace_root` exists.

THIS FILE COVERS THE CONSUMER ONLY. Wiring the producer (`_requirement_set_sha256` at
generated_cad.py:6448 and `_verify_and_publish` at generated_cad.py:9438) comes after,
and must pass the same value at both -- if the identity and the scheduled set disagree,
this is the same defect wearing a different hat.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest

from agent_orchestrator.cad_verification import HOLE_PATTERN_CHECK_ID
from agent_orchestrator.verification_adapters import (
    VerificationContractError,
    validate_artifact_verification_model,
)

_FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "persisted_production_artifact"


def _model(**overrides: Any) -> dict[str, Any]:
    """The real persisted model, with only its machine-specific paths rebound."""

    model = dict(
        json.loads((_FIXTURE / "production-artifact.json").read_text())["artifact_model"]
    )
    model["step_path"] = str(_FIXTURE / "artifact.step")
    model["stl_path"] = str(_FIXTURE / "artifact.stl")
    model["construction_record_path"] = str(_FIXTURE / "construction-record.json")
    model.update(overrides)
    return model


def test_the_fixture_is_a_real_artifact_that_validates_today() -> None:
    """Guard the fixture. Everything below is meaningless if the baseline does not pass."""

    validated = validate_artifact_verification_model(_model())

    assert {check["check_id"] for check in validated["verification_checks"]} == {
        "overall_envelope",
        "acknowledged_requirement_gaps",
        "artifact_integrity",
    }
    assert HOLE_PATTERN_CHECK_ID not in {
        check["check_id"] for check in validated["verification_checks"]
    }


def test_the_brief_names_no_hole_pattern() -> None:
    """Guard the other half of the fixture.

    The reproduction depends on this brief scheduling no hole metrology on its own. If it
    ever did, a nomination could not change the derived set and the tests below would
    pass for the wrong reason.
    """

    assert "hole" not in _model()["original_brief"].casefold()


def test_an_artifact_may_carry_the_measurements_it_nominated() -> None:
    """The reproduction. Today the key is unknown and the model is rejected outright."""

    validated = validate_artifact_verification_model(
        _model(nominated_measurements=["scalar_measurements.minimum_wall_thickness_mm"])
    )

    assert validated["nominated_measurements"] == (
        "scalar_measurements.minimum_wall_thickness_mm",
    )


def test_a_nomination_reaches_the_re_derivation() -> None:
    """The nomination must change the expected set, not sit on the model unread.

    This artifact carries three checks and no hole metrology. Declaring that it nominated
    a hole measurement means the verifier should now expect a fourth check, so THIS model
    must stop matching. A nomination that validated unchanged would be decoration.
    """

    with pytest.raises(VerificationContractError) as caught:
        validate_artifact_verification_model(
            _model(nominated_measurements=["hole_pattern.hole_diameter_mm"])
        )

    assert "do not match the original brief" in str(caught.value)


def test_an_unrelated_nomination_does_not_change_the_expected_set() -> None:
    """Only the measurement actually nominated is scheduled.

    A rule that fires on the wrong input is the defect being removed, not a fix for it.
    """

    validated = validate_artifact_verification_model(
        _model(nominated_measurements=["scalar_measurements.minimum_wall_thickness_mm"])
    )

    assert {check["check_id"] for check in validated["verification_checks"]} == {
        "overall_envelope",
        "acknowledged_requirement_gaps",
        "artifact_integrity",
    }


def test_an_absent_field_stays_absent_through_normalization() -> None:
    """532 persisted artifacts have no such key, and the normalized model is hashed.

    `test_strict_model_validator_normalizes_exact_content_addressed_contract` pins
    `normalized == model`, so emitting an empty tuple here would re-identify every
    artifact in the repository. Absent means nominated nothing, and stays absent.
    """

    validated = validate_artifact_verification_model(_model())

    assert "nominated_measurements" not in validated
    assert validated == _model()


@pytest.mark.parametrize(
    "value", [None, "hole_pattern.hole_diameter_mm", [1], [""], ["  "]]
)
def test_a_malformed_nomination_is_refused(value: Any) -> None:
    """The field is a contract, not free-form. A bare string is a common near-miss.

    `"hole_pattern.hole_diameter_mm"` iterates as characters, which would silently
    nominate 29 single-letter measurement paths instead of one real one.
    """

    with pytest.raises(VerificationContractError):
        validate_artifact_verification_model(_model(nominated_measurements=value))
