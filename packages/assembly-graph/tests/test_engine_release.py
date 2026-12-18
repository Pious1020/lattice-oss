from assembly_graph import (
    DeclaredMechanism,
    ENGINE_VALVE_OVERLAP_CHECK_ID,
    MECHANISM_DECLARATION_CHECK_ID,
    MechanismCheckOutcome,
    MechanismRequirement,
    VerdictStatus,
    engine_release_ledger,
    mechanism_release_ledger,
)


MATING = MechanismRequirement("chk-assembly-mating", "mating")
ASSEMBLABILITY = MechanismRequirement("chk-assembly-assemblability", "assemblability")
MOBILITY = MechanismRequirement("chk-assembly-mobility", "mobility")
MOTION = MechanismRequirement("chk-assembly-motion", "motion")
TIMED_CLEARANCE = MechanismRequirement(
    "chk-mechanism-timed-clearance",
    "timed clearance",
)


def test_mechanism_release_requires_every_declared_check_verified_correct() -> None:
    mechanism = DeclaredMechanism(
        mechanism_id="single-cylinder",
        required_checks=(MATING, ASSEMBLABILITY, MOBILITY, MOTION, TIMED_CLEARANCE),
    )
    passed = mechanism_release_ledger(
        assembly_id="engine",
        mechanism=mechanism,
        outcomes={
            requirement.check_id: MechanismCheckOutcome("verified_correct")
            for requirement in mechanism.required_checks
        },
    )
    missing_motion = mechanism_release_ledger(
        assembly_id="engine",
        mechanism=DeclaredMechanism(
            mechanism_id="two-stroke",
            required_checks=(MATING, ASSEMBLABILITY, MOBILITY, MOTION),
        ),
        outcomes={
            MATING.check_id: MechanismCheckOutcome("verified_correct"),
            ASSEMBLABILITY.check_id: MechanismCheckOutcome("verified_correct"),
            MOBILITY.check_id: MechanismCheckOutcome("verified_correct"),
        },
    )

    assert passed.status is VerdictStatus.VERIFIED_CORRECT
    assert passed.passed is True
    assert missing_motion.status is VerdictStatus.NOT_ATTEMPTED
    assert missing_motion.passed is False
    assert missing_motion.to_dict()["required_checks"][3]["status"] == "not_attempted"


def test_robot_drivetrain_requires_only_its_declared_checks() -> None:
    robot_drivetrain = DeclaredMechanism(
        mechanism_id="robot-drivetrain",
        required_checks=(MATING, ASSEMBLABILITY, MOBILITY, MOTION),
    )

    ledger = mechanism_release_ledger(
        assembly_id="robot",
        mechanism=robot_drivetrain,
        outcomes={
            requirement.check_id: MechanismCheckOutcome("verified_correct")
            for requirement in robot_drivetrain.required_checks
        },
    )

    assert ledger.passed is True
    assert [check.check_id for check in ledger.required_checks] == [
        "chk-assembly-mating",
        "chk-assembly-assemblability",
        "chk-assembly-mobility",
        "chk-assembly-motion",
    ]


def test_verified_wrong_outranks_other_fail_closed_statuses() -> None:
    mechanism = DeclaredMechanism(
        mechanism_id="timed-mechanism",
        required_checks=(MATING, ASSEMBLABILITY, MOBILITY, MOTION, TIMED_CLEARANCE),
    )
    ledger = mechanism_release_ledger(
        assembly_id="assembly",
        mechanism=mechanism,
        outcomes={
            MATING.check_id: MechanismCheckOutcome("not_verifiable", "stale manifest"),
            ASSEMBLABILITY.check_id: MechanismCheckOutcome("verified_correct"),
            MOBILITY.check_id: MechanismCheckOutcome("not_attempted", "not run"),
            MOTION.check_id: MechanismCheckOutcome("verified_wrong", "collision at 95 degrees"),
            TIMED_CLEARANCE.check_id: MechanismCheckOutcome(
                "not_verifiable",
                "missing timed-clearance geometry",
            ),
        },
    )

    assert ledger.status is VerdictStatus.VERIFIED_WRONG
    assert ledger.passed is False
    assert [item.status.value for item in ledger.required_checks] == [
        "not_verifiable",
        "verified_correct",
        "not_attempted",
        "verified_wrong",
        "not_verifiable",
    ]


def test_undeclared_or_empty_mechanism_fails_closed_with_a_named_check() -> None:
    undeclared = mechanism_release_ledger(
        assembly_id="unknown",
        mechanism=None,
        outcomes={},
    )
    empty = mechanism_release_ledger(
        assembly_id="unknown",
        mechanism=DeclaredMechanism(mechanism_id="unknown", required_checks=()),
        outcomes={},
    )

    for ledger, reason in (
        (undeclared, "mechanism declaration is missing"),
        (empty, "declares no required checks"),
    ):
        assert ledger.status is VerdictStatus.NOT_VERIFIABLE
        assert ledger.passed is False
        assert len(ledger.required_checks) == 1
        assert ledger.required_checks[0].check_id == MECHANISM_DECLARATION_CHECK_ID
        assert ledger.required_checks[0].reason.find(reason) >= 0


def test_legacy_engine_shim_preserves_conditional_valve_requirement() -> None:
    ledger = engine_release_ledger(
        assembly_id="engine",
        mating_status="verified_correct",
        mating_reason="mating passed",
        assemblability_status="verified_correct",
        assemblability_reason="assemblability passed",
        mobility_status="verified_correct",
        mobility_reason="mobility passed",
        motion_status="verified_correct",
        motion_reason="motion passed",
        valve_train_present=False,
        valve_overlap_status=None,
        valve_overlap_reason=None,
    )

    assert ledger.passed is True
    assert ENGINE_VALVE_OVERLAP_CHECK_ID not in {
        check.check_id for check in ledger.required_checks
    }
