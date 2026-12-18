import os
from pathlib import Path
from cad_generation import generate_script
from cad_ir import (
    BaseBox,
    BasePlate,
    Boss,
    Cutout,
    Hole,
    PartIR,
    Provenance,
)

# REGENERATING note:
# To regenerate these golden files deliberately when codegen changes, run:
# REGENERATE_GOLDENS=1 uv run pytest packages/cad-generation/tests/test_golden_scripts.py -q


def plate_ir() -> PartIR:
    return PartIR(
        part_id="cmp-plate", spec_id="spec-plate", name="plate", frame="local",
        must_satisfy_interfaces=["ifc-a"],
        features=[
            BasePlate(id="base", size_x_mm=50, size_y_mm=50, thickness_mm=4, corner_fillet_mm=3),
            Hole(id="hole-ifc-a-0", position=(15, 15), dia_mm=3.6,
                 provenance=Provenance(interface="ifc-a")),
            Hole(id="hole-ifc-a-1", position=(-15, 15), dia_mm=3.6,
                 provenance=Provenance(interface="ifc-a")),
        ],
    )


def enclosure_ir() -> PartIR:
    return PartIR(
        part_id="cmp-enc", spec_id="spec-enc", name="enclosure base", frame="local",
        features=[
            BaseBox(id="base", size_x_mm=80, size_y_mm=60, height_mm=25, wall_mm=2.4, floor_mm=2.4),
            Boss(id="boss-0", position=(20, 15), od_mm=7, height_mm=5, bore_dia_mm=4.0),
            Cutout(id="cutout-usb", wall="+x", center_u_mm=0, center_z_mm=8,
                   width_mm=10, height_mm=4, provenance=Provenance(note="usb-c")),
        ],
    )


def test_golden_scripts():
    golden_dir = Path(__file__).parent / "golden"
    golden_dir.mkdir(exist_ok=True)

    plate_golden_path = golden_dir / "plate.py.golden"
    enclosure_golden_path = golden_dir / "enclosure.py.golden"

    plate_content = generate_script(plate_ir())
    enclosure_content = generate_script(enclosure_ir())

    if os.environ.get("REGENERATE_GOLDENS") == "1":
        plate_golden_path.write_text(plate_content, encoding="utf-8")
        enclosure_golden_path.write_text(enclosure_content, encoding="utf-8")

    assert plate_golden_path.exists(), (
        f"Golden file {plate_golden_path} does not exist. "
        "Run with REGENERATE_GOLDENS=1 to generate."
    )
    assert enclosure_golden_path.exists(), (
        f"Golden file {enclosure_golden_path} does not exist. "
        "Run with REGENERATE_GOLDENS=1 to generate."
    )

    # Assert byte equality (regression lock on emitted code)
    assert plate_golden_path.read_text(encoding="utf-8") == plate_content
    assert enclosure_golden_path.read_text(encoding="utf-8") == enclosure_content
