import pytest
from unittest.mock import MagicMock

from validator.checks import CheckContext
from validator.checks_soft import chk_cost_estimate, chk_overbuilt, chk_printability


def test_chk_printability_pass():
    ctx = CheckContext(
        spec=MagicMock(id="p1", process="FDM"),
        facts={"bbox_mm": {"min": [0, 0, 0], "max": [100, 100, 50]}},
    )
    res = chk_printability(ctx)[0]
    assert res.status == "pass"
    assert res.measured["dx"] == 100


def test_chk_printability_warn_plate():
    ctx = CheckContext(
        spec=MagicMock(id="p1", process="FDM"),
        facts={"bbox_mm": {"min": [0, 0, 0], "max": [250, 100, 50]}},
    )
    res = chk_printability(ctx)[0]
    assert res.status == "warn"
    assert "exceeds plate" in res.message


def test_chk_printability_warn_height():
    ctx = CheckContext(
        spec=MagicMock(id="p1", process="FDM"),
        facts={"bbox_mm": {"min": [0, 0, 0], "max": [100, 100, 300]}},
    )
    res = chk_printability(ctx)[0]
    assert res.status == "warn"
    assert "z-height" in res.message


def test_chk_printability_warn_aspect():
    ctx = CheckContext(
        spec=MagicMock(id="p1", process="FDM"),
        facts={"bbox_mm": {"min": [0, 0, 0], "max": [10, 100, 60]}},
    )
    res = chk_printability(ctx)[0]
    assert res.status == "warn"
    assert "aspect ratio" in res.message


def test_printability_does_not_assume_fdm_for_other_processes():
    facts = {"bbox_mm": {"min": [0, 0, 0], "max": [250, 100, 50]}}
    unknown = chk_printability(
        CheckContext(spec=MagicMock(id="p1", process="unknown"), facts=facts)
    )[0]
    cnc = chk_printability(
        CheckContext(spec=MagicMock(id="p1", process="CNC"), facts=facts)
    )[0]

    assert unknown.status == "not_evaluated"
    assert cnc.status == "not_applicable"


def test_chk_overbuilt_pass():
    spec = MagicMock(id="p1", process="FDM", parameters={"wall_thickness": 2.0})
    ctx = CheckContext(spec=spec)
    res = chk_overbuilt(ctx)[0]
    assert res.status == "pass"


def test_chk_overbuilt_warn():
    # FDM min_wall = 1.6. 3x = 4.8
    spec = MagicMock(id="p1", process="FDM", parameters={"wall_thickness": 5.0})
    ctx = CheckContext(spec=spec)
    res = chk_overbuilt(ctx)[0]
    assert res.status == "warn"
    assert "wall_thickness" in res.measured["violations"]


def test_chk_cost_estimate_pass():
    # Vol 10000 = 0.5 USD. 2 fasteners = 0.16 USD. Total 0.66
    ctx = CheckContext(
        facts={"volume_mm3": 10000},
        fasteners=[MagicMock(id="f1"), MagicMock(id="f2")],
    )
    res = chk_cost_estimate(ctx, budget_usd=1.0)[0]
    assert res.status == "pass"
    assert pytest.approx(res.measured["cost_usd"]) == 0.66


def test_chk_cost_estimate_warn():
    ctx = CheckContext(facts={"volume_mm3": 100000}, fasteners=[])
    res = chk_cost_estimate(ctx, budget_usd=2.0)[0]
    assert res.status == "warn"
    assert "exceeds budget" in res.message
