import hashlib
import json
import zipfile

import pytest

import onshape.package as package_module
from onshape.client import OnshapeClient
from onshape.live import LiveOnshape
from onshape.manifest import build_import_receipt, validate_import_receipt
from onshape.package import build_package, verify_package


def _steps(tmp_path):
    part = tmp_path / "part.step"
    assembly = tmp_path / "assembly.stp"
    part.write_bytes(b"ISO-10303-21; PART")
    assembly.write_bytes(b"ISO-10303-21; ASSEMBLY")
    return part, assembly


def test_onshape_package_is_deterministic_and_hashes_all_steps(tmp_path):
    part, assembly = _steps(tmp_path)
    first = build_package(
        tmp_path / "first.zip",
        "project",
        "run-one",
        [part, assembly],
        units="inch",
    )
    second = build_package(
        tmp_path / "second.zip",
        "project",
        "run-one",
        [part, assembly],
        units="inch",
    )
    assert first.read_bytes() == second.read_bytes()

    with zipfile.ZipFile(first) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["manifest_version"] == 2
    assert [item["file"] for item in manifest["step_files"]] == [
        "part.step",
        "assembly.stp",
    ]
    for item, path in zip(manifest["step_files"], (part, assembly), strict=True):
        assert item["units"] == "inch"
        assert item["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert item["byte_size"] == path.stat().st_size
    assert manifest["lifecycle"]["packaged"]["status"] == "verified"
    assert manifest["lifecycle"]["physically_validated"]["status"] == "not_evaluated"
    assert manifest["lifecycle"]["released"]["status"] == "not_evaluated"


def test_package_publication_never_overwrites_last_known_good(tmp_path):
    part, _assembly = _steps(tmp_path)
    output = tmp_path / "existing.zip"
    output.write_bytes(b"last-known-good")

    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        build_package(output, "project", "run", [part])

    assert output.read_bytes() == b"last-known-good"


def test_failed_staged_verification_leaves_no_published_package(tmp_path, monkeypatch):
    part, _assembly = _steps(tmp_path)
    output = tmp_path / "not-published.zip"

    def reject(_path):
        raise ValueError("injected staged verification failure")

    monkeypatch.setattr(package_module, "verify_package", reject)
    with pytest.raises(ValueError, match="injected staged verification failure"):
        package_module.build_package(output, "project", "run", [part])

    assert not output.exists()
    assert not list(tmp_path.glob(".onshape-package-*.zip"))


def test_step_symlink_is_rejected_at_secure_intake(tmp_path):
    part, _assembly = _steps(tmp_path)
    link = tmp_path / "linked.step"
    link.symlink_to(part)

    with pytest.raises(FileNotFoundError, match="securely opened"):
        build_package(tmp_path / "package.zip", "project", "run", [link])


def test_import_receipt_binds_every_file_without_physical_or_release_claim(tmp_path):
    part, assembly = _steps(tmp_path)
    receipt = build_import_receipt(
        {"id": "doc-one", "href": "https://cad.onshape.test/doc-one", "name": "doc"},
        [part, assembly],
        [
            {"id": "translation-part", "requestState": "DONE"},
            {"id": "translation-assembly", "requestState": "DONE"},
        ],
        units="millimeter",
    )
    validate_import_receipt(receipt)

    assert [item["file"] for item in receipt["imports"]] == ["part.step", "assembly.stp"]
    assert receipt["lifecycle"]["onshape_import"]["status"] == "completed"
    assert receipt["lifecycle"]["physically_validated"]["status"] == "not_evaluated"
    assert receipt["lifecycle"]["released"]["status"] == "not_evaluated"
    assert receipt["record_validation"]["scope"] == "import_receipt_only"

    tampered = json.loads(json.dumps(receipt))
    tampered["imports"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="hash closure mismatch|digest mismatch"):
        validate_import_receipt(tampered)


def test_client_returns_validated_receipt_additively(tmp_path):
    part, assembly = _steps(tmp_path)
    result = OnshapeClient().push_package("document", [part, assembly])
    assert set(result) == {"document", "imports", "mock", "receipt"}
    validate_import_receipt(result["receipt"])
    assert result["receipt"]["mock"] is True


def test_onshape_verifier_rejects_physical_promotion(tmp_path):
    part, _assembly = _steps(tmp_path)
    package = build_package(tmp_path / "package.zip", "project", "run", [part])
    changed = tmp_path / "changed.zip"
    with zipfile.ZipFile(package) as source, zipfile.ZipFile(changed, "w") as destination:
        manifest = json.loads(source.read("manifest.json"))
        manifest["lifecycle"]["physically_validated"]["status"] = "verified"
        for info in source.infolist():
            payload = (
                json.dumps(manifest, indent=2, sort_keys=True).encode()
                if info.filename == "manifest.json"
                else source.read(info.filename)
            )
            destination.writestr(info, payload)

    with pytest.raises(ValueError, match="lifecycle/hash contract"):
        verify_package(changed)


def test_live_push_run_includes_step_stp_and_case_variants(tmp_path):
    artifacts = tmp_path / "run-live" / "artifacts"
    artifacts.mkdir(parents=True)
    paths = [
        artifacts / "part.step",
        artifacts / "assembly.stp",
        artifacts / "CAP.STEP",
    ]
    for index, path in enumerate(paths):
        path.write_bytes(f"ISO-10303-21; {index}".encode())
    (artifacts / "ignore.stl").write_bytes(b"solid ignored")

    class Transport:
        def __init__(self):
            self.translation_count = 0

        def request(self, method, path, **kwargs):
            if path == "/api/v6/documents":
                return 200, {}, json.dumps(
                    {"id": "doc-live", "href": "https://cad.onshape.test/doc-live"}
                ).encode()
            self.translation_count += 1
            return 200, {}, json.dumps(
                {"id": f"translation-{self.translation_count}"}
            ).encode()

    result = LiveOnshape(Transport()).push_run(tmp_path / "run-live")
    validate_import_receipt(result["receipt"])
    assert {item["file"] for item in result["receipt"]["imports"]} == {
        "part.step",
        "assembly.stp",
        "CAP.STEP",
    }
    assert result["receipt"]["lifecycle"]["onshape_import"]["status"] == "submitted"
