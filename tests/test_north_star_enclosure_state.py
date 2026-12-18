"""State-level documentation for missing north-star enclosure requirements.

These tests intentionally pin the current electronics enclosure state so the
gaps stay visible until the state model is expanded.
"""

from examples.electronics_enclosure.state_builder import build_state


def _requirement_ids():
    entities, _ = build_state()
    return {entity.id for entity in entities if getattr(entity, "kind", None) == "interface"}


def test_electronics_enclosure_state_still_lacks_north_star_usb_c_requirement():
    req_ids = _requirement_ids()
    assert "req-usb-c" not in req_ids
    assert "req-usb-c-clearance" not in req_ids


def test_electronics_enclosure_state_still_lacks_ventilation_requirement():
    req_ids = _requirement_ids()
    assert "req-ventilation" not in req_ids
    assert "req-airflow" not in req_ids


def test_electronics_enclosure_state_still_lacks_height_envelope_requirement():
    req_ids = _requirement_ids()
    assert "req-height-envelope" not in req_ids
    assert "req-max-height" not in req_ids


def test_electronics_enclosure_geometry_remains_unchanged():
    entities, _ = build_state()
    parts = {entity.id: entity for entity in entities if getattr(entity, "template", None)}

    base = parts["spec-enc-base"]
    lid = parts["spec-enc-lid"]

    assert base.parameters["size_x_mm"] == 88.0
    assert base.parameters["size_y_mm"] == 68.0
    assert base.parameters["height_mm"] == 20.0
    assert lid.parameters["size_x_mm"] == 88.0
    assert lid.parameters["size_y_mm"] == 68.0
    assert lid.parameters["thickness_mm"] == 2.0
