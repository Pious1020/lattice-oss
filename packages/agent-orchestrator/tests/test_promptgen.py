from agent_orchestrator.promptgen import cad_generation_prompt, cad_repair_prompt, compress_spec
from design_state import Envelope, Interface, PartSpec, ValidationResult


def fixtures():
    spec = PartSpec(
        id="spec-mount-plate", component="cmp-mount-plate", description="cam plate",
        must_satisfy_interfaces=["ifc-plate-cam-inserts"],
        parameters={"thickness_mm": 4.0, "size_mm": 50.0},
        envelope_bbox_mm=Envelope(min=(-26, -26, -0.1), max=(26, 26, 4.1)),
        material="PETG",
    )
    ifc = Interface(
        id="ifc-plate-cam-inserts", component="cmp-mount-plate", kind="boss_pattern",
        frame="frm-plate", stable_key="spec-mount-plate/cam-inserts",
        spec={"pattern": "rect", "nx": 2, "ny": 2, "dx_mm": 30.0, "dy_mm": 30.0,
              "hole_dia_mm": 3.6, "origin_in_frame": [0, 0, 4.0], "normal": [0, 0, 1],
              "internal_note_should_not_leak": "x" * 500},
    )
    return spec, {ifc.id: ifc}


def test_compressed_slice_has_dims_but_not_noise():
    spec, ifcs = fixtures()
    out = compress_spec(spec, ifcs)
    assert "hole_dia_mm" in out and "30.0" in out and "thickness_mm=4" in out
    assert "internal_note_should_not_leak" not in out  # only whitelisted spec keys
    assert len(out) < 800  # compressed, not a dump


def test_generation_prompt_carries_contract():
    spec, ifcs = fixtures()
    p = cad_generation_prompt(spec, ifcs)
    assert "def build(params)" in p and "ENVELOPE" in p and "no magic numbers" in p


def test_repair_prompt_contains_only_failures_and_numbers():
    spec, ifcs = fixtures()
    vr = ValidationResult(
        id="vr-0001", check="chk-screw-length", severity="hard", status="fail",
        measured={"length_mm": 4.0, "required_min": 5.6}, message="screw too short",
        suggested_fix="use M2.5x8",
    )
    p = cad_repair_prompt(spec, ifcs, "def build(params): ...", [vr])
    assert "chk-screw-length" in p and "use M2.5x8" in p and "required_min" in p
    assert "Fix ONLY" in p
