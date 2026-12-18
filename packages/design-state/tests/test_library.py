"""Tests for component library."""

from assembly_graph.patterns import expand_pattern
from design_state.library import instantiate, list_components, load_component


def test_library_keys():
    keys = list_components()
    assert "rpi-hq-cam-v1" in keys
    assert "extrusion-2020-v1" in keys
    assert "generic-pcb-60x40-v1" in keys
    assert "nema17-v1" in keys
    assert "vesa-100-v1" in keys


def test_load_component():
    data = load_component("rpi-hq-cam-v1")
    assert data["key"] == "rpi-hq-cam-v1"
    assert data["name"] == "Raspberry Pi HQ Camera"


def test_instantiate_component():
    comp, ifcs = instantiate("rpi-hq-cam-v1", "cmp-test-cam", "frm-test")
    assert comp.id == "cmp-test-cam"
    assert comp.name == "Raspberry Pi HQ Camera"
    assert comp.frame == "frm-test"
    assert comp.kind == "reference"

    assert len(ifcs) == 1
    ifc = ifcs[0]
    assert ifc.id == "ifc-test-cam-mount-holes"
    assert ifc.component == "cmp-test-cam"
    assert ifc.frame == "frm-test"
    assert ifc.stable_key == "rpi-hq-cam-v1/mount-holes"
    assert ifc.id in comp.interfaces


def test_pattern_expansion():
    keys = list_components()
    for key in keys:
        comp, ifcs = instantiate(key, f"cmp-{key}", "frm-test")
        for ifc in ifcs:
            if ifc.kind in ("hole_pattern", "boss_pattern"):
                points = expand_pattern(ifc.spec)
                assert isinstance(points, list)
                for pt in points:
                    assert len(pt) == 2
