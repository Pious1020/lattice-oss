"""Isolated pypdf worker. Invoke only through a bounded process runner.

The worker reads one local path, emits one bounded JSON object, and never opens
URLs, follows links, extracts attachments, renders images, or executes PDF
actions.  Its parent owns process, network, filesystem, deadline, and output
containment.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


_CONFIG_KEYS = {"max_pages", "max_objects", "max_page_chars", "max_total_chars"}


def _error(code: str, message: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "ok": False,
        "error": {"code": code, "message": message},
    }


def _config(value: object) -> dict[str, int]:
    if not isinstance(value, dict) or set(value) != _CONFIG_KEYS:
        raise ValueError("invalid parser configuration")
    result: dict[str, int] = {}
    ceilings = {
        "max_pages": 500,
        "max_objects": 250_000,
        "max_page_chars": 250_000,
        "max_total_chars": 4_000_000,
    }
    for key, ceiling in ceilings.items():
        item = value[key]
        if isinstance(item, bool) or not isinstance(item, int) or not 1 <= item <= ceiling:
            raise ValueError("invalid parser configuration")
        result[key] = item
    return result


def _object_count(reader: Any) -> int:
    count = 0
    xref = getattr(reader, "xref", None)
    if isinstance(xref, dict):
        for entries in xref.values():
            if isinstance(entries, dict):
                count += len(entries)
    object_streams = getattr(reader, "xref_objStm", None)
    if isinstance(object_streams, dict):
        count += len(object_streams)
    return count


def _resolved(value: Any) -> Any:
    getter = getattr(value, "get_object", None)
    return getter() if callable(getter) else value


def _security_flags(reader: Any) -> tuple[str, ...]:
    flags: set[str] = set()
    try:
        root = _resolved(reader.trailer.get("/Root"))
        if not isinstance(root, dict):
            return ()
        if "/OpenAction" in root:
            flags.add("open_action")
        if "/AA" in root:
            flags.add("additional_actions")
        if "/AcroForm" in root:
            flags.add("forms")
        names = _resolved(root.get("/Names"))
        if isinstance(names, dict):
            if "/JavaScript" in names:
                flags.add("javascript")
            if "/EmbeddedFiles" in names:
                flags.add("embedded_files")
    except Exception:
        flags.add("active_content_inspection_incomplete")
    return tuple(sorted(flags))


def _page_security_flags(page: Any) -> tuple[str, ...]:
    flags: set[str] = set()
    try:
        if "/AA" in page:
            flags.add("page_actions")
        if "/Annots" in page:
            flags.add("annotations")
    except Exception:
        flags.add("page_active_content_inspection_incomplete")
    return tuple(sorted(flags))


def _image_count(page: Any) -> int:
    """Count XObject entries without decoding image or form payloads."""

    try:
        resources = _resolved(page.get("/Resources"))
        if not isinstance(resources, dict):
            return 0
        xobjects = _resolved(resources.get("/XObject"))
        if not isinstance(xobjects, dict):
            return 0
        return min(len(xobjects), 10_000)
    except Exception:
        return 0


def _bounded_title(reader: Any) -> str | None:
    try:
        metadata = reader.metadata
        value = metadata.title if metadata is not None else None
    except Exception:
        return None
    if not isinstance(value, str):
        return None
    value = value.replace("\x00", "").strip()
    if not value:
        return None
    encoded = value.encode("utf-8")
    if len(encoded) > 500:
        value = encoded[:500].decode("utf-8", errors="ignore").rstrip()
    return value or None


def parse_pdf(path: Path, config: dict[str, int]) -> dict[str, Any]:
    try:
        import pypdf
        from pypdf import PdfReader
        from pypdf.errors import (
            EmptyFileError,
            FileNotDecryptedError,
            PdfReadError,
            PdfStreamError,
            WrongPasswordError,
        )
    except ImportError:
        return _error("parser_unavailable", "pypdf is unavailable")

    try:
        if path.is_symlink() or not path.is_file():
            return _error("malformed", "input is not a regular PDF file")
        with path.open("rb") as stream:
            prefix = stream.read(1_024)
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 4_096))
            suffix = stream.read(4_096)
        if b"%PDF-" not in prefix:
            return _error("malformed", "PDF signature is missing")
        if b"%%EOF" not in suffix:
            return _error("truncated", "PDF EOF marker is missing")
        try:
            reader = PdfReader(
                path,
                strict=False,
                root_object_recovery_limit=min(config["max_objects"], 10_000),
            )
        except WrongPasswordError:
            return _error("password_protected", "PDF requires a password")
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    return _error("password_protected", "PDF requires a password")
            except (FileNotDecryptedError, WrongPasswordError):
                return _error("password_protected", "PDF requires a password")
        object_count = _object_count(reader)
        if object_count > config["max_objects"]:
            return _error("object_limit", "PDF object count exceeded its bound")
        page_count = len(reader.pages)
        if page_count < 1:
            return _error("malformed", "PDF contains no pages")
        if page_count > config["max_pages"]:
            return _error("page_limit", "PDF page count exceeded its bound")

        pages: list[dict[str, Any]] = []
        total_chars = 0
        security_flags = set(_security_flags(reader))
        for page_number, page in enumerate(reader.pages, start=1):
            page_flags = _page_security_flags(page)
            security_flags.update(page_flags)
            page_error: str | None = None
            try:
                try:
                    text = page.extract_text(extraction_mode="layout") or ""
                except (TypeError, ValueError):
                    text = page.extract_text() or ""
            except Exception:
                text = ""
                page_error = "page_parse_failed"
            if not isinstance(text, str):
                return _error("parser_failed", "PDF parser returned non-text page content")
            if len(text) > config["max_page_chars"]:
                return _error("output_limit", "PDF page text exceeded its bound")
            total_chars += len(text)
            if total_chars > config["max_total_chars"]:
                return _error("output_limit", "PDF extracted text exceeded its bound")
            pages.append(
                {
                    "page_number": page_number,
                    "text": text,
                    "image_count": _image_count(page),
                    "error": page_error,
                    "security_flags": list(page_flags),
                }
            )
        return {
            "schema_version": 1,
            "ok": True,
            "parser": {"name": "pypdf", "version": pypdf.__version__},
            "page_count": page_count,
            "object_count": object_count,
            "title": _bounded_title(reader),
            "security_flags": sorted(security_flags),
            "pages": pages,
        }
    except (EmptyFileError, PdfStreamError):
        return _error("truncated", "PDF stream is empty or truncated")
    except (FileNotDecryptedError, WrongPasswordError):
        return _error("password_protected", "PDF requires a password")
    except PdfReadError:
        return _error("malformed", "PDF structure could not be parsed")
    except (OSError, ValueError, RecursionError):
        return _error("malformed", "PDF could not be parsed safely")
    except Exception:
        return _error("parser_failed", "PDF parser failed safely")


def main() -> None:
    if len(sys.argv) != 3:
        payload = _error("invalid_request", "worker arguments are invalid")
    else:
        try:
            raw_config = json.loads(sys.argv[2])
            config = _config(raw_config)
            raw_path = Path(sys.argv[1])
            if not raw_path.is_absolute():
                raise ValueError("input path is not absolute")
            payload = parse_pdf(raw_path, config)
        except (ValueError, TypeError, json.JSONDecodeError):
            payload = _error("invalid_request", "worker arguments are invalid")
    wire = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    sys.stdout.write(wire)
    sys.stdout.write("\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
