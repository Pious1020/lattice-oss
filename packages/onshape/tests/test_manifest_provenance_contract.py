import json
from pathlib import Path
from typing import Any

from onshape.manifest import onshape_manifest_section


class DummyRun:
    def __init__(self, project: str, run_id: str, provenance: Any = None):
        self.project = project
        self.id = run_id
        if provenance is not None:
            self.provenance = provenance


def test_manifest_provenance_from_dict():
    # Test when provenance is a dictionary in the run dict
    run_dict = {
        "project": "test-project",
        "id": "run-999",
        "provenance": {"commit": "abcdef", "author": "test-user"},
    }
    step_files = [Path("part.step")]
    section = onshape_manifest_section(run_dict, step_files)

    assert "provenance" in section
    assert section["provenance"] == {"commit": "abcdef", "author": "test-user"}

    # Verify JSON serialization
    serialized = json.dumps(section)
    deserialized = json.loads(serialized)
    assert deserialized["provenance"] == {"commit": "abcdef", "author": "test-user"}


def test_manifest_provenance_from_object():
    # Test when provenance is an attribute in a run object
    run_obj = DummyRun(
        project="test-project-obj",
        run_id="run-888",
        provenance={"system": "git", "version": "1.0"},
    )
    step_files = [Path("part.step")]
    section = onshape_manifest_section(run_obj, step_files)

    assert "provenance" in section
    assert section["provenance"] == {"system": "git", "version": "1.0"}

    # Verify JSON serialization
    serialized = json.dumps(section)
    deserialized = json.loads(serialized)
    assert deserialized["provenance"] == {"system": "git", "version": "1.0"}


def test_manifest_no_provenance():
    # Test when provenance is not provided
    run_dict = {"project": "test-project", "id": "run-777"}
    step_files = [Path("part.step")]
    section = onshape_manifest_section(run_dict, step_files)

    assert "provenance" not in section

    # Verify JSON serialization is successful
    serialized = json.dumps(section)
    deserialized = json.loads(serialized)
    assert "provenance" not in deserialized
