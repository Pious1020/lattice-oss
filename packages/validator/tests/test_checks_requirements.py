from design_state import Requirement, Assumption, ValidationResult
from validator.checks_requirements import chk_requirement_coverage, chk_assumptions_confirmed


def test_requirement_coverage_pass():
    # 1. Covered path: active, has verified_by, at least one matches
    req = Requirement(
        id="req-1",
        text="Part must be light",
        kind="geometric",
        status="active",
        verified_by=["chk-weight", "chk-material"],
        unverifiable=False,
    )
    res_so_far = [
        ValidationResult(
            id="vr-1",
            check="chk-weight",
            severity="hard",
            status="pass",
            target={"component": "cmp-1"},
        )
    ]
    results = chk_requirement_coverage([req], res_so_far)
    assert len(results) == 1
    assert results[0].check == "chk-requirement-coverage"
    assert results[0].status == "pass"
    assert results[0].severity == "hard"
    assert results[0].target == {"requirement": "req-1"}


def test_requirement_coverage_fail():
    # 2. Uncovered path: active, has verified_by, none matches, unverifiable=False
    req = Requirement(
        id="req-2",
        text="Part must be stiff",
        kind="geometric",
        status="active",
        verified_by=["chk-stiffness"],
        unverifiable=False,
    )
    res_so_far = [
        ValidationResult(
            id="vr-1",
            check="chk-weight",
            severity="hard",
            status="pass",
            target={"component": "cmp-1"},
        )
    ]
    results = chk_requirement_coverage([req], res_so_far)
    assert len(results) == 1
    assert results[0].status == "fail"
    assert results[0].severity == "hard"
    assert results[0].target == {"requirement": "req-2"}
    assert "no PASSING validation results" in results[0].message


def test_failed_check_does_not_cover_requirement():
    """The core A3 fix: a verified_by check that RAN but FAILED must not count as
    coverage. Previously coverage keyed on check-name presence, so this passed."""
    req = Requirement(
        id="req-wall",
        text="walls >= 2mm",
        kind="manufacturing",
        status="active",
        verified_by=["chk-wall-thickness"],
        unverifiable=False,
    )
    res_so_far = [
        ValidationResult(
            id="vr-1",
            check="chk-wall-thickness",
            severity="hard",
            status="fail",
            target={"component": "cmp-1"},
        )
    ]
    results = chk_requirement_coverage([req], res_so_far)
    assert len(results) == 1
    assert results[0].status == "fail"  # NOT covered by a failing check
    assert results[0].severity == "hard"


def test_passing_evidence_is_recorded():
    """A covered requirement records the passing result ids and state_version."""
    req = Requirement(
        id="req-if",
        text="interfaces realized",
        kind="interface",
        status="active",
        verified_by=["chk-interfaces-realized"],
        unverifiable=False,
    )
    res_so_far = [
        ValidationResult(
            id="vr-a",
            check="chk-interfaces-realized",
            severity="hard",
            status="pass",
            target={"component": "cmp-1"},
        ),
        ValidationResult(
            id="vr-b",
            check="chk-interfaces-realized",
            severity="hard",
            status="pass",
            target={"component": "cmp-2"},
        ),
    ]
    results = chk_requirement_coverage([req], res_so_far, state_version="ver-99")
    assert results[0].status == "pass"
    assert results[0].state_version == "ver-99"
    got_ids = {e["result_id"] for e in results[0].evidence}
    assert got_ids == {"vr-a", "vr-b"}


def test_requirement_coverage_unverifiable():
    # 3. Unverifiable path: active, has verified_by, none matches, unverifiable=True
    req = Requirement(
        id="req-3",
        text="Part must look nice",
        kind="aesthetic",
        status="active",
        verified_by=["chk-aesthetic-eval"],
        unverifiable=True,
    )
    res_so_far = [
        ValidationResult(
            id="vr-1",
            check="chk-weight",
            severity="hard",
            status="pass",
            target={"component": "cmp-1"},
        )
    ]
    results = chk_requirement_coverage([req], res_so_far)
    assert len(results) == 1
    assert results[0].status == "warn"
    assert results[0].severity == "soft"
    assert results[0].target == {"requirement": "req-3"}
    assert "is unverifiable but has verified_by checks" in results[0].message


def test_requirement_coverage_ignored():
    # 4. Inactive requirement: status is not active (superseded or rejected)
    req_superseded = Requirement(
        id="req-4",
        text="Old requirement",
        kind="geometric",
        status="superseded",
        verified_by=["chk-weight"],
    )
    req_rejected = Requirement(
        id="req-5",
        text="Rejected requirement",
        kind="geometric",
        status="rejected",
        verified_by=["chk-weight"],
    )
    # 5. Active requirement with empty verified_by
    req_empty = Requirement(
        id="req-6",
        text="Active but no checks specified",
        kind="geometric",
        status="active",
        verified_by=[],
    )
    results = chk_requirement_coverage([req_superseded, req_rejected, req_empty], [])
    assert len(results) == 0


def test_assumptions_confirmed():
    # Test assumption paths: unconfirmed, confirmed, rejected
    ass1 = Assumption(
        id="asu-1",
        text="Space is tight",
        status="unconfirmed",
    )
    ass2 = Assumption(
        id="asu-2",
        text="Material is PLA",
        status="confirmed",
    )
    ass3 = Assumption(
        id="asu-3",
        text="Ambiguity resolved",
        status="rejected",
    )

    results = chk_assumptions_confirmed([ass1, ass2, ass3])
    assert len(results) == 3

    # Check unconfirmed
    r1 = next(r for r in results if r.target["assumption"] == "asu-1")
    assert r1.status == "warn"
    assert r1.severity == "soft"
    assert "unconfirmed" in r1.message

    # Check confirmed
    r2 = next(r for r in results if r.target["assumption"] == "asu-2")
    assert r2.status == "pass"
    assert r2.severity == "soft"
    assert "confirmed" in r2.message

    # Check rejected
    r3 = next(r for r in results if r.target["assumption"] == "asu-3")
    assert r3.status == "skip"
    assert r3.severity == "soft"
    assert "rejected" in r3.message


def test_entities_mapping_support():
    # Test that mapping/dict inputs work correctly for both functions
    req = Requirement(
        id="req-1",
        text="Part must be light",
        kind="geometric",
        status="active",
        verified_by=["chk-weight"],
    )
    ass = Assumption(
        id="asu-1",
        text="Space is tight",
        status="unconfirmed",
    )

    entities_dict = {
        "req-1": req,
        "asu-1": ass,
    }

    res1 = chk_requirement_coverage(entities_dict, [])
    assert len(res1) == 1
    assert res1[0].target["requirement"] == "req-1"

    res2 = chk_assumptions_confirmed(entities_dict)
    assert len(res2) == 1
    assert res2[0].target["assumption"] == "asu-1"


def test_requirement_applies_to():
    # 1. Positive case: nonempty applies_to, matches a target value
    req_pos = Requirement(
        id="req-pos",
        text="Stiffness for component 1",
        kind="geometric",
        status="active",
        verified_by=["chk-stiffness"],
        applies_to=["cmp-1"],
    )
    res_pos = [
        ValidationResult(
            id="vr-pos-1",
            check="chk-stiffness",
            severity="hard",
            status="pass",
            target={"component": "cmp-1"},
        )
    ]
    results_pos = chk_requirement_coverage([req_pos], res_pos)
    assert len(results_pos) == 1
    assert results_pos[0].status == "pass"
    assert results_pos[0].evidence[0]["result_id"] == "vr-pos-1"
    assert results_pos[0].evidence[0]["check"] == "chk-stiffness"
    assert results_pos[0].evidence[0]["matched_target"] == "cmp-1"

    # 2. Unrelated case: nonempty applies_to, target does not match
    req_unrelated = Requirement(
        id="req-unrelated",
        text="Stiffness for component 1",
        kind="geometric",
        status="active",
        verified_by=["chk-stiffness"],
        applies_to=["cmp-1"],
    )
    res_unrelated = [
        ValidationResult(
            id="vr-unrelated-1",
            check="chk-stiffness",
            severity="hard",
            status="pass",
            target={"component": "cmp-2"},  # Different component
        )
    ]
    results_unrelated = chk_requirement_coverage([req_unrelated], res_unrelated)
    assert len(results_unrelated) == 1
    assert results_unrelated[0].status == "fail"  # Not covered

    # 3. Failure case: nonempty applies_to, target matches but check failed
    req_fail = Requirement(
        id="req-fail",
        text="Stiffness for component 1",
        kind="geometric",
        status="active",
        verified_by=["chk-stiffness"],
        applies_to=["cmp-1"],
    )
    res_fail = [
        ValidationResult(
            id="vr-fail-1",
            check="chk-stiffness",
            severity="hard",
            status="fail",  # failed check
            target={"component": "cmp-1"},
        )
    ]
    results_fail = chk_requirement_coverage([req_fail], res_fail)
    assert len(results_fail) == 1
    assert results_fail[0].status == "fail"  # Not covered
