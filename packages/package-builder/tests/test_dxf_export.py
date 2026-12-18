import pytest
from unittest.mock import patch, mock_open
from package_builder.dxf_export import export_to_dxf

def test_export_to_dxf_success():
    geometry_data = {
        "entities": [
            {"type": "POINT", "coordinate": [1.0, 2.0]},
            {"type": "LINE", "start": [0.0, 0.0], "end": [3.0, 4.0]},
            {"type": "CIRCLE", "center": [5.0, 5.0], "radius": 2.5}
        ]
    }
    
    m = mock_open()
    with patch("builtins.open", m):
        content = export_to_dxf(geometry_data, "test.dxf")
        
    m.assert_called_once_with("test.dxf", "w")
    m().write.assert_called_once_with(content)
    
    assert "POINT" in content
    assert "LINE" in content
    assert "CIRCLE" in content
    assert "EOF" in content

def test_export_to_dxf_validation_errors():
    # Invalid geometry_data type
    with pytest.raises(TypeError):
        export_to_dxf("not-a-dict", "test.dxf")
        
    # Invalid filepath type
    with pytest.raises(ValueError):
        export_to_dxf({"entities": []}, "")
        
    # Missing entities
    with pytest.raises(ValueError):
        export_to_dxf({}, "test.dxf")
        
    # Invalid entities type
    with pytest.raises(TypeError):
        export_to_dxf({"entities": "not-a-list"}, "test.dxf")
        
    # Unsupported entity type
    with pytest.raises(ValueError):
        export_to_dxf({"entities": [{"type": "UNKNOWN"}]}, "test.dxf")
        
    # Invalid POINT
    with pytest.raises(ValueError):
        export_to_dxf({"entities": [{"type": "POINT", "coordinate": [1.0]}]}, "test.dxf")
        
    # Invalid LINE
    with pytest.raises(ValueError):
        export_to_dxf({"entities": [{"type": "LINE", "start": [1.0], "end": [2.0, 3.0]}]}, "test.dxf")
        
    # Invalid CIRCLE
    with pytest.raises(ValueError):
        export_to_dxf({"entities": [{"type": "CIRCLE", "center": [1.0, 2.0], "radius": -5.0}]}, "test.dxf")
