from design_state import Interface, PartSpec
from validator import CheckContext
from validator.checks import chk_pattern_collisions


def _boss_interface(id_: str, center: tuple[float, float], boss_od: float) -> Interface:
    return Interface(
        id=id_,
        component="cmp-box",
        kind="boss_pattern",
        frame="frm-box",
        stable_key=f"box/{id_}",
        spec={"pattern": None, "center_mm": center, "boss_od_mm": boss_od}
    )


def test_boss_collision_varied_radii_collision():
    # Boss A: center (0, 0), boss_od = 6.0 (radius = 3.0)
    # Boss B: center (5, 0), boss_od = 5.0 (radius = 2.5)
    # Distance = 5.0, sum of radii = 5.5 -> collision expected
    spec = PartSpec(
        id="spec-box",
        component="cmp-box",
        description="box",
        must_satisfy_interfaces=["ifc-a", "ifc-b"]
    )
    ctx = CheckContext(
        spec=spec,
        interfaces={
            "ifc-a": _boss_interface("ifc-a", (0.0, 0.0), 6.0),
            "ifc-b": _boss_interface("ifc-b", (5.0, 0.0), 5.0)
        }
    )
    results = chk_pattern_collisions(ctx)
    assert len(results) == 2  # one result per interface (in loop, index+1 makes inner loop find it once for first)
    # wait! Let's look at checks.py loop:
    # for index, left in enumerate(interfaces):
    #     collisions = []
    #     for right in interfaces[index + 1:]:
    #         ...
    # So left="ifc-a", right="ifc-b" -> chk_pattern_collisions adds one result for "ifc-a" (left.id)
    # with collisions populated, and one result for "ifc-b" (index = 1, right is empty list) with collisions empty.
    # Let's check results:
    assert results[0].target == {"interface": "ifc-a"}
    assert results[0].status == "fail"
    assert len(results[0].measured["collisions"]) == 1
    assert results[0].measured["collisions"][0]["other_interface"] == "ifc-b"
    assert results[0].measured["collisions"][0]["distance_mm"] == 5.0
    assert results[0].measured["collisions"][0]["required_mm"] == 5.5

    assert results[1].target == {"interface": "ifc-b"}
    assert results[1].status == "pass"


def test_boss_collision_varied_radii_clear():
    # Boss A: center (0, 0), boss_od = 6.0 (radius = 3.0)
    # Boss B: center (6, 0), boss_od = 5.0 (radius = 2.5)
    # Distance = 6.0, sum of radii = 5.5 -> clear expected
    spec = PartSpec(
        id="spec-box",
        component="cmp-box",
        description="box",
        must_satisfy_interfaces=["ifc-a", "ifc-b"]
    )
    ctx = CheckContext(
        spec=spec,
        interfaces={
            "ifc-a": _boss_interface("ifc-a", (0.0, 0.0), 6.0),
            "ifc-b": _boss_interface("ifc-b", (6.0, 0.0), 5.0)
        }
    )
    results = chk_pattern_collisions(ctx)
    assert results[0].status == "pass"
    assert results[1].status == "pass"


def test_boss_collision_varied_radii_multiple_patterns():
    # Multiple boss check
    spec = PartSpec(
        id="spec-box",
        component="cmp-box",
        description="box",
        must_satisfy_interfaces=["ifc-a", "ifc-b", "ifc-c"]
    )
    ctx = CheckContext(
        spec=spec,
        interfaces={
            "ifc-a": _boss_interface("ifc-a", (0.0, 0.0), 4.0), # R=2.0
            "ifc-b": _boss_interface("ifc-b", (3.0, 0.0), 3.0), # R=1.5, dist=3.0 < 3.5 -> collides with A
            "ifc-c": _boss_interface("ifc-c", (7.0, 0.0), 4.0)  # R=2.0, dist from B = 4.0 >= 3.5 -> clear
        }
    )
    results = chk_pattern_collisions(ctx)
    # ifc-a is index 0: compared with ifc-b (collides) and ifc-c (dist=7.0 >= 4.0 -> clear)
    assert results[0].target == {"interface": "ifc-a"}
    assert results[0].status == "fail"
    assert len(results[0].measured["collisions"]) == 1
    assert results[0].measured["collisions"][0]["other_interface"] == "ifc-b"

    # ifc-b is index 1: compared with ifc-c (dist=4.0 >= 3.5 -> clear)
    assert results[1].target == {"interface": "ifc-b"}
    assert results[1].status == "pass"

    # ifc-c is index 2: compared with nothing
    assert results[2].target == {"interface": "ifc-c"}
    assert results[2].status == "pass"
