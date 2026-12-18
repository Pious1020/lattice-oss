import json
import zipfile

import pytest
from onshape.package import build_package


def test_package_zip_contains_manifest_and_parts(tmp_path):
    step = tmp_path / "plate.step"
    step.write_text("ISO-10303-21;")
    bom = tmp_path / "bom.csv"
    bom.write_text("id,qty\n")
    out = build_package(tmp_path / "pkg.zip", "cam mount", "run-001", [step], [bom])
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert {"plate.step", "bom.csv", "manifest.json", "IMPORT_INSTRUCTIONS.md"} <= names
        m = json.loads(z.read("manifest.json"))
        assert m["parts"] == [{"file": "plate.step", "format": "STEP"}]
        assert m["run"] == "run-001"


def test_empty_input_refused(tmp_path):
    empty = tmp_path / "empty.step"
    empty.write_text("")
    with pytest.raises(FileNotFoundError):
        build_package(tmp_path / "pkg.zip", "x", "run-x", [empty])
