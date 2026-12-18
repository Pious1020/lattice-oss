import pytest

# Guard the tests with importorskip for cadquery as specified
pytest.importorskip("cadquery")

import cadquery as cq
from cad_runner.render import render_svg, render_summary_image


def test_render_svg(tmp_path):
    # Build inline camera-mount-like box with cadquery
    # Base box: 50x50x20 mm
    box = cq.Workplane("XY").box(50.0, 50.0, 20.0)
    # Add a hole representing a camera mount
    box = box.faces(">Z").workplane().hole(1/4 * 25.4)  # 1/4 inch mount hole

    step_path = tmp_path / "camera_mount.step"
    cq.exporters.export(box, str(step_path))

    out_svg = tmp_path / "camera_mount.svg"
    rendered = render_svg(step_path, out_svg)

    assert rendered == out_svg
    assert rendered.exists()
    
    content = rendered.read_text()
    assert "<svg" in content


def test_render_summary_image(tmp_path):
    # Create two simple parts
    box1 = cq.Workplane("XY").box(10.0, 10.0, 10.0)
    box2 = cq.Workplane("XY").box(20.0, 20.0, 20.0)

    step1 = tmp_path / "part_one.step"
    step2 = tmp_path / "part_two.step"

    cq.exporters.export(box1, str(step1))
    cq.exporters.export(box2, str(step2))

    out_dir = tmp_path / "renders"
    rendered_files = render_summary_image([step1, step2], out_dir)

    assert len(rendered_files) == 2
    assert (out_dir / "part_one.svg").exists()
    assert (out_dir / "part_two.svg").exists()

    for f in rendered_files:
        assert f.exists()
        content = f.read_text()
        assert "<svg" in content
