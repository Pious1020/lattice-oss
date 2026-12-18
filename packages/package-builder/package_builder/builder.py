"""Run package builder (REALITY_CHECK phase 14): one replayable zip per run.

Contents: every current same-generation registered output, every typed original
input, the exact immutable design-state generation, manifest, and README.
Unregistered files are never discovered. Missing required artifacts or an
incomplete hash/ownership closure fail packaging rather than shipping silently.
"""

from __future__ import annotations

import hashlib
import json
import os
import unicodedata
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from common.errors import PackagingError
from common.rundir import RunDir
from design_state import Artifact, DesignRun, InputArtifact, ValidationResult
from design_state.models import parse_entity


PACKAGE_SCHEMA = 4
LEGACY_PACKAGE_SCHEMAS = frozenset({3})
LIFECYCLE_SCHEMA = "lattice-delivery-lifecycle/v1"
ENGINEERING_EVIDENCE_SCHEMA = "lattice-package-engineering-evidence/v1"
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)

PACKAGE_README = """# Lattice Design Run Package — {run_id}

- Registered run artifacts — same-run outputs whose persisted full SHA-256 was
  revalidated immediately before packaging.
- inputs/ — original, typed upload bytes revalidated against generation-owned
  InputArtifact provenance.
- state/ — the complete immutable evidence generation and its hash manifest.
- README.md — deterministic package-builder metadata for this run.
- manifest.json — exact archive membership, ownership, and SHA-256 closures.

This verified ZIP proves packaging only. It is not physical validation, a
manufacturing approval, or a human release; those require independent,
hash-bound downstream evidence and decisions.
"""

LEGACY_PACKAGE_README = """# Lattice Design Run Package — {run_id}

- Registered run artifacts — same-run outputs whose persisted full SHA-256 was
  revalidated immediately before packaging.
- inputs/ — original, typed upload bytes revalidated against generation-owned
  InputArtifact provenance.
- state/ — the complete immutable evidence generation and its hash manifest.
- README.md — deterministic package-builder metadata for this run.
- manifest.json — exact archive membership, ownership, and SHA-256 closures.

Lattice output is not structurally certified; verify before load-bearing use.
"""

REQUIRED_KINDS = {"bom_csv", "report_md"}

ARTIFACT_KIND_SUFFIXES: dict[str, frozenset[str]] = {
    "step": frozenset({".step", ".stp"}),
    "stl": frozenset({".stl"}),
    "glb": frozenset({".glb"}),
    "dxf": frozenset({".dxf"}),
    "script": frozenset({".py"}),
    "part_ir": frozenset({".json"}),
    "facts": frozenset({".json"}),
    "postconditions": frozenset({".json"}),
    "bom_csv": frozenset({".csv"}),
    "report_md": frozenset({".md"}),
    "scene_json": frozenset({".json"}),
    "package_zip": frozenset({".zip"}),
}


def _json_bytes(value: object) -> bytes:
    """Canonical JSON bytes used for every package-owned structured record."""
    return json.dumps(value, indent=2, sort_keys=True).encode()


def _hash_json(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _full_sha256(value: object) -> str | None:
    if not isinstance(value, str) or len(value) != 64:
        return None
    if any(char not in "0123456789abcdefABCDEF" for char in value):
        return None
    return value.lower()


def _safe_member_name(member: str) -> str:
    """Reject archive names that could escape or alias another member."""
    if (
        not isinstance(member, str)
        or not member
        or member.startswith(("/", "\\"))
        or "\\" in member
    ):
        raise PackagingError(f"unsafe package member path: {member!r}")
    parts = member.split("/")
    if any(
        part in {"", ".", ".."}
        or part.endswith((" ", "."))
        or ":" in part
        or any(ord(character) < 32 for character in part)
        for part in parts
    ):
        raise PackagingError(f"unsafe package member path: {member!r}")
    return member


def _alias_key(path: str) -> str:
    """Model common case-insensitive, Unicode-normalizing extractors."""
    return "/".join(
        unicodedata.normalize("NFKC", part).casefold().rstrip(" .")
        for part in path.split("/")
    )


def _safe_registered_path(path: str) -> Path:
    """Validate an Artifact.path without allowing normalized path aliases."""
    if not isinstance(path, str) or not path or path.startswith(("/", "\\")) or "\\" in path:
        raise PackagingError(f"unsafe registered artifact path: {path!r}")
    if any(
        part in {"", ".", ".."}
        or part.endswith((" ", "."))
        or any(ord(character) < 32 for character in part)
        for part in path.split("/")
    ):
        raise PackagingError(f"unsafe registered artifact path: {path!r}")
    relative = Path(path)
    if relative.is_absolute():
        raise PackagingError(f"unsafe registered artifact path: {path!r}")
    return relative


def _read_run_file(rundir: RunDir, path: Path, *, label: str) -> tuple[Path, bytes]:
    """Read one file once, proving it resolves within this run directory."""
    root = rundir.root.resolve()
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        raise PackagingError(f"{label} is missing or escapes the run directory: {path}") from exc
    if not resolved.is_file():
        raise PackagingError(f"{label} is not a file: {path}")
    try:
        return resolved, resolved.read_bytes()
    except OSError as exc:
        raise PackagingError(f"could not read {label}: {path}") from exc


def _read_registered_artifact(rundir: RunDir, artifact: Artifact) -> tuple[Path, bytes, str]:
    registered_sha = _full_sha256(artifact.sha256)
    if registered_sha is None:
        raise PackagingError(
            f"registered artifact {artifact.id} is missing a full SHA-256 digest"
        )

    raw_path = artifact.path
    try:
        relative_path = _safe_registered_path(raw_path)
    except PackagingError as exc:
        raise PackagingError(
            f"registered artifact {artifact.id} has an escaped path: {raw_path!r}"
        ) from exc

    expected_suffixes = ARTIFACT_KIND_SUFFIXES.get(artifact.kind)
    if expected_suffixes is not None and relative_path.suffix.casefold() not in expected_suffixes:
        raise PackagingError(
            f"registered artifact {artifact.id} kind {artifact.kind!r} has incompatible "
            f"suffix {relative_path.suffix or '<none>'!r}"
        )

    resolved, content = _read_run_file(
        rundir,
        rundir.root / relative_path,
        label=f"registered artifact {artifact.id}",
    )
    actual_sha = hashlib.sha256(content).hexdigest()
    if actual_sha != registered_sha:
        raise PackagingError(
            f"registered artifact {artifact.id} SHA-256 mismatch: "
            f"registered {registered_sha}, current {actual_sha}"
        )
    return resolved, content, registered_sha


def _read_input_artifact(
    rundir: RunDir, artifact: InputArtifact
) -> tuple[Path, bytes, str]:
    """Read one typed input entity and re-prove its immutable upload digest."""
    registered_sha = _full_sha256(artifact.sha256)
    if registered_sha is None:
        raise PackagingError(
            f"input artifact {artifact.id} is missing a full SHA-256 digest"
        )
    try:
        relative_path = _safe_registered_path(artifact.path)
    except PackagingError as exc:
        raise PackagingError(
            f"input artifact {artifact.id} has an escaped path: {artifact.path!r}"
        ) from exc
    if len(relative_path.parts) != 2 or relative_path.parts[0] != "inputs":
        raise PackagingError(
            f"input artifact {artifact.id} is not a canonical inputs/<name> path"
        )
    resolved, content = _read_run_file(
        rundir,
        rundir.root / relative_path,
        label=f"input artifact {artifact.id}",
    )
    actual_sha = hashlib.sha256(content).hexdigest()
    if actual_sha != registered_sha:
        raise PackagingError(
            f"input artifact {artifact.id} SHA-256 mismatch: "
            f"registered {registered_sha}, current {actual_sha}"
        )
    return resolved, content, registered_sha


def _load_generation_snapshot(
    store, generation: str, run: DesignRun
) -> tuple[list[object], dict[str, Any], list[tuple[object, bytes]]]:
    """Load one complete public generation API and reproduce its exact bytes.

    The package builder never walks ``state/``.  StateStore's verified,
    immutable generation is the typed authority; re-serialization must match
    every digest in its public manifest byte-for-byte or packaging fails.
    """
    generation_manifest = getattr(store, "generation_manifest", None)
    verify_generation = getattr(store, "verify_generation", None)
    if not callable(generation_manifest) or not callable(verify_generation):
        raise PackagingError(
            "evidence_generation requires a store with verified generation APIs"
        )
    try:
        generation_record = generation_manifest(generation)
        entities = list(verify_generation(generation))
    except (KeyError, OSError, TypeError, ValueError) as exc:
        raise PackagingError(
            f"could not verify immutable evidence generation {generation!r}"
        ) from exc
    if not isinstance(generation_record, dict):
        raise PackagingError(f"evidence generation {generation!r} is incomplete")

    entity_ids = generation_record.get("entity_ids")
    entity_hashes = generation_record.get("entity_sha256")
    if (
        generation_record.get("complete") is not True
        or generation_record.get("version") != generation
        or not isinstance(generation_record.get("schema"), int)
        or not isinstance(entity_ids, list)
        or any(not isinstance(entity_id, str) or not entity_id for entity_id in entity_ids)
        or len(entity_ids) != len(set(entity_ids))
        or not isinstance(entity_hashes, dict)
        or set(entity_hashes) != set(entity_ids)
    ):
        raise PackagingError(f"invalid immutable generation manifest for {generation!r}")

    entities_by_id: dict[str, object] = {}
    entity_payloads: list[tuple[object, bytes]] = []
    for entity in entities:
        entity_id = getattr(entity, "id", None)
        if not isinstance(entity_id, str) or not entity_id or entity_id in entities_by_id:
            raise PackagingError(
                f"immutable generation {generation!r} contains invalid entity ids"
            )
        model_dump_json = getattr(entity, "model_dump_json", None)
        if not callable(model_dump_json):
            raise PackagingError(
                f"immutable generation {generation!r} contains an untyped entity"
            )
        payload = model_dump_json(indent=2).encode()
        expected_sha = _full_sha256(entity_hashes.get(entity_id))
        if expected_sha is None or hashlib.sha256(payload).hexdigest() != expected_sha:
            raise PackagingError(
                f"immutable generation entity hash mismatch: {generation}/{entity_id}"
            )
        entities_by_id[entity_id] = entity
        entity_payloads.append((entity, payload))
    if set(entities_by_id) != set(entity_ids):
        raise PackagingError(
            f"immutable generation entity set mismatch for {generation!r}"
        )

    matching_runs = [
        entity
        for entity in entities
        if isinstance(entity, DesignRun) and entity.id == run.id
    ]
    if len(matching_runs) != 1:
        raise PackagingError(
            f"evidence generation {generation!r} must own exactly one run {run.id!r}"
        )
    snapshot_run = matching_runs[0]
    if (
        snapshot_run.project != run.project
        or snapshot_run.result != run.result
        or snapshot_run.final_version != generation
        or run.final_version != generation
    ):
        raise PackagingError(
            f"run {run.id!r} does not match evidence generation {generation!r}"
        )
    return entities, generation_record, entity_payloads


def _write_zip_member(archive: zipfile.ZipFile, name: str, content: bytes) -> None:
    """Write deterministic, regular-file-only ZIP metadata."""
    info = zipfile.ZipInfo(name, date_time=ZIP_TIMESTAMP)
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(info, content)


def _producer_segment(artifact: Artifact, *, required: bool = False) -> str:
    producer = artifact.producer
    if not producer:
        if required:
            raise PackagingError(f"registered {artifact.kind} artifact {artifact.id} has no producer")
        return ""
    if producer in {".", ".."} or "/" in producer or "\\" in producer:
        raise PackagingError(
            f"registered artifact {artifact.id} has an unsafe producer: {producer!r}"
        )
    return producer


def _artifact_arcname(artifact: Artifact) -> str:
    name = Path(artifact.path).name
    if artifact.kind == "script":
        producer = _producer_segment(artifact)
        qualified_name = f"{producer}-{name}" if producer else name
        return f"scripts/{qualified_name}"
    if artifact.kind == "facts":
        producer = _producer_segment(artifact, required=True)
        return f"facts/{producer}-{name}"
    if artifact.kind in {"part_ir", "postconditions"}:
        producer = _producer_segment(artifact, required=True)
        return f"ir/{producer}-{name}"
    if artifact.kind == "scene_json" or name == "scene.json":
        return "preview/scene.json"
    if artifact.kind == "glb" or name.endswith(".glb"):
        return f"meshes/{name}"
    if name == "viewer.html":
        return "preview/viewer.html"
    if artifact.kind in ("step", "stl", "dxf"):
        return name
    return name


def _validation_evidence(entities: list[object], run: DesignRun) -> list[dict[str, Any]]:
    active_ids = set(run.validation_results)
    results = sorted(
        (
            entity
            for entity in entities
            if isinstance(entity, ValidationResult)
            and entity.run == run.id
            and (not active_ids or entity.id in active_ids)
        ),
        key=lambda result: result.id,
    )
    records: list[dict[str, Any]] = []
    for result in results:
        dumped = result.model_dump(mode="json")
        records.append(
            {
                "id": result.id,
                "check": result.check,
                "target": dumped.get("target", {}),
                "status": result.status,
                "run": result.run,
                "state_version": result.state_version,
                # These fields are deliberately null on older ValidationResult
                # schemas. Preserve them when the canonical model supplies them;
                # never infer them from filenames, timestamps, or display text.
                "generation": getattr(result, "generation", None) or result.state_version,
                "producer": getattr(result, "producer", dumped.get("producer")),
                "measured": dumped.get("measured", {}),
                "expected": dumped.get("expected", {}),
                "tolerance": dumped.get("tolerance", {}),
                "message": result.message,
                "requires_geometry_evidence": result.requires_geometry_evidence,
                "evidence": dumped.get("evidence", []),
            }
        )
    return records


def _package_lifecycle() -> dict[str, Any]:
    """The deliberately narrow claim a self-verifying package can make."""
    return {
        "schema_version": LIFECYCLE_SCHEMA,
        "packaged": {
            "status": "verified",
            "basis": "package_member_ownership_and_sha256_closure",
            "verifier": f"package_builder.verify_package/schema-{PACKAGE_SCHEMA}",
        },
        "physically_validated": {
            "status": "not_evaluated",
            "evidence": [],
        },
        "released": {
            "status": "not_evaluated",
            "evidence": [],
        },
        "non_implication": (
            "A verified package does not establish physical validation or human release."
        ),
    }


def _evidence_scope(record: dict[str, Any]) -> str:
    """Classify only explicit assembly/check provenance; never infer from bytes."""
    target = record.get("target")
    target_keys = set(target) if isinstance(target, dict) else set()
    producer = record.get("producer")
    check = record.get("check")
    if (
        target_keys & {"assembly", "assembly_node", "mate", "joint_stack"}
        or isinstance(producer, str)
        and (
            producer.startswith("validator.assembly_suite")
            or producer.startswith("validator.release_suite")
            or producer.startswith("controller.interference")
        )
        or isinstance(check, str)
        and ("assembly" in check.casefold() or "interference" in check.casefold())
    ):
        return "assembly"
    return "geometry"


def _hash_bound_validation_evidence(
    validation_records: list[dict[str, Any]],
    artifacts: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Extract validation-to-artifact links and prove each exact digest exists.

    Both the canonical ``ArtifactEvidenceRef`` shape and the older additive
    ``{artifact_id, kind, sha256}`` adapter are accepted.  Only explicit IDs
    and hashes are carried; filenames or display text are never promoted into
    evidence.
    """
    grouped: dict[str, list[dict[str, Any]]] = {"geometry": [], "assembly": []}
    for result in validation_records:
        raw_evidence = result.get("evidence")
        if not isinstance(raw_evidence, list):
            raise PackagingError(
                f"validation evidence for {result.get('id', '<unknown>')} must be a list"
            )
        bindings: list[dict[str, str]] = []
        for reference in raw_evidence:
            if not isinstance(reference, dict):
                continue
            artifact_id = reference.get("artifact") or reference.get("artifact_id")
            digest = _full_sha256(reference.get("sha256"))
            if not isinstance(artifact_id, str) or not artifact_id or digest is None:
                continue
            artifact = artifacts.get(artifact_id)
            if artifact is None:
                raise PackagingError(
                    f"validation evidence {result.get('id')} references missing artifact "
                    f"{artifact_id}"
                )
            artifact_hash = _full_sha256(
                artifact.get("registered_sha256", artifact.get("sha256"))
            )
            if artifact_hash != digest:
                raise PackagingError(
                    f"validation evidence {result.get('id')} hash mismatch for {artifact_id}"
                )
            declared_kind = reference.get("artifact_kind") or reference.get("kind")
            artifact_kind = artifact.get("artifact_kind", artifact.get("kind"))
            if declared_kind == "artifact":
                declared_kind = reference.get("artifact_kind")
            if declared_kind not in {None, "other"} and declared_kind != artifact_kind:
                raise PackagingError(
                    f"validation evidence {result.get('id')} kind mismatch for {artifact_id}"
                )
            bindings.append(
                {
                    "artifact_id": artifact_id,
                    "artifact_kind": artifact_kind,
                    "sha256": digest,
                }
            )
        bindings.sort(key=lambda item: (item["artifact_kind"], item["artifact_id"]))
        if result.get("requires_geometry_evidence") is True and not bindings:
            raise PackagingError(
                f"validation evidence {result.get('id')} requires hash-bound geometry artifacts"
            )
        if not bindings:
            continue
        scope = _evidence_scope(result)
        grouped[scope].append(
            {
                "validation_id": result.get("id"),
                "check": result.get("check"),
                "status": result.get("status"),
                "generation": result.get("generation"),
                "producer": result.get("producer"),
                "target": result.get("target"),
                "artifacts": bindings,
            }
        )
    for records in grouped.values():
        records.sort(key=lambda item: item["validation_id"])
    return {
        "schema_version": ENGINEERING_EVIDENCE_SCHEMA,
        "geometry": grouped["geometry"],
        "assembly": grouped["assembly"],
    }


def verify_package(zip_path: Path) -> None:
    """Independently verify package membership, ownership, and hash closure."""
    try:
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
            duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
            if duplicates:
                raise PackagingError(f"package contains duplicate member names: {duplicates}")

            member_aliases: dict[str, str] = {}
            for name in names:
                _safe_member_name(name)
                alias = _alias_key(name)
                if not alias or alias in member_aliases:
                    other = member_aliases.get(alias, "<empty alias>")
                    raise PackagingError(
                        f"package contains aliasing member names: {other!r} and {name!r}"
                    )
                member_aliases[alias] = name

            try:
                manifest = json.loads(archive.read("manifest.json"))
                files = manifest["files"]
                if not isinstance(manifest, dict) or not isinstance(files, list):
                    raise TypeError("files must be a list")
                declared_names = [entry["file"] for entry in files]
            except (KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise PackagingError(f"invalid package manifest: {exc}") from exc

            run_id = manifest.get("run")
            if not isinstance(run_id, str) or not run_id.strip():
                raise PackagingError("invalid package manifest: run must be non-empty")
            evidence_generation = manifest.get("evidence_generation")
            if evidence_generation is not None and (
                not isinstance(evidence_generation, str) or not evidence_generation.strip()
            ):
                raise PackagingError("invalid package manifest: evidence_generation must be a string")
            if manifest.get("hash_algo") != "sha256":
                raise PackagingError("invalid package manifest: hash_algo must be sha256")
            schema_version = manifest.get("schema_version")
            if schema_version not in {*LEGACY_PACKAGE_SCHEMAS, PACKAGE_SCHEMA}:
                raise PackagingError("invalid package manifest: unsupported schema_version")
            if schema_version == PACKAGE_SCHEMA and manifest.get("lifecycle") != _package_lifecycle():
                raise PackagingError("invalid package manifest: lifecycle claim mismatch")
            replay_complete = manifest.get("replay_complete")
            if replay_complete is not (evidence_generation is not None):
                raise PackagingError("invalid package manifest: replay completeness mismatch")

            duplicate_declarations = sorted(
                name for name, count in Counter(declared_names).items() if count > 1
            )
            if duplicate_declarations:
                raise PackagingError(
                    f"package manifest contains duplicate file names: {duplicate_declarations}"
                )
            declared_aliases: dict[str, str] = {}
            for name in declared_names:
                _safe_member_name(name)
                alias = _alias_key(name)
                if not alias or alias in declared_aliases:
                    other = declared_aliases.get(alias, "<empty alias>")
                    raise PackagingError(
                        f"package manifest contains aliasing file names: {other!r} and {name!r}"
                    )
                declared_aliases[alias] = name

            expected_members = set(declared_names) | {"manifest.json"}
            members = set(names)
            if members != expected_members:
                raise PackagingError(
                    f"package member set mismatch: expected {sorted(expected_members)}, "
                    f"got {sorted(members)}"
                )

            artifact_ids: set[str] = set()
            source_aliases: dict[str, str] = {}
            registered_kinds: set[str] = set()
            generated_members: set[str] = set()
            registered_entries: dict[str, tuple[dict[str, Any], bytes]] = {}
            state_manifest_entry: tuple[dict[str, Any], bytes] | None = None
            state_entity_entries: dict[str, tuple[dict[str, Any], bytes]] = {}
            input_entries: dict[str, tuple[dict[str, Any], bytes]] = {}
            for entry in files:
                if not isinstance(entry, dict):
                    raise PackagingError("invalid package manifest entry: expected an object")
                try:
                    content = archive.read(entry["file"])
                    expected_hash = entry["sha256"]
                    kind = entry["kind"]
                    ownership = entry["ownership"]
                except (KeyError, TypeError) as exc:
                    raise PackagingError(f"invalid package manifest entry: {exc}") from exc
                if not isinstance(kind, str) or not kind:
                    raise PackagingError(f"invalid package kind: {entry['file']}")
                normalized_hash = _full_sha256(expected_hash)
                if normalized_hash is None or normalized_hash != expected_hash:
                    raise PackagingError(f"invalid package hash: {entry['file']}")
                actual_hash = hashlib.sha256(content).hexdigest()
                if actual_hash != expected_hash:
                    raise PackagingError(f"package hash mismatch: {entry['file']}")

                if not isinstance(ownership, dict):
                    raise PackagingError(f"invalid package ownership: {entry['file']}")
                owner_type = ownership.get("type")
                if owner_type == "registered_artifact":
                    artifact_id = ownership.get("artifact_id")
                    artifact_run = ownership.get("run")
                    source_path = ownership.get("source_path")
                    registered_hash = ownership.get("sha256")
                    producer = ownership.get("producer")
                    generation = ownership.get("generation")
                    expected_entry_fields = {
                        "file",
                        "kind",
                        "sha256",
                        "artifact_id",
                        "artifact_run",
                        "producer",
                        "artifact_kind",
                        "source_path",
                        "registered_sha256",
                        "ownership",
                    }
                    if set(entry) != expected_entry_fields:
                        raise PackagingError(
                            f"registered artifact manifest fields are incomplete: {entry['file']}"
                        )
                    expected_ownership = {
                        "type": "registered_artifact",
                        "run": artifact_run,
                        "generation": generation,
                        "artifact_id": artifact_id,
                        "source_path": source_path,
                        "sha256": registered_hash,
                        "producer": producer,
                    }
                    if ownership != expected_ownership:
                        raise PackagingError(
                            f"registered artifact ownership has unknown fields: {entry['file']}"
                        )
                    if artifact_run != run_id:
                        raise PackagingError(
                            f"foreign-run artifact ownership in manifest: {entry['file']}"
                        )
                    if generation != manifest.get("evidence_generation"):
                        raise PackagingError(
                            f"artifact generation ownership mismatch: {entry['file']}"
                        )
                    if not isinstance(artifact_id, str) or not artifact_id:
                        raise PackagingError(f"invalid artifact id in manifest: {entry['file']}")
                    if not isinstance(producer, str):
                        raise PackagingError(
                            f"invalid registered producer in manifest: {entry['file']}"
                        )
                    if kind not in {*ARTIFACT_KIND_SUFFIXES, "other"}:
                        raise PackagingError(
                            f"invalid registered artifact kind in manifest: {entry['file']}"
                        )
                    if artifact_id in artifact_ids:
                        raise PackagingError(f"duplicate artifact id in manifest: {artifact_id}")
                    artifact_ids.add(artifact_id)
                    if not isinstance(source_path, str):
                        raise PackagingError(
                            f"invalid registered source path in manifest: {entry['file']}"
                        )
                    source_relative = _safe_registered_path(source_path)
                    expected_suffixes = ARTIFACT_KIND_SUFFIXES.get(kind)
                    if (
                        expected_suffixes is not None
                        and source_relative.suffix.casefold() not in expected_suffixes
                    ):
                        raise PackagingError(
                            f"registered artifact suffix mismatch in manifest: {entry['file']}"
                        )
                    source_alias = _alias_key(source_path)
                    if source_alias in source_aliases:
                        raise PackagingError(
                            "registered artifact source paths alias: "
                            f"{source_aliases[source_alias]!r} and {source_path!r}"
                        )
                    source_aliases[source_alias] = source_path
                    if _full_sha256(registered_hash) != expected_hash:
                        raise PackagingError(
                            f"registered artifact hash mismatch in manifest: {entry['file']}"
                        )
                    if entry.get("artifact_kind") != kind:
                        raise PackagingError(
                            f"registered artifact kind mismatch in manifest: {entry['file']}"
                        )
                    if any(
                        (
                            entry.get("artifact_id") != artifact_id,
                            entry.get("artifact_run") != artifact_run,
                            entry.get("source_path") != source_path,
                            entry.get("registered_sha256") != registered_hash,
                            entry.get("producer") != producer,
                        )
                    ):
                        raise PackagingError(
                            f"registered artifact ownership fields disagree: {entry['file']}"
                        )
                    registered_kinds.add(kind)
                    registered_entries[artifact_id] = (entry, content)
                elif owner_type == "generation_manifest":
                    expected_entry_fields = {
                        "file",
                        "kind",
                        "sha256",
                        "generation",
                        "ownership",
                    }
                    expected_ownership = {
                        "type": "generation_manifest",
                        "run": run_id,
                        "generation": evidence_generation,
                        "sha256": expected_hash,
                    }
                    if (
                        set(entry) != expected_entry_fields
                        or entry["file"] != "state/MANIFEST.json"
                        or kind != "state_manifest"
                        or entry.get("generation") != evidence_generation
                        or ownership != expected_ownership
                        or state_manifest_entry is not None
                    ):
                        raise PackagingError("invalid generation manifest ownership")
                    state_manifest_entry = (entry, content)
                elif owner_type == "generation_entity":
                    entity_id = ownership.get("entity_id")
                    entity_type = ownership.get("entity_type")
                    generation_sha = ownership.get("sha256")
                    expected_entry_fields = {
                        "file",
                        "kind",
                        "sha256",
                        "entity_id",
                        "entity_type",
                        "generation_sha256",
                        "ownership",
                    }
                    expected_ownership = {
                        "type": "generation_entity",
                        "run": run_id,
                        "generation": evidence_generation,
                        "entity_id": entity_id,
                        "entity_type": entity_type,
                        "sha256": generation_sha,
                    }
                    if (
                        set(entry) != expected_entry_fields
                        or kind != "state_entity"
                        or not isinstance(entity_id, str)
                        or not entity_id
                        or not isinstance(entity_type, str)
                        or not entity_type
                        or _full_sha256(generation_sha) != expected_hash
                        or entry.get("entity_id") != entity_id
                        or entry.get("entity_type") != entity_type
                        or entry.get("generation_sha256") != generation_sha
                        or ownership != expected_ownership
                        or entry["file"] != f"state/entities/{entity_id}.json"
                        or entity_id in state_entity_entries
                    ):
                        raise PackagingError(
                            f"invalid generation entity ownership: {entry['file']}"
                        )
                    state_entity_entries[entity_id] = (entry, content)
                elif owner_type == "generation_input":
                    input_id = ownership.get("input_artifact_id")
                    input_kind = ownership.get("input_kind")
                    source_path = ownership.get("source_path")
                    input_sha = ownership.get("sha256")
                    provenance = ownership.get("provenance")
                    expected_entry_fields = {
                        "file",
                        "kind",
                        "sha256",
                        "input_artifact_id",
                        "input_kind",
                        "source_path",
                        "registered_sha256",
                        "provenance",
                        "ownership",
                    }
                    expected_ownership = {
                        "type": "generation_input",
                        "run": run_id,
                        "generation": evidence_generation,
                        "input_artifact_id": input_id,
                        "input_kind": input_kind,
                        "source_path": source_path,
                        "sha256": input_sha,
                        "provenance": provenance,
                    }
                    if (
                        set(entry) != expected_entry_fields
                        or not isinstance(input_id, str)
                        or not input_id
                        or input_kind not in {"board_outline", "reference_step", "supporting_document"}
                        or not isinstance(source_path, str)
                        or entry["file"] != source_path
                        or kind != f"input_{input_kind}"
                        or _full_sha256(input_sha) != expected_hash
                        or not isinstance(provenance, dict)
                        or entry.get("input_artifact_id") != input_id
                        or entry.get("input_kind") != input_kind
                        or entry.get("source_path") != source_path
                        or entry.get("registered_sha256") != input_sha
                        or entry.get("provenance") != provenance
                        or ownership != expected_ownership
                        or input_id in input_entries
                    ):
                        raise PackagingError(
                            f"invalid generation input ownership: {entry['file']}"
                        )
                    relative_input = _safe_registered_path(source_path)
                    if len(relative_input.parts) != 2 or relative_input.parts[0] != "inputs":
                        raise PackagingError(
                            f"invalid generation input path: {entry['file']}"
                        )
                    input_entries[input_id] = (entry, content)
                elif owner_type == "package_builder_generated":
                    if set(entry) != {"file", "kind", "sha256", "ownership"}:
                        raise PackagingError(
                            f"generated package manifest fields are invalid: {entry['file']}"
                        )
                    expected_ownership = {
                        "type": "package_builder_generated",
                        "run": run_id,
                        "generation": manifest.get("evidence_generation"),
                    }
                    if ownership != expected_ownership:
                        raise PackagingError(
                            f"generated package ownership mismatch: {entry['file']}"
                        )
                    if entry["file"] != "README.md" or kind != "readme":
                        raise PackagingError(
                            f"unrecognized package-builder generated member: {entry['file']}"
                        )
                    readme_template = (
                        PACKAGE_README
                        if schema_version == PACKAGE_SCHEMA
                        else LEGACY_PACKAGE_README
                    )
                    expected_readme = readme_template.format(run_id=run_id).encode()
                    if content != expected_readme:
                        raise PackagingError("generated README content mismatch")
                    generated_members.add(entry["file"])
                else:
                    raise PackagingError(f"unknown package ownership type: {entry['file']}")

            if generated_members != {"README.md"}:
                raise PackagingError("package must contain exactly one generated README.md")

            if evidence_generation is None:
                if (
                    manifest.get("state_generation") is not None
                    or state_manifest_entry is not None
                    or state_entity_entries
                    or input_entries
                ):
                    raise PackagingError("non-replay package contains generation-owned members")
            else:
                if state_manifest_entry is None:
                    raise PackagingError("replay package is missing its generation manifest")
                _state_entry, state_manifest_bytes = state_manifest_entry
                try:
                    state_manifest = json.loads(state_manifest_bytes)
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise PackagingError("invalid packaged generation manifest") from exc
                if (
                    not isinstance(state_manifest, dict)
                    or _json_bytes(state_manifest) != state_manifest_bytes
                    or state_manifest.get("complete") is not True
                    or state_manifest.get("version") != evidence_generation
                    or not isinstance(state_manifest.get("schema"), int)
                ):
                    raise PackagingError("invalid packaged generation manifest")
                generation_entity_ids = state_manifest.get("entity_ids")
                generation_entity_hashes = state_manifest.get("entity_sha256")
                if (
                    not isinstance(generation_entity_ids, list)
                    or any(
                        not isinstance(entity_id, str) or not entity_id
                        for entity_id in generation_entity_ids
                    )
                    or len(generation_entity_ids) != len(set(generation_entity_ids))
                    or not isinstance(generation_entity_hashes, dict)
                    or set(generation_entity_hashes) != set(generation_entity_ids)
                    or set(state_entity_entries) != set(generation_entity_ids)
                ):
                    raise PackagingError("packaged generation entity closure mismatch")

                parsed_entities: list[object] = []
                for entity_id in sorted(generation_entity_ids):
                    entry, content = state_entity_entries[entity_id]
                    expected_generation_sha = generation_entity_hashes[entity_id]
                    if (
                        _full_sha256(expected_generation_sha) != expected_generation_sha
                        or entry["generation_sha256"] != expected_generation_sha
                        or hashlib.sha256(content).hexdigest() != expected_generation_sha
                    ):
                        raise PackagingError(
                            f"packaged generation entity hash mismatch: {entity_id}"
                        )
                    try:
                        entity_data = json.loads(content)
                        entity = parse_entity(entity_data)
                    except (
                        KeyError,
                        TypeError,
                        ValueError,
                        json.JSONDecodeError,
                        UnicodeDecodeError,
                    ) as exc:
                        raise PackagingError(
                            f"invalid packaged generation entity: {entity_id}"
                        ) from exc
                    if (
                        entity.id != entity_id
                        or entity.type != entry["entity_type"]
                        or entity.model_dump_json(indent=2).encode() != content
                    ):
                        raise PackagingError(
                            f"packaged generation entity identity mismatch: {entity_id}"
                        )
                    parsed_entities.append(entity)

                state_entity_closure = sorted(generation_entity_hashes.items())
                expected_state_generation = {
                    "schema": state_manifest["schema"],
                    "version": evidence_generation,
                    "parent": state_manifest.get("parent"),
                    "state_hash": state_manifest.get("state_hash"),
                    "engine_version": state_manifest.get("engine_version"),
                    "complete": True,
                    "manifest_sha256": hashlib.sha256(state_manifest_bytes).hexdigest(),
                    "entity_count": len(parsed_entities),
                    "entities_sha256": _hash_json(state_entity_closure),
                }
                if manifest.get("state_generation") != expected_state_generation:
                    raise PackagingError("package state-generation summary mismatch")
                if state_manifest.get("engine_version") != manifest.get("engine_version"):
                    raise PackagingError("package and state engine versions disagree")

                snapshot_runs = [
                    entity
                    for entity in parsed_entities
                    if isinstance(entity, DesignRun) and entity.id == run_id
                ]
                if len(snapshot_runs) != 1:
                    raise PackagingError("packaged generation does not own exactly one run")
                snapshot_run = snapshot_runs[0]
                if (
                    snapshot_run.final_version != evidence_generation
                    or snapshot_run.result != manifest.get("result")
                ):
                    raise PackagingError("packaged run does not match generation metadata")

                expected_artifacts = {
                    entity.id: entity
                    for entity in parsed_entities
                    if isinstance(entity, Artifact)
                    and entity.run == run_id
                    and not entity.stale
                    and entity.kind != "package_zip"
                }
                if set(registered_entries) != set(expected_artifacts):
                    raise PackagingError(
                        "registered package artifacts do not close over the generation"
                    )
                for artifact_id, (entry, _content) in registered_entries.items():
                    artifact = expected_artifacts[artifact_id]
                    if any(
                        (
                            artifact.kind != entry["kind"],
                            artifact.path != entry["source_path"],
                            artifact.sha256 != entry["registered_sha256"],
                            artifact.producer != entry["producer"],
                            artifact.run != entry["artifact_run"],
                        )
                    ):
                        raise PackagingError(
                            f"registered artifact disagrees with generation: {artifact_id}"
                        )

                expected_inputs = {
                    entity.id: entity
                    for entity in parsed_entities
                    if isinstance(entity, InputArtifact)
                }
                if set(input_entries) != set(expected_inputs):
                    raise PackagingError("packaged inputs do not close over the generation")
                for input_id, (entry, _content) in input_entries.items():
                    input_artifact = expected_inputs[input_id]
                    if any(
                        (
                            input_artifact.kind != entry["input_kind"],
                            input_artifact.path != entry["source_path"],
                            input_artifact.sha256 != entry["registered_sha256"],
                            input_artifact.provenance != entry["provenance"],
                        )
                    ):
                        raise PackagingError(
                            f"packaged input disagrees with generation: {input_id}"
                        )

                expected_validation = _validation_evidence(parsed_entities, snapshot_run)
                if manifest.get("validation_evidence") != expected_validation:
                    raise PackagingError("packaged validation evidence disagrees with generation")

            if schema_version == PACKAGE_SCHEMA:
                validation_records = manifest.get("validation_evidence")
                if not isinstance(validation_records, list) or any(
                    not isinstance(item, dict) for item in validation_records
                ):
                    raise PackagingError("package validation evidence must be a list of objects")
                artifact_records = {
                    artifact_id: entry
                    for artifact_id, (entry, _content) in registered_entries.items()
                }
                expected_engineering_evidence = _hash_bound_validation_evidence(
                    validation_records,
                    artifact_records,
                )
                if manifest.get("engineering_evidence") != expected_engineering_evidence:
                    raise PackagingError("package engineering evidence binding mismatch")

            required_kinds = manifest.get("required_artifact_kinds")
            if (
                not isinstance(required_kinds, list)
                or any(not isinstance(kind, str) or not kind for kind in required_kinds)
                or len(required_kinds) != len(set(required_kinds))
                or "step" not in required_kinds
            ):
                raise PackagingError("invalid required artifact-kind closure")
            missing_required = set(required_kinds) - registered_kinds
            if missing_required:
                raise PackagingError(
                    f"package is missing required registered kinds: {sorted(missing_required)}"
                )

            expected_summary = dict(Counter(entry["kind"] for entry in files))
            if manifest.get("contents_summary") != expected_summary:
                raise PackagingError("package contents summary mismatch")

            closure = sorted((entry["file"], entry["sha256"]) for entry in files)
            actual_closure = hashlib.sha256(
                json.dumps(closure, sort_keys=True).encode()
            ).hexdigest()
            if actual_closure != manifest.get("files_sha256"):
                raise PackagingError("package manifest closure mismatch")

            ownership_closure = sorted(
                (entry["file"], entry["ownership"]) for entry in files
            )
            actual_ownership_closure = hashlib.sha256(
                json.dumps(ownership_closure, sort_keys=True).encode()
            ).hexdigest()
            if actual_ownership_closure != manifest.get("ownership_sha256"):
                raise PackagingError("package ownership closure mismatch")

            artifact_closure = sorted(
                (
                    entry["artifact_id"],
                    entry["artifact_run"],
                    entry["source_path"],
                    entry["registered_sha256"],
                    entry["file"],
                )
                for entry in files
                if entry["ownership"]["type"] == "registered_artifact"
            )
            actual_artifact_closure = hashlib.sha256(
                json.dumps(artifact_closure, sort_keys=True).encode()
            ).hexdigest()
            if actual_artifact_closure != manifest.get("registered_artifacts_sha256"):
                raise PackagingError("registered artifact closure mismatch")
    except zipfile.BadZipFile as exc:
        raise PackagingError(f"invalid package zip: {zip_path}") from exc


def build_run_package(
    rundir: RunDir,
    run: DesignRun,
    store,
    required_kinds: set[str] | None = None,
    evidence_generation: str | None = None,
) -> Path:
    from common.version import ENGINE_VERSION

    if required_kinds is None:
        required_kinds = REQUIRED_KINDS

    generation_record: dict[str, Any] | None = None
    generation_payloads: list[tuple[object, bytes]] = []
    if evidence_generation is not None:
        entities, generation_record, generation_payloads = _load_generation_snapshot(
            store, evidence_generation, run
        )
    else:
        entities = list(store.all_entities())
    all_artifacts = [entity for entity in entities if isinstance(entity, Artifact)]
    artifacts = sorted(
        (
            entity
            for entity in all_artifacts
            if isinstance(entity, Artifact)
            and entity.run == run.id
            and not entity.stale
            and entity.kind != "package_zip"
        ),
        key=lambda artifact: (artifact.kind, artifact.producer, artifact.id),
    )
    kinds = {artifact.kind for artifact in artifacts}
    missing = required_kinds - kinds
    if missing:
        raise PackagingError(f"package incomplete, missing artifact kinds: {sorted(missing)}")
    if "step" not in kinds:
        raise PackagingError("package incomplete: no STEP exports registered")

    duplicate_artifact_ids = sorted(
        artifact_id
        for artifact_id, count in Counter(artifact.id for artifact in artifacts).items()
        if count > 1
    )
    if duplicate_artifact_ids:
        raise PackagingError(f"duplicate registered artifact ids: {duplicate_artifact_ids}")

    manifest: dict[str, Any] = {
        "schema_version": PACKAGE_SCHEMA,
        "run": run.id,
        "result": run.result,
        "engine_version": ENGINE_VERSION,
        "evidence_generation": evidence_generation,
        "replay_complete": evidence_generation is not None,
        "state_generation": None,
        "required_artifact_kinds": sorted(set(required_kinds) | {"step"}),
        "validation_evidence": _validation_evidence(entities, run),
        "lifecycle": _package_lifecycle(),
        "files": [],
    }
    archive_entries: list[tuple[str, bytes]] = []
    seen = {"manifest.json"}
    seen_aliases = {_alias_key("manifest.json"): "manifest.json"}
    selected_sources: dict[Path, str] = {}
    selected_source_aliases: dict[str, str] = {}

    def add_bytes(
        content: bytes,
        arc_path: str,
        kind: str,
        *,
        artifact: Artifact | None = None,
        registered_sha: str | None = None,
        ownership: dict[str, Any] | None = None,
        extra_fields: dict[str, Any] | None = None,
    ) -> None:
        arc_path = _safe_member_name(arc_path)
        if arc_path in seen:
            raise PackagingError(f"duplicate logical archive name: {arc_path}")
        alias = _alias_key(arc_path)
        if not alias or alias in seen_aliases:
            other = seen_aliases.get(alias, "<empty alias>")
            raise PackagingError(
                f"aliasing logical archive names: {other!r} and {arc_path!r}"
            )
        seen.add(arc_path)
        seen_aliases[alias] = arc_path

        content_sha = hashlib.sha256(content).hexdigest()
        entry: dict[str, Any] = {"file": arc_path, "kind": kind, "sha256": content_sha}
        if artifact is not None:
            if ownership is not None or extra_fields is not None:
                raise PackagingError("registered artifacts cannot override ownership")
            if registered_sha != content_sha:
                raise PackagingError(
                    f"registered artifact {artifact.id} changed during package planning"
                )
            entry.update(
                {
                    "artifact_id": artifact.id,
                    "artifact_run": artifact.run,
                    "producer": artifact.producer,
                    "artifact_kind": artifact.kind,
                    "source_path": artifact.path,
                    "registered_sha256": registered_sha,
                    "ownership": {
                        "type": "registered_artifact",
                        "run": artifact.run,
                        "generation": evidence_generation,
                        "artifact_id": artifact.id,
                        "source_path": artifact.path,
                        "sha256": registered_sha,
                        "producer": artifact.producer,
                    },
                }
            )
        elif ownership is not None:
            entry.update(extra_fields or {})
            entry["ownership"] = ownership
        else:
            if extra_fields is not None:
                raise PackagingError("generated package member has unexpected fields")
            entry["ownership"] = {
                "type": "package_builder_generated",
                "run": run.id,
                "generation": evidence_generation,
            }
        archive_entries.append((arc_path, content))
        manifest["files"].append(entry)

    # Preflight every selected registered artifact before creating the ZIP. The
    # bytes read here are the bytes later written, eliminating a hash/write race.
    for artifact in artifacts:
        resolved, content, registered_sha = _read_registered_artifact(rundir, artifact)
        if resolved in selected_sources:
            raise PackagingError(
                f"registered artifact source alias: {selected_sources[resolved]} and {artifact.id}"
            )
        selected_sources[resolved] = artifact.id
        source_alias = _alias_key(artifact.path)
        if not source_alias or source_alias in selected_source_aliases:
            other = selected_source_aliases.get(source_alias, "<empty alias>")
            raise PackagingError(
                f"registered artifact path aliases: {other!r} and {artifact.path!r}"
            )
        selected_source_aliases[source_alias] = artifact.path
        add_bytes(
            content,
            _artifact_arcname(artifact),
            artifact.kind,
            artifact=artifact,
            registered_sha=registered_sha,
        )

    registered_manifest_entries = {
        entry["artifact_id"]: entry
        for entry in manifest["files"]
        if entry["ownership"]["type"] == "registered_artifact"
    }
    manifest["engineering_evidence"] = _hash_bound_validation_evidence(
        manifest["validation_evidence"],
        registered_manifest_entries,
    )

    if evidence_generation is not None:
        assert generation_record is not None
        generation_manifest_bytes = _json_bytes(generation_record)
        generation_manifest_sha = hashlib.sha256(generation_manifest_bytes).hexdigest()
        generation_entity_hashes = generation_record["entity_sha256"]
        state_entity_closure = sorted(generation_entity_hashes.items())
        state_entity_closure_sha = _hash_json(state_entity_closure)
        manifest["state_generation"] = {
            "schema": generation_record["schema"],
            "version": evidence_generation,
            "parent": generation_record.get("parent"),
            "state_hash": generation_record.get("state_hash"),
            "engine_version": generation_record.get("engine_version"),
            "complete": True,
            "manifest_sha256": generation_manifest_sha,
            "entity_count": len(generation_payloads),
            "entities_sha256": state_entity_closure_sha,
        }
        add_bytes(
            generation_manifest_bytes,
            "state/MANIFEST.json",
            "state_manifest",
            ownership={
                "type": "generation_manifest",
                "run": run.id,
                "generation": evidence_generation,
                "sha256": generation_manifest_sha,
            },
            extra_fields={"generation": evidence_generation},
        )

        for entity, payload in sorted(
            generation_payloads, key=lambda item: getattr(item[0], "id")
        ):
            entity_id = entity.id
            entity_type = entity.type
            generation_sha = generation_entity_hashes[entity_id]
            add_bytes(
                payload,
                f"state/entities/{entity_id}.json",
                "state_entity",
                ownership={
                    "type": "generation_entity",
                    "run": run.id,
                    "generation": evidence_generation,
                    "entity_id": entity_id,
                    "entity_type": entity_type,
                    "sha256": generation_sha,
                },
                extra_fields={
                    "entity_id": entity_id,
                    "entity_type": entity_type,
                    "generation_sha256": generation_sha,
                },
            )

        input_sources: dict[Path, str] = {}
        input_source_aliases: dict[str, str] = {}
        for input_artifact in sorted(
            (entity for entity in entities if isinstance(entity, InputArtifact)),
            key=lambda entity: entity.id,
        ):
            resolved, content, input_sha = _read_input_artifact(rundir, input_artifact)
            if resolved in input_sources:
                raise PackagingError(
                    "input artifact source alias: "
                    f"{input_sources[resolved]} and {input_artifact.id}"
                )
            input_sources[resolved] = input_artifact.id
            source_alias = _alias_key(input_artifact.path)
            if not source_alias or source_alias in input_source_aliases:
                other = input_source_aliases.get(source_alias, "<empty alias>")
                raise PackagingError(
                    f"input artifact path aliases: {other!r} and {input_artifact.path!r}"
                )
            input_source_aliases[source_alias] = input_artifact.path
            provenance = input_artifact.model_dump(mode="json")["provenance"]
            add_bytes(
                content,
                input_artifact.path,
                f"input_{input_artifact.kind}",
                ownership={
                    "type": "generation_input",
                    "run": run.id,
                    "generation": evidence_generation,
                    "input_artifact_id": input_artifact.id,
                    "input_kind": input_artifact.kind,
                    "source_path": input_artifact.path,
                    "sha256": input_sha,
                    "provenance": provenance,
                },
                extra_fields={
                    "input_artifact_id": input_artifact.id,
                    "input_kind": input_artifact.kind,
                    "source_path": input_artifact.path,
                    "registered_sha256": input_sha,
                    "provenance": provenance,
                },
            )

    # Unregistered discovery is deliberately excluded.  Optional preview,
    # attempt, and state bytes ship only when represented by a same-run,
    # non-stale Artifact with a full digest, just like required outputs.

    readme = PACKAGE_README.format(run_id=run.id).encode()
    add_bytes(readme, "README.md", "readme")

    manifest["files"].sort(key=lambda file: file["file"])
    archive_entries.sort(key=lambda item: item[0])
    manifest["contents_summary"] = dict(Counter(file["kind"] for file in manifest["files"]))
    # Manifest closure: a single digest over every (file, full-sha256) entry.
    # A verifier recomputes each extracted file's sha256, rebuilds this list and
    # this digest, and any tamper (content or dropped/added file) breaks it.
    manifest["hash_algo"] = "sha256"
    closure = sorted((file["file"], file["sha256"]) for file in manifest["files"])
    manifest["files_sha256"] = hashlib.sha256(
        json.dumps(closure, sort_keys=True).encode()
    ).hexdigest()
    ownership_closure = sorted(
        (file["file"], file["ownership"]) for file in manifest["files"]
    )
    manifest["ownership_sha256"] = hashlib.sha256(
        json.dumps(ownership_closure, sort_keys=True).encode()
    ).hexdigest()
    artifact_closure = sorted(
        (
            file["artifact_id"],
            file["artifact_run"],
            file["source_path"],
            file["registered_sha256"],
            file["file"],
        )
        for file in manifest["files"]
        if file["ownership"]["type"] == "registered_artifact"
    )
    manifest["registered_artifacts_sha256"] = hashlib.sha256(
        json.dumps(artifact_closure, sort_keys=True).encode()
    ).hexdigest()

    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    out = rundir.artifacts / "package.zip"
    temporary = rundir.artifacts / "package.zip.tmp"
    temporary.unlink(missing_ok=True)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for arc_path, content in archive_entries:
                _write_zip_member(archive, arc_path, content)
            _write_zip_member(archive, "manifest.json", _json_bytes(manifest))
        with temporary.open("rb") as package_file:
            os.fsync(package_file.fileno())
        verify_package(temporary)
        os.replace(temporary, out)
        with out.open("rb") as package_file:
            os.fsync(package_file.fileno())
        directory_fd = os.open(rundir.artifacts, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)
    return out
