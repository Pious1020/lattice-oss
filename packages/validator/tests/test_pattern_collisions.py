from design_state import Interface, PartSpec
from validator import CheckContext
from validator.checks import chk_pattern_collisions


def _interface(id_: str, center: tuple[float, float]) -> Interface:
    return Interface(id=id_, component="cmp-box", kind="boss_pattern", frame="frm-box",
                     stable_key=f"box/{id_}", spec={"pattern": None, "center_mm": center,
                                                       "boss_od_mm": 7.0})


def test_pattern_collision_uses_feature_positions_and_diameters():
    spec = PartSpec(id="spec-box", component="cmp-box", description="box",
                    must_satisfy_interfaces=["ifc-a", "ifc-b"])
    ctx = CheckContext(spec=spec, interfaces={"ifc-a": _interface("ifc-a", (0, 0)),
                                               "ifc-b": _interface("ifc-b", (4, 0))})
    assert chk_pattern_collisions(ctx)[0].status == "fail"


def test_pattern_collision_allows_separate_bosses():
    spec = PartSpec(id="spec-box", component="cmp-box", description="box",
                    must_satisfy_interfaces=["ifc-a", "ifc-b"])
    ctx = CheckContext(spec=spec, interfaces={"ifc-a": _interface("ifc-a", (0, 0)),
                                               "ifc-b": _interface("ifc-b", (8, 0))})
    assert chk_pattern_collisions(ctx)[0].status == "pass"
