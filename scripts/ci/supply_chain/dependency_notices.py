#!/usr/bin/env python3
"""Generate and validate deterministic, lock-bound dependency license inventories."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import sysconfig
import tarfile
import tomllib
from typing import Any


ROOT = Path(__file__).resolve().parents[3]
PYTHON_LOCK = Path("uv.lock")
RUST_LOCK = Path("apps/macos/Cargo.lock")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
NOTICE_FILE_RE = re.compile(
    r"^(?:authors|copyright|license|licenses|copying|notice|unlicense)"
    r"(?:$|[._-].*)",
    re.IGNORECASE,
)
SOURCE_FILE_SUFFIXES = {
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".js",
    ".json",
    ".m",
    ".mm",
    ".py",
    ".rs",
    ".toml",
}
SPDX_ASSET = Path("scripts/ci/supply_chain/canonical_license_texts.v1.json")
SPDX_LICENSE_MEMBERS = {
    "Apache-2.0": "Apache-2.0",
    "CC0-1.0": "CC0-1.0",
    "MIT": "MIT",
}
PYTHON_LICENSE_CLASSIFIERS = {
    "Apache Software License": "Apache-2.0",
    "MIT License": "MIT",
}
COLORAMA_LICENSE = """Copyright (c) 2010 Jonathan Hartley
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.
* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.
* Neither the name of the copyright holder nor the names of its contributors
  may be used to endorse or promote products derived from this software
  without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical_bytes(value: Any) -> bytes:
    """Return the canonical JSON encoding used by inventory and record hashes."""

    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        + b"\n"
    )


def load_document(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("dependency notice document must be a JSON object")
    return value


def _canonical_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).casefold()


def _source_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _lock_path(ecosystem: str, requested: Path | None) -> Path:
    default = PYTHON_LOCK if ecosystem == "python" else RUST_LOCK
    if ecosystem not in {"python", "rust"}:
        raise ValueError(f"unsupported dependency ecosystem: {ecosystem}")
    candidate = requested if requested is not None else default
    if not isinstance(candidate, Path):
        raise TypeError("dependency lock path must be a pathlib.Path")
    posix = PurePosixPath(candidate.as_posix())
    if (
        posix.is_absolute()
        or not posix.parts
        or any(part in {"", ".", ".."} for part in posix.parts)
        or "\\" in candidate.as_posix()
    ):
        raise ValueError("dependency lock path must be repository-relative and normalized")
    return Path(posix.as_posix())


def source_artifact_profile(ecosystem: str) -> dict[str, str]:
    """Describe the source artifacts whose embedded notices are inventoried."""

    if ecosystem == "python":
        soabi = sysconfig.get_config_var("SOABI")
        if not isinstance(soabi, str) or not soabi.strip():
            raise ValueError("Python SOABI is unavailable")
        return {
            "implementation": platform.python_implementation(),
            "kind": "python-installed-artifacts",
            "machine": platform.machine(),
            "platform": sysconfig.get_platform(),
            "soabi": soabi,
            "system": platform.system(),
            "version": platform.python_version(),
        }
    if ecosystem == "rust":
        return {"kind": "cargo-registry-archives"}
    raise ValueError(f"unsupported dependency ecosystem: {ecosystem}")


def _external_packages(ecosystem: str, lock_path: Path) -> list[dict[str, Any]]:
    packages = tomllib.loads(lock_path.read_text(encoding="utf-8")).get("package", [])
    if ecosystem == "python":
        selected = [
            package
            for package in packages
            if isinstance(package.get("source"), dict)
            and isinstance(package["source"].get("registry"), str)
        ]
    elif ecosystem == "rust":
        selected = [
            package
            for package in packages
            if isinstance(package.get("source"), str)
            and package["source"].startswith("registry+")
        ]
    else:
        raise ValueError(f"unsupported dependency ecosystem: {ecosystem}")
    return sorted(
        selected,
        key=lambda package: (
            str(package["name"]),
            str(package["version"]),
            _source_key(package["source"]),
        ),
    )


def _artifact_hashes(ecosystem: str, package: dict[str, Any]) -> list[str]:
    if ecosystem == "rust":
        checksum = str(package.get("checksum", "")).casefold()
        if not SHA256_RE.fullmatch(checksum):
            raise ValueError(f"Rust package {package.get('name')} lacks a checksum")
        return [f"sha256:{checksum}"]

    artifacts: list[dict[str, Any]] = []
    if isinstance(package.get("sdist"), dict):
        artifacts.append(package["sdist"])
    artifacts.extend(
        artifact
        for artifact in package.get("wheels", [])
        if isinstance(artifact, dict)
    )
    hashes = sorted(
        {
            str(artifact["hash"]).casefold()
            for artifact in artifacts
            if isinstance(artifact.get("hash"), str)
        }
    )
    if not hashes or any(
        not re.fullmatch(r"sha256:[0-9a-f]{64}", digest) for digest in hashes
    ):
        raise ValueError(f"Python package {package.get('name')} lacks locked hashes")
    return hashes


def _normalized_text(raw: bytes, *, source: str) -> str:
    if len(raw) > 1024 * 1024:
        raise ValueError(f"license text is unexpectedly large: {source}")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError(f"license text is empty: {source}")
    return text + "\n"


def _add_text(
    texts: dict[str, dict[str, str]],
    raw: bytes,
    *,
    source: str,
    source_raw: bytes | None = None,
) -> dict[str, str]:
    text = _normalized_text(raw, source=source)
    digest = _sha256(text.encode("utf-8"))
    record = {"sha256": digest, "text": text}
    previous = texts.setdefault(digest, record)
    if previous != record:
        raise ValueError("license text digest collision")
    return {
        "sha256": digest,
        "source": source,
        "source_sha256": _sha256(source_raw if source_raw is not None else raw),
    }


def _spdx_license(
    identifier: str,
) -> tuple[bytes, str, bytes]:
    member = SPDX_LICENSE_MEMBERS.get(identifier)
    if member is None:
        raise ValueError(f"no canonical SPDX text is configured for {identifier}")
    asset = load_document(ROOT / SPDX_ASSET)
    if asset.get("schema_version") != 1:
        raise ValueError("canonical SPDX asset metadata is invalid")
    record = asset.get("licenses", {}).get(identifier)
    if (
        not isinstance(record, dict)
        or record.get("member") != member
        or not isinstance(record.get("provenance"), dict)
    ):
        raise ValueError(f"canonical SPDX asset is missing: {identifier}")
    relative = PurePosixPath(str(record.get("path", "")))
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"canonical SPDX asset path is unsafe: {identifier}")
    source_raw = (ROOT / relative).read_bytes()
    if _sha256(source_raw) != record.get("source_sha256"):
        raise ValueError(f"canonical SPDX source hash drift: {identifier}")
    source_text = _normalized_text(source_raw, source=relative.as_posix())
    marker = record.get("start_marker")
    if not isinstance(marker, str) or marker not in source_text:
        raise ValueError(f"canonical SPDX start marker is invalid: {identifier}")
    license_raw = source_text[source_text.index(marker) :].encode("utf-8")
    if _sha256(license_raw) != record.get("text_sha256"):
        raise ValueError(f"canonical SPDX text hash drift: {identifier}")
    return (
        license_raw,
        f"canonical-license-text:{identifier}@asset-v1/{member}",
        source_raw,
    )


def _declared_spdx_identifiers(expression: str) -> list[str]:
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9.+-]*", expression)
    identifiers = sorted(
        {
            token
            for token in tokens
            if token.upper() not in {"AND", "OR", "WITH"}
        }
    )
    if not identifiers:
        raise ValueError("declared SPDX expression contains no license identifiers")
    return identifiers


def _canonical_spdx_expression(expression: str) -> str:
    return re.sub(r"\s*/\s*", " OR ", expression.strip())


def _fallback_spdx_identifiers(expression: str) -> list[str]:
    identifiers = _declared_spdx_identifiers(expression)
    operators = re.findall(r"\b(AND|OR|WITH)\b", expression, flags=re.IGNORECASE)
    if operators and all(operator.casefold() == "or" for operator in operators):
        for preferred in ("MIT", "Apache-2.0"):
            if preferred in identifiers:
                return [preferred]
    if len(identifiers) == 1:
        return identifiers
    raise ValueError(
        f"cannot select one canonical license from expression: {expression}"
    )


def _is_notice_file(path: PurePosixPath) -> bool:
    return (
        NOTICE_FILE_RE.match(path.name) is not None
        and path.suffix.casefold() not in SOURCE_FILE_SUFFIXES
    )


def _license_binding(package: dict[str, Any]) -> str:
    return _sha256(
        canonical_bytes(
            {
                "name": package["name"],
                "version": package["version"],
                "source": package["source"],
                "declared_license": package["declared_license"],
                "metadata": package["metadata"],
                "license_text_sha256": package["license_text_sha256"],
                "license_text_evidence": package["license_text_evidence"],
            }
        )
    )


def _document_binding(document: dict[str, Any]) -> str:
    return _sha256(
        canonical_bytes(
            {
                key: value
                for key, value in document.items()
                if key != "content_sha256"
            }
        )
    )


def _finalize_document(document: dict[str, Any]) -> dict[str, Any]:
    document["content_sha256"] = _document_binding(document)
    return document


def _declared_python_license(
    metadata: importlib.metadata.PackageMetadata,
    *,
    name: str,
) -> str:
    expression = str(metadata.get("License-Expression") or "").strip()
    if expression:
        return expression
    classifiers = [
        item.removeprefix("License :: OSI Approved :: ").strip()
        for item in metadata.get_all("Classifier", [])
        if item.startswith("License :: OSI Approved :: ")
    ]
    if classifiers:
        return " OR ".join(
            sorted(
                {
                    PYTHON_LICENSE_CLASSIFIERS.get(classifier, classifier)
                    for classifier in classifiers
                }
            )
        )
    license_field = str(metadata.get("License") or "").strip()
    if license_field:
        first_line = next(
            (line.strip() for line in license_field.splitlines() if line.strip()),
            "",
        )
        return first_line or f"License text declared by {name}"
    if _canonical_name(name) == "cadquery-ocp-proxy":
        return "Apache-2.0"
    raise ValueError(f"Python package {name} has no declared license metadata")


def _python_distributions() -> dict[tuple[str, str], importlib.metadata.Distribution]:
    result: dict[tuple[str, str], importlib.metadata.Distribution] = {}
    for distribution in importlib.metadata.distributions():
        name = distribution.metadata.get("Name")
        if not name:
            continue
        key = (_canonical_name(str(name)), str(distribution.version))
        if key in result:
            continue
        result[key] = distribution
    return result


def _python_license_files(
    distribution: importlib.metadata.Distribution,
) -> list[tuple[Path, PurePosixPath]]:
    declared = {
        PurePosixPath(value).as_posix()
        for value in distribution.metadata.get_all("License-File", [])
        if isinstance(value, str) and value.strip()
    }
    matched_declared: set[str] = set()
    selected: dict[str, tuple[Path, PurePosixPath]] = {}
    for item in sorted(
        distribution.files or (),
        key=lambda entry: str(entry).casefold(),
    ):
        relative = PurePosixPath(str(item))
        relative_text = relative.as_posix()
        declared_matches = {
            candidate
            for candidate in declared
            if relative_text == candidate
            or relative_text.endswith(f"/licenses/{candidate}")
            or (
                "/" not in candidate
                and relative.parent.name.endswith(".dist-info")
                and relative.name == candidate
            )
        }
        if not declared_matches and not _is_notice_file(relative):
            continue
        located = distribution.locate_file(item)
        if not located.is_file():
            continue
        matched_declared.update(declared_matches)
        selected[relative_text] = (located, relative)
    missing = declared - matched_declared
    if missing:
        raise ValueError(
            "Python distribution is missing declared License-File entries: "
            + ", ".join(sorted(missing))
        )
    return [selected[key] for key in sorted(selected)]


def _python_document(repository_root: Path, lock_relative: Path) -> dict[str, Any]:
    lock_path = repository_root / lock_relative
    locked = _external_packages("python", lock_path)
    distributions = _python_distributions()
    packages: list[dict[str, Any]] = []
    texts: dict[str, dict[str, str]] = {}

    for raw_package in locked:
        name = str(raw_package["name"])
        version = str(raw_package["version"])
        distribution = distributions.get((_canonical_name(name), version))
        text_evidence: list[dict[str, str]] = []

        if distribution is None:
            if (_canonical_name(name), version) != ("colorama", "0.4.6"):
                raise ValueError(f"locked Python distribution is not installed: {name}=={version}")
            metadata_payload = canonical_bytes(
                {
                    "name": "colorama",
                    "version": "0.4.6",
                    "declared_license": "BSD-3-Clause",
                    "source": "platform-conditional locked distribution",
                }
            )
            metadata_source = "locked-fallback:colorama@0.4.6/METADATA"
            declared_license = "BSD-3-Clause"
            colorama_raw = COLORAMA_LICENSE.encode("utf-8")
            text_evidence.append(
                _add_text(
                    texts,
                    colorama_raw,
                    source=(
                        "embedded-package-license:"
                        "colorama@0.4.6/BSD-3-Clause"
                    ),
                )
            )
        else:
            metadata_text = distribution.read_text("METADATA")
            if metadata_text is None:
                raise ValueError(f"Python distribution lacks METADATA: {name}=={version}")
            metadata_payload = metadata_text.encode("utf-8")
            metadata_source = f"python-dist:{name}@{version}/METADATA"
            declared_license = _declared_python_license(
                distribution.metadata,
                name=name,
            )
            for located, relative in _python_license_files(distribution):
                text_evidence.append(
                    _add_text(
                        texts,
                        located.read_bytes(),
                        source=f"python-dist:{name}@{version}/{relative.as_posix()}",
                    )
                )

            if not text_evidence:
                fallback_identifier = (
                    "Apache-2.0"
                    if _canonical_name(name) == "cadquery-ocp-proxy"
                    or "apache" in declared_license.casefold()
                    else "MIT"
                    if "mit" in declared_license.casefold()
                    else None
                )
                if fallback_identifier is None:
                    raise ValueError(
                        f"Python distribution has no preserved license text: {name}=={version}"
                    )
                fallback_raw, fallback_source, fallback_source_raw = _spdx_license(
                    fallback_identifier
                )
                text_evidence.append(
                    _add_text(
                        texts,
                        fallback_raw,
                        source=fallback_source,
                        source_raw=fallback_source_raw,
                    )
                )

        text_evidence = sorted(
            {
                (entry["sha256"], entry["source"], entry["source_sha256"]): entry
                for entry in text_evidence
            }.values(),
            key=lambda entry: (
                entry["sha256"],
                entry["source"],
                entry["source_sha256"],
            ),
        )
        package = {
            "name": name,
            "version": version,
            "source": raw_package["source"],
            "lock_record_sha256": _sha256(canonical_bytes(raw_package)),
            "artifact_hashes": _artifact_hashes("python", raw_package),
            "declared_license": declared_license,
            "metadata": {
                "source": metadata_source,
                "sha256": _sha256(metadata_payload),
            },
            "license_text_sha256": sorted(
                {entry["sha256"] for entry in text_evidence}
            ),
            "license_text_evidence": text_evidence,
        }
        package["license_evidence_sha256"] = _license_binding(package)
        packages.append(package)

    return _finalize_document({
        "schema_version": 3,
        "ecosystem": "python",
        "source_artifact_profile": source_artifact_profile("python"),
        "lockfile": {
            "path": lock_relative.as_posix(),
            "sha256": _sha256(lock_path.read_bytes()),
        },
        "package_count": len(packages),
        "packages": packages,
        "license_texts": sorted(texts.values(), key=lambda item: item["sha256"]),
    })


def _crate_archive(name: str, version: str) -> Path:
    cargo_home = Path(
        os.environ.get("CARGO_HOME", str(Path.home() / ".cargo"))
    )
    roots = [
        cargo_home / "registry" / "cache",
        cargo_home / "registry" / "src",
    ]
    candidates: list[Path] = []
    for root in roots[:1]:
        if root.is_dir():
            candidates.extend(root.glob(f"*/{name}-{version}.crate"))
    if not candidates:
        raise ValueError(f"cached Cargo archive is missing: {name}@{version}")
    return sorted(candidates)[0]


def _archive_members(
    archive_path: Path,
    *,
    name: str,
    version: str,
) -> tuple[bytes, str, dict[str, Any], list[tuple[bytes, str]]]:
    with tarfile.open(archive_path, "r:gz") as archive:
        files = {
            member.name: member
            for member in archive.getmembers()
            if member.isfile()
        }
        manifest_names = sorted(
            member_name
            for member_name in files
            if PurePosixPath(member_name).name == "Cargo.toml"
        )
        if not manifest_names:
            raise ValueError(f"crate archive lacks Cargo.toml: {name}@{version}")
        manifest_name = manifest_names[0]
        extracted = archive.extractfile(files[manifest_name])
        if extracted is None:
            raise ValueError(f"cannot read Cargo.toml: {name}@{version}")
        manifest = extracted.read()
        manifest_data = tomllib.loads(manifest.decode("utf-8"))
        package_metadata = manifest_data.get("package", {})
        explicit_license = package_metadata.get("license-file")
        manifest_root = PurePosixPath(manifest_name).parent
        explicit_member: PurePosixPath | None = None
        if explicit_license is not None:
            if not isinstance(explicit_license, str) or not explicit_license.strip():
                raise ValueError(f"crate has an invalid license-file: {name}@{version}")
            explicit_relative = PurePosixPath(explicit_license)
            if explicit_relative.is_absolute() or ".." in explicit_relative.parts:
                raise ValueError(f"crate license-file escapes its archive: {name}@{version}")
            explicit_member = manifest_root / explicit_relative
        license_files: list[tuple[bytes, str]] = []
        for member_name in sorted(files):
            member_path = PurePosixPath(member_name)
            try:
                relative = member_path.relative_to(manifest_root)
            except ValueError:
                continue
            if member_path != explicit_member and not _is_notice_file(relative):
                continue
            payload = archive.extractfile(files[member_name])
            if payload is None:
                continue
            license_files.append(
                (
                    payload.read(),
                    f"cargo-crate:{name}@{version}/{relative.as_posix()}",
                )
            )
        return (
            manifest,
            f"cargo-crate:{name}@{version}/{PurePosixPath(manifest_name).as_posix()}",
            manifest_data,
            license_files,
        )


def _rust_document(repository_root: Path, lock_relative: Path) -> dict[str, Any]:
    lock_path = repository_root / lock_relative
    locked = _external_packages("rust", lock_path)
    packages: list[dict[str, Any]] = []
    texts: dict[str, dict[str, str]] = {}

    for raw_package in locked:
        name = str(raw_package["name"])
        version = str(raw_package["version"])
        archive_path = _crate_archive(name, version)
        expected = str(raw_package["checksum"]).casefold()
        actual = _sha256(archive_path.read_bytes())
        if actual != expected:
            raise ValueError(f"cached Cargo archive checksum drift: {name}@{version}")
        manifest, metadata_source, manifest_data, license_files = _archive_members(
            archive_path,
            name=name,
            version=version,
        )
        package_metadata = manifest_data.get("package", {})
        declared_license = _canonical_spdx_expression(
            str(package_metadata.get("license") or "")
        )
        if not declared_license:
            raise ValueError(f"crate has no declared license: {name}@{version}")
        text_evidence = [
            _add_text(texts, raw, source=source)
            for raw, source in license_files
        ]
        if not text_evidence:
            for identifier in _fallback_spdx_identifiers(declared_license):
                fallback_raw, fallback_source, fallback_source_raw = _spdx_license(
                    identifier
                )
                text_evidence.append(
                    _add_text(
                        texts,
                        fallback_raw,
                        source=fallback_source,
                        source_raw=fallback_source_raw,
                    )
                )
        text_evidence = sorted(
            {
                (entry["sha256"], entry["source"], entry["source_sha256"]): entry
                for entry in text_evidence
            }.values(),
            key=lambda entry: (
                entry["sha256"],
                entry["source"],
                entry["source_sha256"],
            ),
        )
        package = {
            "name": name,
            "version": version,
            "source": raw_package["source"],
            "lock_record_sha256": _sha256(canonical_bytes(raw_package)),
            "artifact_hashes": _artifact_hashes("rust", raw_package),
            "declared_license": declared_license,
            "metadata": {
                "source": metadata_source,
                "sha256": _sha256(manifest),
            },
            "license_text_sha256": sorted(
                {entry["sha256"] for entry in text_evidence}
            ),
            "license_text_evidence": text_evidence,
        }
        package["license_evidence_sha256"] = _license_binding(package)
        packages.append(package)

    return _finalize_document({
        "schema_version": 3,
        "ecosystem": "rust",
        "source_artifact_profile": source_artifact_profile("rust"),
        "lockfile": {
            "path": lock_relative.as_posix(),
            "sha256": _sha256(lock_path.read_bytes()),
        },
        "package_count": len(packages),
        "packages": packages,
        "license_texts": sorted(texts.values(), key=lambda item: item["sha256"]),
    })


def generate_document(
    ecosystem: str,
    *,
    repository_root: Path = ROOT,
    lock_path: Path | None = None,
) -> dict[str, Any]:
    lock_relative = _lock_path(ecosystem, lock_path)
    if ecosystem == "python":
        return _python_document(repository_root, lock_relative)
    if ecosystem == "rust":
        return _rust_document(repository_root, lock_relative)
    raise ValueError(f"unsupported dependency ecosystem: {ecosystem}")


def _validate_package_metadata(
    ecosystem: str,
    package: dict[str, Any],
    metadata: dict[str, Any],
) -> None:
    name = package["name"]
    version = package["version"]
    source = metadata["source"]
    if ecosystem == "python":
        expected = f"python-dist:{name}@{version}/METADATA"
        fallback = "locked-fallback:colorama@0.4.6/METADATA"
        if source != expected and not (
            _canonical_name(name) == "colorama"
            and version == "0.4.6"
            and source == fallback
        ):
            raise ValueError("dependency notice metadata source mismatch")
        return
    expected_prefix = f"cargo-crate:{name}@{version}/"
    if not source.startswith(expected_prefix) or not source.endswith("/Cargo.toml"):
        raise ValueError("dependency notice metadata source mismatch")


def _validate_license_evidence_source(
    ecosystem: str,
    package: dict[str, Any],
    evidence: dict[str, str],
) -> None:
    name = package["name"]
    version = package["version"]
    source = evidence["source"]
    spdx_match = re.fullmatch(
        r"canonical-license-text:([^@]+)@asset-v1/[^/]+",
        source,
    )
    if spdx_match is not None:
        identifier = spdx_match.group(1)
        if identifier not in _declared_spdx_identifiers(
            package["declared_license"]
        ):
            raise ValueError(
                "canonical SPDX license evidence is outside the declared license"
            )
        canonical_raw, canonical_source, canonical_source_raw = _spdx_license(
            identifier
        )
        canonical_text = _normalized_text(
            canonical_raw,
            source=canonical_source,
        )
        if (
            source != canonical_source
            or evidence["source_sha256"] != _sha256(canonical_source_raw)
            or evidence["sha256"] != _sha256(canonical_text.encode("utf-8"))
        ):
            raise ValueError("canonical SPDX license evidence does not match its asset")
        return
    if ecosystem == "python":
        if source.startswith(f"python-dist:{name}@{version}/"):
            return
        if (
            _canonical_name(name) == "colorama"
            and version == "0.4.6"
            and source
            == "embedded-package-license:colorama@0.4.6/BSD-3-Clause"
        ):
            return
        raise ValueError("Python license evidence source mismatch")
    if source.startswith(f"cargo-crate:{name}@{version}/"):
        return
    raise ValueError("Cargo license evidence source mismatch")


def validate_document(
    document: dict[str, Any],
    *,
    expected_ecosystem: str,
    repository_root: Path = ROOT,
    lock_path: Path | None = None,
) -> None:
    if set(document) != {
        "content_sha256",
        "ecosystem",
        "license_texts",
        "lockfile",
        "package_count",
        "packages",
        "schema_version",
        "source_artifact_profile",
    }:
        raise ValueError("dependency notice document has invalid keys")
    if document.get("schema_version") != 3:
        raise ValueError("unsupported dependency notice schema")
    if document.get("ecosystem") != expected_ecosystem:
        raise ValueError("dependency notice ecosystem mismatch")
    profile = document.get("source_artifact_profile")
    if expected_ecosystem == "python":
        if (
            not isinstance(profile, dict)
            or set(profile)
            != {
                "implementation",
                "kind",
                "machine",
                "platform",
                "soabi",
                "system",
                "version",
            }
            or profile.get("kind") != "python-installed-artifacts"
            or any(
                not isinstance(profile.get(key), str)
                or not profile[key].strip()
                or len(profile[key]) > 128
                or "/" in profile[key]
                or "\\" in profile[key]
                for key in (
                    "implementation",
                    "machine",
                    "platform",
                    "soabi",
                    "system",
                    "version",
                )
            )
            or re.fullmatch(r"\d+\.\d+\.\d+(?:[-+._A-Za-z0-9]*)?", profile["version"])
            is None
        ):
            raise ValueError("Python dependency notice artifact profile is invalid")
    elif profile != {"kind": "cargo-registry-archives"}:
        raise ValueError("Rust dependency notice artifact profile is invalid")
    content_sha256 = document.get("content_sha256")
    if (
        not isinstance(content_sha256, str)
        or not SHA256_RE.fullmatch(content_sha256)
    ):
        raise ValueError("dependency notice content binding is invalid")
    expected_lock = _lock_path(expected_ecosystem, lock_path)
    lock_record = document.get("lockfile")
    if (
        not isinstance(lock_record, dict)
        or set(lock_record) != {"path", "sha256"}
        or lock_record.get("path") != expected_lock.as_posix()
    ):
        raise ValueError("dependency notice lock path mismatch")
    lock_path = repository_root / expected_lock
    if not lock_path.is_file():
        raise ValueError("dependency notice lockfile is missing")
    if lock_record.get("sha256") != _sha256(lock_path.read_bytes()):
        raise ValueError("dependency notice lock hash drift")

    texts = document.get("license_texts")
    if not isinstance(texts, list) or not texts:
        raise ValueError("dependency notice license texts are missing")
    text_by_sha: dict[str, dict[str, Any]] = {}
    for entry in texts:
        if not isinstance(entry, dict) or set(entry) != {"sha256", "text"}:
            raise ValueError("invalid dependency license text record")
        digest = entry.get("sha256")
        text = entry.get("text")
        if (
            not isinstance(digest, str)
            or not SHA256_RE.fullmatch(digest)
            or not isinstance(text, str)
            or not text.strip()
            or digest != _sha256(text.encode("utf-8"))
        ):
            raise ValueError("dependency license text hash drift")
        if digest in text_by_sha:
            raise ValueError("duplicate dependency license text")
        text_by_sha[digest] = entry
    if [entry["sha256"] for entry in texts] != sorted(text_by_sha):
        raise ValueError("dependency license texts are not sorted")

    packages = document.get("packages")
    if not isinstance(packages, list):
        raise ValueError("dependency notice packages are missing")
    if document.get("package_count") != len(packages):
        raise ValueError("dependency notice package count drift")
    locked = _external_packages(expected_ecosystem, lock_path)
    locked_by_identity = {
        (
            str(package["name"]),
            str(package["version"]),
            _source_key(package["source"]),
        ): package
        for package in locked
    }
    seen: set[tuple[str, str, str]] = set()
    order: list[tuple[str, str, str]] = []
    for package in packages:
        if not isinstance(package, dict) or set(package) != {
            "artifact_hashes",
            "declared_license",
            "license_evidence_sha256",
            "license_text_evidence",
            "license_text_sha256",
            "lock_record_sha256",
            "metadata",
            "name",
            "source",
            "version",
        }:
            raise ValueError("invalid dependency notice package")
        identity = (
            str(package.get("name", "")),
            str(package.get("version", "")),
            _source_key(package.get("source")),
        )
        if identity in seen:
            raise ValueError("duplicate dependency notice package")
        seen.add(identity)
        order.append(identity)
        raw = locked_by_identity.get(identity)
        if raw is None:
            raise ValueError("dependency notice package is absent from lock")
        if package.get("lock_record_sha256") != _sha256(canonical_bytes(raw)):
            raise ValueError("dependency notice lock record hash drift")
        if package.get("artifact_hashes") != _artifact_hashes(expected_ecosystem, raw):
            raise ValueError("dependency notice artifact hash drift")
        if not isinstance(package.get("declared_license"), str) or not package[
            "declared_license"
        ].strip():
            raise ValueError("dependency notice declared license is missing")
        if expected_ecosystem == "rust":
            if not re.fullmatch(
                r"[A-Za-z0-9.+() -]+",
                package["declared_license"],
            ):
                raise ValueError("Cargo declared license is not an SPDX expression")
            _declared_spdx_identifiers(package["declared_license"])
        metadata = package.get("metadata")
        if (
            not isinstance(metadata, dict)
            or set(metadata) != {"source", "sha256"}
            or not isinstance(metadata.get("source"), str)
            or not metadata["source"].strip()
            or not isinstance(metadata.get("sha256"), str)
            or not SHA256_RE.fullmatch(metadata["sha256"])
        ):
            raise ValueError("dependency notice metadata is invalid")
        _validate_package_metadata(expected_ecosystem, package, metadata)
        references = package.get("license_text_sha256")
        if (
            not isinstance(references, list)
            or not references
            or len(references) != len(set(references))
            or any(reference not in text_by_sha for reference in references)
        ):
            raise ValueError("dependency notice license text reference is missing")
        if references != sorted(references):
            raise ValueError("dependency notice license text references are not sorted")
        evidence_records = package.get("license_text_evidence")
        if not isinstance(evidence_records, list) or not evidence_records:
            raise ValueError("dependency notice license evidence is missing")
        evidence_order: list[tuple[str, str, str]] = []
        evidence_hashes: set[str] = set()
        for evidence in evidence_records:
            if not isinstance(evidence, dict) or set(evidence) != {
                "sha256",
                "source",
                "source_sha256",
            }:
                raise ValueError("dependency notice license evidence is invalid")
            digest = evidence.get("sha256")
            source = evidence.get("source")
            source_digest = evidence.get("source_sha256")
            if (
                not isinstance(digest, str)
                or digest not in text_by_sha
                or not isinstance(source, str)
                or not source.strip()
                or source.startswith("/")
                or not isinstance(source_digest, str)
                or not SHA256_RE.fullmatch(source_digest)
            ):
                raise ValueError("dependency notice license evidence is invalid")
            _validate_license_evidence_source(
                expected_ecosystem,
                package,
                evidence,
            )
            evidence_hashes.add(digest)
            evidence_order.append((digest, source, source_digest))
        if len(evidence_order) != len(set(evidence_order)):
            raise ValueError("duplicate dependency notice license evidence")
        if evidence_order != sorted(evidence_order):
            raise ValueError("dependency notice license evidence is not sorted")
        if evidence_hashes != set(references):
            raise ValueError(
                "dependency notice license evidence does not match its references"
            )
        binding = package.get("license_evidence_sha256")
        if (
            not isinstance(binding, str)
            or not SHA256_RE.fullmatch(binding)
            or binding != _license_binding(package)
        ):
            raise ValueError("dependency notice license evidence hash drift")
    if seen != set(locked_by_identity):
        raise ValueError("dependency notice lock coverage is incomplete")
    if order != sorted(order):
        raise ValueError("dependency notice packages are not sorted")
    if content_sha256 != _document_binding(document):
        raise ValueError("dependency notice content hash drift")


def verify_document_sources(
    document: dict[str, Any],
    *,
    actual_bytes: bytes,
    expected_ecosystem: str,
    repository_root: Path = ROOT,
    lock_path: Path | None = None,
) -> None:
    """Regenerate from authenticated local sources and require exact bytes."""

    expected = generate_document(
        expected_ecosystem,
        repository_root=repository_root,
        lock_path=lock_path,
    )
    validate_document(
        expected,
        expected_ecosystem=expected_ecosystem,
        repository_root=repository_root,
        lock_path=lock_path,
    )
    expected_bytes = canonical_bytes(expected)
    if actual_bytes != expected_bytes or document != expected:
        raise ValueError(
            "dependency notice source verification failed: "
            "inventory differs from authenticated source artifacts"
        )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    generate = subparsers.add_parser("generate")
    generate.add_argument("--ecosystem", choices=("python", "rust"), required=True)
    generate.add_argument("--lock-path", type=Path)
    generate.add_argument("--output", type=Path, required=True)
    validate = subparsers.add_parser("validate")
    validate.add_argument("path", type=Path)
    validate.add_argument("--ecosystem", choices=("python", "rust"), required=True)
    validate.add_argument("--lock-path", type=Path)
    validate.add_argument("--verify-sources", action="store_true")
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.command == "generate":
        document = generate_document(args.ecosystem, lock_path=args.lock_path)
        validate_document(
            document,
            expected_ecosystem=args.ecosystem,
            lock_path=args.lock_path,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(canonical_bytes(document))
        return 0
    actual_bytes = args.path.read_bytes()
    document = load_document(args.path)
    validate_document(
        document,
        expected_ecosystem=args.ecosystem,
        lock_path=args.lock_path,
    )
    if args.verify_sources:
        verify_document_sources(
            document,
            actual_bytes=actual_bytes,
            expected_ecosystem=args.ecosystem,
            lock_path=args.lock_path,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
