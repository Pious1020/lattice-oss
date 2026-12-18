"""LiveOnshape – real API calls over HmacTransport.

Implements:
  - create_document(name)            POST /api/v6/documents
  - import_step(did, wid, step)      POST /api/v6/translations  (multipart)
  - poll_translation(tid, …)         GET  /api/v6/translations/{tid}
  - push_run(run_dir)                orchestrates the above for a run directory

All I/O goes through transport.request() so everything is unit-testable
with a fake transport (no network required).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

from onshape.transport import HmacTransport
from onshape.manifest import DEFAULT_UNITS, build_import_receipt

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DONE_STATES: frozenset[str] = frozenset({"DONE", "FAILED"})
_DEFAULT_BOUNDARY: str = "LatticeBoundary7829a4f1"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_multipart(
    step_path: Path,
    *,
    boundary: str = _DEFAULT_BOUNDARY,
) -> tuple[bytes, str]:
    """Return ``(body_bytes, content_type)`` for a multipart/form-data upload.

    The body contains a single file part whose name is ``"file"`` and whose
    filename matches the stem of *step_path*.  The boundary is injectable for
    deterministic testing.
    """
    with open(step_path, "rb") as fh:
        file_data = fh.read()

    filename = step_path.name
    crlf = b"\r\n"

    # fmt: off
    body = (
        b"--" + boundary.encode() + crlf
        + f'Content-Disposition: form-data; name="file"; filename="{filename}"'.encode() + crlf
        + b"Content-Type: application/octet-stream" + crlf
        + crlf
        + file_data + crlf
        + b"--" + boundary.encode() + b"--" + crlf
    )
    # fmt: on

    content_type = f"multipart/form-data; boundary={boundary}"
    return body, content_type


# ---------------------------------------------------------------------------
# LiveOnshape
# ---------------------------------------------------------------------------


class LiveOnshape:
    """High-level Onshape operations backed by :class:`~onshape.transport.HmacTransport`.

    Parameters
    ----------
    transport:
        A configured :class:`~onshape.transport.HmacTransport` (or any object
        whose ``request(method, path, ...)`` signature matches).
    multipart_boundary:
        Fixed MIME boundary injected into multipart bodies.  Override in tests
        to produce deterministic payloads.
    """

    def __init__(
        self,
        transport: HmacTransport,
        *,
        multipart_boundary: str = _DEFAULT_BOUNDARY,
    ) -> None:
        self._transport = transport
        self._boundary = multipart_boundary

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _json_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send *method* to *path* with optional JSON *payload*; return parsed JSON."""
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        _status, _headers, resp_body = self._transport.request(
            method,
            path,
            body=body,
            content_type="application/json",
        )
        return json.loads(resp_body) if resp_body else {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def create_document(self, name: str) -> dict[str, Any]:
        """Create a new Onshape document.

        Parameters
        ----------
        name:
            Human-readable document name.

        Returns
        -------
        dict with at least ``"id"`` and ``"href"``.
        """
        return self._json_request(
            "POST",
            "/api/v6/documents",
            {"name": name, "isPublic": False},
        )

    def import_step(
        self,
        did: str,
        wid: str,
        step_path: Path | str,
        *,
        boundary: str | None = None,
    ) -> dict[str, Any]:
        """Upload a STEP file as an Onshape translation.

        Parameters
        ----------
        did:
            Document ID.
        wid:
            Workspace ID.
        step_path:
            Local path to the ``*.step`` / ``*.stp`` file.
        boundary:
            Override the multipart boundary (defaults to instance boundary).

        Returns
        -------
        dict with at least ``"id"`` (translation ID).
        """
        step_path = Path(step_path)
        if not step_path.exists():
            raise FileNotFoundError(step_path)

        used_boundary = boundary if boundary is not None else self._boundary
        body, content_type = _build_multipart(step_path, boundary=used_boundary)

        path = "/api/v6/translations"
        # Onshape expects did/wid as query params for the blob-upload endpoint
        query = f"documentId={did}&workspaceId={wid}&allowFaultyParts=true&createComposite=false&flattenAssemblies=false&yAxisIsUp=false&importHidden=false&splitAssembliesIntoMultiBodyPartsStudios=false"

        _status, _headers, resp_body = self._transport.request(
            "POST",
            path,
            query=query,
            body=body,
            content_type=content_type,
        )
        return json.loads(resp_body) if resp_body else {}

    def poll_translation(
        self,
        tid: str,
        *,
        timeout_s: float = 120.0,
        poll_s: float = 2.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> dict[str, Any]:
        """Poll until a translation reaches a terminal state.

        Parameters
        ----------
        tid:
            Translation ID returned by :meth:`import_step`.
        timeout_s:
            Maximum seconds to wait before raising :class:`TimeoutError`.
        poll_s:
            Seconds between poll attempts.
        sleep_fn:
            Callable used for sleeping between polls; inject ``lambda _: None``
            in tests.

        Returns
        -------
        Final translation dict (``requestState`` is ``"DONE"`` or ``"FAILED"``).

        Raises
        ------
        TimeoutError
            If *timeout_s* elapses without a terminal state.
        """
        deadline = time.monotonic() + timeout_s
        path = f"/api/v6/translations/{tid}"

        while True:
            result = self._json_request("GET", path)
            state = result.get("requestState", "")
            if state in _DONE_STATES:
                return result

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Translation {tid!r} did not complete within {timeout_s}s "
                    f"(last state: {state!r})"
                )

            sleep_fn(min(poll_s, remaining))

    def push_run(
        self,
        run_dir: Path | str,
        *,
        wid: str = "main",
        units: str = DEFAULT_UNITS,
    ) -> dict[str, Any]:
        """Create an Onshape document for a run and import every ``*.step`` artifact.

        The document is named from the run directory's basename (i.e. the run
        ID).  All ``*.step`` files found directly in ``<run_dir>/artifacts/``
        are uploaded and their translation IDs returned.

        Parameters
        ----------
        run_dir:
            Path to the run output directory (must contain ``artifacts/``).
        wid:
            Workspace ID to import into (defaults to ``"main"``).

        Returns
        -------
        dict with keys ``"document"`` and ``"translations"`` (list of dicts).
        """
        run_dir = Path(run_dir)
        run_id = run_dir.name
        artifacts_dir = run_dir / "artifacts"

        step_files = sorted(
            path
            for path in artifacts_dir.iterdir()
            if path.is_file() and path.suffix.casefold() in {".step", ".stp"}
        )
        if not step_files:
            raise FileNotFoundError(f"no STEP artifacts found in {artifacts_dir}")

        doc = self.create_document(run_id)
        did = doc["id"]

        translations: list[dict[str, Any]] = []
        for step_file in step_files:
            trans = self.import_step(did, wid, step_file)
            translations.append(trans)

        receipt = build_import_receipt(
            doc,
            step_files,
            translations,
            units=units,
            mock=False,
        )
        return {"document": doc, "translations": translations, "receipt": receipt}
