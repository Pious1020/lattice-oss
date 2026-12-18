import json
import zipfile

import pytest

from common.errors import PackagingError
from package_builder import verify_package
from package_builder.builder import build_run_package
from tests.test_provenance_closure import _seed_run


def _rewrite_with_extra_member(source, destination):
    with (
        zipfile.ZipFile(source) as original,
        zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as tampered,
    ):
        for info in original.infolist():
            tampered.writestr(info, original.read(info.filename))
        tampered.writestr("undeclared.txt", b"unexpected")


def _rewrite_with_duplicate_member(source, destination, dup_name):
    """Append a second physical entry that reuses an already-declared member name,
    with byte-identical content so no per-file hash mismatch can incidentally
    catch it — only an explicit duplicate-name check can."""
    with zipfile.ZipFile(source) as original:
        payload = original.read(dup_name)
        infos = original.infolist()
        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as tampered:
            for info in infos:
                tampered.writestr(info, original.read(info.filename))
            tampered.writestr(dup_name, payload)


def _rewrite_manifest(source, destination, mutate):
    with zipfile.ZipFile(source) as original:
        manifest = json.loads(original.read("manifest.json"))
        mutate(manifest)
        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as tampered:
            for info in original.infolist():
                content = (
                    json.dumps(manifest, indent=2, sort_keys=True).encode()
                    if info.filename == "manifest.json"
                    else original.read(info.filename)
                )
                tampered.writestr(info, content)


def test_verify_package_accepts_complete_package(tmp_path):
    rundir, run, store = _seed_run(tmp_path)
    package = build_run_package(rundir, run, store)

    verify_package(package)


def test_verify_package_rejects_undeclared_member(tmp_path):
    rundir, run, store = _seed_run(tmp_path)
    package = build_run_package(rundir, run, store)
    tampered = tmp_path / "tampered-package.zip"

    _rewrite_with_extra_member(package, tampered)

    with pytest.raises(PackagingError, match="member set mismatch"):
        verify_package(tampered)


def test_verify_package_rejects_duplicate_member(tmp_path):
    rundir, run, store = _seed_run(tmp_path)
    package = build_run_package(rundir, run, store)
    tampered = tmp_path / "duplicate-package.zip"

    # README.md is always a declared member; a second byte-identical entry under
    # the same name keeps set(namelist()) == expected and every per-file hash
    # correct, so only an explicit duplicate-name check rejects it.
    _rewrite_with_duplicate_member(package, tampered, "README.md")

    with zipfile.ZipFile(tampered) as z:
        assert z.namelist().count("README.md") == 2  # genuinely duplicated

    with pytest.raises(PackagingError, match="duplicate member names"):
        verify_package(tampered)


def test_verify_package_rejects_casefold_alias_member(tmp_path):
    rundir, run, store = _seed_run(tmp_path)
    package = build_run_package(rundir, run, store)
    tampered = tmp_path / "alias-package.zip"

    with (
        zipfile.ZipFile(package) as original,
        zipfile.ZipFile(tampered, "w", zipfile.ZIP_DEFLATED) as rewritten,
    ):
        for info in original.infolist():
            rewritten.writestr(info, original.read(info.filename))
        rewritten.writestr("readme.md", b"alias")

    with pytest.raises(PackagingError, match="aliasing member names"):
        verify_package(tampered)


def test_verify_package_rejects_foreign_or_missing_ownership(tmp_path):
    rundir, run, store = _seed_run(tmp_path)
    package = build_run_package(rundir, run, store)

    foreign = tmp_path / "foreign-owner.zip"

    def make_foreign(manifest):
        registered = next(
            entry
            for entry in manifest["files"]
            if entry["ownership"]["type"] == "registered_artifact"
        )
        registered["ownership"]["run"] = "run-foreign"
        registered["artifact_run"] = "run-foreign"

    _rewrite_manifest(package, foreign, make_foreign)
    with pytest.raises(PackagingError, match="foreign-run artifact ownership"):
        verify_package(foreign)

    missing = tmp_path / "missing-owner.zip"

    def remove_ownership(manifest):
        manifest["files"][0].pop("ownership")

    _rewrite_manifest(package, missing, remove_ownership)
    with pytest.raises(PackagingError, match="invalid package manifest entry"):
        verify_package(missing)
