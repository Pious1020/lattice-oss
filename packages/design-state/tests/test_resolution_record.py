"""Tests for component resolution records."""

from design_state.library import resolution_record


def test_resolution_record():
    record = resolution_record("rpi-hq-cam-v1", "cmp-test-cam", "frm-test")

    assert record["component"] == {
        "id": "cmp-test-cam",
        "name": "Raspberry Pi HQ Camera",
        "kind": "reference",
        "frame": "frm-test",
        "source": {
            "library": "lattice-std",
            "key": "rpi-hq-cam-v1",
            "datasheet_url": (
                "https://datasheets.raspberrypi.com/hqcam/"
                "raspberry-pi-hq-camera-product-brief.pdf"
            ),
        },
    }

    assert record["interfaces"] == [
        {
            "id": "ifc-test-cam-mount-holes",
            "component": "cmp-test-cam",
            "kind": "hole_pattern",
            "frame": "frm-test",
            "stable_key": "rpi-hq-cam-v1/mount-holes",
        }
    ]
