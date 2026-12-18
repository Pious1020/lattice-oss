from __future__ import annotations

import hashlib
import io
import json
import stat
import zipfile
import zlib
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import main
from api.assistant import (
    AssistantStore,
    AssistantStoreError,
    AssistantTransport,
    ValidatedAttachment,
)


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(kind + data) & 0xFFFFFFFF
    return len(data).to_bytes(4, "big") + kind + data + crc.to_bytes(4, "big")


def _valid_png() -> bytes:
    ihdr = (1).to_bytes(4, "big") + (1).to_bytes(4, "big") + bytes([8, 6, 0, 0, 0])
    scanline = zlib.compress(b"\x00\x11\x22\x33\xff")
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", scanline)
        + _png_chunk(b"IEND", b"")
    )


def _jpeg_segment(marker: int, payload: bytes) -> bytes:
    return b"\xff" + bytes([marker]) + (len(payload) + 2).to_bytes(2, "big") + payload


def _valid_jpeg() -> bytes:
    # One-component, one-pixel baseline frame. The transport validates bounded
    # JPEG structure; native image decoding remains outside the API boundary.
    frame = bytes([8, 0, 1, 0, 1, 1, 1, 0x11, 0])
    scan = bytes([1, 1, 0, 0, 63, 0])
    return (
        b"\xff\xd8"
        + _jpeg_segment(0xC0, frame)
        + _jpeg_segment(0xDA, scan)
        + b"\x12\xff\x00\x34\xff\xd9"
    )


def _native_manifest(**changes: object) -> dict[str, object]:
    manifest: dict[str, object] = {
        "schemaVersion": 2,
        "workspaceID": "workspace-attachment-test",
        "designName": "Attachment Test",
        "createdAt": "2026-07-15T12:00:00Z",
        "updatedAt": "2026-07-15T12:00:00Z",
    }
    manifest.update(changes)
    return manifest


def _zip_bytes(
    entries: dict[str, bytes],
    *,
    special_entry: zipfile.ZipInfo | None = None,
) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
        if special_entry is not None:
            archive.writestr(special_entry, b"target")
    return output.getvalue()


def _real_attachment_client(
    tmp_path: Path,
) -> tuple[TestClient, AssistantTransport]:
    transport = AssistantTransport(
        tmp_path / "assistant-index.json",
        attachment_validator=main._assistant_attachment_validator,
    )
    app = FastAPI()
    app.include_router(transport.router)
    return TestClient(app), transport


def test_ascii_stl_uses_strict_bounded_grammar_and_accepts_named_endsolid() -> None:
    valid = b"""solid bracket
facet normal 0 0 1e0
  outer loop
    vertex 0 0 0
    vertex 1.0 0 0
    vertex 0 1 0
  endloop
endfacet
endsolid bracket
"""
    validated = main._assistant_attachment_validator("bracket.stl", "model/stl", valid)
    assert validated == ValidatedAttachment("model/stl", "reference_stl", None)

    loose_token_match = valid.replace(b"    vertex 0 1 0", b"    arbitrary 0 1 0")
    mismatched_name = valid.replace(b"endsolid bracket", b"endsolid another")
    nonfinite = valid.replace(b"facet normal 0 0 1e0", b"facet normal 0 0 1e9999")
    for malformed in (loose_token_match, mismatched_name, nonfinite):
        with pytest.raises(ValueError, match="STL attachment is malformed"):
            main._assistant_attachment_validator("bracket.stl", "model/stl", malformed)


def test_png_validates_all_chunks_crc_image_stream_and_terminal_iend() -> None:
    content = _valid_png()
    validated = main._assistant_attachment_validator("pixel.png", "image/png", content)
    assert validated == ValidatedAttachment("image/png", "reference_image", None)

    corrupt_crc = bytearray(content)
    corrupt_crc[-1] ^= 0x01
    bad_deflate = (
        content[:33]
        + _png_chunk(b"IDAT", b"not-a-deflate-stream")
        + _png_chunk(b"IEND", b"")
    )
    missing_iend = content[:-12]
    trailing = content + b"trailing"
    for malformed in (bytes(corrupt_crc), bad_deflate, missing_iend, trailing):
        with pytest.raises(ValueError, match="PNG attachment"):
            main._assistant_attachment_validator("pixel.png", "image/png", malformed)


def test_jpeg_requires_complete_sof_sos_entropy_scan_and_terminal_eoi() -> None:
    content = _valid_jpeg()
    validated = main._assistant_attachment_validator("pixel.jpg", "image/jpeg", content)
    assert validated == ValidatedAttachment("image/jpeg", "reference_image", None)

    no_scan = content.split(b"\xff\xda", 1)[0] + b"\xff\xd9"
    no_eoi = content[:-2]
    trailing = content + b"trailing"
    truncated_segment = content[:6]
    for malformed in (no_scan, no_eoi, trailing, truncated_segment):
        with pytest.raises(ValueError, match="JPEG attachment"):
            main._assistant_attachment_validator("pixel.jpg", "image/jpeg", malformed)


@pytest.mark.parametrize(
    "document",
    [
        b'{"value":NaN}',
        b'{"value":Infinity}',
        b'{"value":-Infinity}',
        b'{"value":1e999}',
        b'{"value":1,"value":2}',
    ],
)
def test_json_attachment_rejects_nonstandard_constants_and_duplicate_keys(
    document: bytes,
) -> None:
    with pytest.raises(ValueError, match="JSON document.*malformed"):
        main._assistant_attachment_validator("facts.json", "application/json", document)

    valid = main._assistant_attachment_validator(
        "facts.json",
        "application/json",
        b'{"value":1.25,"enabled":true}',
    )
    assert valid.kind == "untrusted_document"
    assert valid.extracted_text == '{"value":1.25,"enabled":true}'


def test_zip_and_latticeproject_have_distinct_conservative_contracts() -> None:
    generic = _zip_bytes({"notes.txt": b"untrusted archive content"})
    generic_validation = main._assistant_attachment_validator(
        "reference.zip",
        "application/zip",
        generic,
    )
    assert generic_validation.kind == "untrusted_archive"

    # Goal 9 currently serializes Finder-visible .latticeproject directories.
    # Goal 1's byte upload can only accept an explicit ZIP transport encoding;
    # this manifest requirement makes that integration mismatch fail closed.
    encoded_native_package = _zip_bytes(
        {"manifest.json": json.dumps(_native_manifest()).encode("utf-8")}
    )
    project_validation = main._assistant_attachment_validator(
        "design.latticeproject",
        "application/x-lattice-project",
        encoded_native_package,
    )
    assert project_validation.kind == "project_package"

    without_manifest = _zip_bytes({"notes.txt": b"not a native project"})
    with pytest.raises(ValueError, match="manifest.json"):
        main._assistant_attachment_validator(
            "design.latticeproject",
            "application/x-lattice-project",
            without_manifest,
        )

    incompatible_manifests = [
        _native_manifest(schemaVersion=999),
        _native_manifest(createdAt="not-a-date"),
        _native_manifest(attachments="not-an-array"),
    ]
    for manifest in incompatible_manifests:
        package = _zip_bytes(
            {"manifest.json": json.dumps(manifest).encode("utf-8")}
        )
        validation = main._assistant_attachment_validator(
            "design.latticeproject",
            "application/x-lattice-project",
            package,
        )
        assert validation.kind == "untrusted_archive"


def test_zip_rejects_traversal_aliases_and_special_file_types() -> None:
    traversal = _zip_bytes({"../escape.txt": b"escape"})
    aliases = _zip_bytes({"A.txt": b"one", "a.txt": b"two"})
    symlink = zipfile.ZipInfo("link")
    symlink.create_system = 3
    symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
    special = _zip_bytes({}, special_entry=symlink)

    for archive in (traversal, aliases, special):
        with pytest.raises(ValueError, match="project package"):
            main._assistant_attachment_validator(
                "reference.zip",
                "application/zip",
                archive,
            )


def test_real_http_upload_deduplicates_and_detects_blob_corruption(tmp_path: Path) -> None:
    client, transport = _real_attachment_client(tmp_path)
    content = _valid_png()
    first = client.post(
        "/assistant/attachments?filename=first.png",
        content=content,
        headers={"Content-Type": "image/png"},
    )
    second = client.post(
        "/assistant/attachments?filename=renamed.png",
        content=content,
        headers={"Content-Type": "image/png"},
    )
    assert first.status_code == second.status_code == 201
    assert first.json()["deduplicated"] is False
    assert second.json()["deduplicated"] is True
    assert first.json()["attachment_id"] == hashlib.sha256(content).hexdigest()
    assert second.json()["display_filename"] == "renamed.png"
    assert "path" not in second.text.casefold()

    blob = transport.store.attachment_dir / first.json()["attachment_id"]
    blob.write_bytes(b"x" * len(content))
    corrupted = client.post(
        "/assistant/attachments?filename=again.png",
        content=content,
        headers={"Content-Type": "image/png"},
    )
    assert corrupted.status_code == 503
    assert corrupted.json()["error"]["code"] == "assistant_storage_unavailable"
    assert "path" not in corrupted.text.casefold()


def test_same_content_with_different_validated_metadata_is_a_stable_conflict(
    tmp_path: Path,
) -> None:
    client, _transport = _real_attachment_client(tmp_path)
    content = b"bounded untrusted text"
    first = client.post(
        "/assistant/attachments?filename=notes.txt",
        content=content,
        headers={"Content-Type": "text/plain"},
    )
    conflict = client.post(
        "/assistant/attachments?filename=notes.md",
        content=content,
        headers={"Content-Type": "text/markdown"},
    )

    assert first.status_code == 201
    assert conflict.status_code == 409
    assert conflict.json() == {
        "error": {
            "code": "attachment_metadata_conflict",
            "message": "attachment bytes already have different validated metadata",
        }
    }


def test_store_requires_exact_dedup_metadata_and_adopts_verified_crash_orphan(
    tmp_path: Path,
) -> None:
    store = AssistantStore(tmp_path / "assistant-index.json")
    content = b"untrusted attachment text"
    validation = ValidatedAttachment(
        media_type="text/plain",
        kind="untrusted_document",
        extracted_text=content.decode("utf-8"),
    )
    first, deduplicated = store.put_attachment(content=content, validation=validation)
    assert deduplicated is False
    assert first["sha256"] == hashlib.sha256(content).hexdigest()

    with pytest.raises(AssistantStoreError, match="metadata conflicts"):
        store.put_attachment(
            content=content,
            validation=ValidatedAttachment(
                media_type="text/plain",
                kind="untrusted_document",
                extracted_text="different extracted semantics",
            ),
        )

    orphan_store = AssistantStore(tmp_path / "orphan-index.json")
    orphan_store.attachment_dir.mkdir(mode=0o700)
    digest = hashlib.sha256(content).hexdigest()
    orphan_blob = orphan_store.attachment_dir / digest
    orphan_blob.write_bytes(content)
    orphan_blob.chmod(0o600)
    adopted, reused = orphan_store.put_attachment(content=content, validation=validation)
    assert reused is True
    assert adopted == first
    assert orphan_store.path.is_file()

    corrupt_store = AssistantStore(tmp_path / "corrupt-index.json")
    corrupt_store.attachment_dir.mkdir(mode=0o700)
    corrupt_blob = corrupt_store.attachment_dir / digest
    corrupt_blob.write_bytes(b"x" * len(content))
    corrupt_blob.chmod(0o600)
    with pytest.raises(AssistantStoreError, match="malformed"):
        corrupt_store.put_attachment(content=content, validation=validation)
    assert not corrupt_store.path.exists()
