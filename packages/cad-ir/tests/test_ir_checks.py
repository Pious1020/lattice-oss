from cad_ir.model import BasePlate, Hole, PartIR
from cad_ir.ir_checks import validate_ir


def test_clean_plate_ir():
    ir = PartIR(
        part_id="p1",
        spec_id="s1",
        name="test part",
        frame="local",
        features=[
            BasePlate(id="base", size_x_mm=100.0, size_y_mm=100.0, thickness_mm=10.0),
            Hole(id="h1", position=(10.0, 10.0), dia_mm=5.0),
        ],
    )
    issues = validate_ir(ir)
    assert not issues


def test_rule_1_exactly_one_base_feature():
    # Zero bases
    ir = PartIR(
        part_id="p1", spec_id="s1", name="test part", frame="local", features=[]
    )
    issues = validate_ir(ir)
    assert len(issues) == 1
    assert issues[0]["severity"] == "error"
    assert issues[0]["feature"] == "base"
    assert "exactly one base feature" in issues[0]["message"]

    # Two bases
    ir = PartIR(
        part_id="p1",
        spec_id="s1",
        name="test part",
        frame="local",
        features=[
            BasePlate(id="b1", size_x_mm=100.0, size_y_mm=100.0, thickness_mm=10.0),
            BasePlate(id="b2", size_x_mm=100.0, size_y_mm=100.0, thickness_mm=10.0),
        ],
    )
    issues = validate_ir(ir)
    assert len(issues) == 1
    assert issues[0]["severity"] == "error"


def test_rule_2_duplicate_feature_ids():
    ir = PartIR(
        part_id="p1",
        spec_id="s1",
        name="test part",
        frame="local",
        features=[
            BasePlate(id="base", size_x_mm=100.0, size_y_mm=100.0, thickness_mm=10.0),
            Hole(id="h1", position=(10.0, 10.0), dia_mm=5.0),
            Hole(id="h1", position=(-10.0, -10.0), dia_mm=5.0),
        ],
    )
    issues = validate_ir(ir)
    assert len(issues) == 1
    assert issues[0]["severity"] == "error"
    assert issues[0]["feature"] == "h1"
    assert "Duplicate" in issues[0]["message"]


def test_rule_3_non_finite_float():
    ir = PartIR(
        part_id="p1",
        spec_id="s1",
        name="test part",
        frame="local",
        features=[
            BasePlate(id="base", size_x_mm=100.0, size_y_mm=float("inf"), thickness_mm=10.0),
        ],
    )
    issues = validate_ir(ir)
    assert len(issues) == 1
    assert issues[0]["severity"] == "error"
    assert issues[0]["feature"] == "base"
    assert "Non-finite" in issues[0]["message"]


def test_rule_4_position_outside_base():
    ir = PartIR(
        part_id="p1",
        spec_id="s1",
        name="test part",
        frame="local",
        features=[
            BasePlate(id="base", size_x_mm=100.0, size_y_mm=100.0, thickness_mm=10.0),
            Hole(id="h1", position=(51.0, 0.0), dia_mm=5.0),
        ],
    )
    issues = validate_ir(ir)
    assert len(issues) == 1
    assert issues[0]["severity"] == "error"
    assert issues[0]["feature"] == "h1"
    assert "Position outside" in issues[0]["message"]


def test_rule_5_holes_overlap():
    ir = PartIR(
        part_id="p1",
        spec_id="s1",
        name="test part",
        frame="local",
        features=[
            BasePlate(id="base", size_x_mm=100.0, size_y_mm=100.0, thickness_mm=10.0),
            Hole(id="h1", position=(0.0, 0.0), dia_mm=10.0),
            Hole(id="h2", position=(5.0, 0.0), dia_mm=10.0),
        ],
    )
    issues = validate_ir(ir)
    assert len(issues) >= 1
    assert issues[0]["severity"] == "warn"
    assert issues[0]["feature"] in ["h1", "h2"]
    assert "overlaps" in issues[0]["message"].lower()


def test_rule_6_hole_dia_invalid():
    # Hole <= 0
    ir1 = PartIR(
        part_id="p1",
        spec_id="s1",
        name="test part",
        frame="local",
        features=[
            BasePlate(id="base", size_x_mm=100.0, size_y_mm=100.0, thickness_mm=10.0),
            Hole(id="h1", position=(0.0, 0.0), dia_mm=-2.0),
        ],
    )
    issues1 = validate_ir(ir1)
    assert len(issues1) == 1
    assert issues1[0]["severity"] == "error"
    assert "Invalid hole diameter" in issues1[0]["message"]

    # Hole >= min(base dims)
    ir2 = PartIR(
        part_id="p1",
        spec_id="s1",
        name="test part",
        frame="local",
        features=[
            BasePlate(id="base", size_x_mm=50.0, size_y_mm=100.0, thickness_mm=10.0),
            Hole(id="h1", position=(0.0, 0.0), dia_mm=60.0),
        ],
    )
    issues2 = validate_ir(ir2)
    assert len(issues2) == 1
    assert issues2[0]["severity"] == "error"
    assert "Invalid hole diameter" in issues2[0]["message"]


def test_rule_7_base_exceeds_envelope():
    ir = PartIR(
        part_id="p1",
        spec_id="s1",
        name="test part",
        frame="local",
        envelope_min=(-40.0, -40.0, 0.0),
        envelope_max=(40.0, 40.0, 10.0),
        features=[
            BasePlate(id="base", size_x_mm=100.0, size_y_mm=100.0, thickness_mm=10.0),
        ],
    )
    issues = validate_ir(ir)
    assert len(issues) == 1
    # Advisory: chk-bbox (hard validator) owns envelope enforcement post-build,
    # so the IR pre-check flags this as a warning rather than aborting generation.
    assert issues[0]["severity"] == "warning"
    assert issues[0]["feature"] == "base"
    assert "exceeds envelope" in issues[0]["message"]
