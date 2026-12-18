from __future__ import annotations

from common.hashutil import sha256_file


def test_sha256_file_is_deterministic(tmp_path):
    path = tmp_path / "artifact.bin"
    path.write_bytes(b"alpha\nbeta\ngamma\n")

    first = sha256_file(path)
    second = sha256_file(path)

    assert first == second
    assert len(first) == 16


def test_sha256_file_supports_full_digest_and_prefix(tmp_path):
    path = tmp_path / "artifact.txt"
    path.write_text("stable content", encoding="utf-8")

    full_digest = sha256_file(path, prefix_len=None)
    prefix_digest = sha256_file(path, prefix_len=8)

    assert len(full_digest) == 64
    assert prefix_digest == full_digest[:8]


def test_sha256_file_changes_when_content_changes(tmp_path):
    path = tmp_path / "artifact.json"
    path.write_text('{"version": 1}', encoding="utf-8")
    original = sha256_file(path, prefix_len=None)

    path.write_text('{"version": 2}', encoding="utf-8")
    updated = sha256_file(path, prefix_len=None)

    assert original != updated
