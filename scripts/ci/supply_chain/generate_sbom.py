#!/usr/bin/env python3
"""Create and validate deterministic, lock-bound SPDX 2.3 JSON documents."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib
from typing import Any
from urllib.parse import quote


_HASH = re.compile(r"--hash=(sha256|sha384|sha512):([0-9a-fA-F]+)")
_REQUIREMENT = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\]+)")
_CHECKSUM_LENGTH = {"SHA256": 64, "SHA384": 96, "SHA512": 128}


@dataclass(frozen=True)
class Component:
    """A source-distinguished package and its exact locked material identity."""

    key: str
    name: str
    version: str
    download_location: str = "NOASSERTION"
    source_info: str | None = None
    purl: str | None = None
    checksum: tuple[str, str] | None = None
    locked_hashes: tuple[tuple[str, str], ...] = ()


def _canonical_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).casefold()


def _source_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _hash_record(value: str) -> tuple[str, str]:
    algorithm, separator, digest = value.partition(":")
    normalized = algorithm.upper().replace("-", "")
    if not separator or normalized not in _CHECKSUM_LENGTH:
        raise ValueError("locked artifact has an unsupported checksum")
    digest = digest.casefold()
    if len(digest) != _CHECKSUM_LENGTH[normalized] or not re.fullmatch(r"[0-9a-f]+", digest):
        raise ValueError("locked artifact has a malformed checksum")
    return normalized, digest


def _purl(ecosystem: str, name: str, version: str) -> str:
    package_type = {
        "python": "pypi",
        "python-build": "pypi",
        "rust": "cargo",
        "javascript": "npm",
    }.get(ecosystem, ecosystem)
    normalized = _canonical_name(name) if package_type == "pypi" else name
    return f"pkg:{package_type}/{quote(normalized, safe='@/')}@{quote(version, safe='') }"


def _uv_components(source: Path, ecosystem: str) -> tuple[list[Component], set[tuple[str, str]]]:
    data = tomllib.loads(source.read_text())
    raw_packages = data.get("package", [])
    components: list[Component] = []
    raw_by_key: dict[str, dict[str, Any]] = {}
    candidates: dict[str, list[str]] = {}

    for raw in raw_packages:
        name = str(raw["name"])
        version = str(raw["version"])
        source_record = raw.get("source", {"workspace": True})
        identity = _source_key(
            {
                "name": _canonical_name(name),
                "version": version,
                "source": source_record,
            }
        )
        if identity in raw_by_key:
            raise ValueError("uv lock contains a duplicate source-qualified package")
        raw_by_key[identity] = raw
        candidates.setdefault(_canonical_name(name), []).append(identity)

        artifacts = []
        if isinstance(raw.get("sdist"), dict):
            artifacts.append(raw["sdist"])
        artifacts.extend(item for item in raw.get("wheels", []) if isinstance(item, dict))
        locked_hashes = tuple(
            sorted(
                {
                    _hash_record(str(item["hash"]))
                    for item in artifacts
                    if isinstance(item.get("hash"), str)
                }
            )
        )
        sdist = raw.get("sdist") if isinstance(raw.get("sdist"), dict) else None
        checksum = (
            _hash_record(str(sdist["hash"]))
            if sdist is not None and isinstance(sdist.get("hash"), str)
            else None
        )
        registry = source_record.get("registry") if isinstance(source_record, dict) else None
        download = (
            str(sdist["url"])
            if sdist is not None and isinstance(sdist.get("url"), str)
            else str(registry)
            if isinstance(registry, str)
            else "NOASSERTION"
        )
        source_info = (
            f"uv registry source: {registry}"
            if isinstance(registry, str)
            else "Repository workspace package recorded by uv.lock"
        )
        components.append(
            Component(
                key=identity,
                name=name,
                version=version,
                download_location=download,
                source_info=source_info,
                purl=_purl(ecosystem, name, version) if isinstance(registry, str) else None,
                checksum=checksum,
                locked_hashes=locked_hashes,
            )
        )

    edges: set[tuple[str, str]] = set()
    for parent_key, raw in raw_by_key.items():
        for dependency in raw.get("dependencies", []):
            if not isinstance(dependency, dict) or not isinstance(dependency.get("name"), str):
                raise ValueError("uv lock contains a malformed dependency")
            matches = list(candidates.get(_canonical_name(dependency["name"]), ()))
            if "version" in dependency:
                matches = [
                    key
                    for key in matches
                    if str(raw_by_key[key]["version"]) == str(dependency["version"])
                ]
            if "source" in dependency:
                expected_source = _source_key(dependency["source"])
                matches = [
                    key
                    for key in matches
                    if _source_key(raw_by_key[key].get("source", {"workspace": True}))
                    == expected_source
                ]
            if len(matches) != 1:
                raise ValueError("uv dependency does not resolve to exactly one locked source")
            edges.add((parent_key, matches[0]))
    return components, edges


def _requirement_components(
    source: Path, ecosystem: str
) -> tuple[list[Component], set[tuple[str, str]]]:
    records: list[tuple[str, list[str]]] = []
    current: tuple[str, list[str]] | None = None
    for raw_line in source.read_text().splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not raw_line[0].isspace():
            if current is not None:
                records.append(current)
            current = (stripped, [])
        elif current is None:
            raise ValueError("hash-locked requirement begins with a continuation")
        if current is not None:
            current[1].extend(f"{algorithm}:{digest}" for algorithm, digest in _HASH.findall(raw_line))
    if current is not None:
        records.append(current)

    components = []
    for requirement, hashes in records:
        match = _REQUIREMENT.fullmatch(requirement.removesuffix("\\").strip().split(";", 1)[0].strip())
        if not match:
            raise ValueError(f"unsupported locked requirement line: {requirement!r}")
        name, version = match.groups()
        locked_hashes = tuple(sorted({_hash_record(value) for value in hashes}))
        if not locked_hashes:
            raise ValueError(f"requirement {name!r} is not hash locked")
        key = _source_key(
            {
                "name": _canonical_name(name),
                "version": version,
                "source": "hashed-requirements",
                "hashes": locked_hashes,
            }
        )
        components.append(
            Component(
                key=key,
                name=name,
                version=version,
                source_info="All permitted distribution hashes from the committed requirements lock",
                purl=_purl(ecosystem, name, version),
                checksum=locked_hashes[0] if len(locked_hashes) == 1 else None,
                locked_hashes=locked_hashes,
            )
        )
    return components, set()


def _cargo_components(source: Path, ecosystem: str) -> tuple[list[Component], set[tuple[str, str]]]:
    data = json.loads(source.read_text())
    raw_packages = data.get("packages", [])
    components = []
    raw_to_stable: dict[str, str] = {}
    for raw in raw_packages:
        raw_package_id = str(
            raw.get("id")
            or _source_key(
                {
                    "name": raw["name"],
                    "version": raw["version"],
                    "source": raw.get("source"),
                }
            )
        )
        source_value = raw.get("source")
        source_text = str(source_value) if source_value is not None else None
        package_id = (
            raw_package_id
            if source_text
            else _source_key(
                {
                    "name": raw["name"],
                    "version": raw["version"],
                    "source": "workspace",
                }
            )
        )
        if raw_package_id in raw_to_stable or package_id in raw_to_stable.values():
            raise ValueError("cargo metadata contains a duplicate source-qualified package")
        raw_to_stable[raw_package_id] = package_id
        if source_text and source_text.startswith("registry+"):
            download = source_text.removeprefix("registry+")
        elif source_text and source_text.startswith("git+"):
            download = source_text.removeprefix("git+")
        else:
            download = "NOASSERTION"
        components.append(
            Component(
                key=package_id,
                name=str(raw["name"]),
                version=str(raw["version"]),
                download_location=download,
                source_info=(
                    f"Cargo package source: {source_text}"
                    if source_text
                    else "Repository workspace package recorded by cargo metadata"
                ),
                purl=(
                    _purl(ecosystem, str(raw["name"]), str(raw["version"]))
                    if source_text and source_text.startswith("registry+")
                    else None
                ),
            )
        )
    edges = {
        (raw_to_stable[str(node["id"])], raw_to_stable[str(dependency)])
        for node in data.get("resolve", {}).get("nodes", [])
        for dependency in node.get("dependencies", [])
        if str(node["id"]) in raw_to_stable and str(dependency) in raw_to_stable
    }
    return components, edges


def _npm_components(source: Path, ecosystem: str) -> tuple[list[Component], set[tuple[str, str]]]:
    data = json.loads(source.read_text())
    components = []
    for path, raw in sorted(data.get("packages", {}).items()):
        if not path:
            continue
        name = str(raw.get("name") or path.rsplit("node_modules/", 1)[-1])
        version = str(raw.get("version", "unknown"))
        resolved = raw.get("resolved")
        integrity = raw.get("integrity")
        checksum = None
        locked_hashes: tuple[tuple[str, str], ...] = ()
        if isinstance(integrity, str):
            # npm integrity values are base64, while SPDX checksumValue is hex.
            # Preserve the exact SRI as source information instead of relabeling it.
            source_info = f"npm lock path: {path}; integrity: {integrity}"
        else:
            source_info = f"npm lock path: {path}"
        components.append(
            Component(
                key=path,
                name=name,
                version=version,
                download_location=str(resolved) if isinstance(resolved, str) else "NOASSERTION",
                source_info=source_info,
                purl=_purl(ecosystem, name, version),
                checksum=checksum,
                locked_hashes=locked_hashes,
            )
        )
    return components, set()


def inventory(ecosystem: str, source: Path) -> tuple[list[Component], set[tuple[str, str]]]:
    if source.name == "uv.lock":
        return _uv_components(source, ecosystem)
    if source.suffix == ".lock" and source.name != "package-lock.json":
        return _requirement_components(source, ecosystem)
    if source.name == "package-lock.json":
        return _npm_components(source, ecosystem)
    return _cargo_components(source, ecosystem)


def packages(source: Path) -> list[tuple[str, str]]:
    """Compatibility inventory used by lightweight callers and older tests."""

    ecosystem = "python" if source.name == "uv.lock" else "javascript" if source.name == "package-lock.json" else "rust"
    components, _ = inventory(ecosystem, source)
    return [(item.name, item.version) for item in components]


def source_epoch() -> int:
    configured = os.environ.get("SOURCE_DATE_EPOCH")
    if configured is not None:
        return int(configured)
    return int(
        subprocess.check_output(["git", "show", "-s", "--format=%ct", "HEAD"], text=True).strip()
    )


def package(spdx_id: str, component: Component) -> dict[str, Any]:
    value: dict[str, Any] = {
        "SPDXID": spdx_id,
        "name": component.name,
        "versionInfo": component.version,
        "downloadLocation": component.download_location,
        "filesAnalyzed": False,
        "licenseConcluded": "NOASSERTION",
        "licenseDeclared": "NOASSERTION",
        "copyrightText": "NOASSERTION",
    }
    if component.source_info:
        value["sourceInfo"] = component.source_info
    if component.purl:
        value["externalRefs"] = [
            {
                "referenceCategory": "PACKAGE-MANAGER",
                "referenceType": "purl",
                "referenceLocator": component.purl,
            }
        ]
    if component.checksum:
        algorithm, checksum = component.checksum
        value["checksums"] = [{"algorithm": algorithm, "checksumValue": checksum}]
    if component.locked_hashes:
        rendered = ", ".join(
            f"{algorithm.casefold()}:{checksum}"
            for algorithm, checksum in component.locked_hashes
        )
        value["comment"] = f"Locked distribution checksums: {rendered}"
    return value


def document(ecosystem: str, source: Path) -> dict[str, Any]:
    components, edges = inventory(ecosystem, source)
    if not components:
        raise ValueError("SBOM input contains no packages")
    by_key = {item.key: item for item in components}
    if len(by_key) != len(components):
        raise ValueError("SBOM input contains duplicate source-qualified packages")
    ordered = sorted(components, key=lambda item: (item.name.casefold(), item.version, item.key))
    ids = {
        item.key: f"SPDXRef-{ecosystem}-{_digest(item.key)[:20]}"
        for item in ordered
    }
    if len(set(ids.values())) != len(ids):
        raise ValueError("SBOM package identifier collision")
    epoch = source_epoch()
    normalized_inventory = json.dumps(
        {
            "ecosystem": ecosystem,
            "components": [item.__dict__ for item in ordered],
            "dependencies": sorted(edges),
            "sourceEpoch": epoch,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    content_hash = hashlib.sha256(normalized_inventory).hexdigest()
    created = datetime.fromtimestamp(epoch, UTC).isoformat().replace("+00:00", "Z")
    package_entries = [package(ids[item.key], item) for item in ordered]
    package_ids = [item["SPDXID"] for item in package_entries]
    relationships = [
        {
            "spdxElementId": "SPDXRef-DOCUMENT",
            "relationshipType": "DESCRIBES",
            "relatedSpdxElement": package_id,
        }
        for package_id in package_ids
    ]
    relationships.extend(
        {
            "spdxElementId": ids[parent],
            "relationshipType": "DEPENDS_ON",
            "relatedSpdxElement": ids[dependency],
        }
        for parent, dependency in sorted(edges, key=lambda pair: (ids[pair[0]], ids[pair[1]]))
    )
    result = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"lattice-{ecosystem}-sbom",
        "documentNamespace": f"https://lattice.local/sbom/{ecosystem}/{content_hash}",
        "creationInfo": {
            "created": created,
            "creators": ["Tool: lattice-supply-chain"],
        },
        "documentDescribes": package_ids,
        "packages": package_entries,
        "relationships": relationships,
    }
    return result


def validate(data: dict[str, Any]) -> None:
    required = {
        "spdxVersion",
        "dataLicense",
        "SPDXID",
        "name",
        "documentNamespace",
        "creationInfo",
        "documentDescribes",
        "packages",
        "relationships",
    }
    if required - data.keys() or data.get("spdxVersion") != "SPDX-2.3":
        raise ValueError("invalid SPDX document header")
    if data.get("SPDXID") != "SPDXRef-DOCUMENT":
        raise ValueError("invalid SPDX document identifier")
    creation = data.get("creationInfo", {})
    if not creation.get("created") or not creation.get("creators"):
        raise ValueError("invalid SPDX creation information")
    package_required = {"SPDXID", "downloadLocation", "name"}
    if any(package_required - item.keys() for item in data.get("packages", [])):
        raise ValueError("invalid SPDX package")
    package_ids = [item["SPDXID"] for item in data.get("packages", [])]
    if not package_ids or len(package_ids) != len(set(package_ids)):
        raise ValueError("invalid SPDX package IDs")
    known = set(package_ids)
    described = data.get("documentDescribes", [])
    if not described or set(described) != known:
        raise ValueError("invalid SPDX described package")
    for item in data.get("packages", []):
        for checksum in item.get("checksums", []):
            algorithm = checksum.get("algorithm")
            digest = checksum.get("checksumValue")
            if (
                algorithm not in _CHECKSUM_LENGTH
                or not isinstance(digest, str)
                or len(digest) != _CHECKSUM_LENGTH[algorithm]
                or not re.fullmatch(r"[0-9a-f]+", digest)
            ):
                raise ValueError("invalid SPDX package checksum")
        for reference in item.get("externalRefs", []):
            if set(reference) != {
                "referenceCategory",
                "referenceType",
                "referenceLocator",
            } or reference["referenceCategory"] != "PACKAGE-MANAGER":
                raise ValueError("invalid SPDX package external reference")
    for relation in data.get("relationships", []):
        if {"spdxElementId", "relatedSpdxElement", "relationshipType"} - relation.keys():
            raise ValueError("invalid SPDX relationship")
        if (
            relation["spdxElementId"] not in known | {"SPDXRef-DOCUMENT"}
            or relation["relatedSpdxElement"] not in known
            or relation["relationshipType"] not in {"DESCRIBES", "DEPENDS_ON"}
        ):
            raise ValueError("invalid SPDX relationship target")
    relationship_describes = {
        item["relatedSpdxElement"]
        for item in data.get("relationships", [])
        if item["spdxElementId"] == "SPDXRef-DOCUMENT"
        and item["relationshipType"] == "DESCRIBES"
    }
    if relationship_describes != set(described):
        raise ValueError("SPDX document does not describe every package")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ecosystem", required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--validate",
        action="store_true",
        help="validate the generated document before writing (validation is always enforced)",
    )
    args = parser.parse_args()
    result = document(args.ecosystem, args.input)
    validate(result)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
