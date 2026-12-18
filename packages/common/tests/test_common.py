from common import RunDir, jsonio


def test_canonical_json_deterministic(tmp_path):
    a = {"b": 1.0000000001, "a": [3.0, -0.0], "c": {"y": 2, "x": 1}}
    b = {"c": {"x": 1, "y": 2}, "a": [3.0, 0.0], "b": 1.0000000001}
    assert jsonio.dumps(a) == jsonio.dumps(b)
    p = jsonio.dump_file(tmp_path / "x.json", a)
    assert jsonio.load_file(p)["a"] == [3.0, 0.0]


def test_rundir_attempt_convention(tmp_path):
    rd = RunDir(tmp_path / "run-001")
    assert rd.next_attempt_index("cmp-x") == 1
    rd.attempt("cmp-x", 1)
    assert rd.next_attempt_index("cmp-x") == 2
    assert rd.attempts_for("cmp-x")[0].name == "attempt-1"
    assert (rd.state / "..").resolve() == rd.root.resolve()
