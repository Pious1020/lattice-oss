from __future__ import annotations

import pytest

from cad_ir.feature_helpers import (
    CONTRACT_III_TOOL_IDS,
    BossNode,
    BossParameters,
    ContractIIIError,
    DEFAULT_RADIAL_CLEARANCE_MM,
    execute_contract_iii_stub,
    validate_contract_iii_node,
)


def _boss_node() -> dict[str, object]:
    return {
        "id": "boss-lid-1",
        "kind": "boss",
        "operation": "add",
        "parameters": {
            "center_mm": [12.0, -8.0, 2.0],
            "outer_diameter_mm": 8.0,
            "height_mm": 6.0,
            "fastener_diameter_mm": 3.0,
            "radial_clearance_mm": DEFAULT_RADIAL_CLEARANCE_MM,
            "pocket_depth_mm": "through",
        },
    }


def test_contract_iii_publishes_exact_stable_ids() -> None:
    assert CONTRACT_III_TOOL_IDS == (
        "boss",
        "hex_panel",
        "port_cutout",
        "tongue_groove_lip",
        "standoff",
        "interference_check",
    )


def test_boss_signature_derives_radial_clearance_pocket() -> None:
    parameters = BossParameters.model_validate(_boss_node()["parameters"])
    node = BossNode.model_validate(_boss_node())

    assert parameters.radial_clearance_mm == pytest.approx(0.15)
    assert parameters.pocket_diameter_mm == pytest.approx(3.30)
    assert node.parameters == parameters


def test_helper_node_preserves_stable_body_target() -> None:
    value = {**_boss_node(), "body_id": "lid-body"}

    node = validate_contract_iii_node(value)

    assert node.body_id == "lid-body"
    assert node.model_dump(mode="json")["body_id"] == "lid-body"


def test_helper_node_rejects_invalid_body_target() -> None:
    value = {**_boss_node(), "body_id": "not a stable body"}

    with pytest.raises(ContractIIIError) as captured:
        validate_contract_iii_node(value, path="features[2]")

    assert captured.value.code == "invalid_helper_node"
    assert captured.value.path == "features[2].body_id"


def test_invalid_helper_has_typed_code_and_parameter_path() -> None:
    invalid = _boss_node()
    invalid["parameters"] = {
        **invalid["parameters"],
        "outer_diameter_mm": 3.0,
    }

    with pytest.raises(ContractIIIError) as captured:
        validate_contract_iii_node(invalid, path="features[4]")

    assert captured.value.code == "invalid_helper_node"
    assert captured.value.path.startswith("features[4].parameters")


def test_installed_stub_returns_typed_unimplemented_with_kind_path() -> None:
    with pytest.raises(ContractIIIError) as captured:
        execute_contract_iii_stub(_boss_node(), path="features[0]")

    assert captured.value.as_mapping() == {
        "code": "unimplemented",
        "message": "Contract III helper 'boss' has no installed geometry backend",
        "path": "features[0].kind",
    }
