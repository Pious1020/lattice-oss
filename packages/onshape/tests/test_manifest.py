from pathlib import Path

from design_state.models import DesignRun, ExportPackage
from onshape.manifest import onshape_manifest_section, record_push


def test_onshape_manifest_section_fields():
    # Test with a dict
    run_dict = {"project": "my-project", "id": "run-123"}
    step_files = [Path("part_a.step"), Path("assembly.step"), Path("part_b.step")]
    section = onshape_manifest_section(run_dict, step_files)

    assert section["target"] == "onshape"
    assert section["suggested_document_name"] == "my-project_run-123"
    assert section["units"] == "millimeter"
    assert isinstance(section["post_import_checklist"], list)
    assert any("mate reconstruction" in item.lower() for item in section["post_import_checklist"])


def test_onshape_manifest_section_assembly_ordered_last():
    # DesignRun model
    run = DesignRun(id="run-456", project="camera_mount")
    step_files = [
        Path("subassembly.step"),
        Path("bracket.step"),
        Path("assembly.step"),
        Path("screw.step"),
    ]
    section = onshape_manifest_section(run, step_files)

    import_order = section["import_order"]
    # bracket.step and screw.step should be before subassembly.step and assembly.step.
    # Because subassembly.step and assembly.step contain 'assembly'.
    assert import_order[-1] == "subassembly.step" or import_order[-1] == "assembly.step"
    # Ensure they are sorted: bracket.step, screw.step, assembly.step, subassembly.step
    assert import_order == [
        "bracket.step",
        "screw.step",
        "assembly.step",
        "subassembly.step",
    ]


def test_record_push_round_trip():
    package = ExportPackage(id="pkg-001", run="run-001", path="path/to/package")
    url = "https://cad.onshape.com/documents/abcdef1234567890"

    updated = record_push(package, url)
    assert updated is not package
    assert updated.onshape_document_url == url
    assert updated.id == "pkg-001"
    assert updated.run == "run-001"
    assert updated.path == "path/to/package"

    # Verify original is unchanged
    assert package.onshape_document_url is None
