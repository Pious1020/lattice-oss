from __future__ import annotations

import hashlib

from api.main import _verified_artifact_identity


def test_universal_reconciliation_rehashes_current_artifact_bytes(tmp_path) -> None:
    artifact = tmp_path / "part.step"
    original = b"ISO-10303-21; verified fixture"
    artifact.write_bytes(original)
    expected = hashlib.sha256(original).hexdigest()

    assert _verified_artifact_identity(
        artifact,
        expected_sha256=expected,
        expected_size_bytes=len(original),
    ) == (expected, len(original))

    artifact.write_bytes(b"tampered after state persistence")

    assert (
        _verified_artifact_identity(
            artifact,
            expected_sha256=expected,
            expected_size_bytes=len(original),
        )
        is None
    )
