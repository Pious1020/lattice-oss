import pytest
from design_state.upload_validation import validate_upload_format

def test_validate_upload_format_success():
    assert validate_upload_format("test.step") == "step"
    assert validate_upload_format("test.STEP") == "step"
    assert validate_upload_format("test.stp") == "step"
    assert validate_upload_format("test.stl") == "stl"
    assert validate_upload_format("test.STL") == "stl"
    assert validate_upload_format("test.dxf") == "dxf"
    assert validate_upload_format("test.pdf") == "pdf"
    assert validate_upload_format("test.png") == "image"
    assert validate_upload_format("test.jpg") == "image"
    assert validate_upload_format("test.jpeg") == "image"
    assert validate_upload_format("test.csv") == "csv"
    assert validate_upload_format("test.zip") == "gerber_zip"

def test_validate_upload_format_failure():
    with pytest.raises(ValueError):
        validate_upload_format("test.txt")
    with pytest.raises(ValueError):
        validate_upload_format("test.exe")
    with pytest.raises(ValueError):
        validate_upload_format("test")
    with pytest.raises(ValueError):
        validate_upload_format("")
