"""Producer-owned runtime bridge for CAD-domain tools 46 through 53.

The generic tool runtime deliberately owns registration and model projection.
This module owns the narrower producer concerns: executing a closed CAD plan,
publishing every private provider file into the trial content store, returning
only a bounded summary, and persisting scorer-only artifact bindings.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from cad_feature_tools.domain_v1.contracts import DOMAIN_TOOL_IDS, DomainExecutionError
from cad_feature_tools.domain_v1.provider import CadDomainProvider
from cad_feature_tools.domain_v1.runtime import build_runtime_records

TOOL_NUMBERS = dict(zip(DOMAIN_TOOL_IDS, range(46, 54), strict=True))
_SAFE_KIND = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_PRIVATE_KEYS = {"artifact_root", "path", "private_root", "root", "workspace"}
_LEDGER_SCHEMA = "lattice.cad-acceptance-runtime-ledger.v1"


class CADRuntimeIntegrationError(RuntimeError):
    """The producer/runtime boundary could not preserve a trusted binding."""


def build_trial_tools(workspace: str | Path) -> tuple[Any, ...]:
    """Return hidden legacy tools 37–45 plus executable CAD tools 46–53.

    ``CADBenchmarkAdapter.engineering_tools`` is invoked before the generic
    coordinator constructs its stack.  The content store is therefore opened
    at the deterministic per-trial location that the stack will also use.  Its
    durable metadata lets the isolated scorer reopen and verify every reference.
    """

    trial_root = Path(workspace).expanduser()
    if not trial_root.is_absolute():
        raise CADRuntimeIntegrationError("trial workspace must be absolute")
    try:
        from engineering_workspaces.artifacts import ContentAddressedArtifactStore
        from engineering_workspaces.provider import engineering_descriptors
        from engineering_workspaces.render_tool import RenderService, build_render_tool
        from tool_runtime.contracts import ToolDescriptor
        from tool_runtime.registry import RegisteredTool
    except ImportError as exc:  # pragma: no cover - installation/configuration boundary
        raise CADRuntimeIntegrationError("production tool dependencies are unavailable") from exc

    if not hasattr(ToolDescriptor, "canonical_mapping"):
        raise CADRuntimeIntegrationError("CAD tools require the canonical tool-descriptor v3 runtime")

    tool_root = trial_root / "runtime" / "tools"
    tool_root.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(tool_root, 0o700)
    store = ContentAddressedArtifactStore(tool_root / "artifacts")
    records: list[Any] = []

    # Preserve the existing numeric namespace.  Rendering remains executable
    # because it can share this trial store; solver/CAM records stay registered
    # but undiscoverable until their host-owned services and catalogs exist.
    render_record = build_render_tool(RenderService(resolver=store, publisher=store))
    for descriptor in engineering_descriptors():
        if descriptor.tool_number == render_record.descriptor.tool_number:
            records.append(render_record)
            continue
        unavailable = replace(
            descriptor,
            handler_state="host_gated_unavailable",
            operational_state="not_applicable",
            availability_reason="host_capability_missing",
            proof_refs=(),
        )
        records.append(RegisteredTool(unavailable, None))

    proof_refs = (_reference_proof_ref(),)
    raw_records = build_runtime_records(
        tool_numbers=TOOL_NUMBERS,
        artifact_root=tool_root / "domain-work",
        proof_refs=proof_refs,
    )
    runtime = _PublishingCADRuntime(
        provider_root=tool_root / "domain-work",
        store=store,
        ledger_root=trial_root / "cad-acceptance" / "runtime-ledgers",
    )
    for raw in raw_records:
        descriptor = ToolDescriptor.from_mapping(raw.descriptor)
        records.append(RegisteredTool(descriptor, runtime.handler(descriptor.tool_id)))
    numbers = [item.descriptor.tool_number for item in records]
    if numbers != list(range(37, 54)):
        raise CADRuntimeIntegrationError("trial tool allocation must be exactly 37 through 53")
    return tuple(records)


class _PublishingCADRuntime:
    def __init__(self, *, provider_root: Path, store: Any, ledger_root: Path) -> None:
        provider_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(provider_root, 0o700)
        ledger_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(ledger_root, 0o700)
        self.provider_root = provider_root.resolve(strict=True)
        self.store = store
        self.ledger_root = ledger_root.resolve(strict=True)
        self._lock = threading.RLock()

    def handler(self, tool_id: str) -> Callable[[Any], dict[str, Any]]:
        if tool_id not in DOMAIN_TOOL_IDS:
            raise CADRuntimeIntegrationError(f"unknown CAD domain tool {tool_id!r}")

        def execute(invocation: Any) -> dict[str, Any]:
            checkpoint = getattr(invocation, "checkpoint", None)
            if callable(checkpoint):
                checkpoint()
            arguments = getattr(invocation, "arguments", invocation)
            generation = str(getattr(invocation, "generation", ""))
            call_id = str(getattr(invocation, "call_id", ""))
            if not isinstance(arguments, Mapping) or not generation or not call_id:
                raise CADRuntimeIntegrationError(
                    "CAD handler requires a generation-bound mapping invocation"
                )
            with self._lock:
                result = self._execute_provider(
                    tool_id=tool_id,
                    call_id=call_id,
                    generation=generation,
                    arguments=arguments,
                )
                references, reimported = self._publish_files(result, generation=generation)
                sanitized = _without_private_paths(result, private_root=self.provider_root)
                result_ref = self.store.publish_json(
                    kind="cad_domain_result",
                    value=sanitized,
                    generation=generation,
                )
                result_mapping = result_ref.to_mapping()
                references.append(result_mapping)
                if len(references) > 32:
                    raise CADRuntimeIntegrationError("CAD result exceeded the runtime artifact bound")
                self._write_ledger(
                    call_id=call_id,
                    generation=generation,
                    tool_id=tool_id,
                    authored_state_sha256=result["authored_state_sha256"],
                    references=references,
                )
            if callable(checkpoint):
                checkpoint()
            warning_codes = [
                str(item.get("code", "warning"))[:80]
                for item in result.get("diagnostics", ())
                if isinstance(item, Mapping) and item.get("severity") == "warning"
            ][:64]
            return {
                "output": {
                    "artifact_count": len(references),
                    "authored_state_sha256": result["authored_state_sha256"],
                    "replayed": bool(result["replayed"]),
                    "result_artifact_id": result_ref.id,
                    "status": "success",
                    "tool_id": tool_id,
                    "warning_codes": warning_codes,
                },
                "artifacts": references,
                "events": [
                    {"kind": "artifact_sha256", "sha256": result_ref.sha256},
                    {
                        "kind": "authored_state_hash",
                        "sha256": result["authored_state_sha256"],
                    },
                    {"kind": "independent_reimport", "sha256": reimported["sha256"]},
                ],
            }

        return execute

    def _execute_provider(
        self,
        *,
        tool_id: str,
        call_id: str,
        generation: str,
        arguments: Mapping[str, Any],
    ) -> dict[str, Any]:
        def resolve(artifact_id: str, digest: str, media_type: str) -> Path:
            resolved = self.store.resolve(
                artifact_id,
                expected_sha256=digest,
                generation=generation,
            )
            if resolved.ref.media_type != media_type:
                raise DomainExecutionError(
                    "artifact_media", "resolved input artifact media type changed"
                )
            return resolved.path

        provider = CadDomainProvider(
            artifact_root=self.provider_root,
            artifact_resolver=resolve,
        )
        result = provider.execute(
            {
                "arguments": dict(arguments),
                "contract_version": "lattice.cad-domain-invocation.v1",
                "generation": generation,
                "request_id": call_id,
                "tool_id": tool_id,
            }
        )
        if result.get("status") != "success":
            diagnostics = result.get("diagnostics")
            diagnostic = diagnostics[0] if isinstance(diagnostics, list) and diagnostics else {}
            code = str(diagnostic.get("code", "kernel_execution"))[:80]
            path = diagnostic.get("path")
            raise DomainExecutionError(
                code,
                "CAD provider rejected the call",
                path=path if isinstance(path, str) else None,
            )
        return result

    def _publish_files(
        self, result: Mapping[str, Any], *, generation: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        raw_artifacts = result.get("artifacts")
        if not isinstance(raw_artifacts, list) or not raw_artifacts:
            raise CADRuntimeIntegrationError("CAD provider returned no artifacts")
        ordered = sorted(raw_artifacts, key=_reimport_priority)
        references: list[dict[str, Any]] = []
        reimported: dict[str, Any] | None = None
        for raw in ordered:
            if not isinstance(raw, Mapping):
                raise CADRuntimeIntegrationError("CAD provider artifact record is invalid")
            source = Path(str(raw.get("path", "")))
            try:
                resolved = source.resolve(strict=True)
            except OSError as exc:
                raise CADRuntimeIntegrationError("CAD provider artifact is unavailable") from exc
            if self.provider_root not in resolved.parents or resolved.is_symlink():
                raise CADRuntimeIntegrationError("CAD provider artifact escaped its private root")
            expected = str(raw.get("sha256", "")).casefold()
            if _sha256_file(resolved) != expected or resolved.stat().st_size != raw.get("size_bytes"):
                raise CADRuntimeIntegrationError("CAD provider artifact binding changed")
            kind = _safe_kind(str(raw.get("artifact_type", "cad_artifact")))
            reference = self.store.import_file(
                resolved,
                kind=kind,
                media_type=str(raw.get("media_type", "application/octet-stream")),
                generation=generation,
                expected_sha256=expected,
                suffix=_safe_suffix(resolved),
            )
            mapping = reference.to_mapping()
            references.append(mapping)
            if reimported is None and _independent_reimport(resolved, reference.media_type):
                reimported = mapping
        if reimported is None:
            raise CADRuntimeIntegrationError("no CAD artifact passed independent re-import")
        return references, reimported

    def _write_ledger(
        self,
        *,
        call_id: str,
        generation: str,
        tool_id: str,
        authored_state_sha256: str,
        references: list[dict[str, Any]],
    ) -> None:
        records = []
        for reference in references:
            resolved = self.store.resolve(
                reference["id"],
                expected_sha256=reference["sha256"],
                generation=generation,
            )
            try:
                relative_path = resolved.path.relative_to(self.store.root).as_posix()
            except ValueError as exc:
                raise CADRuntimeIntegrationError("published artifact escaped the content store") from exc
            records.append({"path": relative_path, "ref": dict(reference)})
        value = {
            "artifacts": records,
            "authored_state_sha256": authored_state_sha256,
            "call_id": call_id,
            "generation": generation,
            "schema_version": _LEDGER_SCHEMA,
            "tool_id": tool_id,
        }
        name = hashlib.sha256(f"{generation}\0{call_id}".encode()).hexdigest() + ".json"
        destination = self.ledger_root / name
        encoded = _canonical_json(value)
        if destination.exists():
            if destination.read_bytes() != encoded:
                raise CADRuntimeIntegrationError("runtime ledger replay binding changed")
            return
        with tempfile.NamedTemporaryFile(
            dir=self.ledger_root,
            prefix=f".{name}.",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        try:
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)


def _reference_proof_ref() -> str:
    receipt = Path(__file__).parents[1] / "cad_acceptance" / "v1" / "preflight-receipt.v1.json"
    if not receipt.is_file():
        return "cad-acceptance-v1-reference-gate-pending"
    return f"sha256:{_sha256_file(receipt)}"


def _safe_kind(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9_.-]+", "_", value.casefold().replace("-", "_"))
    normalized = normalized.strip("_.-")
    if not normalized or not normalized[0].isalpha():
        normalized = f"cad_{normalized or 'artifact'}"
    if len(normalized) < 3:
        normalized = f"cad_{normalized}"
    normalized = normalized[:128]
    if _SAFE_KIND.fullmatch(normalized) is None:
        raise CADRuntimeIntegrationError("CAD provider returned an invalid artifact kind")
    return normalized


def _safe_suffix(path: Path) -> str:
    suffix = path.suffix.casefold()
    if re.fullmatch(r"\.[a-z0-9]{1,12}", suffix) is None:
        raise CADRuntimeIntegrationError("CAD provider returned an invalid artifact suffix")
    return suffix


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_json(value: Any) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
        + "\n"
    ).encode()


def _without_private_paths(value: Any, *, private_root: Path) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _without_private_paths(item, private_root=private_root)
            for key, item in value.items()
            if str(key).casefold() not in _PRIVATE_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_without_private_paths(item, private_root=private_root) for item in value]
    if isinstance(value, str):
        candidate = Path(value)
        if candidate.is_absolute():
            try:
                candidate.relative_to(private_root)
            except ValueError:
                return value
            return "<private-cad-artifact>"
    return value


def _reimport_priority(value: Any) -> tuple[int, str]:
    if not isinstance(value, Mapping):
        return 99, ""
    suffix = Path(str(value.get("path", ""))).suffix.casefold()
    priority = {
        ".step": 0,
        ".stp": 0,
        ".iges": 1,
        ".igs": 1,
        ".dxf": 2,
        ".svg": 3,
        ".pdf": 4,
        ".stl": 5,
        ".3mf": 6,
        ".zip": 7,
        ".json": 8,
    }.get(suffix, 50)
    return priority, str(value.get("artifact_id", ""))


def _independent_reimport(path: Path, media_type: str) -> bool:
    """Perform a second, bounded format read before claiming runtime evidence."""

    suffix = path.suffix.casefold()
    try:
        if suffix in {".step", ".stp"}:
            from OCP.IFSelect import IFSelect_RetDone
            from OCP.STEPControl import STEPControl_Reader

            reader = STEPControl_Reader()
            return reader.ReadFile(str(path)) == IFSelect_RetDone and reader.TransferRoots() > 0
        if suffix in {".iges", ".igs"}:
            from OCP.IFSelect import IFSelect_RetDone
            from OCP.IGESControl import IGESControl_Reader

            reader = IGESControl_Reader()
            return reader.ReadFile(str(path)) == IFSelect_RetDone and reader.TransferRoots() > 0
        if suffix == ".dxf":
            import ezdxf

            return len(ezdxf.readfile(path).modelspace()) > 0
        if suffix == ".svg":
            return ElementTree.parse(path).getroot().tag.rsplit("}", 1)[-1] == "svg"
        if suffix == ".pdf":
            from pypdf import PdfReader

            return bool(PdfReader(path, strict=True).pages)
        if suffix in {".3mf", ".zip"}:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                return bool(names) and all(".." not in name.split("/") for name in names)
        if suffix == ".stl":
            data = path.read_bytes()
            return len(data) >= 84 or b"facet" in data[:4096].casefold()
        if suffix == ".json" or media_type == "application/json":
            json.loads(
                path.read_text(encoding="utf-8"),
                parse_constant=_reject_json_constant,
            )
            return True
    except Exception:
        # Native and format libraries expose several unrelated exception types;
        # this proof is a boolean boundary and deliberately leaks none of them.
        return False
    return False


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant {value}")


__all__ = ["CADRuntimeIntegrationError", "TOOL_NUMBERS", "build_trial_tools"]
