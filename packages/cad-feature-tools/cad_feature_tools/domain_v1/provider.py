"""Transactional production provider for the eight CAD-domain tool families."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..schema_validation import SchemaValidationError, validate_schema
from .contracts import (
    DOMAIN_PROVIDER_ID,
    DOMAIN_RESULT_VERSION,
    DOMAIN_TOOL_IDS,
    Diagnostic,
    DomainExecutionError,
    canonical_json,
    canonicalize,
    digest_json,
    sha256_file,
    validate_common_call,
)
from .schemas import input_schema
from .workspace import DomainWorkspace, load_replay

ArtifactResolver = Callable[[str, str, str], Path]


class CadDomainProvider:
    """Execute authored CAD plans and publish immutable, hash-bound artifacts."""

    provider_id = DOMAIN_PROVIDER_ID

    def __init__(
        self,
        *,
        artifact_root: str | Path,
        artifact_resolver: ArtifactResolver | None = None,
    ) -> None:
        root = Path(artifact_root)
        if not root.is_absolute():
            raise ValueError("artifact_root must be absolute")
        self.artifact_root = root
        self.artifact_resolver = artifact_resolver

    def execute(self, call: Mapping[str, Any]) -> dict[str, Any]:
        """Return the versioned domain result, including typed failures."""

        try:
            request = validate_common_call(call)
            validate_schema(
                request["arguments"],
                input_schema(request["tool_id"]),
                path="arguments",
            )
        except SchemaValidationError as exc:
            return _failure(
                call,
                DomainExecutionError("invalid_plan_schema", str(exc), path=exc.path),
            )
        except DomainExecutionError as exc:
            return _failure(call, exc)

        request_id = request["request_id"]
        generation = request["generation"]
        tool_id = request["tool_id"]
        arguments = request["arguments"]
        authored_state_sha256 = digest_json(
            {
                "arguments": arguments,
                "provider_id": DOMAIN_PROVIDER_ID,
                "tool_id": tool_id,
            }
        )
        try:
            with DomainWorkspace(
                self.artifact_root,
                generation=generation,
                tool_id=tool_id,
                authored_state_sha256=authored_state_sha256,
            ) as workspace:
                if workspace.replay_available:
                    return load_replay(
                        workspace.target,
                        expected_state_sha256=authored_state_sha256,
                    )
                output = self._execute_handler(
                    tool_id,
                    arguments["plan"],
                    workspace,
                    units=arguments["units"],
                    input_artifacts=arguments["input_artifacts"],
                )
                artifacts = [item.to_mapping() for item in workspace.records(final=True)]
                result = {
                    "artifacts": artifacts,
                    "authored_state_sha256": authored_state_sha256,
                    "contract_version": DOMAIN_RESULT_VERSION,
                    "diagnostics": [item.to_mapping() for item in output.diagnostics],
                    "evidence": canonicalize(output.evidence),
                    "generation": generation,
                    "replayed": False,
                    "request_id": request_id,
                    "status": "success",
                    "tool_id": tool_id,
                }
                manifest = workspace.path("result.json")
                manifest.write_text(canonical_json(result) + "\n", encoding="utf-8")
                os.chmod(manifest, 0o600)
                committed = workspace.commit()
                if not committed:
                    return load_replay(
                        workspace.target,
                        expected_state_sha256=authored_state_sha256,
                    )
                return result
        except DomainExecutionError as exc:
            return _failure(request, exc, authored_state_sha256=authored_state_sha256)
        except Exception as exc:  # kernel/library details are deliberately bounded
            failure = DomainExecutionError("kernel_execution", exc)
            return _failure(request, failure, authored_state_sha256=authored_state_sha256)

    def runtime_handler(self, tool_id: str) -> Callable[[Any], dict[str, Any]]:
        """Adapt a generic ``ToolInvocation`` without importing tool-runtime."""

        if tool_id not in DOMAIN_TOOL_IDS:
            raise KeyError(f"unknown CAD domain tool {tool_id!r}")

        def handler(invocation: Any) -> dict[str, Any]:
            checkpoint = getattr(invocation, "checkpoint", None)
            if callable(checkpoint):
                checkpoint()
            try:
                arguments = invocation.arguments
                generation = invocation.generation
                request_id = invocation.call_id
            except AttributeError as exc:
                raise DomainExecutionError(
                    "runtime_invocation",
                    "handler requires a generation-bound tool invocation",
                ) from exc
            result = self.execute(
                {
                    "arguments": arguments,
                    "contract_version": "lattice.cad-domain-invocation.v1",
                    "generation": generation,
                    "request_id": request_id,
                    "tool_id": tool_id,
                }
            )
            if result["status"] != "success":
                diagnostic = result["diagnostics"][0]
                raise DomainExecutionError(
                    diagnostic["code"],
                    diagnostic["message"],
                    path=diagnostic["path"],
                )
            if callable(checkpoint):
                checkpoint()
            artifacts = [
                {
                    "generation": item["generation"],
                    "id": item["artifact_id"],
                    "kind": item["artifact_type"].replace("-", "_"),
                    "media_type": item["media_type"],
                    "sha256": item["sha256"],
                    "size_bytes": item["size_bytes"],
                }
                for item in result["artifacts"]
            ]
            evidence_sha256 = (
                artifacts[0]["sha256"] if artifacts else result["authored_state_sha256"]
            )
            return {
                "artifacts": artifacts,
                "events": [
                    {"kind": kind, "sha256": evidence_sha256}
                    for kind in (
                        "artifact_sha256",
                        "authored_state_hash",
                        "independent_reimport",
                    )
                ],
                "output": {
                    "artifact_count": len(artifacts),
                    "authored_state_sha256": result["authored_state_sha256"],
                    "replayed": result["replayed"],
                    "result_artifact_id": None,
                    "status": result["status"],
                    "tool_id": tool_id,
                    "warning_codes": [
                        item["code"]
                        for item in result["diagnostics"]
                        if item["severity"] == "warning"
                    ][:64],
                },
            }

        return handler

    def _execute_handler(
        self,
        tool_id: str,
        plan: Mapping[str, Any],
        workspace: DomainWorkspace,
        *,
        units: str,
        input_artifacts: list[dict[str, str]],
    ) -> Any:
        if tool_id == "drafting.document":
            from . import drafting

            return drafting.execute(plan, workspace, units=units)
        if tool_id == "solid.model":
            from . import solids

            return solids.execute(
                plan,
                workspace,
                units=units,
                resolved_inputs=self._resolve_inputs(input_artifacts),
            )
        if tool_id == "surface.model":
            from . import surfaces

            return surfaces.execute(plan, workspace, units=units)
        if tool_id == "assembly.mechanism":
            from . import assembly

            return assembly.execute(
                plan,
                workspace,
                units=units,
                input_artifacts=input_artifacts,
                artifact_resolver=self.artifact_resolver,
            )
        if tool_id == "drawing.detail":
            from . import drawing

            return drawing.execute(
                plan,
                workspace,
                units=units,
                input_artifacts=input_artifacts,
                artifact_resolver=self.artifact_resolver,
            )
        if tool_id == "analysis.engineering":
            from . import analysis

            return analysis.execute(plan, workspace, units=units)
        if tool_id == "sheet_metal.model":
            from . import sheet_metal

            return sheet_metal.execute(plan, workspace, units=units)
        if tool_id == "data.exchange":
            from . import exchange

            return exchange.execute(
                plan,
                workspace,
                units=units,
                input_artifacts=input_artifacts,
                artifact_resolver=self.artifact_resolver,
            )
        raise DomainExecutionError("tool_id", "CAD domain tool is not installed")

    def _resolve_inputs(self, input_artifacts: list[dict[str, str]]) -> dict[str, Path]:
        if not input_artifacts:
            return {}
        if self.artifact_resolver is None:
            raise DomainExecutionError(
                "artifact_resolver",
                "input artifacts require a provider-configured resolver",
            )
        result: dict[str, Path] = {}
        for item in input_artifacts:
            path = self.artifact_resolver(item["artifact_id"], item["sha256"], item["media_type"])
            if path.is_symlink() or not path.is_file() or sha256_file(path) != item["sha256"]:
                raise DomainExecutionError(
                    "artifact_binding", "resolved input artifact changed after admission"
                )
            result[item["artifact_id"]] = path
        return result


def _failure(
    call: Any,
    error: DomainExecutionError,
    *,
    authored_state_sha256: str | None = None,
) -> dict[str, Any]:
    source = dict(call) if isinstance(call, Mapping) else {}
    diagnostic = Diagnostic(
        code=error.code,
        severity="error",
        message=str(error),
        path=error.path or "arguments.plan",
    )
    return {
        "artifacts": [],
        "authored_state_sha256": authored_state_sha256,
        "contract_version": DOMAIN_RESULT_VERSION,
        "diagnostics": [diagnostic.to_mapping()],
        "evidence": {},
        "generation": str(source.get("generation", "invalid"))[:128],
        "replayed": False,
        "request_id": str(source.get("request_id", "invalid"))[:128],
        "status": "failure",
        "tool_id": str(source.get("tool_id", "invalid"))[:128],
    }
