"""The reuse identity and the scheduled check set must read one nomination list.

WHY THIS FILE EXISTS
Two places derive the generated check set from a brief, and they must agree:

    `_requirement_set_sha256`   generated_cad.py:6414 -- folds the derived checks into
                                the artifact reuse identity
    `_verify_and_publish`       generated_cad.py:9395 -- schedules the checks that
                                actually run against the solid

If one learns about nominations and the other does not, a part hashes as one thing and is
measured as another. That is the defect class behind eight findings in this session, and
it is why the previous attempt at this change was reverted after breaking all 11
quadcopter parts.

`_nominated_measurements_for_state` is the single derivation both must use. It reads
`RequirementRecord.acceptance_threshold["path"]` -- the same field
`_nominated_measurement` (generated_cad.py:3788) reads -- and scopes to mandatory records,
which is the scope `_canonical_requirement_ids` (generated_cad.py:6404) already uses for
the identity and `_nominated_measurement_verdicts` (generated_cad.py:9682) already uses
for the verdicts. A third scoping rule here would be a third copy of the same fact.

Measured 2026-08-03 across the 198 persisted design states that carry a hole-pattern
nomination: 161 of those nominations sit on mandatory records and 42 do not, and 16,188
nominations are persisted in total across 638 records -- 4,383 minimum-wall, 2,360
`hole_count`, 1,267 `hole_pattern.hole_diameter_mm`, 154
`hole_pattern.bolt_circle_diameter_mm`. None of them schedules any metrology today.

The fixture is the `universal_project_state` of a real persisted design state, copied
verbatim from the retained quadcopter run's rear left arm. Its brief names no hole, and it
nominates `hole_pattern.hole_diameter_mm` on a mandatory record -- the exact shape of the
21 refusals.
"""

from __future__ import annotations

import json
import pathlib

from design_state.universal import UniversalProjectState

from agent_orchestrator.cad_verification import HOLE_PATTERN_CHECK_ID
from agent_orchestrator.generated_cad import (
    GeneratedCadExecutor,
    GeneratedCadRequest,
    _generated_verification_requirements,
)

_FIXTURE = (
    pathlib.Path(__file__).parent / "fixtures" / "nominating_universal_project_state.json"
)


def _state() -> UniversalProjectState:
    return UniversalProjectState.model_validate(json.loads(_FIXTURE.read_text()))


def _check_ids(brief: str, nominations: tuple[str, ...]) -> set[str]:
    required, structural = _generated_verification_requirements(
        brief, nominated_measurements=nominations
    )
    return {check.check_id for check in (*required, *structural)}


def test_the_fixture_nominates_a_hole_measurement_on_a_mandatory_record() -> None:
    """Guard the fixture. Without a mandatory hole nomination this proves nothing."""

    nominating = {
        record.acceptance_threshold["path"]
        for record in _state().spec.requirements
        if record.mandatory
        and isinstance(record.acceptance_threshold, dict)
        and record.acceptance_threshold.get("path")
    }

    assert "hole_pattern.hole_diameter_mm" in nominating


def test_the_derivation_returns_the_nominated_paths() -> None:
    """The single source both call sites read."""

    nominations = GeneratedCadExecutor._nominated_measurements_for_state(_state())

    assert "hole_pattern.hole_diameter_mm" in nominations
    assert "scalar_measurements.minimum_wall_thickness_mm" in nominations


def test_the_derivation_is_ordered_and_deduplicated() -> None:
    """It feeds a hash. Two runs over one state must produce the same bytes.

    `_requirement_set_sha256` folds the derived checks into the reuse identity, so a
    derivation whose order depended on record order would give one part two identities.
    """

    nominations = GeneratedCadExecutor._nominated_measurements_for_state(_state())

    assert list(nominations) == sorted(set(nominations))
    assert nominations == GeneratedCadExecutor._nominated_measurements_for_state(_state())


def test_a_non_mandatory_nomination_is_not_scheduled() -> None:
    """Mandatory is the scope the identity and the verdicts already use.

    42 of the 203 persisted hole-pattern nominations sit on non-mandatory records. A
    requirement that raises no publication obligation must not enlarge the check set,
    or the identity covers checks no verdict will ever consult.
    """

    state = _state()
    for record in state.spec.requirements:
        if isinstance(record.acceptance_threshold, dict) and record.acceptance_threshold.get(
            "path"
        ) == "hole_pattern.hole_diameter_mm":
            object.__setattr__(record, "mandatory", False)

    nominations = GeneratedCadExecutor._nominated_measurements_for_state(state)

    assert "hole_pattern.hole_diameter_mm" not in nominations


def test_a_state_that_nominates_nothing_derives_nothing() -> None:
    """Absent must stay empty, so an unchanged part keeps its existing identity."""

    state = _state()
    for record in state.spec.requirements:
        object.__setattr__(record, "acceptance_threshold", None)

    assert GeneratedCadExecutor._nominated_measurements_for_state(state) == ()


def test_the_reuse_identity_covers_the_nominated_check() -> None:
    """The identity site must consume the nominations too, not only the scheduler.

    `_requirement_set_sha256` folds the derived checks into the artifact reuse identity.
    If it ignored nominations while `_verify_and_publish` honoured them, a part would be
    measured against a hole check and then reuse an artifact hashed without one -- the
    exact disagreement that broke all 11 quadcopter parts.

    Asserted on WHICH checks the identity covers, not on whether its digest moved. The
    requirement records are hashed too, so editing a record to drop its nomination shifts
    the digest whether or not the derived check set was ever consulted -- a digest
    comparison passes with the wiring removed, and mine did until this was rewritten.
    """

    request = GeneratedCadRequest.from_text("a mounting plate; overall 160 x 40 x 12 mm")
    required, structural = GeneratedCadExecutor._identity_checks(request, _state())

    assert HOLE_PATTERN_CHECK_ID in {
        check.check_id for check in (*required, *structural)
    }


def test_the_nomination_schedules_the_hole_check_the_brief_never_mentions() -> None:
    """End to end: the state's own nominations reach the scheduled check set.

    This is the refusal being removed. The part nominated a hole measurement, the brief
    names no hole, and today no `hole_pattern_metrology` check is ever scheduled, so the
    nomination cannot bind and publication refuses.
    """

    brief = "Rear Left Arm, one part of: a quadcopter frame; overall 160 x 40 x 12 mm"
    nominations = GeneratedCadExecutor._nominated_measurements_for_state(_state())

    assert HOLE_PATTERN_CHECK_ID not in _check_ids(brief, ())
    assert HOLE_PATTERN_CHECK_ID in _check_ids(brief, nominations)
