"""Unit tests for the artifact MIME allowlist extension point."""

from __future__ import annotations

from api.main import ALLOWED_SUFFIXES


def test_artifact_suffix_allowlist_is_explicit():
    expected = {".step", ".stp", ".stl", ".csv", ".md", ".json", ".zip", ".glb", ".dxf"}
    assert ALLOWED_SUFFIXES == expected


def test_artifact_suffix_allowlist_is_path_extension_only():
    assert all(suffix.startswith(".") for suffix in ALLOWED_SUFFIXES)
    assert all(suffix == suffix.lower() for suffix in ALLOWED_SUFFIXES)
