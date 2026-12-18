from design_state.datasheet_parser import extract_dimensions_from_pdf_text

def test_extract_dimensions():
    # Test simple patterns
    text1 = "width: 15.4mm"
    res1 = extract_dimensions_from_pdf_text(text1)
    assert len(res1) == 1
    assert res1[0]['label'] == 'width'
    assert res1[0]['value'] == 15.4
    assert res1[0]['unit'] == 'mm'
    assert res1[0]['confidence'] == 1.0

    # Test height with space and inches
    text2 = "height 12.0 in"
    res2 = extract_dimensions_from_pdf_text(text2)
    assert len(res2) == 1
    assert res2[0]['label'] == 'height'
    assert res2[0]['value'] == 12.0
    assert res2[0]['unit'] == 'in'
    assert res2[0]['confidence'] == 1.0

    # Test multiple dimensions
    text3 = "The package depth is 5mm, and length-10.5 inches."
    res3 = extract_dimensions_from_pdf_text(text3)
    assert len(res3) == 2
    assert res3[0]['label'] == 'depth'
    assert res3[0]['value'] == 5.0
    assert res3[0]['unit'] == 'mm'
    
    assert res3[1]['label'] == 'length'
    assert res3[1]['value'] == 10.5
    assert res3[1]['unit'] == 'inches'

    # Test no label match
    text4 = "15mm thickness" # 'thickness' is after value, so label group won't match as prefix in current regex, which is fine, or it matches as dimension
    res4 = extract_dimensions_from_pdf_text(text4)
    # 15mm is matched, but label prefix is empty
    assert len(res4) == 1
    assert res4[0]['value'] == 15.0
    assert res4[0]['unit'] == 'mm'
