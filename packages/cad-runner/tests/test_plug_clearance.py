import cadquery as cq

from cad_runner.interference import check_interference


def _export_step(shape, path):
    cq.exporters.export(shape, str(path))


def test_plug_envelope_clearance_and_overlap(tmp_path):
    plug = cq.Workplane("XY").circle(10.0).extrude(20.0)

    envelope_outer = cq.Workplane("XY").circle(13.0).extrude(22.0)
    envelope_inner = cq.Workplane("XY").circle(11.0).extrude(22.0)
    envelope = envelope_outer.cut(envelope_inner)

    plug_path = tmp_path / "plug.step"
    envelope_path = tmp_path / "envelope.step"
    _export_step(plug, plug_path)
    _export_step(envelope, envelope_path)

    nominal = check_interference(
        str(plug_path),
        {"translation_mm": [0.0, 0.0, 1.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]},
        str(envelope_path),
        {"translation_mm": [0.0, 0.0, 0.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]},
    )
    assert nominal["common_volume_mm3"] == 0.0

    shifted = check_interference(
        str(plug_path),
        {"translation_mm": [1.5, 0.0, 1.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]},
        str(envelope_path),
        {"translation_mm": [0.0, 0.0, 0.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]},
    )
    assert shifted["common_volume_mm3"] > 0.0
