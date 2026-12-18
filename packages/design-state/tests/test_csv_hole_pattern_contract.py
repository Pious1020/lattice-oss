import pytest
from design_state.library import parse_mounting_hole_csv


def test_csv_mounting_holes_valid_no_headers():
    csv_text = "0,0\n10.5,-20.1\n"
    spec = parse_mounting_hole_csv(csv_text)
    assert spec == {"pattern": "points", "points": [[0.0, 0.0], [10.5, -20.1]]}


def test_csv_mounting_holes_valid_with_headers():
    csv_text = "x_mm,y_mm\n1.2,3.4\n5.6,7.8\n"
    spec = parse_mounting_hole_csv(csv_text)
    assert spec == {"pattern": "points", "points": [[1.2, 3.4], [5.6, 7.8]]}


def test_csv_mounting_holes_with_spaces_and_empty_lines():
    csv_text = "  x_mm  ,  y_mm  \n\n  10  ,  20  \n\n  30  ,  40  \n"
    spec = parse_mounting_hole_csv(csv_text)
    assert spec == {"pattern": "points", "points": [[10.0, 20.0], [30.0, 40.0]]}


def test_csv_mounting_holes_rejects_duplicates():
    csv_text = "10,20\n10,20\n"
    with pytest.raises(ValueError, match="duplicate coordinate"):
        parse_mounting_hole_csv(csv_text)

    csv_text_with_headers = "x_mm,y_mm\n5.0,5.0\n1.0,2.0\n5.0,5.0\n"
    with pytest.raises(ValueError, match="duplicate coordinate"):
        parse_mounting_hole_csv(csv_text_with_headers)

    with pytest.raises(ValueError, match="duplicate coordinate"):
        parse_mounting_hole_csv("1.0,2.0\n1.0000000001,2.0\n")


def test_csv_mounting_holes_rejects_invalid_headers():
    csv_text = "x,y\n1,2\n"
    with pytest.raises(ValueError, match="coordinates must be numeric"):
        parse_mounting_hole_csv(csv_text)


def test_csv_mounting_holes_rejects_non_numeric():
    csv_text = "1,abc\n"
    with pytest.raises(ValueError, match="coordinates must be numeric"):
        parse_mounting_hole_csv(csv_text)


def test_csv_mounting_holes_rejects_wrong_number_of_columns():
    csv_text = "1\n"
    with pytest.raises(ValueError, match="expected exactly x_mm,y_mm"):
        parse_mounting_hole_csv(csv_text)

    csv_text_three = "1,2,3\n"
    with pytest.raises(ValueError, match="expected exactly x_mm,y_mm"):
        parse_mounting_hole_csv(csv_text_three)


def test_csv_mounting_holes_rejects_empty():
    csv_text = ""
    with pytest.raises(ValueError, match="no mounting-hole coordinates"):
        parse_mounting_hole_csv(csv_text)

    csv_text_only_headers = "x_mm,y_mm\n"
    with pytest.raises(ValueError, match="no mounting-hole coordinates"):
        parse_mounting_hole_csv(csv_text_only_headers)
