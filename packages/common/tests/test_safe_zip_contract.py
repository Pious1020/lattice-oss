import zipfile
import pytest
from common.jsonio import safe_zip_members
from common.errors import PackagingError


def test_duplicate_zip_members(tmp_path):
    zip_path = tmp_path / "test_dup.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr("file.txt", "content1")
        # To bypass zipfile's default duplicate avoidance or overwrite behavior if any,
        # we can pass ZipInfo or just call writestr multiple times.
        z.writestr("file.txt", "content2")

    with pytest.raises(PackagingError) as exc_info:
        safe_zip_members(zip_path)
    assert "duplicate" in str(exc_info.value)


def test_absolute_path_zip_members_slash(tmp_path):
    zip_path = tmp_path / "test_abs_slash.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr("/absolute/path.txt", "content")

    with pytest.raises(PackagingError) as exc_info:
        safe_zip_members(zip_path)
    assert "unsafe" in str(exc_info.value)


def test_absolute_path_zip_members_drive(tmp_path):
    zip_path = tmp_path / "test_abs_drive.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        # C:/path is absolute on Windows and also matches drive checks
        z.writestr("C:/absolute/path.txt", "content")

    with pytest.raises(PackagingError) as exc_info:
        safe_zip_members(zip_path)
    assert "unsafe" in str(exc_info.value)


def test_safe_zip_members_valid(tmp_path):
    zip_path = tmp_path / "test_valid.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr("file1.txt", "content1")
        z.writestr("dir/file2.txt", "content2")

    members = safe_zip_members(zip_path)
    assert members == ["file1.txt", "dir/file2.txt"]
