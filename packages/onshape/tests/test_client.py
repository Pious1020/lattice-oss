import pytest
from onshape.client import MockTransport, OnshapeClient


def test_push_package_mock_round_trip(tmp_path):
    step = tmp_path / "part.step"
    step.write_text("ISO-10303-21;")
    client = OnshapeClient()
    out = client.push_package("camera mount", [step])
    assert out["mock"] is True
    assert out["document"]["id"] == "mockdoc123"
    assert len(out["imports"]) == 1


def test_missing_file_raises(tmp_path):
    client = OnshapeClient(transport=MockTransport())
    doc = client.create_document("x")
    with pytest.raises(FileNotFoundError):
        client.import_step(doc["id"], tmp_path / "nope.step")
