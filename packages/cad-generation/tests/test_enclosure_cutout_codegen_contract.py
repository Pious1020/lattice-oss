from cad_generation import generate_script
from cad_ir import (
    BaseBox,
    Cutout,
    PartIR,
    Provenance,
)


def make_enclosure_ir(cutouts):
    return PartIR(
        part_id="test-enclosure",
        spec_id="test-spec",
        name="test box",
        frame="local",
        features=[
            BaseBox(id="base", size_x_mm=100.0, size_y_mm=80.0, height_mm=40.0, wall_mm=2.5, floor_mm=2.5),
            *cutouts
        ]
    )


def test_enclosure_cutout_codegen_deterministic():
    # Define cutouts in different orders
    cutout_a = Cutout(id="cutout-a", wall="+x", center_u_mm=10, center_z_mm=15, width_mm=8, height_mm=5, provenance=Provenance(note="a"))
    cutout_b = Cutout(id="cutout-b", wall="-y", center_u_mm=-5, center_z_mm=20, width_mm=12, height_mm=6, provenance=Provenance(note="b"))
    
    ir1 = make_enclosure_ir([cutout_a, cutout_b])
    ir2 = make_enclosure_ir([cutout_b, cutout_a])
    
    script1 = generate_script(ir1)
    script2 = generate_script(ir2)
    
    assert script1 == script2
    # Verify the generated content
    assert "origin=(50, 10, 15)" in script1
    assert "origin=(-5, -40, 20)" in script1


def test_enclosure_cutout_positions_and_dimensions():
    # Test cutout calculations for +x, -x, +y, -y walls
    cutouts = [
        Cutout(id="c-px", wall="+x", center_u_mm=10, center_z_mm=15, width_mm=8, height_mm=6, provenance=Provenance(note="px")),
        Cutout(id="c-nx", wall="-x", center_u_mm=10, center_z_mm=15, width_mm=8, height_mm=6, provenance=Provenance(note="nx")),
        Cutout(id="c-py", wall="+y", center_u_mm=20, center_z_mm=25, width_mm=12, height_mm=4, provenance=Provenance(note="py")),
        Cutout(id="c-ny", wall="-y", center_u_mm=20, center_z_mm=25, width_mm=12, height_mm=4, provenance=Provenance(note="ny")),
    ]
    
    ir = make_enclosure_ir(cutouts)
    script = generate_script(ir)
    
    # Base Box: size_x_mm=100.0, size_y_mm=80.0, wall_mm=2.5. thickness t = 2.5 * 3 = 7.5
    # Wall +x: x = 50.0. Box: box(t, w, h) -> box(7.5, 8, 6)
    assert "origin=(50, 10, 15)" in script
    assert ".box(7.5, 8, 6)" in script
    
    # Wall -x: x = -50.0. Box: box(7.5, 8, 6)
    assert "origin=(-50, 10, 15)" in script
    
    # Wall +y: y = 40.0. Box: box(w, t, h) -> box(12, 7.5, 4)
    assert "origin=(20, 40, 25)" in script
    assert ".box(12, 7.5, 4)" in script
    
    # Wall -y: y = -40.0. Box: box(12, 7.5, 4)
    assert "origin=(20, -40, 25)" in script
