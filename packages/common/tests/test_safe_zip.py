from __future__ import annotations

import zipfile

import pytest

from common.errors import PackagingError
from common.jsonio import safe_zip_members


def _write_zip(path, members: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)


def test_safe_zip_members_accepts_normal_archive(tmp_path):
    archive_path = tmp_path / "ok.zip"
    _write_zip(archive_path, {"data/file.txt": "hello", "root.json": "{}"})

    assert safe_zip_members(archive_path) == ["data/file.txt", "root.json"]


def test_safe_zip_members_rejects_traversal_entries(tmp_path):
    archive_path = tmp_path / "bad.zip"
    _write_zip(archive_path, {"../evil.txt": "nope", "good.txt": "ok"})

    with pytest.raises(PackagingError, match="unsafe zip members"):
        safe_zip_members(archive_path)
