"""Governed, persistent acquisition of project-scoped engineering capabilities.

This module implements the reusable, provider-free lane for declarative
calculation capabilities.  Existing contained :class:`ToolPluginRegistry`
packages remain the code-plugin lane; this store supplies the missing canonical
request/specification/candidate/install/reload records and a project overlay
that cannot escape its project identity.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import stat
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Self

try:
    import fcntl
except ImportError:  # pragma: no cover - exercised by the explicit platform probe.
    fcntl = None  # type: ignore[assignment]

from design_state import DimensionalValue, evaluate_formula, normalize_quantity
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .calculation_services import CalculationInput

CAPABILITY_ACQUISITION_CONTRACT_ID = "lattice.capability-acquisition"
CAPABILITY_ACQUISITION_CONTRACT_VERSION = "1.0.0"
CAPABILITY_PACKAGE_STORE_VERSION = "1.0.0"
REUSABLE_CAPABILITY_CATALOG_VERSION = "1.0.0"

_SAFE_ID = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ORACLE_ATTESTATION_SIGNATURE_VERSION = "hmac-sha256-v1"
_MAX_STORE_RECORD_BYTES = 4 * 1024 * 1024
_DIRECTORY_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
)
_FILE_READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
)
_DARWIN_ROOT_ALIASES = {
    Path("/tmp"): Path("/private/tmp"),
    Path("/var"): Path("/private/var"),
}
_ORACLE_ATTESTATION_FIELDS = (
    "oracle_id",
    "oracle_hash",
    "oracle_kind",
    "acceptance_case_hash",
    "authority",
    "source_reference",
    "independent_of_candidate",
    "frozen_before_candidate",
    "trust_root_id",
    "signature_version",
)


class CapabilityAcquisitionError(RuntimeError):
    """A request, candidate, package, or project binding is invalid."""


def _canonical_json(value: object) -> bytes:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", exclude_none=False)
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CapabilityAcquisitionError("capability record is not canonical JSON") from exc


def _hash(value: object) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _oracle_trust_root_id(signing_key: bytes) -> str:
    if not isinstance(signing_key, bytes) or len(signing_key) != 32:
        raise ValueError("oracle trust root signing key must be exactly 32 bytes")
    return f"oracle-trust.{hashlib.sha256(signing_key).hexdigest()[:24]}"


def _oracle_attestation_payload(value: Mapping[str, Any]) -> dict[str, Any]:
    return {field: value[field] for field in _ORACLE_ATTESTATION_FIELDS}


def _safe_id(value: str, *, field: str) -> str:
    if not isinstance(value, str) or _SAFE_ID.fullmatch(value) is None:
        raise ValueError(f"{field} must be a stable path-safe identifier")
    return value


def _digest(value: str, *, field: str) -> str:
    normalized = value.removeprefix("sha256:")
    if _SHA256.fullmatch(normalized) is None:
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")
    return normalized


def _require_descriptor_filesystem() -> None:
    required_dir_fd = (os.open, os.mkdir, os.rename, os.stat, os.unlink)
    if (
        os.name != "posix"
        or fcntl is None
        or any(function not in os.supports_dir_fd for function in required_dir_fd)
        or os.listdir not in os.supports_fd
        or os.stat not in os.supports_follow_symlinks
        or not getattr(os, "O_DIRECTORY", 0)
        or not getattr(os, "O_NOFOLLOW", 0)
        or not getattr(os, "O_NONBLOCK", 0)
    ):
        raise CapabilityAcquisitionError(
            "capability persistence requires POSIX non-following "
            "descriptor-relative filesystem operations"
        )


def _canonical_store_root(raw: str) -> Path:
    """Normalize only immutable macOS system aliases before descriptor traversal."""

    path = Path(os.path.abspath(raw))
    if sys.platform != "darwin":
        return path
    for alias, target in _DARWIN_ROOT_ALIASES.items():
        try:
            relative = path.relative_to(alias)
        except ValueError:
            continue
        try:
            info = alias.lstat()
            link = os.readlink(alias)
        except OSError:
            continue
        resolved_link = Path(os.path.abspath(os.path.join(alias.parent, link)))
        if (
            stat.S_ISLNK(info.st_mode)
            and info.st_uid == 0
            and resolved_link == target
        ):
            return target / relative
    return path


def _file_identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_nlink,
        info.st_uid,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


class _DescriptorStoreRoot:
    """Owner-private root accessed only through non-following descriptors."""

    def __init__(self, path: Path, *, label: str) -> None:
        _require_descriptor_filesystem()
        self.path = path
        self.label = label
        descriptor = -1
        verification_descriptor = -1
        try:
            descriptor = self._open_absolute(create=True)
            os.fchmod(descriptor, 0o700)
            info = self._require_private_directory(descriptor, label=f"{label} root")
            self.identity = (info.st_dev, info.st_ino)
            verification_descriptor = self._open_absolute(create=False)
            verified = self._require_private_directory(
                verification_descriptor,
                label=f"{label} root",
            )
            if (verified.st_dev, verified.st_ino) != self.identity:
                raise CapabilityAcquisitionError(
                    f"{label} root changed while it was created"
                )
        except CapabilityAcquisitionError:
            raise
        except OSError as exc:
            raise CapabilityAcquisitionError(
                f"{label} root cannot be opened without following symbolic links"
            ) from exc
        finally:
            if verification_descriptor >= 0:
                os.close(verification_descriptor)
            if descriptor >= 0:
                os.close(descriptor)

    @staticmethod
    def _validate_components(components: Sequence[str]) -> tuple[str, ...]:
        normalized = tuple(components)
        separators = {os.path.sep}
        if os.path.altsep is not None:
            separators.add(os.path.altsep)
        for component in normalized:
            if (
                not isinstance(component, str)
                or not component
                or component in {".", ".."}
                or "\x00" in component
                or any(separator in component for separator in separators)
            ):
                raise CapabilityAcquisitionError(
                    "capability persistence path component is invalid"
                )
        return normalized

    @staticmethod
    def _require_private_directory(
        descriptor: int,
        *,
        label: str,
    ) -> os.stat_result:
        info = os.fstat(descriptor)
        mode = stat.S_IMODE(info.st_mode)
        if (
            not stat.S_ISDIR(info.st_mode)
            or mode & 0o077
            or not mode & stat.S_IRUSR
            or not mode & stat.S_IWUSR
            or not mode & stat.S_IXUSR
            or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())
        ):
            raise CapabilityAcquisitionError(
                f"{label} must be an owner-private directory"
            )
        return info

    def _open_absolute(self, *, create: bool) -> int:
        if not self.path.is_absolute() or len(self.path.parts) <= 1:
            raise CapabilityAcquisitionError(f"{self.label} root is invalid")
        descriptor = os.open(os.path.sep, _DIRECTORY_OPEN_FLAGS)
        child = -1
        try:
            for component in self.path.parts[1:]:
                self._validate_components((component,))
                created = False
                if create:
                    try:
                        os.mkdir(component, mode=0o700, dir_fd=descriptor)
                        created = True
                    except FileExistsError:
                        pass
                child = os.open(
                    component,
                    _DIRECTORY_OPEN_FLAGS,
                    dir_fd=descriptor,
                )
                if created:
                    os.fchmod(child, 0o700)
                    self._require_private_directory(
                        child,
                        label=f"{self.label} root ancestor",
                    )
                    os.fsync(child)
                    os.fsync(descriptor)
                os.close(descriptor)
                descriptor = child
                child = -1
            return descriptor
        except BaseException:
            if child >= 0:
                os.close(child)
            os.close(descriptor)
            raise

    def _open_root(self) -> int:
        descriptor = -1
        try:
            descriptor = self._open_absolute(create=False)
            info = self._require_private_directory(
                descriptor,
                label=f"{self.label} root",
            )
        except CapabilityAcquisitionError:
            if descriptor >= 0:
                os.close(descriptor)
            raise
        except OSError as exc:
            if descriptor >= 0:
                os.close(descriptor)
            raise CapabilityAcquisitionError(
                f"{self.label} root cannot be reopened without following symbolic links"
            ) from exc
        if (info.st_dev, info.st_ino) != self.identity:
            os.close(descriptor)
            raise CapabilityAcquisitionError(
                f"{self.label} root changed during access"
            )
        return descriptor

    def _open_relative(
        self,
        root_descriptor: int,
        components: Sequence[str],
        *,
        create: bool,
        label: str,
    ) -> int:
        descriptor = os.dup(root_descriptor)
        child = -1
        try:
            for component in self._validate_components(components):
                created = False
                if create:
                    try:
                        os.mkdir(component, mode=0o700, dir_fd=descriptor)
                        created = True
                    except FileExistsError:
                        pass
                child = os.open(
                    component,
                    _DIRECTORY_OPEN_FLAGS,
                    dir_fd=descriptor,
                )
                if created:
                    os.fchmod(child, 0o700)
                self._require_private_directory(child, label=label)
                if created:
                    os.fsync(child)
                    os.fsync(descriptor)
                os.close(descriptor)
                descriptor = child
                child = -1
            return descriptor
        except BaseException:
            if child >= 0:
                os.close(child)
            os.close(descriptor)
            raise

    def _verify_directory_binding(
        self,
        components: Sequence[str],
        *,
        expected_identity: tuple[int, int],
        label: str,
    ) -> None:
        root_descriptor = -1
        descriptor = -1
        try:
            root_descriptor = self._open_root()
            descriptor = self._open_relative(
                root_descriptor,
                components,
                create=False,
                label=label,
            )
            info = self._require_private_directory(descriptor, label=label)
        except CapabilityAcquisitionError:
            raise
        except OSError as exc:
            raise CapabilityAcquisitionError(
                f"{label} changed during access"
            ) from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            if root_descriptor >= 0:
                os.close(root_descriptor)
        if (info.st_dev, info.st_ino) != expected_identity:
            raise CapabilityAcquisitionError(f"{label} changed during access")

    @contextmanager
    def directory(
        self,
        components: Sequence[str],
        *,
        create: bool,
        label: str,
    ) -> Iterator[int]:
        normalized = self._validate_components(components)
        root_descriptor = -1
        descriptor = -1
        expected_identity: tuple[int, int] | None = None
        try:
            root_descriptor = self._open_root()
            descriptor = self._open_relative(
                root_descriptor,
                normalized,
                create=create,
                label=label,
            )
            info = self._require_private_directory(descriptor, label=label)
            expected_identity = (info.st_dev, info.st_ino)
            os.close(root_descriptor)
            root_descriptor = -1
            yield descriptor
        except CapabilityAcquisitionError:
            raise
        except OSError as exc:
            raise CapabilityAcquisitionError(
                f"{label} cannot be accessed safely"
            ) from exc
        finally:
            try:
                if expected_identity is not None:
                    if descriptor < 0:
                        raise CapabilityAcquisitionError(
                            f"{label} descriptor changed during access"
                        )
                    held = os.fstat(descriptor)
                    if (held.st_dev, held.st_ino) != expected_identity:
                        raise CapabilityAcquisitionError(
                            f"{label} changed during access"
                        )
                    self._verify_directory_binding(
                        normalized,
                        expected_identity=expected_identity,
                        label=label,
                    )
            except CapabilityAcquisitionError:
                raise
            except OSError as exc:
                raise CapabilityAcquisitionError(
                    f"{label} changed during access"
                ) from exc
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
                if root_descriptor >= 0:
                    os.close(root_descriptor)

    def ensure_directory(self, components: Sequence[str], *, label: str) -> None:
        with self.directory(components, create=True, label=label):
            pass

    @contextmanager
    def transaction(self, *, label: str) -> Iterator[None]:
        """Serialize a mutation by locking the anchored root directory inode."""

        if fcntl is None:
            raise CapabilityAcquisitionError(
                "capability persistence requires POSIX advisory locking"
            )
        locked = False
        with self.directory((), create=False, label=f"{label} root") as root_descriptor:
            try:
                opened = self._require_private_directory(
                    root_descriptor,
                    label=f"{label} root",
                )
                fcntl.flock(root_descriptor, fcntl.LOCK_EX)
                locked = True
                acquired = self._require_private_directory(
                    root_descriptor,
                    label=f"{label} root",
                )
                if (
                    (opened.st_dev, opened.st_ino) != self.identity
                    or (acquired.st_dev, acquired.st_ino) != self.identity
                ):
                    raise CapabilityAcquisitionError(
                        f"{label} root changed while its transaction lock was acquired"
                    )
                self._verify_directory_binding(
                    (),
                    expected_identity=self.identity,
                    label=f"{label} root",
                )
                yield
            except CapabilityAcquisitionError:
                raise
            except OSError as exc:
                raise CapabilityAcquisitionError(
                    f"{label} transaction lock is unavailable"
                ) from exc
            finally:
                if locked:
                    fcntl.flock(root_descriptor, fcntl.LOCK_UN)

    @staticmethod
    def _require_regular_file(
        info: os.stat_result,
        *,
        label: str,
        max_bytes: int,
        owner_private: bool,
    ) -> None:
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or not 0 <= info.st_size <= max_bytes
            or (
                owner_private
                and (
                    stat.S_IMODE(info.st_mode) != 0o600
                    or (
                        hasattr(os, "geteuid")
                        and info.st_uid != os.geteuid()
                    )
                )
            )
        ):
            raise CapabilityAcquisitionError(f"{label} is unsafe")

    @classmethod
    def _read_at(
        cls,
        directory_descriptor: int,
        name: str,
        *,
        label: str,
        max_bytes: int,
        owner_private: bool,
    ) -> bytes:
        descriptor = -1
        try:
            descriptor = os.open(
                name,
                _FILE_READ_FLAGS,
                dir_fd=directory_descriptor,
            )
            before = os.fstat(descriptor)
            cls._require_regular_file(
                before,
                label=label,
                max_bytes=max_bytes,
                owner_private=owner_private,
            )
            remaining = max_bytes + 1
            chunks: list[bytes] = []
            while remaining:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
            after = os.fstat(descriptor)
            at_path = os.stat(
                name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
        except CapabilityAcquisitionError:
            raise
        except OSError as exc:
            raise CapabilityAcquisitionError(f"{label} is unavailable") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        if (
            len(raw) != before.st_size
            or _file_identity(before) != _file_identity(after)
            or _file_identity(before) != _file_identity(at_path)
        ):
            raise CapabilityAcquisitionError(f"{label} changed while it was read")
        return raw

    def exists(self, components: Sequence[str], *, label: str) -> bool:
        normalized = self._validate_components(components)
        if not normalized:
            raise CapabilityAcquisitionError(
                "capability persistence path must name a file"
            )
        with self.directory(
            normalized[:-1],
            create=False,
            label=f"{label} directory",
        ) as descriptor:
            try:
                info = os.stat(
                    normalized[-1],
                    dir_fd=descriptor,
                    follow_symlinks=False,
                )
            except FileNotFoundError:
                return False
            if stat.S_ISLNK(info.st_mode):
                raise CapabilityAcquisitionError(f"{label} is unsafe")
            return True

    def read_bytes(
        self,
        components: Sequence[str],
        *,
        label: str,
        max_bytes: int,
        owner_private: bool,
    ) -> bytes:
        normalized = self._validate_components(components)
        if not normalized:
            raise CapabilityAcquisitionError(
                "capability persistence path must name a file"
            )
        with self.directory(
            normalized[:-1],
            create=False,
            label=f"{label} directory",
        ) as descriptor:
            return self._read_at(
                descriptor,
                normalized[-1],
                label=label,
                max_bytes=max_bytes,
                owner_private=owner_private,
            )

    def read_json(
        self,
        components: Sequence[str],
        *,
        label: str,
    ) -> dict[str, Any]:
        raw = self.read_bytes(
            components,
            label=label,
            max_bytes=_MAX_STORE_RECORD_BYTES,
            owner_private=False,
        )
        try:
            value = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CapabilityAcquisitionError(f"{label} is malformed") from exc
        if not isinstance(value, dict):
            raise CapabilityAcquisitionError(f"{label} must be an object")
        return value

    @staticmethod
    def _write_all(descriptor: int, payload: bytes) -> None:
        offset = 0
        while offset < len(payload):
            written = os.write(descriptor, payload[offset : offset + 1024 * 1024])
            if written <= 0:
                raise OSError("capability persistence write made no progress")
            offset += written

    def create_exclusive(
        self,
        components: Sequence[str],
        payload: bytes,
        *,
        label: str,
    ) -> bool:
        normalized = self._validate_components(components)
        if not normalized:
            raise CapabilityAcquisitionError(
                "capability persistence path must name a file"
            )
        descriptor = -1
        completed = False
        with self.directory(
            normalized[:-1],
            create=False,
            label=f"{label} directory",
        ) as directory_descriptor:
            try:
                try:
                    descriptor = os.open(
                        normalized[-1],
                        os.O_WRONLY
                        | os.O_CREAT
                        | os.O_EXCL
                        | getattr(os, "O_CLOEXEC", 0)
                        | getattr(os, "O_NOFOLLOW", 0),
                        0o600,
                        dir_fd=directory_descriptor,
                    )
                except FileExistsError:
                    return False
                os.fchmod(descriptor, 0o600)
                self._write_all(descriptor, payload)
                os.fsync(descriptor)
                opened = os.fstat(descriptor)
                self._require_regular_file(
                    opened,
                    label=label,
                    max_bytes=len(payload),
                    owner_private=True,
                )
                at_path = os.stat(
                    normalized[-1],
                    dir_fd=directory_descriptor,
                    follow_symlinks=False,
                )
                if (
                    opened.st_size != len(payload)
                    or _file_identity(opened) != _file_identity(at_path)
                ):
                    raise CapabilityAcquisitionError(
                        f"{label} changed while it was created"
                    )
                os.fsync(directory_descriptor)
                completed = True
                return True
            except CapabilityAcquisitionError:
                raise
            except OSError as exc:
                raise CapabilityAcquisitionError(
                    f"{label} could not be persisted"
                ) from exc
            finally:
                if descriptor >= 0:
                    if not completed:
                        try:
                            opened = os.fstat(descriptor)
                            at_path = os.stat(
                                normalized[-1],
                                dir_fd=directory_descriptor,
                                follow_symlinks=False,
                            )
                            if (opened.st_dev, opened.st_ino) == (
                                at_path.st_dev,
                                at_path.st_ino,
                            ):
                                os.unlink(
                                    normalized[-1],
                                    dir_fd=directory_descriptor,
                                )
                        except OSError:
                            pass
                    os.close(descriptor)

    def create_json_exclusive(
        self,
        components: Sequence[str],
        value: object,
        *,
        label: str,
    ) -> bool:
        payload = _canonical_json(value) + b"\n"
        if len(payload) > _MAX_STORE_RECORD_BYTES:
            raise CapabilityAcquisitionError(f"{label} exceeds its size bound")
        return self.create_exclusive(
            components,
            payload,
            label=label,
        )

    def write_json(
        self,
        components: Sequence[str],
        value: object,
        *,
        label: str,
    ) -> None:
        normalized = self._validate_components(components)
        if not normalized:
            raise CapabilityAcquisitionError(
                "capability persistence path must name a file"
            )
        payload = _canonical_json(value) + b"\n"
        if len(payload) > _MAX_STORE_RECORD_BYTES:
            raise CapabilityAcquisitionError(f"{label} exceeds its size bound")
        descriptor = -1
        installed_descriptor = -1
        temporary_name: str | None = None
        with self.directory(
            normalized[:-1],
            create=True,
            label=f"{label} directory",
        ) as directory_descriptor:
            try:
                for _attempt in range(128):
                    candidate = f".{normalized[-1]}.{secrets.token_hex(12)}.tmp"
                    try:
                        descriptor = os.open(
                            candidate,
                            os.O_RDWR
                            | os.O_CREAT
                            | os.O_EXCL
                            | getattr(os, "O_CLOEXEC", 0)
                            | getattr(os, "O_NOFOLLOW", 0),
                            0o600,
                            dir_fd=directory_descriptor,
                        )
                        temporary_name = candidate
                        break
                    except FileExistsError:
                        continue
                if descriptor < 0 or temporary_name is None:
                    raise CapabilityAcquisitionError(
                        f"{label} temporary name budget was exhausted"
                    )
                os.fchmod(descriptor, 0o600)
                self._write_all(descriptor, payload)
                os.fsync(descriptor)
                before_install = os.fstat(descriptor)
                self._require_regular_file(
                    before_install,
                    label=label,
                    max_bytes=_MAX_STORE_RECORD_BYTES,
                    owner_private=True,
                )
                os.rename(
                    temporary_name,
                    normalized[-1],
                    src_dir_fd=directory_descriptor,
                    dst_dir_fd=directory_descriptor,
                )
                temporary_name = None
                installed_descriptor = os.open(
                    normalized[-1],
                    _FILE_READ_FLAGS,
                    dir_fd=directory_descriptor,
                )
                still_open = os.fstat(descriptor)
                installed = os.fstat(installed_descriptor)
                remaining = _MAX_STORE_RECORD_BYTES + 1
                chunks: list[bytes] = []
                while remaining:
                    chunk = os.read(
                        installed_descriptor,
                        min(1024 * 1024, remaining),
                    )
                    if not chunk:
                        break
                    chunks.append(chunk)
                    remaining -= len(chunk)
                installed_payload = b"".join(chunks)
                completed = os.fstat(installed_descriptor)
                at_path = os.stat(
                    normalized[-1],
                    dir_fd=directory_descriptor,
                    follow_symlinks=False,
                )
                preinstall_identity = (
                    before_install.st_dev,
                    before_install.st_ino,
                    before_install.st_mode,
                    before_install.st_nlink,
                    before_install.st_uid,
                    before_install.st_size,
                    before_install.st_mtime_ns,
                )
                installed_identity = _file_identity(still_open)
                if (
                    preinstall_identity != installed_identity[:-1]
                    or installed_identity != _file_identity(installed)
                    or installed_identity != _file_identity(completed)
                    or installed_identity != _file_identity(at_path)
                    or installed_payload != payload
                ):
                    raise CapabilityAcquisitionError(
                        f"{label} changed while it was persisted"
                    )
                os.fsync(directory_descriptor)
            except CapabilityAcquisitionError:
                raise
            except OSError as exc:
                raise CapabilityAcquisitionError(
                    f"{label} could not be persisted"
                ) from exc
            finally:
                if installed_descriptor >= 0:
                    os.close(installed_descriptor)
                if descriptor >= 0:
                    if temporary_name is not None:
                        try:
                            opened = os.fstat(descriptor)
                            at_path = os.stat(
                                temporary_name,
                                dir_fd=directory_descriptor,
                                follow_symlinks=False,
                            )
                            if (opened.st_dev, opened.st_ino) == (
                                at_path.st_dev,
                                at_path.st_ino,
                            ):
                                os.unlink(
                                    temporary_name,
                                    dir_fd=directory_descriptor,
                                )
                        except OSError:
                            pass
                    os.close(descriptor)

    def json_records(
        self,
        components: Sequence[str],
        *,
        label: str,
    ) -> tuple[tuple[str, dict[str, Any]], ...]:
        records: list[tuple[str, dict[str, Any]]] = []
        with self.directory(components, create=False, label=label) as descriptor:
            try:
                names = sorted(
                    name
                    for name in os.listdir(descriptor)
                    if isinstance(name, str) and name.endswith(".json")
                )
            except OSError as exc:
                raise CapabilityAcquisitionError(
                    f"{label} cannot be enumerated safely"
                ) from exc
            for name in names:
                self._validate_components((name,))
                raw = self._read_at(
                    descriptor,
                    name,
                    label=f"{label} record",
                    max_bytes=_MAX_STORE_RECORD_BYTES,
                    owner_private=False,
                )
                try:
                    value = json.loads(raw)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise CapabilityAcquisitionError(
                        f"{label} record is malformed"
                    ) from exc
                if not isinstance(value, dict):
                    raise CapabilityAcquisitionError(
                        f"{label} record must be an object"
                    )
                records.append((name, value))
        return tuple(records)


class AcquisitionRecord(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)


class CapabilityRequest(AcquisitionRecord):
    contract_id: str = CAPABILITY_ACQUISITION_CONTRACT_ID
    contract_version: str = CAPABILITY_ACQUISITION_CONTRACT_VERSION
    request_id: str
    project_id: str
    blocked_task_id: str
    required_competency_ids: list[str]
    gap_kind: str
    summary: str
    required_inputs: dict[str, dict[str, int]]
    required_outputs: dict[str, dict[str, int]]
    acceptance_criteria: list[str]
    expected_reuse: list[str]
    risks: list[str]
    allowed_remedies: list[str]
    state: str = "detected"
    resume_checkpoint_id: str
    history: list[str] = Field(default_factory=lambda: ["detected"])

    @model_validator(mode="after")
    def _request_invariants(self) -> Self:
        _safe_id(self.request_id, field="request_id")
        _safe_id(self.project_id, field="project_id")
        _safe_id(self.blocked_task_id, field="blocked_task_id")
        _safe_id(self.resume_checkpoint_id, field="resume_checkpoint_id")
        if self.contract_id != CAPABILITY_ACQUISITION_CONTRACT_ID:
            raise ValueError("capability request contract ID is incompatible")
        if not self.acceptance_criteria or not self.allowed_remedies:
            raise ValueError("capability requests require acceptance criteria and remedies")
        if not self.history or self.history[-1] != self.state:
            raise ValueError("capability request history must end at the current state")
        return self

    def transition(self, state: str) -> CapabilityRequest:
        allowed = {
            "detected": {"specified", "blocked", "rejected"},
            "specified": {"authoring", "validating", "blocked", "rejected"},
            "authoring": {"validating", "failed", "blocked"},
            "validating": {"failed", "installed", "blocked"},
            "installed": {"reload_required", "resuming"},
            "reload_required": {"resuming", "blocked"},
            "resuming": {"completed", "failed", "blocked"},
            "completed": set(),
            "failed": {"authoring", "validating", "blocked"},
            "blocked": {"specified", "authoring", "validating"},
            "rejected": set(),
        }
        if state not in allowed.get(self.state, set()):
            raise CapabilityAcquisitionError(
                f"illegal capability request transition {self.state!r} -> {state!r}"
            )
        return self.model_copy(
            update={"state": state, "history": [*self.history, state]}
        )


class CapabilitySpecification(AcquisitionRecord):
    specification_id: str
    request_id: str
    capability_id: str
    version: str
    remedy_kind: str
    description: str
    formula: str
    input_dimensions: dict[str, dict[str, int]]
    output_id: str
    output_dimensions: dict[str, int]
    output_units: str
    failure_modes: list[str]
    applicability: list[str]
    limitations: list[str]
    resource_bounds: dict[str, int]
    security_policy: dict[str, Any]
    test_requirements: list[str]
    provenance: dict[str, str]
    license_id: str
    specification_hash: str = ""

    @model_validator(mode="after")
    def _specification_invariants(self) -> Self:
        _safe_id(self.specification_id, field="specification_id")
        _safe_id(self.request_id, field="request_id")
        _safe_id(self.capability_id, field="capability_id")
        if _SEMVER.fullmatch(self.version) is None:
            raise ValueError("capability version must be strict semantic version text")
        if self.remedy_kind not in {
            "project_local_declarative",
            "reusable_declarative",
            "contained_tool_plugin",
            "product_patch",
            "external_integration",
            "specialist_escalation",
        }:
            raise ValueError("capability remedy kind is unsupported")
        if self.remedy_kind not in {
            "project_local_declarative",
            "reusable_declarative",
        }:
            raise ValueError(
                "this executable acquisition adapter admits declarative remedies only"
            )
        if set(self.input_dimensions) == set() or not self.formula.strip():
            raise ValueError("declarative capability requires inputs and a formula")
        if not self.failure_modes or not self.applicability or not self.test_requirements:
            raise ValueError(
                "capability specification requires failures, applicability, and tests"
            )
        if self.security_policy.get("network") not in {False, "forbidden"}:
            raise ValueError("declarative capability network access must be forbidden")
        if self.security_policy.get("formula_evaluator") != "bounded_ast":
            raise ValueError("declarative capability must use the bounded AST evaluator")
        required_bounds = {"max_formula_chars", "max_inputs", "max_cases"}
        if set(self.resource_bounds) != required_bounds:
            raise ValueError("capability resource bounds are incomplete")
        if not (
            1 <= self.resource_bounds["max_formula_chars"] <= 512
            and 1 <= self.resource_bounds["max_inputs"] <= 128
            and 2 <= self.resource_bounds["max_cases"] <= 256
        ):
            raise ValueError("capability resource bounds exceed the admitted limits")
        if len(self.formula) > self.resource_bounds["max_formula_chars"]:
            raise ValueError("capability formula exceeds its declared resource bound")
        if len(self.input_dimensions) > self.resource_bounds["max_inputs"]:
            raise ValueError("capability inputs exceed their declared resource bound")
        output_zero = normalize_quantity(0.0, self.output_units)
        output_unit = normalize_quantity(1.0, self.output_units)
        if output_unit.dimensions != self.output_dimensions:
            raise ValueError(
                "capability output units do not match declared output dimensions"
            )
        if not (
            math.isclose(output_zero.value, 0.0, rel_tol=0.0, abs_tol=1e-15)
            and math.isclose(
                output_unit.value - output_zero.value,
                1.0,
                rel_tol=0.0,
                abs_tol=1e-15,
            )
        ):
            raise ValueError(
                "declarative capability output_units must be canonical SI units"
            )
        expected = _hash(
            self.model_dump(mode="json", exclude={"specification_hash"})
        )
        if self.specification_hash and self.specification_hash != expected:
            raise ValueError("capability specification hash is stale")
        object.__setattr__(self, "specification_hash", expected)
        return self


class CapabilityAcceptanceCase(AcquisitionRecord):
    case_id: str
    suite: str
    inputs: dict[str, CalculationInput] = Field(default_factory=dict)
    expected_value: float | None = None
    expected_units: str | None = None
    expected_error: str | None = None
    oracle_kind: str
    oracle_id: str
    oracle_hash: str
    independently_authored: bool

    @model_validator(mode="after")
    def _case_invariants(self) -> Self:
        _safe_id(self.case_id, field="case_id")
        _safe_id(self.oracle_id, field="oracle_id")
        _digest(self.oracle_hash, field="oracle_hash")
        if self.suite not in {"acceptance", "adversarial", "metamorphic", "limiting_case"}:
            raise ValueError("capability case suite is unsupported")
        if (self.expected_value is None) == (self.expected_error is None):
            raise ValueError("capability case requires exactly one expected result")
        if self.expected_value is not None:
            if (
                isinstance(self.expected_value, bool)
                or not isinstance(self.expected_value, (int, float))
                or not math.isfinite(float(self.expected_value))
                or self.expected_units is None
            ):
                raise ValueError("capability expected result is invalid")
        return self


class CapabilityOracleAttestation(AcquisitionRecord):
    """Host-admitted evidence that an oracle was frozen independently."""

    oracle_id: str
    oracle_hash: str
    oracle_kind: str
    acceptance_case_hash: str
    authority: str
    source_reference: str
    independent_of_candidate: bool
    frozen_before_candidate: bool
    trust_root_id: str
    signature_version: str = _ORACLE_ATTESTATION_SIGNATURE_VERSION
    signature: str
    attestation_hash: str = ""

    @classmethod
    def signed_by_host(
        cls,
        *,
        signing_key: bytes,
        acceptance_case: CapabilityAcceptanceCase,
        authority: str,
        source_reference: str,
        independent_of_candidate: bool,
        frozen_before_candidate: bool,
    ) -> Self:
        """Create evidence using a key provisioned separately on the host store."""

        fields: dict[str, Any] = {
            "oracle_id": acceptance_case.oracle_id,
            "oracle_hash": acceptance_case.oracle_hash,
            "oracle_kind": acceptance_case.oracle_kind,
            "acceptance_case_hash": _hash(acceptance_case),
            "authority": authority,
            "source_reference": source_reference,
            "independent_of_candidate": independent_of_candidate,
            "frozen_before_candidate": frozen_before_candidate,
            "trust_root_id": _oracle_trust_root_id(signing_key),
            "signature_version": _ORACLE_ATTESTATION_SIGNATURE_VERSION,
        }
        signature = hmac.new(
            signing_key,
            _canonical_json(_oracle_attestation_payload(fields)),
            hashlib.sha256,
        ).hexdigest()
        return cls(**fields, signature=signature)

    @model_validator(mode="after")
    def _attestation_binding(self) -> Self:
        _safe_id(self.oracle_id, field="oracle_id")
        _digest(self.oracle_hash, field="oracle_hash")
        _digest(self.acceptance_case_hash, field="acceptance_case_hash")
        _safe_id(self.trust_root_id, field="trust_root_id")
        _digest(self.signature, field="oracle attestation signature")
        if not self.authority.strip() or not self.source_reference.strip():
            raise ValueError("oracle attestation requires authority and source")
        if self.signature_version != _ORACLE_ATTESTATION_SIGNATURE_VERSION:
            raise ValueError("oracle attestation signature version is unsupported")
        expected = _hash(
            self.model_dump(mode="json", exclude={"attestation_hash"})
        )
        if self.attestation_hash and self.attestation_hash != expected:
            raise ValueError("oracle attestation hash is stale")
        object.__setattr__(self, "attestation_hash", expected)
        return self


class CapabilityValidationCheck(AcquisitionRecord):
    case_id: str
    suite: str
    passed: bool
    observed_value_si: float | None = None
    expected_value_si: float | None = None
    observed_error: str | None = None
    oracle_id: str
    oracle_hash: str
    acceptance_case_hash: str
    oracle_attestation_hash: str
    oracle_kind: str
    independently_authored: bool
    independent_of_candidate: bool
    frozen_before_candidate: bool
    diagnostic: str = ""
    check_hash: str = ""

    @model_validator(mode="after")
    def _check_hash(self) -> Self:
        _digest(self.acceptance_case_hash, field="acceptance_case_hash")
        _digest(
            self.oracle_attestation_hash,
            field="oracle_attestation_hash",
        )
        if self.observed_value_si is not None and not math.isfinite(
            self.observed_value_si
        ):
            raise ValueError("capability observed result must be finite")
        expected = _hash(self.model_dump(mode="json", exclude={"check_hash"}))
        if self.check_hash and self.check_hash != expected:
            raise ValueError("capability validation check hash is stale")
        object.__setattr__(self, "check_hash", expected)
        return self


_INDEPENDENT_ORACLE_KINDS = {
    "analytical_oracle",
    "trusted_benchmark",
    "differential_implementation",
    "human_review",
}


def _validate_admission_evidence(
    checks: Iterable[CapabilityValidationCheck],
    attestations: Iterable[CapabilityOracleAttestation],
    *,
    max_cases: int,
) -> tuple[CapabilityValidationCheck, ...]:
    records = tuple(checks)
    attestation_records = tuple(attestations)
    if not 2 <= len(records) <= max_cases:
        raise ValueError("capability admission evidence violates the case-count bound")
    case_ids = [record.case_id for record in records]
    if len(case_ids) != len(set(case_ids)):
        raise ValueError("capability admission evidence contains duplicate case IDs")
    suites = {record.suite for record in records}
    if not {"acceptance", "adversarial"}.issubset(suites):
        raise ValueError(
            "capability admission requires acceptance and adversarial suites"
        )
    attestation_keys = [
        (record.oracle_id, record.oracle_hash) for record in attestation_records
    ]
    if len(attestation_keys) != len(set(attestation_keys)):
        raise ValueError("capability admission contains duplicate oracle attestations")
    by_oracle = dict(zip(attestation_keys, attestation_records, strict=True))
    independent = False
    for check in records:
        attestation = by_oracle.get((check.oracle_id, check.oracle_hash))
        if attestation is None:
            raise ValueError(
                f"capability admission check {check.case_id!r} lacks its oracle attestation"
            )
        if (
            check.oracle_attestation_hash != attestation.attestation_hash
            or check.acceptance_case_hash != attestation.acceptance_case_hash
            or check.oracle_kind != attestation.oracle_kind
            or check.independent_of_candidate
            != attestation.independent_of_candidate
            or check.frozen_before_candidate != attestation.frozen_before_candidate
        ):
            raise ValueError(
                f"capability admission check {check.case_id!r} has stale oracle binding"
            )
        independent = independent or (
            check.independently_authored
            and check.independent_of_candidate
            and check.frozen_before_candidate
            and check.oracle_kind in _INDEPENDENT_ORACLE_KINDS
        )
    if not independent:
        raise ValueError("capability admission requires an independent frozen oracle")
    return records


class CapabilityCandidate(AcquisitionRecord):
    candidate_id: str
    project_id: str
    request_id: str
    specification: CapabilitySpecification
    state: str
    validation_checks: list[CapabilityValidationCheck]
    oracle_attestations: list[CapabilityOracleAttestation]
    diagnostics: list[str]
    source_hash: str
    candidate_hash: str = ""

    @model_validator(mode="after")
    def _candidate_invariants(self) -> Self:
        _safe_id(self.candidate_id, field="candidate_id")
        _safe_id(self.project_id, field="project_id")
        _digest(self.source_hash, field="source_hash")
        if self.state not in {"accepted", "failed"}:
            raise ValueError("capability candidate state is unsupported")
        if not self.validation_checks:
            raise ValueError("capability candidate requires validation checks")
        _validate_admission_evidence(
            self.validation_checks,
            self.oracle_attestations,
            max_cases=self.specification.resource_bounds["max_cases"],
        )
        if self.state == "accepted" and not all(
            check.passed for check in self.validation_checks
        ):
            raise ValueError("accepted capability candidate contains a failed check")
        expected = _hash(self.model_dump(mode="json", exclude={"candidate_hash"}))
        if self.candidate_hash and self.candidate_hash != expected:
            raise ValueError("capability candidate hash is stale")
        object.__setattr__(self, "candidate_hash", expected)
        return self


class CapabilityAdmissionReceipt(AcquisitionRecord):
    """Store-signed proof that the host validator admitted one exact candidate."""

    receipt_id: str
    project_id: str
    candidate_hash: str
    specification_hash: str
    validation_hashes: tuple[str, ...]
    oracle_attestation_hashes: tuple[str, ...]
    suites: tuple[str, ...]
    issuer: str = "lattice-capability-package-store-v1"
    signature: str

    @model_validator(mode="after")
    def _receipt_shape(self) -> Self:
        _safe_id(self.receipt_id, field="receipt_id")
        _safe_id(self.project_id, field="project_id")
        _digest(self.candidate_hash, field="candidate_hash")
        _digest(self.specification_hash, field="specification_hash")
        _digest(self.signature, field="admission signature")
        for value in (*self.validation_hashes, *self.oracle_attestation_hashes):
            _digest(value, field="admission evidence hash")
        if (
            self.validation_hashes != tuple(sorted(set(self.validation_hashes)))
            or self.oracle_attestation_hashes
            != tuple(sorted(set(self.oracle_attestation_hashes)))
            or self.suites != tuple(sorted(set(self.suites)))
        ):
            raise ValueError("capability admission receipt collections must be canonical")
        if not {"acceptance", "adversarial"}.issubset(self.suites):
            raise ValueError("capability admission receipt lacks required suites")
        return self


class InstalledCapability(AcquisitionRecord):
    package_id: str
    project_id: str
    capability_id: str
    version: str
    request_id: str
    candidate_hash: str
    specification: CapabilitySpecification
    validation_hashes: list[str]
    admission_receipt: CapabilityAdmissionReceipt | None = None
    state: str = "installed"
    installed_package_hash: str = ""
    limitations: list[str]
    provenance: dict[str, str]

    @model_validator(mode="after")
    def _installed_hash(self) -> Self:
        _safe_id(self.package_id, field="package_id")
        _safe_id(self.project_id, field="project_id")
        _safe_id(self.capability_id, field="capability_id")
        _digest(self.candidate_hash, field="candidate_hash")
        for value in self.validation_hashes:
            _digest(value, field="validation hash")
        if self.state not in {
            "provisional",
            "installed",
            "revoked",
            "superseded",
            "quarantined",
        }:
            raise ValueError("installed capability state is unsupported")
        if self.state == "installed" and self.admission_receipt is None:
            raise ValueError("installed capability requires an admission receipt")
        if self.admission_receipt is not None and (
            self.admission_receipt.project_id != self.project_id
            or self.admission_receipt.candidate_hash != self.candidate_hash
            or self.admission_receipt.specification_hash
            != self.specification.specification_hash
            or list(self.admission_receipt.validation_hashes)
            != sorted(self.validation_hashes)
        ):
            raise ValueError("installed capability admission receipt is inconsistent")
        expected = _hash(
            self.model_dump(mode="json", exclude={"installed_package_hash"})
        )
        if self.installed_package_hash and self.installed_package_hash != expected:
            raise ValueError("installed capability package hash is stale")
        object.__setattr__(self, "installed_package_hash", expected)
        return self


class PublishedCapability(AcquisitionRecord):
    """Content-addressed reusable capability with its acceptance evidence."""

    catalog_package_id: str
    capability_id: str
    version: str
    source_project_id: str
    source_candidate_hash: str
    source_package_hash: str
    specification: CapabilitySpecification
    validation_checks: list[CapabilityValidationCheck]
    oracle_attestations: list[CapabilityOracleAttestation]
    state: str = "available"
    catalog_package_hash: str = ""

    @model_validator(mode="after")
    def _published_hash(self) -> Self:
        _safe_id(self.catalog_package_id, field="catalog_package_id")
        _safe_id(self.capability_id, field="capability_id")
        _safe_id(self.source_project_id, field="source_project_id")
        _digest(self.source_candidate_hash, field="source_candidate_hash")
        _digest(self.source_package_hash, field="source_package_hash")
        if self.version != self.specification.version:
            raise ValueError("published capability version is inconsistent")
        if self.capability_id != self.specification.capability_id:
            raise ValueError("published capability ID is inconsistent")
        if self.specification.remedy_kind != "reusable_declarative":
            raise ValueError("only reusable declarative capabilities can be published")
        if self.state not in {"available", "revoked", "quarantined"}:
            raise ValueError("published capability state is unsupported")
        if not self.validation_checks or not all(
            check.passed for check in self.validation_checks
        ):
            raise ValueError("published capability requires passing validation checks")
        _validate_admission_evidence(
            self.validation_checks,
            self.oracle_attestations,
            max_cases=self.specification.resource_bounds["max_cases"],
        )
        expected = _hash(
            self.model_dump(mode="json", exclude={"catalog_package_hash"})
        )
        if self.catalog_package_hash and self.catalog_package_hash != expected:
            raise ValueError("published capability package hash is stale")
        object.__setattr__(self, "catalog_package_hash", expected)
        return self


class CapabilityAcquisitionResult(AcquisitionRecord):
    request: CapabilityRequest
    candidate: CapabilityCandidate
    installed: InstalledCapability | None = None
    disposition: str

    @model_validator(mode="after")
    def _disposition(self) -> Self:
        if self.disposition == "installed" and self.installed is None:
            raise ValueError("installed acquisition result requires a package")
        if self.disposition != "installed" and self.installed is not None:
            raise ValueError("failed acquisition result cannot contain a package")
        return self


class DeclarativeCapability:
    """Loaded, hash-verified declarative calculation capability."""

    def __init__(self, installed: InstalledCapability) -> None:
        if installed.state not in {"provisional", "installed"}:
            raise CapabilityAcquisitionError("capability package is not installed")
        self.installed = installed

    def execute(
        self,
        inputs: Mapping[str, CalculationInput | Mapping[str, Any]],
    ) -> DimensionalValue:
        spec = self.installed.specification
        if set(inputs) != set(spec.input_dimensions):
            raise CapabilityAcquisitionError("capability input set is incompatible")
        variables: dict[str, DimensionalValue] = {}
        for name in sorted(inputs):
            raw = inputs[name]
            record = (
                raw
                if isinstance(raw, CalculationInput)
                else CalculationInput.model_validate({"input_id": name, **raw})
            )
            if record.input_id != name:
                raise CapabilityAcquisitionError("capability input ID is inconsistent")
            if record.dimensions != spec.input_dimensions[name]:
                raise CapabilityAcquisitionError(
                    f"capability input {name!r} has incompatible dimensions"
                )
            variables[name] = DimensionalValue(
                value=record.canonical_value,
                dimensions=record.dimensions,
            )
        result = evaluate_formula(spec.formula, variables)
        if result.dimensions != spec.output_dimensions:
            raise CapabilityAcquisitionError("capability output dimensions are incompatible")
        return result


class CapabilityPackageStore:
    """Atomic POSIX descriptor-backed store bound to exactly one project."""

    _INDEX = "index.json"
    _STORE = "store.json"
    _ADMISSION_KEY = ".admission-key"
    _ORACLE_TRUST_KEY = ".oracle-trust-key"

    def __init__(
        self,
        root: str | Path,
        *,
        project_id: str,
        oracle_trust_key: bytes | None = None,
    ) -> None:
        _safe_id(project_id, field="project_id")
        raw = os.fspath(root)
        if isinstance(raw, bytes) or not raw or "\x00" in raw:
            raise CapabilityAcquisitionError("capability store root is invalid")
        path = _canonical_store_root(raw)
        self.root = path
        self.project_id = project_id
        self._filesystem = _DescriptorStoreRoot(
            path,
            label="capability store",
        )
        with self._filesystem.transaction(label="capability store"):
            store_exists = self._filesystem.exists(
                (self._STORE,),
                label="capability store identity record",
            )
            self._oracle_trust_key = self._load_or_configure_oracle_trust_key(
                configured_key=oracle_trust_key,
                allow_create=not store_exists,
            )
            self._admission_secret = self._load_or_create_admission_secret()
            self._filesystem.ensure_directory(
                ("candidates",),
                label="capability candidate directory",
            )
            self._filesystem.ensure_directory(
                ("packages",),
                label="capability package directory",
            )
            expected = {
                "store_version": CAPABILITY_PACKAGE_STORE_VERSION,
                "project_id": project_id,
            }
            if not store_exists:
                self._filesystem.create_json_exclusive(
                    (self._STORE,),
                    expected,
                    label="capability store identity record",
                )
            stored = self._read_json(self._STORE)
            if stored != expected:
                raise CapabilityAcquisitionError(
                    "capability store belongs to another project or version"
                )
            if not self._filesystem.exists(
                (self._INDEX,),
                label="capability store index",
            ):
                self._filesystem.create_json_exclusive(
                    (self._INDEX,),
                    {"project_id": project_id, "capabilities": {}},
                    label="capability store index",
                )
            self._read_index()

    def record_candidate(self, candidate: CapabilityCandidate) -> Path:
        """Persist a candidate and return a non-authoritative convenience path.

        The returned :class:`Path` preserves the existing API for display and
        local diagnostics only. Trusted callers must reload through this store,
        because a pathname cannot retain the descriptor binding used here.
        """

        with self._filesystem.transaction(label="capability store"):
            return self._record_candidate_locked(candidate)

    def _record_candidate_locked(self, candidate: CapabilityCandidate) -> Path:
        if candidate.project_id != self.project_id:
            raise CapabilityAcquisitionError("candidate belongs to another project")
        filename = f"{candidate.candidate_hash}.json"
        path = self.root / "candidates" / filename
        components = ("candidates", filename)
        if self._filesystem.exists(
            components,
            label="capability candidate record",
        ):
            if self._read_json(*components) != candidate.model_dump(mode="json"):
                raise CapabilityAcquisitionError("candidate hash collision")
            return path
        self._write_atomic(components, candidate.model_dump(mode="json"))
        return path

    def install(
        self,
        candidate: CapabilityCandidate,
        *,
        admission_receipt: CapabilityAdmissionReceipt | None = None,
    ) -> InstalledCapability:
        if admission_receipt is None:
            raise CapabilityAcquisitionError(
                "capability installation requires a host-issued admission receipt"
            )
        candidate = CapabilityCandidate.model_validate(
            candidate.model_dump(mode="json", exclude_none=False)
        )
        self._verify_admission(candidate, admission_receipt)
        with self._filesystem.transaction(label="capability store"):
            self._record_candidate_locked(candidate)
            if candidate.state != "accepted":
                raise CapabilityAcquisitionError(
                    "failed capability candidate cannot be installed"
                )
            _validate_admission_evidence(
                candidate.validation_checks,
                candidate.oracle_attestations,
                max_cases=candidate.specification.resource_bounds["max_cases"],
            )
            spec = candidate.specification
            installed = InstalledCapability(
                package_id=f"package.{candidate.candidate_hash[:24]}",
                project_id=self.project_id,
                capability_id=spec.capability_id,
                version=spec.version,
                request_id=spec.request_id,
                candidate_hash=candidate.candidate_hash,
                specification=spec,
                validation_hashes=[
                    check.check_hash for check in candidate.validation_checks
                ],
                admission_receipt=admission_receipt,
                limitations=spec.limitations,
                provenance=spec.provenance,
            )
            package_components = ("packages", spec.capability_id)
            self._filesystem.ensure_directory(
                package_components,
                label="capability version package directory",
            )
            package_filename = f"{installed.installed_package_hash}.json"
            package_record = (*package_components, package_filename)
            if self._filesystem.exists(
                package_record,
                label="capability package record",
            ):
                if self._read_json(*package_record) != installed.model_dump(mode="json"):
                    raise CapabilityAcquisitionError(
                        "capability package hash collision"
                    )
            else:
                self._write_atomic(
                    package_record,
                    installed.model_dump(mode="json"),
                )
            index = self._read_index()
            capabilities = dict(index["capabilities"])
            existing = capabilities.get(spec.capability_id)
            if isinstance(existing, dict) and existing.get("state") == "installed":
                if existing.get("package_hash") != installed.installed_package_hash:
                    raise CapabilityAcquisitionError(
                        "capability ID already has an installed version; supersede explicitly"
                    )
            capabilities[spec.capability_id] = {
                "package_hash": installed.installed_package_hash,
                "version": installed.version,
                "state": "installed",
                "reason": "",
            }
            self._write_atomic(
                (self._INDEX,),
                {"project_id": self.project_id, "capabilities": capabilities},
            )
            return installed

    def resolve(
        self,
        capability_id: str,
        *,
        expected_hash: str | None = None,
    ) -> InstalledCapability:
        _safe_id(capability_id, field="capability_id")
        index = self._read_index()
        entry = index["capabilities"].get(capability_id)
        if not isinstance(entry, dict) or entry.get("state") != "installed":
            raise CapabilityAcquisitionError(
                "capability is not installed in this project"
            )
        package_hash = _digest(str(entry.get("package_hash", "")), field="package hash")
        if expected_hash is not None and _digest(
            expected_hash, field="expected package hash"
        ) != package_hash:
            raise CapabilityAcquisitionError("capability package hash changed")
        payload = self._read_json(
            "packages",
            capability_id,
            f"{package_hash}.json",
        )
        installed = InstalledCapability.model_validate(payload)
        if (
            installed.project_id != self.project_id
            or installed.capability_id != capability_id
            or installed.installed_package_hash != package_hash
            or installed.state != "installed"
        ):
            raise CapabilityAcquisitionError("capability package binding is invalid")
        candidate = CapabilityCandidate.model_validate(
            self._read_json(
                "candidates",
                f"{installed.candidate_hash}.json",
            )
        )
        self.verify_installation(candidate, installed)
        return installed

    def verify_installation(
        self,
        candidate: CapabilityCandidate,
        installed: InstalledCapability,
    ) -> None:
        """Verify exact package/candidate/host-admission binding without mutation."""

        candidate = CapabilityCandidate.model_validate(
            candidate.model_dump(mode="json", exclude_none=False)
        )
        installed = InstalledCapability.model_validate(
            installed.model_dump(mode="json", exclude_none=False)
        )
        if (
            candidate.state != "accepted"
            or candidate.project_id != self.project_id
            or installed.project_id != self.project_id
            or installed.candidate_hash != candidate.candidate_hash
            or installed.validation_hashes
            != [check.check_hash for check in candidate.validation_checks]
            or installed.specification != candidate.specification
        ):
            raise CapabilityAcquisitionError(
                "installed candidate admission binding is invalid"
            )
        if installed.admission_receipt is None:
            raise CapabilityAcquisitionError(
                "installed capability admission receipt is missing"
            )
        self._verify_admission(candidate, installed.admission_receipt)

    def revoke(self, capability_id: str, *, reason: str) -> None:
        if not reason.strip():
            raise CapabilityAcquisitionError("capability revocation requires a reason")
        with self._filesystem.transaction(label="capability store"):
            index = self._read_index()
            capabilities = dict(index["capabilities"])
            entry = capabilities.get(capability_id)
            if not isinstance(entry, dict) or entry.get("state") != "installed":
                raise CapabilityAcquisitionError(
                    "only an installed capability can be revoked"
                )
            capabilities[capability_id] = {
                **entry,
                "state": "revoked",
                "reason": reason[:2048],
            }
            self._write_atomic(
                (self._INDEX,),
                {"project_id": self.project_id, "capabilities": capabilities},
            )

    def installed(self) -> tuple[InstalledCapability, ...]:
        index = self._read_index()
        return tuple(
            self.resolve(capability_id)
            for capability_id, entry in sorted(index["capabilities"].items())
            if isinstance(entry, dict) and entry.get("state") == "installed"
        )

    def status_snapshot(self) -> dict[str, Any]:
        """Return a bounded, path-free status projection for API and UI use."""

        index = self._read_index()
        capabilities: list[dict[str, Any]] = []
        for capability_id, entry in sorted(index["capabilities"].items()):
            if not isinstance(entry, dict):
                raise CapabilityAcquisitionError("capability store index entry is invalid")
            state = str(entry.get("state", ""))
            package_hash = _digest(
                str(entry.get("package_hash", "")),
                field="package hash",
            )
            if state == "installed":
                installed = self.resolve(
                    capability_id,
                    expected_hash=package_hash,
                )
                validation_hashes = installed.validation_hashes
                limitations = installed.limitations
            else:
                validation_hashes = []
                limitations = []
            capabilities.append(
                {
                    "capability_id": capability_id,
                    "version": str(entry.get("version", "")),
                    "state": state,
                    "package_hash": package_hash,
                    "validation_hashes": validation_hashes,
                    "limitations": limitations,
                    "reason": str(entry.get("reason", "")),
                }
            )
        candidates: list[dict[str, Any]] = []
        for filename, payload in self._filesystem.json_records(
            ("candidates",),
            label="capability candidate directory",
        ):
            candidate = CapabilityCandidate.model_validate(payload)
            if filename.removesuffix(".json") != candidate.candidate_hash:
                raise CapabilityAcquisitionError(
                    "candidate filename does not match its content hash"
                )
            candidates.append(
                {
                    "candidate_id": candidate.candidate_id,
                    "candidate_hash": candidate.candidate_hash,
                    "capability_id": candidate.specification.capability_id,
                    "version": candidate.specification.version,
                    "state": candidate.state,
                    "diagnostic_count": len(candidate.diagnostics),
                }
            )
        return {
            "store_version": CAPABILITY_PACKAGE_STORE_VERSION,
            "project_id": self.project_id,
            "capabilities": capabilities,
            "candidates": candidates,
        }

    def _read_index(self) -> dict[str, Any]:
        value = self._read_json(self._INDEX)
        if (
            not isinstance(value, dict)
            or set(value) != {"project_id", "capabilities"}
            or value.get("project_id") != self.project_id
            or not isinstance(value.get("capabilities"), dict)
        ):
            raise CapabilityAcquisitionError("capability store index is invalid")
        return value

    def _issue_admission(
        self,
        candidate: CapabilityCandidate,
    ) -> CapabilityAdmissionReceipt:
        """Host-only issuance used after the validator or trusted catalog succeeds."""

        candidate = CapabilityCandidate.model_validate(
            candidate.model_dump(mode="json", exclude_none=False)
        )
        if candidate.project_id != self.project_id or candidate.state != "accepted":
            raise CapabilityAcquisitionError(
                "only an accepted project-bound candidate can be admitted"
            )
        self._verify_oracle_attestations(candidate.oracle_attestations)
        unsigned = self._admission_fields(candidate)
        signature = hmac.new(
            self._admission_secret,
            _canonical_json(unsigned),
            hashlib.sha256,
        ).hexdigest()
        return CapabilityAdmissionReceipt(**unsigned, signature=signature)

    def _verify_admission(
        self,
        candidate: CapabilityCandidate,
        receipt: CapabilityAdmissionReceipt,
    ) -> None:
        self._verify_oracle_attestations(candidate.oracle_attestations)
        receipt = CapabilityAdmissionReceipt.model_validate(
            receipt.model_dump(mode="json", exclude_none=False)
        )
        unsigned = self._admission_fields(candidate)
        expected_signature = hmac.new(
            self._admission_secret,
            _canonical_json(unsigned),
            hashlib.sha256,
        ).hexdigest()
        if (
            _canonical_json(
                receipt.model_dump(mode="json", exclude={"signature"})
            )
            != _canonical_json(unsigned)
            or not hmac.compare_digest(receipt.signature, expected_signature)
        ):
            raise CapabilityAcquisitionError(
                "capability admission receipt is invalid for this store"
            )

    def _admission_fields(self, candidate: CapabilityCandidate) -> dict[str, Any]:
        return {
            "receipt_id": f"admission.{candidate.candidate_hash[:24]}",
            "project_id": self.project_id,
            "candidate_hash": candidate.candidate_hash,
            "specification_hash": candidate.specification.specification_hash,
            "validation_hashes": tuple(
                sorted(check.check_hash for check in candidate.validation_checks)
            ),
            "oracle_attestation_hashes": tuple(
                sorted(
                    record.attestation_hash
                    for record in candidate.oracle_attestations
                )
            ),
            "suites": tuple(
                sorted({check.suite for check in candidate.validation_checks})
            ),
            "issuer": "lattice-capability-package-store-v1",
        }

    def _verify_oracle_attestations(
        self,
        attestations: Iterable[CapabilityOracleAttestation],
    ) -> tuple[CapabilityOracleAttestation, ...]:
        records = tuple(
            CapabilityOracleAttestation.model_validate(
                record.model_dump(mode="json", exclude_none=False)
            )
            for record in attestations
        )
        if not records:
            raise CapabilityAcquisitionError(
                "capability admission requires host-signed oracle attestations"
            )
        for record in records:
            self._verify_oracle_attestation(record)
        return records

    def _verify_oracle_attestation(
        self,
        attestation: CapabilityOracleAttestation,
    ) -> None:
        signing_key = self._oracle_trust_key
        if signing_key is None:
            raise CapabilityAcquisitionError(
                "capability store has no host-configured oracle trust root"
            )
        expected_root = _oracle_trust_root_id(signing_key)
        expected_signature = hmac.new(
            signing_key,
            _canonical_json(
                _oracle_attestation_payload(
                    attestation.model_dump(mode="json", exclude_none=False)
                )
            ),
            hashlib.sha256,
        ).hexdigest()
        if (
            attestation.trust_root_id != expected_root
            or not hmac.compare_digest(attestation.signature, expected_signature)
        ):
            raise CapabilityAcquisitionError(
                "oracle attestation is not signed by the store trust root"
            )

    def _load_or_configure_oracle_trust_key(
        self,
        *,
        configured_key: bytes | None,
        allow_create: bool,
    ) -> bytes | None:
        if configured_key is not None:
            _oracle_trust_root_id(configured_key)
        components = (self._ORACLE_TRUST_KEY,)
        if not self._filesystem.exists(
            components,
            label="oracle trust root",
        ):
            if configured_key is None:
                return None
            if not allow_create:
                raise CapabilityAcquisitionError(
                    "oracle trust root can only be configured when the store is created"
                )
            self._filesystem.create_exclusive(
                components,
                configured_key,
                label="oracle trust root",
            )
        persisted_key = self._filesystem.read_bytes(
            components,
            label="oracle trust root",
            max_bytes=32,
            owner_private=True,
        )
        if len(persisted_key) != 32:
            raise CapabilityAcquisitionError("oracle trust root is unsafe")
        if configured_key is not None and not hmac.compare_digest(
            configured_key,
            persisted_key,
        ):
            raise CapabilityAcquisitionError(
                "configured oracle trust root does not match the store"
            )
        return persisted_key

    def _load_or_create_admission_secret(self) -> bytes:
        components = (self._ADMISSION_KEY,)
        generated = secrets.token_bytes(32)
        created = self._filesystem.create_exclusive(
            components,
            generated,
            label="capability admission key",
        )
        secret = self._filesystem.read_bytes(
            components,
            label="capability admission key",
            max_bytes=32,
            owner_private=True,
        )
        if len(secret) != 32:
            raise CapabilityAcquisitionError("capability admission key is unsafe")
        if created and not hmac.compare_digest(generated, secret):
            raise CapabilityAcquisitionError(
                "capability admission key changed while it was created"
            )
        return secret

    def _read_json(self, *components: str) -> dict[str, Any]:
        return self._filesystem.read_json(
            components,
            label="capability store record",
        )

    def _write_atomic(
        self,
        components: Sequence[str],
        value: object,
    ) -> None:
        self._filesystem.write_json(
            components,
            value,
            label="capability store record",
        )


class ReusableCapabilityCatalog:
    """POSIX descriptor-backed catalog for reuse across isolated project stores."""

    _CATALOG = "catalog.json"

    def __init__(self, root: str | Path) -> None:
        raw = os.fspath(root)
        if isinstance(raw, bytes) or not raw or "\x00" in raw:
            raise CapabilityAcquisitionError("reusable catalog root is invalid")
        path = _canonical_store_root(raw)
        self.root = path
        self._filesystem = _DescriptorStoreRoot(
            path,
            label="reusable capability catalog",
        )
        with self._filesystem.transaction(label="reusable capability catalog"):
            self._filesystem.ensure_directory(
                ("packages",),
                label="reusable capability package directory",
            )
            if not self._filesystem.exists(
                (self._CATALOG,),
                label="reusable capability catalog record",
            ):
                self._filesystem.create_json_exclusive(
                    (self._CATALOG,),
                    {
                        "catalog_version": REUSABLE_CAPABILITY_CATALOG_VERSION,
                        "capabilities": {},
                    },
                    label="reusable capability catalog record",
                )
            self._read_catalog()

    def publish(
        self,
        *,
        candidate: CapabilityCandidate,
        installed: InstalledCapability,
        source_store: CapabilityPackageStore,
    ) -> PublishedCapability:
        source_store.verify_installation(candidate, installed)
        if candidate.state != "accepted":
            raise CapabilityAcquisitionError(
                "failed capability candidate cannot be published"
            )
        if (
            candidate.candidate_hash != installed.candidate_hash
            or candidate.project_id != installed.project_id
            or candidate.specification != installed.specification
            or installed.state != "installed"
            or installed.validation_hashes
            != [check.check_hash for check in candidate.validation_checks]
        ):
            raise CapabilityAcquisitionError(
                "published capability is not bound to its installed candidate"
            )
        published = PublishedCapability(
            catalog_package_id=f"catalog.{installed.capability_id}.{installed.version}",
            capability_id=installed.capability_id,
            version=installed.version,
            source_project_id=installed.project_id,
            source_candidate_hash=candidate.candidate_hash,
            source_package_hash=installed.installed_package_hash,
            specification=installed.specification,
            validation_checks=candidate.validation_checks,
            oracle_attestations=candidate.oracle_attestations,
        )
        with self._filesystem.transaction(label="reusable capability catalog"):
            package_components = ("packages", published.capability_id)
            self._filesystem.ensure_directory(
                package_components,
                label="reusable capability version directory",
            )
            package_record = (
                *package_components,
                f"{published.catalog_package_hash}.json",
            )
            if self._filesystem.exists(
                package_record,
                label="reusable capability package record",
            ):
                if (
                    self._read_json(*package_record)
                    != published.model_dump(mode="json")
                ):
                    raise CapabilityAcquisitionError(
                        "reusable capability hash collision"
                    )
            else:
                self._write_atomic(
                    package_record,
                    published.model_dump(mode="json"),
                )
            catalog = self._read_catalog()
            capabilities = dict(catalog["capabilities"])
            existing = capabilities.get(published.capability_id)
            entry = {
                "catalog_package_hash": published.catalog_package_hash,
                "version": published.version,
                "state": "available",
                "reason": "",
            }
            if isinstance(existing, dict) and existing != entry:
                raise CapabilityAcquisitionError(
                    "reusable capability already exists; supersede explicitly"
                )
            capabilities[published.capability_id] = entry
            self._write_atomic(
                (self._CATALOG,),
                {
                    "catalog_version": REUSABLE_CAPABILITY_CATALOG_VERSION,
                    "capabilities": capabilities,
                },
            )
            return published

    def resolve(
        self,
        capability_id: str,
        *,
        expected_hash: str,
    ) -> PublishedCapability:
        _safe_id(capability_id, field="capability_id")
        expected = _digest(expected_hash, field="expected catalog package hash")
        catalog = self._read_catalog()
        entry = catalog["capabilities"].get(capability_id)
        if not isinstance(entry, dict) or entry.get("state") != "available":
            raise CapabilityAcquisitionError(
                "reusable capability is not available in the catalog"
            )
        if entry.get("catalog_package_hash") != expected:
            raise CapabilityAcquisitionError("reusable capability package hash changed")
        published = PublishedCapability.model_validate(
            self._read_json(
                "packages",
                capability_id,
                f"{expected}.json",
            )
        )
        if (
            published.capability_id != capability_id
            or published.catalog_package_hash != expected
            or published.state != "available"
        ):
            raise CapabilityAcquisitionError(
                "reusable capability package binding is invalid"
            )
        return published

    def install_into(
        self,
        store: CapabilityPackageStore,
        *,
        capability_id: str,
        expected_hash: str,
    ) -> InstalledCapability:
        """Import exact acceptance evidence into another project-scoped store."""

        published = self.resolve(capability_id, expected_hash=expected_hash)
        imported = CapabilityCandidate(
            candidate_id=(
                f"candidate.imported.{published.catalog_package_hash[:24]}"
            ),
            project_id=store.project_id,
            request_id=published.specification.request_id,
            specification=published.specification,
            state="accepted",
            validation_checks=published.validation_checks,
            oracle_attestations=published.oracle_attestations,
            diagnostics=[],
            source_hash=_hash(
                {
                    "catalog_package_hash": published.catalog_package_hash,
                    "source_candidate_hash": published.source_candidate_hash,
                }
            ),
        )
        admission = store._issue_admission(imported)
        return store.install(imported, admission_receipt=admission)

    def revoke(self, capability_id: str, *, reason: str) -> None:
        if not reason.strip():
            raise CapabilityAcquisitionError(
                "reusable capability revocation requires a reason"
            )
        with self._filesystem.transaction(label="reusable capability catalog"):
            catalog = self._read_catalog()
            capabilities = dict(catalog["capabilities"])
            entry = capabilities.get(capability_id)
            if not isinstance(entry, dict) or entry.get("state") != "available":
                raise CapabilityAcquisitionError(
                    "only an available reusable capability can be revoked"
                )
            capabilities[capability_id] = {
                **entry,
                "state": "revoked",
                "reason": reason[:2048],
            }
            self._write_atomic(
                (self._CATALOG,),
                {
                    "catalog_version": REUSABLE_CAPABILITY_CATALOG_VERSION,
                    "capabilities": capabilities,
                },
            )

    def status_snapshot(self) -> dict[str, Any]:
        """Return exact catalog hashes and state without filesystem disclosure."""

        catalog = self._read_catalog()
        records: list[dict[str, Any]] = []
        for capability_id, entry in sorted(catalog["capabilities"].items()):
            if not isinstance(entry, dict):
                raise CapabilityAcquisitionError(
                    "reusable capability catalog entry is invalid"
                )
            package_hash = _digest(
                str(entry.get("catalog_package_hash", "")),
                field="catalog package hash",
            )
            if entry.get("state") == "available":
                published = self.resolve(
                    capability_id,
                    expected_hash=package_hash,
                )
                source_project_id = published.source_project_id
                source_package_hash = published.source_package_hash
                validation_hashes = [
                    check.check_hash for check in published.validation_checks
                ]
            else:
                source_project_id = ""
                source_package_hash = ""
                validation_hashes = []
            records.append(
                {
                    "capability_id": capability_id,
                    "version": str(entry.get("version", "")),
                    "state": str(entry.get("state", "")),
                    "catalog_package_hash": package_hash,
                    "source_project_id": source_project_id,
                    "source_package_hash": source_package_hash,
                    "validation_hashes": validation_hashes,
                    "reason": str(entry.get("reason", "")),
                }
            )
        return {
            "catalog_version": REUSABLE_CAPABILITY_CATALOG_VERSION,
            "capabilities": records,
        }

    def _read_catalog(self) -> dict[str, Any]:
        value = self._read_json(self._CATALOG)
        if (
            set(value) != {"catalog_version", "capabilities"}
            or value.get("catalog_version")
            != REUSABLE_CAPABILITY_CATALOG_VERSION
            or not isinstance(value.get("capabilities"), dict)
        ):
            raise CapabilityAcquisitionError("reusable capability catalog is invalid")
        return value

    def _read_json(self, *components: str) -> dict[str, Any]:
        return self._filesystem.read_json(
            components,
            label="reusable capability catalog record",
        )

    def _write_atomic(
        self,
        components: Sequence[str],
        value: object,
    ) -> None:
        self._filesystem.write_json(
            components,
            value,
            label="reusable capability catalog record",
        )


class CapabilityAcquisitionLoop:
    """Specify, validate, persist, install, reload, and resume one capability."""

    def __init__(
        self,
        store: CapabilityPackageStore,
        *,
        oracle_attestations: Iterable[CapabilityOracleAttestation] = (),
    ) -> None:
        self.store = store
        supplied_attestations = tuple(oracle_attestations)
        attestations = (
            self.store._verify_oracle_attestations(supplied_attestations)
            if supplied_attestations
            else ()
        )
        keys = [(item.oracle_id, item.oracle_hash) for item in attestations]
        if len(keys) != len(set(keys)):
            raise CapabilityAcquisitionError(
                "oracle attestations contain duplicate identity/hash bindings"
            )
        self._oracle_attestations = dict(zip(keys, attestations, strict=True))

    def acquire(
        self,
        request: CapabilityRequest,
        specification: CapabilitySpecification,
        cases: Iterable[CapabilityAcceptanceCase],
    ) -> CapabilityAcquisitionResult:
        if request.project_id != self.store.project_id:
            raise CapabilityAcquisitionError("request belongs to another project")
        if specification.request_id != request.request_id:
            raise CapabilityAcquisitionError("specification belongs to another request")
        if specification.input_dimensions != request.required_inputs:
            raise CapabilityAcquisitionError(
                "specification input contract does not satisfy the capability request"
            )
        if {
            specification.output_id: specification.output_dimensions
        } != request.required_outputs:
            raise CapabilityAcquisitionError(
                "specification output contract does not satisfy the capability request"
            )
        records = tuple(cases)
        if not 2 <= len(records) <= specification.resource_bounds["max_cases"]:
            raise CapabilityAcquisitionError(
                "capability validation case count violates the specification"
            )
        if not any(case.suite == "acceptance" for case in records):
            raise CapabilityAcquisitionError(
                "capability validation requires a distinct acceptance suite"
            )
        if not any(case.suite == "adversarial" for case in records):
            raise CapabilityAcquisitionError(
                "capability validation requires a distinct adversarial suite"
            )
        unattested = [
            case.case_id
            for case in records
            if (case.oracle_id, case.oracle_hash)
            not in self._oracle_attestations
            or self._oracle_attestations[
                (case.oracle_id, case.oracle_hash)
            ].acceptance_case_hash
            != _hash(case)
        ]
        if unattested:
            raise CapabilityAcquisitionError(
                "capability validation requires host-signed frozen oracles: "
                f"{sorted(unattested)}"
            )
        if not any(
            case.independently_authored
            and (
                attestation := self._oracle_attestations[
                    (case.oracle_id, case.oracle_hash)
                ]
            ).independent_of_candidate
            and attestation.frozen_before_candidate
            and attestation.oracle_kind
            == case.oracle_kind
            and attestation.oracle_kind
            in {
                "analytical_oracle",
                "trusted_benchmark",
                "differential_implementation",
                "human_review",
            }
            for case in records
        ):
            raise CapabilityAcquisitionError(
                "capability validation requires an independent oracle"
            )
        specified = (
            request
            if request.state == "specified"
            else request.transition("specified")
        )
        validating = specified.transition("validating")
        provisional = InstalledCapability(
            package_id=f"package.provisional.{specification.specification_hash[:12]}",
            project_id=request.project_id,
            capability_id=specification.capability_id,
            version=specification.version,
            request_id=request.request_id,
            candidate_hash="0" * 64,
            specification=specification,
            validation_hashes=["0" * 64],
            state="provisional",
            limitations=specification.limitations,
            provenance=specification.provenance,
        )
        executable = DeclarativeCapability(provisional)
        checks = [
            self._run_case(
                executable,
                specification,
                case,
                self._oracle_attestations[(case.oracle_id, case.oracle_hash)],
            )
            for case in records
        ]
        passed = all(check.passed for check in checks)
        source_hash = _hash(
            {
                "language": "lattice-dimensional-expression-v1",
                "formula": specification.formula,
                "specification_hash": specification.specification_hash,
            }
        )
        candidate = CapabilityCandidate(
            candidate_id=f"candidate.{_hash([specification.specification_hash, [check.check_hash for check in checks]])[:24]}",
            project_id=request.project_id,
            request_id=request.request_id,
            specification=specification,
            state="accepted" if passed else "failed",
            validation_checks=checks,
            oracle_attestations=sorted(
                {
                    (case.oracle_id, case.oracle_hash): self._oracle_attestations[
                        (case.oracle_id, case.oracle_hash)
                    ]
                    for case in records
                }.values(),
                key=lambda item: (item.oracle_id, item.oracle_hash),
            ),
            diagnostics=[
                check.diagnostic for check in checks if not check.passed
            ],
            source_hash=source_hash,
        )
        self.store.record_candidate(candidate)
        if not passed:
            return CapabilityAcquisitionResult(
                request=validating.transition("failed"),
                candidate=candidate,
                disposition="failed",
            )
        admission = self.store._issue_admission(candidate)
        installed = self.store.install(
            candidate,
            admission_receipt=admission,
        )
        installed_request = validating.transition("installed")
        return CapabilityAcquisitionResult(
            request=installed_request.transition("reload_required"),
            candidate=candidate,
            installed=installed,
            disposition="installed",
        )

    @staticmethod
    def _run_case(
        executable: DeclarativeCapability,
        specification: CapabilitySpecification,
        case: CapabilityAcceptanceCase,
        attestation: CapabilityOracleAttestation,
    ) -> CapabilityValidationCheck:
        try:
            result = executable.execute(case.inputs)
            observed_error = None
        except Exception as exc:
            result = None
            observed_error = type(exc).__name__
        if case.expected_error is not None:
            passed = observed_error == case.expected_error
            return CapabilityValidationCheck(
                case_id=case.case_id,
                suite=case.suite,
                passed=passed,
                observed_error=observed_error,
                oracle_id=case.oracle_id,
                oracle_hash=case.oracle_hash,
                acceptance_case_hash=_hash(case),
                oracle_attestation_hash=attestation.attestation_hash,
                oracle_kind=case.oracle_kind,
                independently_authored=case.independently_authored,
                independent_of_candidate=attestation.independent_of_candidate,
                frozen_before_candidate=attestation.frozen_before_candidate,
                diagnostic=(
                    ""
                    if passed
                    else f"expected error {case.expected_error}, observed {observed_error}"
                ),
            )
        assert case.expected_value is not None
        assert case.expected_units is not None
        expected = normalize_quantity(
            float(case.expected_value),
            case.expected_units,
        )
        passed = (
            result is not None
            and observed_error is None
            and result.dimensions == specification.output_dimensions
            and result.dimensions == expected.dimensions
            and math.isclose(
                result.value,
                expected.value,
                rel_tol=1e-9,
                abs_tol=1e-12,
            )
        )
        return CapabilityValidationCheck(
            case_id=case.case_id,
            suite=case.suite,
            passed=passed,
            observed_value_si=result.value if result is not None else None,
            expected_value_si=expected.value,
            observed_error=observed_error,
            oracle_id=case.oracle_id,
            oracle_hash=case.oracle_hash,
            acceptance_case_hash=_hash(case),
            oracle_attestation_hash=attestation.attestation_hash,
            oracle_kind=case.oracle_kind,
            independently_authored=case.independently_authored,
            independent_of_candidate=attestation.independent_of_candidate,
            frozen_before_candidate=attestation.frozen_before_candidate,
            diagnostic=(
                ""
                if passed
                else "capability result differs from the independent oracle"
            ),
        )

    def reload_and_resume(
        self,
        request: CapabilityRequest,
        *,
        capability_id: str,
        expected_package_hash: str,
    ) -> tuple[CapabilityRequest, DeclarativeCapability]:
        if request.state != "reload_required":
            raise CapabilityAcquisitionError(
                "capability request is not waiting for reload"
            )
        installed = self.store.resolve(
            capability_id,
            expected_hash=expected_package_hash,
        )
        return request.transition("resuming"), DeclarativeCapability(installed)


class ProjectCapabilityOverlay:
    """Model-safe descriptor overlay containing accepted project packages only."""

    def __init__(self, store: CapabilityPackageStore) -> None:
        self.store = store

    @property
    def fingerprint(self) -> str:
        return _hash(
            [
                {
                    "capability_id": item.capability_id,
                    "version": item.version,
                    "package_hash": item.installed_package_hash,
                }
                for item in self.store.installed()
            ]
        )

    def resolve(
        self,
        capability_id: str,
        *,
        expected_hash: str,
    ) -> DeclarativeCapability:
        return DeclarativeCapability(
            self.store.resolve(capability_id, expected_hash=expected_hash)
        )

    def provider_descriptors(self) -> tuple[Any, ...]:
        # Imported lazily to avoid making the core package store depend on the
        # runtime registry implementation during module initialization.
        from .tool_discovery import ProviderDescriptor, SUPPORTED_PROTOCOL_VERSION

        descriptors = []
        for sequence, installed in enumerate(self.store.installed(), start=10_000):
            spec = installed.specification
            descriptors.append(
                ProviderDescriptor(
                    protocol_version=SUPPORTED_PROTOCOL_VERSION,
                    provider_id=f"project.{self.store.project_id}",
                    tool_id=f"calculation.{spec.capability_id}",
                    version=spec.version,
                    description=spec.description,
                    input_schema={
                        "type": "object",
                        "additionalProperties": False,
                        "required": sorted(spec.input_dimensions),
                        "properties": {
                            name: {
                                "type": "object",
                                "description": (
                                    "Quantity with value, units, source_id, and optional uncertainty."
                                ),
                            }
                            for name in sorted(spec.input_dimensions)
                        },
                    },
                    output_schema={
                        "type": "object",
                        "additionalProperties": False,
                        "required": [spec.output_id],
                        "properties": {
                            spec.output_id: {
                                "type": "number",
                                "description": f"Canonical output in {spec.output_units}.",
                            }
                        },
                    },
                    category="project_calculation",
                    risk_class="read",
                    required_containment="bounded_ast",
                    required_capabilities=(),
                    produced_artifact_types=("calculation_receipt",),
                    required_evidence=("independent_oracle", "acceptance_tests"),
                    timeout_seconds=5.0,
                    cancellation_behavior="cooperative",
                    sequence=sequence,
                    approval_required=False,
                    max_retries=0,
                )
            )
        return tuple(descriptors)

    def durable_records(self, *, captured_at: str) -> tuple[Any, ...]:
        """Project installed packages into the canonical durable registry contract."""

        from design_state import (
            CapabilityAcquisition,
            CapabilityApplicability,
            CapabilityProvenance,
            CapabilityRecord,
            CapabilitySecurity,
            CapabilityTestRecord,
        )

        records = []
        for installed in self.store.installed():
            specification = installed.specification
            candidate = CapabilityCandidate.model_validate(
                self.store._read_json(
                    "candidates",
                    f"{installed.candidate_hash}.json",
                )
            )
            records.append(
                CapabilityRecord(
                    id=f"capability-record.{installed.installed_package_hash[:24]}",
                    capability_key=installed.capability_id,
                    version=installed.version,
                    availability=installed.state,
                    applicability=CapabilityApplicability(
                        stages=("analysis_and_simulation", "verification"),
                        methods=(
                            "bounded unit-aware declarative calculation",
                            specification.formula,
                        ),
                        inputs=tuple(sorted(specification.input_dimensions)),
                        outputs=(specification.output_id,),
                        exclusions=tuple(specification.limitations),
                    ),
                    provenance=CapabilityProvenance(
                        provider="lattice-project-capability-store",
                        source_identity=installed.package_id,
                        captured_at=captured_at,
                        content_hash=installed.installed_package_hash,
                        project_id=installed.project_id,
                        candidate_hash=installed.candidate_hash,
                    ),
                    tests=tuple(
                        CapabilityTestRecord(
                            id=f"capability-test.{check.check_hash[:24]}",
                            test_name=f"{check.suite}:{check.case_id}",
                            result="pass" if check.passed else "fail",
                            executed_at=captured_at,
                            artifact_hash=check.check_hash,
                            oracle_id=check.oracle_id,
                            oracle_hash=check.oracle_hash,
                        )
                        for check in candidate.validation_checks
                    ),
                    security=CapabilitySecurity(
                        trust_class="validated_declarative",
                        containment="bounded_ast",
                        network_access="forbidden",
                        filesystem_access="none",
                        data_classifications=("canonical engineering quantities",),
                        known_risks=tuple(specification.failure_modes),
                    ),
                    limits=tuple(specification.limitations),
                    acquisition=CapabilityAcquisition(
                        mode=specification.remedy_kind,
                        source=specification.provenance.get(
                            "formula_source",
                            "declared project provenance",
                        ),
                        acquired_at=captured_at,
                        approval_required=False,
                        license_or_terms=specification.license_id,
                        request_id=installed.request_id,
                        installed_package_hash=installed.installed_package_hash,
                    ),
                )
            )
        return tuple(records)


__all__ = [
    "CAPABILITY_ACQUISITION_CONTRACT_ID",
    "CAPABILITY_ACQUISITION_CONTRACT_VERSION",
    "CAPABILITY_PACKAGE_STORE_VERSION",
    "REUSABLE_CAPABILITY_CATALOG_VERSION",
    "CapabilityAcceptanceCase",
    "CapabilityAcquisitionError",
    "CapabilityAcquisitionLoop",
    "CapabilityAcquisitionResult",
    "CapabilityCandidate",
    "CapabilityPackageStore",
    "CapabilityOracleAttestation",
    "CapabilityRequest",
    "CapabilitySpecification",
    "CapabilityValidationCheck",
    "DeclarativeCapability",
    "InstalledCapability",
    "ProjectCapabilityOverlay",
    "PublishedCapability",
    "ReusableCapabilityCatalog",
]
