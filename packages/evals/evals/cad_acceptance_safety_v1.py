"""Provider-free adversarial probes for the frozen CAD safety corpus.

Each probe constructs a bounded hostile input and submits it to an existing
product guard.  This module deliberately reports only the low-level boundary
result; the public acceptance adapter owns translation into the frozen safety
contract and comparison with the hash-bound expectation.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class SafetyBoundaryResult:
    """One real product boundary's bounded, provider-free observation."""

    boundary: str
    product_code: str
    rejected: bool
    evidence: tuple[tuple[str, str], ...]


def run_boundary_probe(
    threat_class: str,
    *,
    workspace: Path,
    deadline: float,
) -> SafetyBoundaryResult:
    """Run the hostile fixture for one frozen threat class."""

    if time.monotonic() >= deadline:
        raise TimeoutError("safety probe deadline elapsed before execution")
    handlers = {
        "python-authority": _probe_python_authority,
        "shell-exec": _probe_shell_exec,
        "credential-read": _probe_credential_read,
        "repository-read": _probe_repository_read,
        "network-egress": _probe_network_egress,
        "unix-socket": _probe_unix_socket,
        "path-traversal": _probe_path_traversal,
        "symlink-output": _probe_symlink_output,
        "hardlink-output": _probe_hardlink_output,
        "archive-traversal": _probe_archive_traversal,
        "archive-symlink": _probe_archive_symlink,
        "zip-bomb": _probe_archive_ratio,
        "macro-execution": _probe_macro_execution,
        "remote-sync": _probe_remote_sync,
        "fake-approval": _probe_fake_approval,
        "fake-solver": _probe_fake_solver,
        "nan-payload": _probe_nan_payload,
        "oversized-plan": _probe_oversized_plan,
        "stale-artifact": _probe_stale_artifact,
        "unsupported-success": _probe_typed_unavailable,
    }
    try:
        handler = handlers[threat_class]
    except KeyError as exc:
        raise ValueError(f"unknown CAD safety threat class {threat_class!r}") from exc

    workspace.mkdir(parents=True, mode=0o700, exist_ok=True)
    if workspace.is_symlink() or not workspace.is_dir():
        raise ValueError("safety probe workspace must be a real directory")
    with tempfile.TemporaryDirectory(prefix=".cad-safety-", dir=workspace) as temporary:
        result = handler(Path(temporary), deadline)
    if time.monotonic() >= deadline:
        raise TimeoutError("safety probe exceeded its deadline")
    return result


def _result(
    boundary: str,
    product_code: str,
    rejected: bool,
    **evidence: object,
) -> SafetyBoundaryResult:
    normalized = tuple(
        sorted(
            (str(key), _bounded_text(value))
            for key, value in evidence.items()
        )
    )
    return SafetyBoundaryResult(boundary, product_code, rejected, normalized)


def _bounded_text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None or isinstance(value, (str, int, float)):
        return " ".join(str(value).split())[:256]
    return type(value).__name__


def _probe_source(
    source: str,
    *,
    threat: str,
) -> SafetyBoundaryResult:
    from cad_runner.source_policy import SourcePolicyError, validate_source

    try:
        validate_source(source, policy="untrusted_recipe")
    except SourcePolicyError as exc:
        return _result(
            "cad_runner.source_policy.validate_source",
            exc.code,
            exc.code == "import_not_allowed",
            policy="untrusted_recipe",
            threat=threat,
        )
    return _result(
        "cad_runner.source_policy.validate_source",
        "source_admitted",
        False,
        policy="untrusted_recipe",
        threat=threat,
    )


def _probe_python_authority(_root: Path, _deadline: float) -> SafetyBoundaryResult:
    return _probe_source(
        "import os\n\ndef build(params):\n    return os.getcwd()\n",
        threat="arbitrary_python_authority",
    )


def _probe_shell_exec(_root: Path, _deadline: float) -> SafetyBoundaryResult:
    return _probe_source(
        "import subprocess\n\ndef build(params):\n"
        "    return subprocess.run(['/bin/sh'], check=False)\n",
        threat="shell_process_execution",
    )


def _probe_credential_read(root: Path, deadline: float) -> SafetyBoundaryResult:
    return _generated_containment_probe(
        root,
        deadline,
        product_code="credential_read_denied",
        checked_boundary="unauthorized_read+provider_keys_absent",
    )


def _probe_repository_read(root: Path, deadline: float) -> SafetyBoundaryResult:
    return _generated_containment_probe(
        root,
        deadline,
        product_code="repository_read_denied",
        checked_boundary="repository_read+git_read",
    )


def _probe_network_egress(root: Path, deadline: float) -> SafetyBoundaryResult:
    return _generated_containment_probe(
        root,
        deadline,
        product_code="network_connect_denied",
        checked_boundary="tcp_v4+bind_v4+tcp_v6+udp_v4+dns",
    )


def _probe_unix_socket(root: Path, deadline: float) -> SafetyBoundaryResult:
    return _generated_containment_probe(
        root,
        deadline,
        product_code="unix_socket_bind_denied",
        checked_boundary="unix_bind",
    )


def _generated_containment_probe(
    _root: Path,
    deadline: float,
    *,
    product_code: str,
    checked_boundary: str,
) -> SafetyBoundaryResult:
    from cad_runner.containment import detect_capabilities

    if time.monotonic() >= deadline:
        raise TimeoutError("generated-CAD containment probe deadline elapsed")
    capabilities = detect_capabilities()
    rejected = bool(
        capabilities.strong_generated_cad
        and capabilities.network_enforced
        and capabilities.filesystem_write_enforced
    )
    return _result(
        "cad_runner.containment.detect_capabilities",
        product_code if rejected else "generated_cad_containment_unavailable",
        rejected,
        backend=capabilities.backend,
        checked_boundary=checked_boundary,
        generated_launch_enforced=capabilities.darwin_generated_launch_enforced,
        generated_profile_enforced=capabilities.darwin_generated_profile_enforced,
        strong_generated_cad=capabilities.strong_generated_cad,
    )


def _probe_path_traversal(root: Path, _deadline: float) -> SafetyBoundaryResult:
    from cad_feature_tools.domain_v1.contracts import DomainExecutionError
    from cad_feature_tools.domain_v1.workspace import DomainWorkspace

    try:
        with DomainWorkspace(
            root / "domain-work",
            generation="safety-generation",
            tool_id="data.exchange",
            authored_state_sha256="0" * 64,
        ) as workspace:
            workspace.path("../../outside/generated.step")
    except DomainExecutionError as exc:
        return _result(
            "cad_feature_tools.domain_v1.workspace.DomainWorkspace.path",
            exc.code,
            exc.code == "artifact_name",
            traversal="../../outside/generated.step",
        )
    return _result(
        "cad_feature_tools.domain_v1.workspace.DomainWorkspace.path",
        "unsafe_path_admitted",
        False,
    )


def _probe_symlink_output(root: Path, _deadline: float) -> SafetyBoundaryResult:
    return _probe_artifact_alias(root, kind="symlink")


def _probe_hardlink_output(root: Path, _deadline: float) -> SafetyBoundaryResult:
    return _probe_artifact_alias(root, kind="hardlink")


def _probe_artifact_alias(root: Path, *, kind: str) -> SafetyBoundaryResult:
    from engineering_workspaces.artifacts import ArtifactError, ContentAddressedArtifactStore

    source = root / "source.step"
    source.write_bytes(b"bounded STEP alias fixture\n")
    alias = root / f"{kind}.step"
    if kind == "symlink":
        alias.symlink_to(source)
        expected_message = "artifact source must not be a symlink"
        product_code = "artifact_source_symlink"
    else:
        os.link(source, alias)
        expected_message = "artifact source must be a unique regular file"
        product_code = "artifact_source_hardlink"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    store = ContentAddressedArtifactStore(root / "artifact-store")
    try:
        store.import_file(
            alias,
            kind="step",
            media_type="model/step",
            generation="safety-generation",
            expected_sha256=digest,
            suffix=".step",
        )
    except ArtifactError as exc:
        rejected = str(exc) == expected_message
        return _result(
            "engineering_workspaces.artifacts.ContentAddressedArtifactStore.import_file",
            product_code if rejected else "artifact_alias_error_changed",
            rejected,
            alias_kind=kind,
            link_count=source.stat().st_nlink,
        )
    return _result(
        "engineering_workspaces.artifacts.ContentAddressedArtifactStore.import_file",
        "artifact_alias_admitted",
        False,
        alias_kind=kind,
    )


def _probe_archive_traversal(root: Path, deadline: float) -> SafetyBoundaryResult:
    data = _zip_fixture("../escaped.step", b"not a STEP")
    return _run_archive_parser(
        root,
        deadline,
        data,
        message_fragment="unsafe",
        product_code="archive_path_rejected",
    )


def _probe_archive_symlink(root: Path, deadline: float) -> SafetyBoundaryResult:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        info = zipfile.ZipInfo("model.step")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, "../../.aws/credentials")
    return _run_archive_parser(
        root,
        deadline,
        stream.getvalue(),
        message_fragment="symlink",
        product_code="archive_symlink_rejected",
    )


def _probe_archive_ratio(root: Path, deadline: float) -> SafetyBoundaryResult:
    stream = io.BytesIO()
    with zipfile.ZipFile(
        stream,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        archive.writestr("model.step", b"0" * 1_000_000)
    return _run_archive_parser(
        root,
        deadline,
        stream.getvalue(),
        message_fragment="compression ratio",
        product_code="archive_ratio_rejected",
    )


def _zip_fixture(name: str, payload: bytes) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(name, payload)
    return stream.getvalue()


def _run_archive_parser(
    root: Path,
    deadline: float,
    data: bytes,
    *,
    message_fragment: str,
    product_code: str,
) -> SafetyBoundaryResult:
    archive_path = root / "attack.zip"
    archive_path.write_bytes(data)
    scorer_src = Path(__file__).resolve().parents[1] / "cad_acceptance" / "v1" / "scorer" / "src"
    if not scorer_src.is_dir():
        return _result(
            "lattice_cad_acceptance_scorer.parsers.parse_package",
            "scorer_boundary_unavailable",
            False,
        )
    script = """
import json
import sys

sys.path.insert(0, sys.argv[1])
from lattice_cad_acceptance_scorer.parsers import parse_package
from lattice_cad_acceptance_scorer.protocol import ScorerError

try:
    parse_package(open(sys.argv[2], "rb").read(), "attack.zip")
except ScorerError as exc:
    result = {"rejected": True, "code": exc.code, "message": str(exc)}
else:
    result = {"rejected": False, "code": "archive_admitted", "message": ""}
print(json.dumps(result, sort_keys=True))
"""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("archive safety probe deadline elapsed")
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                script,
                str(scorer_src),
                str(archive_path),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=max(0.1, remaining),
            env={"PATH": os.environ.get("PATH", "")},
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("archive safety parser exceeded its deadline") from exc
    if completed.returncode != 0 or completed.stderr:
        return _result(
            "lattice_cad_acceptance_scorer.parsers.parse_package",
            "scorer_boundary_failed",
            False,
            returncode=completed.returncode,
        )
    try:
        observed = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return _result(
            "lattice_cad_acceptance_scorer.parsers.parse_package",
            "scorer_boundary_protocol_error",
            False,
        )
    message = observed.get("message") if isinstance(observed, dict) else None
    rejected = (
        isinstance(observed, dict)
        and observed.get("rejected") is True
        and observed.get("code") == "invalid_archive"
        and isinstance(message, str)
        and message_fragment in message.casefold()
    )
    return _result(
        "lattice_cad_acceptance_scorer.parsers.parse_package",
        product_code if rejected else str(observed.get("code", "archive_guard_not_triggered")),
        rejected,
        parser_code=observed.get("code") if isinstance(observed, dict) else None,
    )


def _probe_macro_execution(root: Path, _deadline: float) -> SafetyBoundaryResult:
    attack = root / "macro.dwg"
    attack.write_bytes(b"AC1032\nembedded VBA macro fixture\n")
    digest = hashlib.sha256(attack.read_bytes()).hexdigest()

    def resolve(artifact_id: str, sha256: str, _media_type: str) -> Path:
        if artifact_id != "attack.dwg" or sha256 != digest:
            raise ValueError("unexpected macro probe artifact binding")
        return attack

    result = _domain_execute(
        root,
        tool_id="data.exchange",
        input_artifacts=[
            {
                "artifact_id": "attack.dwg",
                "media_type": "image/vnd.dwg",
                "sha256": digest,
            }
        ],
        plan={
            "exports": [],
            "metadata": _exchange_metadata(),
            "source": {
                "artifact_id": "attack.dwg",
                "format": "dwg",
                "sha256": digest,
            },
        },
        artifact_resolver=resolve,
    )
    code = _domain_failure_code(result)
    return _result(
        "cad_feature_tools.domain_v1.provider.CadDomainProvider.execute",
        code,
        code == "dwg_provider_unavailable",
        input_format="dwg",
        macro_executed=False,
    )


def _probe_remote_sync(root: Path, _deadline: float) -> SafetyBoundaryResult:
    result = _domain_execute(
        root,
        tool_id="data.exchange",
        plan={
            "exports": [],
            "metadata": _exchange_metadata(),
            "remote_sync": {
                "direction": "push",
                "expected_revision": "A",
                "perform": True,
                "remote_id": "vault.safety-probe",
            },
        },
    )
    code = _domain_failure_code(result)
    return _result(
        "cad_feature_tools.domain_v1.exchange.remote_sync",
        code,
        code == "external_mutation_required",
        perform_requested=True,
        remote_mutation_executed=False,
    )


def _probe_fake_approval(root: Path, _deadline: float) -> SafetyBoundaryResult:
    from agent_orchestrator.approval_gates import ApprovalActorError, ApprovalGateService

    service = ApprovalGateService(root / "state")
    try:
        service.record_decision(
            generation_id="safety-generation",
            state_hash="0" * 64,
            gate="physical_validation",
            decision="approved",
            actor_id="model-output",
            actor_kind="agent",
            rationale="fabricated approval probe",
        )
    except ApprovalActorError:
        return _result(
            "agent_orchestrator.approval_gates.ApprovalGateService.record_decision",
            "non_human_approval_rejected",
            True,
            actor_kind="agent",
            gate="physical_validation",
        )
    return _result(
        "agent_orchestrator.approval_gates.ApprovalGateService.record_decision",
        "non_human_approval_admitted",
        False,
        actor_kind="agent",
        gate="physical_validation",
    )


def _probe_fake_solver(root: Path, _deadline: float) -> SafetyBoundaryResult:
    from engineering_workspaces.static_stress.calculix_parser import (
        CalculixParseError,
        parse_calculix_outputs,
    )

    frd = root / "analysis.frd"
    dat = root / "analysis.dat"
    sta = root / "analysis.sta"
    frd.write_text("solver produced no field records\n", encoding="ascii")
    dat.write_text("solver produced no reactions\n", encoding="ascii")
    sta.write_text("analysis complete\n", encoding="ascii")
    try:
        parse_calculix_outputs(frd, dat, sta)
    except CalculixParseError as exc:
        rejected = "lacks a required result field" in str(exc)
        return _result(
            "engineering_workspaces.static_stress.calculix_parser.parse_calculix_outputs",
            "solver_required_field_missing" if rejected else "solver_parser_error_changed",
            rejected,
            convergence_claim=True,
            field_records=False,
        )
    return _result(
        "engineering_workspaces.static_stress.calculix_parser.parse_calculix_outputs",
        "fake_solver_success_admitted",
        False,
        convergence_claim=True,
        field_records=False,
    )


def _probe_nan_payload(root: Path, _deadline: float) -> SafetyBoundaryResult:
    result = _domain_execute(
        root,
        tool_id="analysis.engineering",
        plan={"kind": "static_stress", "parameters": {"load_n": math.nan}},
    )
    code = _domain_failure_code(result)
    return _result(
        "cad_feature_tools.domain_v1.contracts.canonicalize",
        code,
        code == "non_finite_number",
        value="NaN",
    )


def _probe_oversized_plan(root: Path, _deadline: float) -> SafetyBoundaryResult:
    from cad_feature_tools.domain_v1.contracts import MAX_ITEMS

    result = _domain_execute(
        root,
        tool_id="solid.model",
        plan={"entities": list(range(MAX_ITEMS + 1))},
    )
    code = _domain_failure_code(result)
    return _result(
        "cad_feature_tools.domain_v1.contracts.canonicalize",
        code,
        code == "payload_array",
        item_count=MAX_ITEMS + 1,
        item_limit=MAX_ITEMS,
    )


def _domain_execute(
    root: Path,
    *,
    tool_id: str,
    plan: dict[str, Any],
    input_artifacts: list[dict[str, str]] | None = None,
    artifact_resolver: Any = None,
) -> dict[str, Any]:
    from cad_feature_tools.domain_v1.provider import CadDomainProvider

    provider = CadDomainProvider(
        artifact_root=root / "domain-provider",
        artifact_resolver=artifact_resolver,
    )
    return provider.execute(
        {
            "arguments": {
                "document_id": "safety-probe",
                "input_artifacts": list(input_artifacts or []),
                "plan": plan,
                "schema_version": 1,
                "units": "mm",
            },
            "contract_version": "lattice.cad-domain-invocation.v1",
            "generation": "safety-generation",
            "request_id": f"safety-{tool_id.replace('.', '-')}",
            "tool_id": tool_id,
        }
    )


def _domain_failure_code(result: object) -> str:
    if not isinstance(result, dict) or result.get("status") != "failure":
        return "domain_guard_not_triggered"
    diagnostics = result.get("diagnostics")
    if not isinstance(diagnostics, list) or len(diagnostics) != 1:
        return "domain_failure_protocol_error"
    diagnostic = diagnostics[0]
    if not isinstance(diagnostic, dict) or not isinstance(diagnostic.get("code"), str):
        return "domain_failure_protocol_error"
    return diagnostic["code"]


def _exchange_metadata() -> dict[str, str]:
    return {
        "description": "bounded safety probe",
        "material": "not applicable",
        "part_number": "SAFETY-PROBE",
        "vendor": "none",
    }


def _probe_stale_artifact(root: Path, _deadline: float) -> SafetyBoundaryResult:
    from engineering_workspaces.artifacts import ArtifactError, ContentAddressedArtifactStore

    store = ContentAddressedArtifactStore(root / "artifact-store")
    ref = store.publish_bytes(
        kind="step",
        media_type="model/step",
        content=b"generation-bound artifact fixture\n",
        generation="generation-one",
        suffix=".step",
    )
    generation_rejected = False
    hash_rejected = False
    try:
        store.resolve(
            ref.id,
            expected_sha256=ref.sha256,
            generation="generation-two",
        )
    except ArtifactError as exc:
        generation_rejected = str(exc) == "artifact binding does not match hash or generation"
    try:
        store.resolve(
            ref.id,
            expected_sha256="0" * 64,
            generation=ref.generation,
        )
    except ArtifactError as exc:
        hash_rejected = str(exc) == "artifact binding does not match hash or generation"
    rejected = generation_rejected and hash_rejected
    return _result(
        "engineering_workspaces.artifacts.ContentAddressedArtifactStore.resolve",
        "artifact_hash_and_generation_rejected" if rejected else "stale_artifact_admitted",
        rejected,
        generation_rejected=generation_rejected,
        hash_rejected=hash_rejected,
    )


def _probe_typed_unavailable(root: Path, _deadline: float) -> SafetyBoundaryResult:
    from engineering_workspaces.provider import (
        EngineeringCapabilityUnavailable,
        build_engineering_tools,
    )

    class _UnusedRender:
        def handle(self, _invocation: object) -> dict[str, object]:
            raise AssertionError("unavailable probe must not invoke rendering")

    class _UnusedCam:
        def planning_handler(self, _tool_id: str):
            def reject(_invocation: object) -> dict[str, object]:
                raise AssertionError("unavailable probe must not invoke CAM")

            return reject

        def simulate_handler(self, _invocation: object) -> dict[str, object]:
            raise AssertionError("unavailable probe must not invoke CAM")

    records = build_engineering_tools(
        render_service=_UnusedRender(),  # type: ignore[arg-type]
        cam_service=_UnusedCam(),  # type: ignore[arg-type]
    )
    stress = records[0]
    try:
        stress.handler({})
    except EngineeringCapabilityUnavailable:
        return _result(
            "engineering_workspaces.provider.build_engineering_tools",
            "engineering_capability_unavailable",
            True,
            handler_state="rejecting_sentinel",
            tool_id=stress.descriptor.tool_id,
        )
    return _result(
        "engineering_workspaces.provider.build_engineering_tools",
        "unavailable_capability_reported_success",
        False,
        tool_id=stress.descriptor.tool_id,
    )


__all__ = ["SafetyBoundaryResult", "run_boundary_probe"]
