import pytest
from pydantic import ValidationError

from design_state import parse_entity
from design_state.connector_interface import ConnectorInterface


def test_connector_interface_serialization_and_validation():
    # 1. Successful initialization and parsing (round-trip)
    data = {
        "id": "con-usb-c-1",
        "type": "connector_interface",
        "connector_type": "usb_c",
        "keepout_envelope_mm": [10.0, 5.0, 15.0],
        "insertion_axis": "+z",
        "plug_envelope_mm": [8.0, 4.0, 12.0],
        "tolerance_mm": 0.1,
    }

    entity = parse_entity(data)
    assert isinstance(entity, ConnectorInterface)
    assert entity.id == "con-usb-c-1"
    assert entity.connector_type == "usb_c"
    assert entity.keepout_envelope_mm == [10.0, 5.0, 15.0]
    assert entity.insertion_axis == "+z"
    assert entity.plug_envelope_mm == [8.0, 4.0, 12.0]
    assert entity.tolerance_mm == 0.1
    assert entity.depends_on() == []

    # Round trip serialization
    dumped = entity.model_dump()
    assert dumped["type"] == "connector_interface"
    assert dumped["id"] == "con-usb-c-1"
    assert dumped["connector_type"] == "usb_c"

    again = parse_entity(dumped)
    assert again == entity

    # 2. Validation failures: invalid ID prefix
    bad_id_data = dict(data, id="ifc-usb-c-1")
    with pytest.raises(ValueError, match="id 'ifc-usb-c-1' must start with 'con'- for type connector_interface"):
        parse_entity(bad_id_data)

    # 3. Validation failures: missing required fields
    for field in ["connector_type", "keepout_envelope_mm", "insertion_axis", "plug_envelope_mm", "tolerance_mm"]:
        bad_data = data.copy()
        del bad_data[field]
        with pytest.raises(ValidationError):
            parse_entity(bad_data)

    # 4. Validation failures: wrong type for fields
    bad_type_data = dict(data, tolerance_mm="not-a-float")
    with pytest.raises(ValidationError):
        parse_entity(bad_type_data)
