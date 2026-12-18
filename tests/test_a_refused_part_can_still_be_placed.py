"""A refused part's retained geometry must reach the placement filter.

WHY THIS FILE EXISTS
Interference is a geometric fact. `verify_assembly` already filters on geometry rather
than publication -- `item.geometry_verified and item.step_path and item.bbox_mm` -- but
the refusal path never assigned `step_path`, so a part whose solid measured correct and
whose STEP was retained could never satisfy that filter.

Measured on `bench-65-20260802-164918`, quadcopter, 11 parts:

    11 / 11 geometry verified
     1 / 11 published
    10 refused parts carry BOTH `measured_bbox_mm` and `refused_artifact`
     0 refused parts carry a `step`

The assembly reported `not_attempted` with one placeable part. Ten parts had every fact
the filter asks about except the one field that was never set from the path that already
computed it: `_write_refused_artifacts` copies the candidate's newest real `.step` out
under a `refused-` prefix and RETURNS that path, which is stored as `refused_artifact`
and then dropped.

The desk run in the same bench shows the same shape at smaller scale: two legs, bbox
`[50.0, 50.0, 725.0]`, `refused_artifact` set, `step` absent, both refused for a hole
nomination rather than for anything about their geometry.

The STEP fixture here is a real refused artifact copied verbatim out of that quadcopter
run, not a hand-written solid.
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import make_assembly  # noqa: E402
from make_assembly import PartOutcome, verify_assembly  # noqa: E402

_REFUSED_STEP = Path(__file__).resolve().parent / "fixtures" / "refused_battery_tray_plate.step"


class _RaisingPlacementModel:
    """Stands in for the placement model without proposing a pose.

    `place_parts` checks `structured_output_version == 1` and that
    `complete_structured` is callable BEFORE it invokes anything, and raises
    `PlacementUnavailable` if either is missing. A bare function would therefore fail
    for a reason that has nothing to do with the filter under test.
    """

    structured_output_version = 1

    def complete_structured(self, *args: object, **kwargs: object) -> object:
        raise RuntimeError("no placement is proposed by this test")


def _refused_outcome(key: str, name: str) -> PartOutcome:
    """Build the outcome the refusal path produces for a measured-correct part."""

    outcome = PartOutcome(key=key, name=name, brief=f"{name} brief")
    outcome.geometry_verified = True
    outcome.bbox_mm = (120.0, 80.0, 4.0)
    outcome.bbox_min_mm = (-60.0, -40.0, -2.0)
    outcome.refused_artifact = str(_REFUSED_STEP)
    outcome.step_path = str(_REFUSED_STEP)
    outcome.verification_status = "pass"
    return outcome


def test_the_fixture_is_a_real_retained_step() -> None:
    """Guard the fixture, so the tests below cannot pass against an empty file."""

    assert _REFUSED_STEP.is_file()
    head = _REFUSED_STEP.read_text(errors="ignore")[:200]
    assert head.startswith("ISO-10303-21")
    assert _REFUSED_STEP.stat().st_size > 1000


def test_two_refused_parts_are_placed_rather_than_skipped() -> None:
    """The filter must accept a refused part that carries geometry and a STEP.

    A raising placement model is enough to tell the two cases apart. If the parts are
    filtered out, `verify_assembly` never reaches placement and says so by counting
    parts. If they get through, the failure comes from placement instead -- which is the
    only thing this test needs to know.
    """

    outcomes = [
        _refused_outcome("part-a", "Quadcopter Arm 1"),
        _refused_outcome("part-b", "Quadcopter Arm 2"),
    ]

    verdict = verify_assembly(
        "a quadcopter frame",
        outcomes,
        [],
        model=_RaisingPlacementModel(),
    )

    reason = str(verdict.get("assembly_verification_reason", ""))
    assert "part(s) with measured-correct geometry" not in reason, reason
    assert verdict.get("assembly_verification") != "not_attempted" or "placement" in reason


def test_a_part_without_retained_geometry_is_still_skipped() -> None:
    """The filter must not be weakened into accepting a part with no STEP at all.

    `_write_refused_artifacts` returns None when the work tree held no `.step` file --
    a real case, since a part can be refused before any solid is produced. That part has
    nothing to measure and must stay out.
    """

    outcomes = []
    for key, name in (("part-a", "Motor Mount 1"), ("part-b", "Motor Mount 2")):
        outcome = _refused_outcome(key, name)
        outcome.refused_artifact = None
        outcome.step_path = None
        outcomes.append(outcome)

    verdict = verify_assembly(
        "a quadcopter frame",
        outcomes,
        [],
        model=_RaisingPlacementModel(),
    )

    assert verdict["assembly_verification"] == "not_attempted"
    assert "part(s) with measured-correct geometry" in str(
        verdict["assembly_verification_reason"]
    )


def test_publication_status_is_not_consulted_by_the_filter() -> None:
    """Pins the geometry gate so interference can never be re-gated on publication.

    Every outcome here is unpublished -- `ok` defaults False and no verification status
    says otherwise. Re-adding a publication term to the filter would put these back to
    `not_attempted`, which is exactly the state the quadcopter was stuck in while
    carrying eleven measured-correct solids.
    """

    outcomes = [
        _refused_outcome("part-a", "Quadcopter Arm 1"),
        _refused_outcome("part-b", "Quadcopter Arm 2"),
    ]
    assert all(not outcome.ok for outcome in outcomes)

    verdict = verify_assembly(
        "a quadcopter frame",
        outcomes,
        [],
        model=_RaisingPlacementModel(),
    )

    assert "part(s) with measured-correct geometry" not in str(
        verdict.get("assembly_verification_reason", "")
    )


def test_the_refusal_path_assigns_the_retained_step(tmp_path: Path, monkeypatch) -> None:
    """The assignment itself: a retained refused artifact becomes the outcome's STEP.

    Drives the real `author_part` with a stubbed executor that writes a solid and then
    refuses, which is what the live path does -- geometry produced, one claim not
    settled. Everything else in the function runs unchanged.
    """

    from agent_orchestrator.generated_cad import GeneratedCadExecutionError

    class _RefusingExecutor:
        def __init__(self, work: Path) -> None:
            self._work = work

        def execute(self, *args: object, **kwargs: object) -> object:
            produced = self._work / "gen" / "runs" / "candidate"
            produced.mkdir(parents=True, exist_ok=True)
            (produced / "part.step").write_bytes(_REFUSED_STEP.read_bytes())
            raise GeneratedCadExecutionError(
                "generated-CAD reached a truthful capability limit before publication: "
                "requirement allocated-feature-0 nominated hole_pattern.hole_diameter_mm "
                "and no measurement was produced",
                verification_report={
                    "status": "pass",
                    "measured_checks": [
                        {
                            "check_id": "overall_envelope",
                            "status": "pass",
                            "actual": {
                                "size_mm": [120.0, 80.0, 4.0],
                                "bounds_mm": {
                                    "min": [-60.0, -40.0, -2.0],
                                    "max": [60.0, 40.0, 2.0],
                                },
                            },
                        },
                        {"check_id": "artifact_integrity", "status": "pass"},
                    ],
                },
            )

    def _fake_build_executor(work: Path, **kwargs: object) -> object:
        return _RefusingExecutor(Path(work))

    monkeypatch.setattr(make_assembly, "build_executor", _fake_build_executor)

    class _Node:
        id = "node-battery-tray"
        name = "Battery Tray Plate"

    outcome = make_assembly.author_part(
        _Node(),
        "a quadcopter frame with a centre plate",
        tmp_path,
        vision=False,
        timeout=30.0,
    )

    assert outcome.refused_artifact is not None, outcome.detail
    assert outcome.step_path == outcome.refused_artifact
    assert outcome.geometry_verified is True
    assert outcome.bbox_mm == (120.0, 80.0, 4.0)
    assert not outcome.ok
