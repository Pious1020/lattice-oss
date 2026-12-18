import pytest
from package_builder.drawing_gen import generate_title_block

def test_generate_title_block_valid():
    res = generate_title_block("My Project", "A", "John Doe")
    assert res == {
        "project_name": "My Project",
        "revision": "A",
        "author": "John Doe"
    }

def test_generate_title_block_invalid_project_name():
    with pytest.raises(ValueError):
        generate_title_block("", "A", "John Doe")

def test_generate_title_block_invalid_author():
    with pytest.raises(ValueError):
        generate_title_block("My Project", "A", "")

def test_generate_title_block_invalid_revision():
    with pytest.raises(ValueError):
        generate_title_block("My Project", "a", "John Doe")
    with pytest.raises(ValueError):
        generate_title_block("My Project", "AB", "John Doe")
    with pytest.raises(ValueError):
        generate_title_block("My Project", "1", "John Doe")
    with pytest.raises(ValueError):
        generate_title_block("My Project", "", "John Doe")
