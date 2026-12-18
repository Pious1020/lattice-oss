"""Hash-bound Onshape import plans and receipts.

An Onshape translation receipt proves only what the remote API reported about
the exact uploaded bytes.  It is deliberately incapable of asserting physical
validation or human release.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any

from design_state.models import ExportPackage

ONSHAPE_PLAN_SCHEMA = "lattice-onshape-import-plan/v2"
ONSHAPE_RECEIPT_SCHEMA = "lattice-onshape-import-receipt/v1"
DEFAULT_UNITS = "millimeter"
_STEP_SUFFIXES = frozenset({".step", ".stp"})
MAX_ONSHAPE_INPUT_BYTES = 256 * 1024 * 1024
_READ_CHUNK_BYTES = 1024 * 1024


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical_hash(value: object) -> str:
    return _sha256_bytes(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )


def _valid_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _read_regular_bytes(path: Path) -> bytes:
    """Freeze one bounded regular file without following a final symlink."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise FileNotFoundError(f"package input cannot be securely opened: {path}") from exc
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size <= 0
            or before.st_size > MAX_ONSHAPE_INPUT_BYTES
        ):
            raise FileNotFoundError(f"package input is not a bounded regular file: {path}")
        chunks: list[bytes] = []
        size = 0
        while chunk := os.read(descriptor, _READ_CHUNK_BYTES):
            size += len(chunk)
            if size > MAX_ONSHAPE_INPUT_BYTES:
                raise FileNotFoundError(f"package input exceeds its byte limit: {path}")
            chunks.append(chunk)
        after = os.fstat(descriptor)
        if (
            (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            or size != after.st_size
        ):
            raise FileNotFoundError(f"package input changed while being frozen: {path}")
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def step_file_records(
    step_files: list[str | Path],
    *,
    units: str = DEFAULT_UNITS,
    require_files: bool = True,
) -> list[dict[str, Any]]:
    """Return deterministic byte identities for every supplied STEP file.

    ``require_files=False`` is the compatibility adapter for callers that use
    :func:`onshape_manifest_section` only to plan names before exports exist.
    Such entries remain explicit ``unavailable`` records and never masquerade
    as hash-bound import evidence.
    """
    if not isinstance(units, str) or not units.strip() or units != units.strip():
        raise ValueError("units must be a non-empty trimmed string")

    records: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for raw_path in step_files:
        path = Path(raw_path)
        if path.suffix.casefold() not in _STEP_SUFFIXES:
            raise ValueError(f"Onshape import input is not a STEP file: {path}")
        alias = path.name.casefold()
        if not path.name or alias in seen_names:
            raise ValueError(f"duplicate Onshape import filename: {path.name!r}")
        seen_names.add(alias)

        try:
            content = _read_regular_bytes(path)
        except FileNotFoundError:
            if require_files:
                raise
            content = None
        if content is not None:
            digest: str | None = _sha256_bytes(content)
            byte_size: int | None = len(content)
            evidence_status = "hash_bound"
        else:
            digest = None
            byte_size = None
            evidence_status = "unavailable"

        records.append(
            {
                "file": path.name,
                "format": "STEP",
                "units": units,
                "sha256": digest,
                "byte_size": byte_size,
                "evidence_status": evidence_status,
            }
        )
    return records


def _sort_step_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        records,
        key=lambda item: (
            1 if "assembly" in item["file"].casefold() else 0,
            item["file"].casefold(),
        ),
    )


def _lifecycle(import_status: str) -> dict[str, Any]:
    return {
        "schema_version": "lattice-delivery-lifecycle/v1",
        "onshape_import": {"status": import_status},
        "physically_validated": {
            "status": "not_evaluated",
            "evidence": [],
        },
        "released": {"status": "not_evaluated", "evidence": []},
        "non_implication": (
            "Packaging or Onshape translation does not establish physical "
            "validation or human release."
        ),
    }


def onshape_manifest_section(
    run: Any,
    step_files: list[Path],
    *,
    units: str = DEFAULT_UNITS,
) -> dict[str, Any]:
    """Generate the 'onshape' section of a manifest.

    Args:
        run: The DesignRun instance or a dictionary representing the run.
        step_files: List of Paths to the STEP files to be imported.

    Returns:
        A dictionary containing the target platform, suggested document name,
        units, sorted import order, and a post-import checklist.
    """
    if isinstance(run, dict):
        project = run.get("project") or "project"
        run_id = run.get("id") or run.get("run") or "run"
        provenance = run.get("provenance")
    else:
        project = getattr(run, "project", None) or "project"
        run_id = getattr(run, "id", None) or getattr(run, "run", None) or "run"
        provenance = getattr(run, "provenance", None)

    suggested_document_name = f"{project}_{run_id}"

    records = _sort_step_records(
        step_file_records(step_files, units=units, require_files=False)
    )
    import_order = [record["file"] for record in records]

    post_import_checklist = [
        "Verify that all listed files imported successfully.",
        "Perform mate reconstruction to restore assembly constraints.",
        "Verify that document workspace units are set to millimeter.",
    ]

    res = {
        "schema_version": ONSHAPE_PLAN_SCHEMA,
        "target": "onshape",
        "suggested_document_name": suggested_document_name,
        "units": units,
        "import_order": import_order,
        "step_files": records,
        "post_import_checklist": post_import_checklist,
        "lifecycle": _lifecycle("planned"),
    }
    if provenance is not None:
        res["provenance"] = provenance
    return res


def build_import_receipt(
    document: dict[str, Any],
    step_files: list[str | Path],
    imports: list[dict[str, Any]],
    *,
    units: str = DEFAULT_UNITS,
    mock: bool = False,
) -> dict[str, Any]:
    """Build and validate a receipt bound to each exact uploaded STEP byte set."""
    records = step_file_records(step_files, units=units, require_files=True)
    if not records:
        raise ValueError("Onshape import receipt requires at least one STEP file")
    if len(records) != len(imports):
        raise ValueError("Onshape import results do not match the supplied STEP files")
    document_id = document.get("id")
    if not isinstance(document_id, str) or not document_id:
        raise ValueError("Onshape import receipt requires a document id")

    imported: list[dict[str, Any]] = []
    states: list[str] = []
    for record, result in zip(records, imports, strict=True):
        translation_id = result.get("id")
        if not isinstance(translation_id, str) or not translation_id:
            raise ValueError(f"Onshape import result lacks an id for {record['file']}")
        raw_state = result.get("requestState", "SUBMITTED")
        if not isinstance(raw_state, str) or not raw_state:
            raise ValueError(f"Onshape import result has an invalid state for {record['file']}")
        state = raw_state.upper()
        states.append(state)
        imported.append(
            {
                **record,
                "translation_id": translation_id,
                "request_state": state,
            }
        )

    if states and all(state == "DONE" for state in states):
        import_status = "completed"
    elif any(state == "FAILED" for state in states):
        import_status = "failed"
    else:
        import_status = "submitted"

    receipt: dict[str, Any] = {
        "schema_version": ONSHAPE_RECEIPT_SCHEMA,
        "document": {
            "id": document_id,
            "href": document.get("href"),
            "name": document.get("name"),
        },
        "units": units,
        "mock": bool(mock),
        "imports": imported,
        "imports_sha256": _canonical_hash(
            [(item["file"], item["sha256"]) for item in imported]
        ),
        "lifecycle": _lifecycle(import_status),
        "record_validation": {
            "status": "pass",
            "method": "schema_and_local_sha256_binding",
            "scope": "import_receipt_only",
        },
    }
    receipt["receipt_sha256"] = _canonical_hash(receipt)
    validate_import_receipt(receipt)
    return receipt


def validate_import_receipt(receipt: dict[str, Any]) -> None:
    """Validate receipt structure, byte closure, and lifecycle non-implication."""
    if not isinstance(receipt, dict):
        raise ValueError("Onshape import receipt must be an object")
    expected_fields = {
        "schema_version",
        "document",
        "units",
        "mock",
        "imports",
        "imports_sha256",
        "lifecycle",
        "record_validation",
        "receipt_sha256",
    }
    if set(receipt) != expected_fields:
        raise ValueError("Onshape import receipt fields are invalid")
    if receipt["schema_version"] != ONSHAPE_RECEIPT_SCHEMA:
        raise ValueError("unsupported Onshape import receipt schema")
    document = receipt["document"]
    if (
        not isinstance(document, dict)
        or set(document) != {"id", "href", "name"}
        or not isinstance(document.get("id"), str)
        or not document["id"]
        or document.get("href") is not None
        and not isinstance(document["href"], str)
        or document.get("name") is not None
        and not isinstance(document["name"], str)
    ):
        raise ValueError("Onshape import receipt document is invalid")
    if not isinstance(receipt["units"], str) or not receipt["units"]:
        raise ValueError("Onshape import receipt units are invalid")
    if not isinstance(receipt["mock"], bool):
        raise ValueError("Onshape import receipt mock marker is invalid")
    imports = receipt["imports"]
    if not isinstance(imports, list):
        raise ValueError("Onshape import receipt imports must be a list")

    seen: set[str] = set()
    closure: list[tuple[str, str]] = []
    expected_import_fields = {
        "file",
        "format",
        "units",
        "sha256",
        "byte_size",
        "evidence_status",
        "translation_id",
        "request_state",
    }
    states: list[str] = []
    for item in imports:
        if not isinstance(item, dict) or set(item) != expected_import_fields:
            raise ValueError("Onshape import receipt item fields are invalid")
        filename = item["file"]
        alias = filename.casefold() if isinstance(filename, str) else ""
        if (
            not filename
            or Path(filename).name != filename
            or Path(filename).suffix.casefold() not in _STEP_SUFFIXES
            or alias in seen
        ):
            raise ValueError("Onshape import receipt contains an invalid STEP filename")
        seen.add(alias)
        if (
            item["format"] != "STEP"
            or item["units"] != receipt["units"]
            or item["evidence_status"] != "hash_bound"
            or not _valid_sha256(item["sha256"])
            or not isinstance(item["byte_size"], int)
            or item["byte_size"] <= 0
            or not isinstance(item["translation_id"], str)
            or not item["translation_id"]
            or item["request_state"]
            not in {"SUBMITTED", "ACTIVE", "PROCESSING", "DONE", "FAILED"}
        ):
            raise ValueError(f"Onshape import receipt item is invalid: {filename!r}")
        closure.append((filename, item["sha256"]))
        states.append(item["request_state"])
    if receipt["imports_sha256"] != _canonical_hash(closure):
        raise ValueError("Onshape import receipt hash closure mismatch")

    lifecycle = receipt["lifecycle"]
    if not isinstance(lifecycle, dict):
        raise ValueError("Onshape import receipt lifecycle is invalid")
    expected_status = (
        "completed"
        if states and all(state == "DONE" for state in states)
        else "failed"
        if any(state == "FAILED" for state in states)
        else "submitted"
    )
    if lifecycle != _lifecycle(expected_status):
        raise ValueError("Onshape import receipt lifecycle is invalid")
    if receipt["record_validation"] != {
        "status": "pass",
        "method": "schema_and_local_sha256_binding",
        "scope": "import_receipt_only",
    }:
        raise ValueError("Onshape import receipt validation scope is invalid")
    claimed_receipt_hash = receipt["receipt_sha256"]
    if not _valid_sha256(claimed_receipt_hash):
        raise ValueError("Onshape import receipt digest is invalid")
    material = dict(receipt)
    material.pop("receipt_sha256")
    if claimed_receipt_hash != _canonical_hash(material):
        raise ValueError("Onshape import receipt digest mismatch")


def record_push(package: ExportPackage, document_url: str) -> ExportPackage:
    """Return a copy of the ExportPackage with the onshape_document_url updated.

    Args:
        package: The ExportPackage model.
        document_url: The Onshape document URL to record.

    Returns:
        An updated ExportPackage copy with the new URL.
    """
    return package.model_copy(update={"onshape_document_url": document_url})
