"""Stable, dependency-free structural verification for literal glTF 2.0 meshes.

The caller must own the containing staging directory and exclude concurrent
writers for the duration of verification. Descriptor, identity, and lexical
path rechecks detect replacement; private-stage isolation closes the unavoidable
post-check mutation window.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import os
import stat
import struct
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote_to_bytes, urlsplit


_MAX_JSON_BYTES = 16 * 1024 * 1024
_MAX_RESOURCE_BYTES = 256 * 1024 * 1024
_MAX_TOTAL_BUFFER_BYTES = 512 * 1024 * 1024
_MAX_TOTAL_IMAGE_BYTES = 64 * 1024 * 1024
_MAX_IMAGE_COUNT = 4_096
_MAX_COLLECTION_ITEMS = 500_000
_MAX_TRIANGLE_COUNT = 500_000
_MAX_PRIMITIVE_COUNT = 100_000
_MAX_ATTRIBUTES_PER_PRIMITIVE = 16
_MAX_DECODED_COMPONENTS = 16_000_000
_MAX_NODE_REFERENCES = 100_000
_MAX_SCENE_NODE_VISITS = 2_000_000
_MAX_IMAGE_PIXELS = 100_000_000
_MAX_IMAGE_CHUNKS = 100_000
_MAX_URI_CHARACTERS = 1_024
_MAX_RESOURCE_NAME_BYTES = 255
_READ_CHUNK_BYTES = 1024 * 1024
_UNSUPPORTED_COMPRESSION = {
    "EXT_meshopt_compression",
    "KHR_draco_mesh_compression",
}
_COMPONENT_FORMAT = {
    5120: ("b", 1),
    5121: ("B", 1),
    5122: ("h", 2),
    5123: ("H", 2),
    5125: ("I", 4),
    5126: ("f", 4),
}
_TYPE_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
_UNSIGNED_INDEX_COMPONENTS = {5121, 5123, 5125}
_IMAGE_SUFFIX_TYPES = {
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
}


class GltfVerificationError(RuntimeError):
    """A glTF export could not be proven to contain a safe triangle mesh."""


@dataclass(frozen=True, slots=True)
class GltfMeshMeasurements:
    """Deterministic counts derived from reachable glTF mesh content."""

    scene_count: int
    node_count: int
    reachable_mesh_count: int
    primitive_count: int
    triangle_count: int

    def as_metadata(self) -> dict[str, int]:
        return {
            "scene_count": self.scene_count,
            "node_count": self.node_count,
            "reachable_mesh_count": self.reachable_mesh_count,
            "primitive_count": self.primitive_count,
            "triangle_count": self.triangle_count,
        }


@dataclass(frozen=True, slots=True)
class GltfVerificationResult:
    """Verified local resource closure and reachable mesh measurements."""

    local_resources: frozenset[str]
    measurements: GltfMeshMeasurements


_Payload = bytes | bytearray


@dataclass(frozen=True, slots=True)
class _BufferView:
    buffer: int
    byte_offset: int
    byte_length: int
    byte_stride: int | None
    target: int | None


@dataclass(frozen=True, slots=True)
class _Accessor:
    buffer_view: int
    component_type: int
    count: int
    value_type: str
    byte_offset: int
    component_size: int
    component_count: int
    element_size: int
    stride: int
    normalized: bool
    minimum: tuple[float, ...] | None
    maximum: tuple[float, ...] | None


@dataclass(frozen=True, slots=True)
class _StablePayload:
    content: _Payload
    identity: tuple[int, ...]


def _strict_int(value: object, *, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise GltfVerificationError(f"{name} must be an integer >= {minimum}")
    return value


def _index(value: object, *, name: str, length: int) -> int:
    result = _strict_int(value, name=name)
    if result >= length:
        raise GltfVerificationError(f"{name} is out of range")
    return result


def _array(
    document: dict[str, object], name: str, *, required: bool = True
) -> list[object]:
    if name not in document and not required:
        return []
    value = document.get(name)
    if not isinstance(value, list) or (required and not value):
        qualifier = "a non-empty array" if required else "an array"
        raise GltfVerificationError(f"glTF {name} must be {qualifier}")
    if len(value) > _MAX_COLLECTION_ITEMS:
        raise GltfVerificationError(f"glTF {name} exceeds the safety limit")
    return value


def _record(value: object, *, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise GltfVerificationError(f"{name} must be an object")
    return value


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _safe_exception_kind(exc: BaseException) -> str:
    kind = type(exc).__name__
    error_number = getattr(exc, "errno", None)
    if isinstance(error_number, int):
        return f"{kind}(errno={error_number})"
    return kind


def _sanitized_cause(exc: BaseException) -> BaseException:
    kind = _safe_exception_kind(exc)
    error_number = getattr(exc, "errno", None)
    for error_type in (
        FileNotFoundError,
        PermissionError,
        NotADirectoryError,
        IsADirectoryError,
    ):
        if isinstance(exc, error_type):
            if isinstance(error_number, int):
                return error_type(error_number, kind)
            return error_type(kind)
    if isinstance(exc, OSError):
        if isinstance(error_number, int):
            return OSError(error_number, kind)
        return OSError(kind)
    if isinstance(exc, ValueError):
        return ValueError(kind)
    return RuntimeError(kind)


def _display_name(path: str | bytes | os.PathLike[str]) -> str:
    try:
        return os.path.basename(os.fsdecode(os.fspath(path))) or "<unnamed>"
    except (TypeError, ValueError, UnicodeError):
        return "<invalid-path>"


def _directory_flags() -> int:
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise GltfVerificationError(
            "secure glTF verification requires POSIX O_NOFOLLOW support"
        )
    if not hasattr(os, "O_DIRECTORY"):
        raise GltfVerificationError(
            "secure glTF verification requires POSIX O_DIRECTORY support"
        )
    return (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_DIRECTORY
        | getattr(os, "O_CLOEXEC", 0)
    )


def _open_bundle_directory(
    path: str | os.PathLike[str],
) -> tuple[int, str, tuple[int, ...]]:
    path_failure: BaseException | None = None
    try:
        raw_path = os.fsdecode(os.fspath(path))
    except TypeError as exc:
        path_failure = _sanitized_cause(exc)
    if path_failure is not None:
        raise GltfVerificationError("glTF path must be path-like") from path_failure
    if "\x00" in raw_path:
        raise GltfVerificationError("glTF path contains a NUL byte")
    absolute = os.path.abspath(raw_path)
    parts = Path(absolute).parts
    if len(parts) < 2 or not parts[-1]:
        raise GltfVerificationError("glTF path must name a file")
    descriptor: int | None = None
    traversal_failure: BaseException | None = None
    try:
        descriptor = os.open(parts[0], _directory_flags())
        for component in parts[1:-1]:
            next_descriptor = os.open(
                component,
                _directory_flags(),
                dir_fd=descriptor,
            )
            os.close(descriptor)
            descriptor = next_descriptor
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode):
            raise GltfVerificationError("glTF parent must be a directory")
        return descriptor, parts[-1], _identity(info)
    except GltfVerificationError:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        raise
    except (OSError, ValueError) as exc:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        traversal_failure = _sanitized_cause(exc)
    if traversal_failure is not None:
        raise GltfVerificationError(
            "glTF path must not traverse symlinked or invalid directories"
        ) from traversal_failure
    raise GltfVerificationError("glTF path traversal failed unexpectedly")


def _stable_read_at(
    directory_descriptor: int,
    name: str,
    *,
    maximum_bytes: int,
    role: str,
) -> _StablePayload:
    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    open_failure: tuple[str, BaseException] | None = None
    try:
        descriptor = os.open(name, flags, dir_fd=directory_descriptor)
    except (OSError, ValueError) as exc:
        open_failure = (_safe_exception_kind(exc), _sanitized_cause(exc))
    if open_failure is not None:
        kind, cause = open_failure
        raise GltfVerificationError(
            f"cannot securely open {role} {_display_name(name)!r}: {kind}"
        ) from cause
    try:
        inspection_failure: tuple[str, BaseException] | None = None
        try:
            initial = os.fstat(descriptor)
            entry = os.stat(
                name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
        except (OSError, ValueError) as exc:
            inspection_failure = (
                _safe_exception_kind(exc),
                _sanitized_cause(exc),
            )
        if inspection_failure is not None:
            kind, cause = inspection_failure
            raise GltfVerificationError(
                f"cannot inspect stable {role} {_display_name(name)!r}: {kind}"
            ) from cause
        if not stat.S_ISREG(initial.st_mode):
            raise GltfVerificationError(f"{role} must be a regular file")
        if initial.st_nlink != 1:
            raise GltfVerificationError(f"{role} must not have hard-link aliases")
        if initial.st_size <= 0:
            raise GltfVerificationError(f"{role} must be non-empty")
        if initial.st_size > maximum_bytes:
            raise GltfVerificationError(f"{role} exceeds the byte safety limit")
        if _identity(initial) != _identity(entry):
            raise GltfVerificationError(f"{role} changed before verification")

        remaining = initial.st_size
        content = bytearray()
        while remaining:
            read_failure: tuple[str, BaseException] | None = None
            try:
                chunk = os.read(descriptor, min(remaining, _READ_CHUNK_BYTES))
            except OSError as exc:
                read_failure = (
                    _safe_exception_kind(exc),
                    _sanitized_cause(exc),
                )
            if read_failure is not None:
                kind, cause = read_failure
                raise GltfVerificationError(
                    f"cannot read stable {role} {_display_name(name)!r}: {kind}"
                ) from cause
            if not chunk:
                raise GltfVerificationError(f"{role} was truncated while reading")
            content.extend(chunk)
            remaining -= len(chunk)
        recheck_failure: tuple[str, BaseException] | None = None
        try:
            if os.read(descriptor, 1):
                raise GltfVerificationError(f"{role} grew while reading")
            after = os.fstat(descriptor)
            final_entry = os.stat(
                name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
        except GltfVerificationError:
            raise
        except (OSError, ValueError) as exc:
            recheck_failure = (
                _safe_exception_kind(exc),
                _sanitized_cause(exc),
            )
        if recheck_failure is not None:
            kind, cause = recheck_failure
            raise GltfVerificationError(
                f"cannot recheck stable {role} {_display_name(name)!r}: {kind}"
            ) from cause
        expected = _identity(initial)
        if expected != _identity(after) or expected != _identity(final_entry):
            raise GltfVerificationError(f"{role} changed during verification")
        return _StablePayload(content, expected)
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _require_entry_identity(
    directory_descriptor: int,
    name: str,
    expected: tuple[int, ...],
    *,
    role: str,
) -> None:
    stat_failure: tuple[str, BaseException] | None = None
    try:
        current = os.stat(
            name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
    except (OSError, ValueError) as exc:
        stat_failure = (_safe_exception_kind(exc), _sanitized_cause(exc))
    if stat_failure is not None:
        kind, cause = stat_failure
        raise GltfVerificationError(
            f"cannot recheck {role} {_display_name(name)!r}: {kind}"
        ) from cause
    if expected != _identity(current):
        raise GltfVerificationError(f"{role} changed during verification")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise GltfVerificationError(f"glTF JSON repeats object key {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise GltfVerificationError(f"glTF JSON contains non-finite value {value}")


def _parse_document(
    directory_descriptor: int, name: str
) -> tuple[dict[str, object], tuple[int, ...]]:
    stable = _stable_read_at(
        directory_descriptor,
        name,
        maximum_bytes=_MAX_JSON_BYTES,
        role="glTF JSON",
    )
    try:
        text = stable.content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GltfVerificationError("glTF JSON must be valid UTF-8") from exc
    try:
        document = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except GltfVerificationError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise GltfVerificationError("glTF document is not strict JSON") from exc
    if not isinstance(document, dict):
        raise GltfVerificationError("glTF document root must be an object")
    asset = document.get("asset")
    if not isinstance(asset, dict) or asset.get("version") != "2.0":
        raise GltfVerificationError("glTF asset.version must equal '2.0'")
    _require_finite_json(document)
    return document, stable.identity


def _require_finite_json(value: object) -> None:
    stack = [value]
    visited = 0
    while stack:
        current = stack.pop()
        visited += 1
        if visited > _MAX_COLLECTION_ITEMS * 32:
            raise GltfVerificationError("glTF JSON exceeds the value safety limit")
        if isinstance(current, float) and not math.isfinite(current):
            raise GltfVerificationError("glTF JSON contains a non-finite number")
        if isinstance(current, dict):
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


def _decode_data_uri(
    uri: str, *, role: str, maximum_bytes: int = _MAX_RESOURCE_BYTES
) -> bytes:
    try:
        header, encoded = uri.split(",", 1)
    except ValueError as exc:
        raise GltfVerificationError(f"{role} data URI has no payload") from exc
    if not header.lower().startswith("data:") or ";base64" not in header.lower():
        raise GltfVerificationError(f"{role} data URI must be base64 encoded")
    try:
        payload = base64.b64decode(unquote_to_bytes(encoded), validate=True)
    except (ValueError, UnicodeEncodeError, binascii.Error) as exc:
        raise GltfVerificationError(f"{role} data URI is malformed") from exc
    if not payload:
        raise GltfVerificationError(f"{role} data URI must be non-empty")
    if len(payload) > maximum_bytes:
        raise GltfVerificationError(f"{role} data URI exceeds the byte safety limit")
    return payload


def _local_resource_name(uri: object, *, role: str) -> str:
    if not isinstance(uri, str) or not uri:
        raise GltfVerificationError(f"{role} resource URI must be non-empty")
    if len(uri) > _MAX_URI_CHARACTERS:
        raise GltfVerificationError(f"{role} resource URI exceeds the safety limit")
    for position, character in enumerate(uri):
        if character == "%" and (
            position + 2 >= len(uri)
            or any(
                digit not in "0123456789abcdefABCDEF"
                for digit in uri[position + 1 : position + 3]
            )
        ):
            raise GltfVerificationError(
                f"{role} resource URI has invalid percent encoding"
            )
    try:
        parsed = urlsplit(uri)
    except ValueError as exc:
        raise GltfVerificationError(f"{role} resource URI is malformed") from exc
    if (
        parsed.scheme
        or parsed.netloc
        or parsed.query
        or parsed.fragment
        or parsed.path.startswith("/")
    ):
        raise GltfVerificationError(
            f"{role} resource URI must be a local single filename"
        )
    try:
        decoded = unquote_to_bytes(parsed.path).decode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError, ValueError) as exc:
        raise GltfVerificationError(f"{role} resource URI is not UTF-8") from exc
    pure = PurePosixPath(decoded)
    if (
        not decoded
        or len(decoded.encode("utf-8")) > _MAX_RESOURCE_NAME_BYTES
        or "/" in decoded
        or "\\" in decoded
        or "\x00" in decoded
        or any(ord(character) < 32 or ord(character) == 127 for character in decoded)
        or pure.is_absolute()
        or len(pure.parts) != 1
        or pure.name in {".", ".."}
        or pure.name.startswith(".")
    ):
        raise GltfVerificationError(
            f"{role} resource URI must be a local single filename"
        )
    return pure.name


def _load_uri(
    uri: object,
    *,
    role: str,
    directory_descriptor: int,
    local_resources: set[str],
    cache: dict[str, _StablePayload],
    reserved_names: set[str],
    maximum_bytes: int = _MAX_RESOURCE_BYTES,
) -> _StablePayload:
    if isinstance(uri, str) and uri[:5].lower() == "data:":
        return _StablePayload(
            _decode_data_uri(uri, role=role, maximum_bytes=maximum_bytes), ()
        )
    name = _local_resource_name(uri, role=role)
    if name in reserved_names:
        raise GltfVerificationError(
            f"{role} resource URI collides with a reserved name"
        )
    if name not in cache:
        cache[name] = _stable_read_at(
            directory_descriptor,
            name,
            maximum_bytes=maximum_bytes,
            role=f"glTF {role} resource",
        )
    local_resources.add(name)
    return cache[name]


def _unsupported_extensions(document: dict[str, object]) -> None:
    for field in ("extensionsUsed", "extensionsRequired"):
        raw = document.get(field, [])
        if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
            raise GltfVerificationError(f"glTF {field} must be an array of strings")
        if _UNSUPPORTED_COMPRESSION.intersection(raw):
            raise GltfVerificationError("compressed glTF geometry is unsupported")
        if field == "extensionsRequired" and raw:
            raise GltfVerificationError("required glTF extensions are unsupported")


def _load_buffers(
    document: dict[str, object],
    directory_descriptor: int,
    reserved_names: set[str],
) -> tuple[list[_Payload], set[str], dict[str, _StablePayload]]:
    records = _array(document, "buffers")
    payloads: list[_Payload] = []
    local_resources: set[str] = set()
    cache: dict[str, _StablePayload] = {}
    identities: dict[tuple[int, int], str] = {}
    total = 0
    for position, raw in enumerate(records):
        record = _record(raw, name=f"glTF buffers[{position}]")
        length = _strict_int(
            record.get("byteLength"),
            name=f"glTF buffers[{position}].byteLength",
            minimum=1,
        )
        if length > _MAX_RESOURCE_BYTES or length > _MAX_TOTAL_BUFFER_BYTES - total:
            raise GltfVerificationError("glTF buffers exceed the total byte limit")
        total += length
        if "uri" not in record:
            raise GltfVerificationError("literal glTF buffers must declare a URI")
        uri = record["uri"]
        if isinstance(uri, str) and uri[:5].lower() != "data:":
            resource_name = _local_resource_name(uri, role=f"buffer {position}")
            if resource_name in reserved_names:
                raise GltfVerificationError(
                    f"buffer {position} resource URI collides with a reserved name"
                )
            if PurePosixPath(resource_name).suffix.lower() != ".bin":
                raise GltfVerificationError(
                    f"buffer {position} resource URI must name a .bin file"
                )
        stable = _load_uri(
            uri,
            role=f"buffer {position}",
            directory_descriptor=directory_descriptor,
            local_resources=local_resources,
            cache=cache,
            reserved_names=reserved_names,
            maximum_bytes=length,
        )
        payload = stable.content
        if stable.identity:
            inode_key = (stable.identity[0], stable.identity[1])
            resource_name = _local_resource_name(uri, role=f"buffer {position}")
            previous = identities.setdefault(inode_key, resource_name)
            if previous != resource_name:
                raise GltfVerificationError("glTF resources must not be hard-link aliases")
        if len(payload) != length:
            raise GltfVerificationError(
                f"glTF buffers[{position}] byteLength does not match its payload"
            )
        payloads.append(payload)
    return payloads, local_resources, cache


def _buffer_views(
    document: dict[str, object], payloads: list[_Payload]
) -> list[_BufferView]:
    result: list[_BufferView] = []
    for position, raw in enumerate(_array(document, "bufferViews")):
        record = _record(raw, name=f"glTF bufferViews[{position}]")
        extensions = record.get("extensions", {})
        if not isinstance(extensions, dict):
            raise GltfVerificationError("glTF bufferView extensions must be an object")
        if _UNSUPPORTED_COMPRESSION.intersection(extensions):
            raise GltfVerificationError("compressed glTF bufferViews are unsupported")
        buffer_index = _index(
            record.get("buffer"),
            name=f"glTF bufferViews[{position}].buffer",
            length=len(payloads),
        )
        offset = _strict_int(
            record.get("byteOffset", 0),
            name=f"glTF bufferViews[{position}].byteOffset",
        )
        length = _strict_int(
            record.get("byteLength"),
            name=f"glTF bufferViews[{position}].byteLength",
            minimum=1,
        )
        if offset + length > len(payloads[buffer_index]):
            raise GltfVerificationError(
                f"glTF bufferViews[{position}] exceeds its buffer"
            )
        stride_value = record.get("byteStride")
        stride: int | None = None
        if stride_value is not None:
            stride = _strict_int(
                stride_value,
                name=f"glTF bufferViews[{position}].byteStride",
                minimum=4,
            )
            if stride > 252 or stride % 4:
                raise GltfVerificationError("glTF bufferView byteStride is invalid")
        target = record.get("target")
        if target is not None and target not in {34962, 34963}:
            raise GltfVerificationError("glTF bufferView target is invalid")
        result.append(_BufferView(buffer_index, offset, length, stride, target))
    return result


def _finite_bound(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise GltfVerificationError(f"{name} must contain finite numbers")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise GltfVerificationError(f"{name} must contain finite numbers") from exc
    if not math.isfinite(number):
        raise GltfVerificationError(f"{name} must contain finite numbers")
    return number


def _accessors(
    document: dict[str, object], views: list[_BufferView]
) -> list[_Accessor]:
    result: list[_Accessor] = []
    for position, raw in enumerate(_array(document, "accessors")):
        record = _record(raw, name=f"glTF accessors[{position}]")
        if "sparse" in record:
            raise GltfVerificationError("sparse glTF accessors are unsupported")
        view_index = _index(
            record.get("bufferView"),
            name=f"glTF accessors[{position}].bufferView",
            length=len(views),
        )
        component_type = record.get("componentType")
        if component_type not in _COMPONENT_FORMAT or isinstance(component_type, bool):
            raise GltfVerificationError("glTF accessor componentType is unsupported")
        value_type = record.get("type")
        if value_type not in _TYPE_COMPONENTS:
            raise GltfVerificationError("glTF accessor type is unsupported")
        count = _strict_int(
            record.get("count"),
            name=f"glTF accessors[{position}].count",
            minimum=1,
        )
        if count > _MAX_COLLECTION_ITEMS * 16:
            raise GltfVerificationError("glTF accessor count exceeds the safety limit")
        byte_offset = _strict_int(
            record.get("byteOffset", 0),
            name=f"glTF accessors[{position}].byteOffset",
        )
        normalized = record.get("normalized", False)
        if not isinstance(normalized, bool):
            raise GltfVerificationError("glTF accessor normalized must be boolean")
        _, component_size = _COMPONENT_FORMAT[component_type]
        component_count = _TYPE_COMPONENTS[value_type]
        element_size = component_size * component_count
        view = views[view_index]
        stride = view.byte_stride or element_size
        if stride < element_size:
            raise GltfVerificationError("glTF accessor stride is smaller than its value")
        if byte_offset % component_size:
            raise GltfVerificationError("glTF accessor byteOffset is misaligned")
        if (view.byte_offset + byte_offset) % component_size:
            raise GltfVerificationError("glTF accessor data is misaligned")
        end = byte_offset + element_size + (count - 1) * stride
        if end > view.byte_length:
            raise GltfVerificationError("glTF accessor exceeds its bufferView")
        parsed_bounds: dict[str, tuple[float, ...]] = {}
        for bound_name in ("min", "max"):
            if bound_name in record:
                bound = record[bound_name]
                if not isinstance(bound, list) or len(bound) != component_count:
                    raise GltfVerificationError(
                        f"glTF accessor {bound_name} has the wrong length"
                    )
                parsed_bounds[bound_name] = tuple(
                    _finite_bound(item, name=f"glTF accessor {bound_name}")
                    for item in bound
                )
        if "min" in parsed_bounds and "max" in parsed_bounds and any(
            lower > upper
            for lower, upper in zip(parsed_bounds["min"], parsed_bounds["max"])
        ):
            raise GltfVerificationError("glTF accessor min exceeds max")
        result.append(
            _Accessor(
                view_index,
                component_type,
                count,
                value_type,
                byte_offset,
                component_size,
                component_count,
                element_size,
                stride,
                normalized,
                parsed_bounds.get("min"),
                parsed_bounds.get("max"),
            )
        )
    return result


def _decode_accessor(
    accessor: _Accessor,
    item_index: int,
    views: list[_BufferView],
    payloads: list[_Payload],
) -> tuple[int | float, ...]:
    view = views[accessor.buffer_view]
    payload = payloads[view.buffer]
    offset = view.byte_offset + accessor.byte_offset + item_index * accessor.stride
    code, _ = _COMPONENT_FORMAT[accessor.component_type]
    try:
        return struct.unpack_from(
            f"<{accessor.component_count}{code}", payload, offset
        )
    except struct.error as exc:
        raise GltfVerificationError("glTF accessor payload is truncated") from exc


def _image_media_type(record: dict[str, object], uri: object, *, role: str) -> str:
    declared = record.get("mimeType")
    if declared is not None and not isinstance(declared, str):
        raise GltfVerificationError(f"{role} mimeType must be a string")
    if isinstance(uri, str) and uri[:5].lower() == "data:":
        try:
            header = uri.split(",", 1)[0]
            media_type = header[5:].split(";", 1)[0].lower()
        except (IndexError, ValueError) as exc:
            raise GltfVerificationError(f"{role} data URI is malformed") from exc
    else:
        name = _local_resource_name(uri, role=role)
        media_type = _IMAGE_SUFFIX_TYPES.get(PurePosixPath(name).suffix.lower(), "")
    if media_type not in _IMAGE_SUFFIX_TYPES.values():
        raise GltfVerificationError(f"{role} has an unsupported image type")
    if declared is not None and declared != media_type:
        raise GltfVerificationError(f"{role} mimeType does not match its resource")
    return media_type


def _verify_png(payload: _Payload, *, role: str) -> None:
    if not payload.startswith(b"\x89PNG\r\n\x1a\n"):
        raise GltfVerificationError(f"{role} PNG signature is invalid")
    offset = 8
    chunks = 0
    saw_header = False
    saw_palette = False
    saw_data = False
    color_type: int | None = None
    while offset < len(payload):
        chunks += 1
        if chunks > _MAX_IMAGE_CHUNKS or offset + 12 > len(payload):
            raise GltfVerificationError(f"{role} PNG chunk framing is invalid")
        length = struct.unpack_from(">I", payload, offset)[0]
        kind = bytes(payload[offset + 4 : offset + 8])
        data_start = offset + 8
        data_end = data_start + length
        chunk_end = data_end + 4
        if chunk_end > len(payload):
            raise GltfVerificationError(f"{role} PNG chunk is truncated")
        if len(kind) != 4 or any(
            byte < ord("A")
            or (ord("Z") < byte < ord("a"))
            or byte > ord("z")
            for byte in kind
        ):
            raise GltfVerificationError(f"{role} PNG chunk type is invalid")
        if kind[2] & 0x20:
            raise GltfVerificationError(f"{role} PNG chunk reserved bit is invalid")
        expected_crc = struct.unpack_from(">I", payload, data_end)[0]
        actual_crc = binascii.crc32(payload[offset + 4 : data_end]) & 0xFFFFFFFF
        if expected_crc != actual_crc:
            raise GltfVerificationError(f"{role} PNG chunk checksum is invalid")
        if not saw_header:
            if kind != b"IHDR" or length != 13:
                raise GltfVerificationError(f"{role} PNG must begin with IHDR")
            (
                width,
                height,
                bit_depth,
                color_type,
                compression,
                filtering,
                interlace,
            ) = struct.unpack_from(">IIBBBBB", payload, data_start)
            allowed_depths = {
                0: {1, 2, 4, 8, 16},
                2: {8, 16},
                3: {1, 2, 4, 8},
                4: {8, 16},
                6: {8, 16},
            }
            if (
                width == 0
                or height == 0
                or width * height > _MAX_IMAGE_PIXELS
                or bit_depth not in allowed_depths.get(color_type, set())
                or compression != 0
                or filtering != 0
                or interlace not in {0, 1}
            ):
                raise GltfVerificationError(f"{role} PNG header is invalid")
            saw_header = True
        elif kind == b"IHDR":
            raise GltfVerificationError(f"{role} PNG repeats IHDR")
        elif kind == b"PLTE":
            if saw_palette or saw_data or length == 0 or length % 3 or length > 768:
                raise GltfVerificationError(f"{role} PNG palette is invalid")
            saw_palette = True
        elif kind == b"IDAT":
            if color_type == 3 and not saw_palette:
                raise GltfVerificationError(f"{role} PNG palette is missing")
            saw_data = True
        elif kind == b"IEND":
            if length != 0 or not saw_data or chunk_end != len(payload):
                raise GltfVerificationError(f"{role} PNG terminator is invalid")
            return
        elif not (kind[0] & 0x20):
            raise GltfVerificationError(f"{role} PNG critical chunk is unsupported")
        offset = chunk_end
    raise GltfVerificationError(f"{role} PNG has no valid terminator")


def _verify_jpeg(payload: _Payload, *, role: str) -> None:
    if not payload.startswith(b"\xff\xd8"):
        raise GltfVerificationError(f"{role} JPEG signature is invalid")
    position = 2
    markers = 0
    saw_frame = False
    saw_scan = False
    while position < len(payload):
        markers += 1
        if markers > _MAX_IMAGE_CHUNKS:
            raise GltfVerificationError(f"{role} JPEG has too many markers")
        if payload[position] != 0xFF:
            raise GltfVerificationError(f"{role} JPEG marker framing is invalid")
        fill_start = position
        while position < len(payload) and payload[position] == 0xFF:
            position += 1
            if position - fill_start > 16:
                raise GltfVerificationError(
                    f"{role} JPEG marker fill exceeds the safety limit"
                )
        if position >= len(payload):
            break
        marker = payload[position]
        position += 1
        if marker == 0xD9:
            if position != len(payload) or not saw_frame or not saw_scan:
                raise GltfVerificationError(f"{role} JPEG terminator is invalid")
            return
        if marker in {0x00, 0x01, 0xD8} or 0xD0 <= marker <= 0xD7:
            raise GltfVerificationError(f"{role} JPEG marker is invalid")
        if position + 2 > len(payload):
            raise GltfVerificationError(f"{role} JPEG segment is truncated")
        segment_length = struct.unpack_from(">H", payload, position)[0]
        if segment_length < 2 or position + segment_length > len(payload):
            raise GltfVerificationError(f"{role} JPEG segment length is invalid")
        segment_end = position + segment_length
        if marker in {0xC0, 0xC1, 0xC2}:
            if segment_length < 8:
                raise GltfVerificationError(f"{role} JPEG frame is invalid")
            precision = payload[position + 2]
            height = struct.unpack_from(">H", payload, position + 3)[0]
            width = struct.unpack_from(">H", payload, position + 5)[0]
            components = payload[position + 7]
            if (
                precision not in {8, 12}
                or width == 0
                or height == 0
                or width * height > _MAX_IMAGE_PIXELS
                or components == 0
                or segment_length != 8 + 3 * components
            ):
                raise GltfVerificationError(f"{role} JPEG frame is invalid")
            saw_frame = True
        elif 0xC0 <= marker <= 0xCF and marker not in {0xC4, 0xC8, 0xCC}:
            raise GltfVerificationError(f"{role} JPEG frame type is unsupported")
        if marker == 0xDA:
            if not saw_frame:
                raise GltfVerificationError(f"{role} JPEG scan precedes its frame")
            saw_scan = True
            position = segment_end
            while position < len(payload):
                marker_start = payload.find(b"\xff", position)
                if marker_start < 0 or marker_start + 1 >= len(payload):
                    raise GltfVerificationError(f"{role} JPEG scan is truncated")
                markers += 1
                if markers > _MAX_IMAGE_CHUNKS:
                    raise GltfVerificationError(f"{role} JPEG has too many markers")
                next_marker = payload[marker_start + 1]
                if next_marker == 0x00:
                    position = marker_start + 2
                    continue
                if 0xD0 <= next_marker <= 0xD7:
                    position = marker_start + 2
                    continue
                position = marker_start
                break
        else:
            position = segment_end
    raise GltfVerificationError(f"{role} JPEG has no valid terminator")


def _verify_image_payload(payload: _Payload, media_type: str, *, role: str) -> None:
    if media_type == "image/png":
        _verify_png(payload, role=role)
    elif media_type == "image/jpeg":
        _verify_jpeg(payload, role=role)
    else:  # pragma: no cover - guarded by _image_media_type
        raise GltfVerificationError(f"{role} has an unsupported image type")


def _images(
    document: dict[str, object],
    *,
    directory_descriptor: int,
    payloads: list[_Payload],
    views: list[_BufferView],
    local_resources: set[str],
    cache: dict[str, _StablePayload],
    reserved_names: set[str],
) -> None:
    records = _array(document, "images", required=False)
    if len(records) > _MAX_IMAGE_COUNT:
        raise GltfVerificationError("glTF images exceed the count safety limit")
    total = 0
    for position, raw in enumerate(records):
        role = f"image {position}"
        record = _record(raw, name=f"glTF images[{position}]")
        has_uri = "uri" in record
        has_view = "bufferView" in record
        if has_uri == has_view:
            raise GltfVerificationError("glTF image must declare exactly one data source")
        if has_uri:
            uri = record["uri"]
            if not (isinstance(uri, str) and uri[:5].lower() == "data:"):
                resource_name = _local_resource_name(uri, role=role)
                if resource_name in reserved_names:
                    raise GltfVerificationError(
                        f"{role} resource URI collides with a reserved name"
                    )
            media_type = _image_media_type(record, uri, role=role)
            remaining = _MAX_TOTAL_IMAGE_BYTES - total
            payload = _load_uri(
                uri,
                role=role,
                directory_descriptor=directory_descriptor,
                local_resources=local_resources,
                cache=cache,
                reserved_names=reserved_names,
                maximum_bytes=remaining,
            ).content
        else:
            view_index = _index(
                record["bufferView"],
                name=f"glTF images[{position}].bufferView",
                length=len(views),
            )
            media_type = record.get("mimeType")
            if media_type not in _IMAGE_SUFFIX_TYPES.values():
                raise GltfVerificationError(
                    "embedded glTF image has an unsupported mimeType"
                )
            view = views[view_index]
            if view.byte_stride is not None or view.target is not None:
                raise GltfVerificationError(
                    "embedded glTF image bufferView must contain only image bytes"
                )
            if view.byte_length > _MAX_TOTAL_IMAGE_BYTES - total:
                raise GltfVerificationError("glTF images exceed the total byte limit")
            payload = payloads[view.buffer][
                view.byte_offset : view.byte_offset + view.byte_length
            ]
        total += len(payload)
        if total > _MAX_TOTAL_IMAGE_BYTES:
            raise GltfVerificationError("glTF images exceed the total byte limit")
        _verify_image_payload(payload, media_type, role=role)


def _finite_vector(value: object, *, length: int, name: str) -> tuple[float, ...]:
    if not isinstance(value, list) or len(value) != length:
        raise GltfVerificationError(f"{name} must contain {length} finite numbers")
    return tuple(_finite_bound(item, name=name) for item in value)


def _validate_node_transform(node: dict[str, object], *, node_index: int) -> None:
    prefix = f"glTF nodes[{node_index}]"
    if "matrix" in node:
        if any(field in node for field in ("translation", "rotation", "scale")):
            raise GltfVerificationError(
                "glTF node matrix cannot be combined with TRS transforms"
            )
        matrix = _finite_vector(node["matrix"], length=16, name=f"{prefix}.matrix")
        if not all(
            math.isclose(actual, expected, rel_tol=0.0, abs_tol=1e-12)
            for actual, expected in zip(
                (matrix[3], matrix[7], matrix[11], matrix[15]),
                (0.0, 0.0, 0.0, 1.0),
            )
        ):
            raise GltfVerificationError("glTF node matrix must be affine")
        left = (matrix[0], matrix[1], matrix[2])
        middle = (matrix[4], matrix[5], matrix[6])
        right = (matrix[8], matrix[9], matrix[10])
        scale = max(abs(value) for value in (*left, *middle, *right))
        if scale == 0.0:
            raise GltfVerificationError("glTF node matrix must be finite and invertible")
        left = tuple(value / scale for value in left)
        middle = tuple(value / scale for value in middle)
        right = tuple(value / scale for value in right)
        lengths = tuple(math.hypot(*column) for column in (left, middle, right))
        if any(length <= 64.0 * math.ulp(1.0) for length in lengths):
            raise GltfVerificationError("glTF node matrix must be invertible")
        unit_columns = tuple(
            tuple(value / length for value in column)
            for column, length in zip((left, middle, right), lengths)
        )
        for first, second in (
            (unit_columns[0], unit_columns[1]),
            (unit_columns[0], unit_columns[2]),
            (unit_columns[1], unit_columns[2]),
        ):
            dot = math.fsum(
                left_value * right_value
                for left_value, right_value in zip(first, second)
            )
            if not math.isclose(dot, 0.0, rel_tol=0.0, abs_tol=1e-6):
                raise GltfVerificationError(
                    "glTF node matrix must be decomposable into TRS"
                )
        determinant = (
            left[0] * (middle[1] * right[2] - middle[2] * right[1])
            - middle[0] * (left[1] * right[2] - left[2] * right[1])
            + right[0] * (left[1] * middle[2] - left[2] * middle[1])
        )
        if not math.isfinite(determinant):
            raise GltfVerificationError("glTF node matrix must be finite and invertible")
        if abs(determinant) <= 64.0 * math.ulp(1.0):
            raise GltfVerificationError("glTF node matrix must be invertible")
        return

    if "translation" in node:
        _finite_vector(
            node["translation"], length=3, name=f"{prefix}.translation"
        )
    if "rotation" in node:
        rotation = _finite_vector(
            node["rotation"], length=4, name=f"{prefix}.rotation"
        )
        norm = math.hypot(*rotation)
        if norm == 0.0 or not math.isclose(norm, 1.0, rel_tol=1e-4, abs_tol=1e-4):
            raise GltfVerificationError("glTF node rotation must be a unit quaternion")
    if "scale" in node:
        scale = _finite_vector(node["scale"], length=3, name=f"{prefix}.scale")
        if any(value == 0.0 for value in scale):
            raise GltfVerificationError("glTF node scale must be invertible")


def _node_graph(
    document: dict[str, object], mesh_count: int
) -> tuple[list[int], set[int], set[int]]:
    raw_nodes = _array(document, "nodes")
    nodes = [
        _record(value, name=f"glTF nodes[{position}]")
        for position, value in enumerate(raw_nodes)
    ]
    children_by_node: list[list[int]] = []
    parents = [0] * len(nodes)
    for node_index, node in enumerate(nodes):
        _validate_node_transform(node, node_index=node_index)
        raw_children = node.get("children", [])
        if not isinstance(raw_children, list):
            raise GltfVerificationError("glTF node children must be an array")
        if len(raw_children) > _MAX_NODE_REFERENCES:
            raise GltfVerificationError(
                "glTF node children exceed the safety limit"
            )
        children = [
            _index(
                child,
                name=f"glTF nodes[{node_index}].children",
                length=len(nodes),
            )
            for child in raw_children
        ]
        if len(children) != len(set(children)):
            raise GltfVerificationError("glTF node repeats a child")
        for child in children:
            parents[child] += 1
            if parents[child] > 1:
                raise GltfVerificationError("glTF node has multiple parents")
        children_by_node.append(children)
        if "mesh" in node:
            _index(
                node["mesh"],
                name=f"glTF nodes[{node_index}].mesh",
                length=mesh_count,
            )

    colors = [0] * len(nodes)

    def visit_for_cycle(node_index: int) -> None:
        if colors[node_index] == 1:
            raise GltfVerificationError("glTF node graph contains a cycle")
        if colors[node_index] == 2:
            return
        colors[node_index] = 1
        for child in children_by_node[node_index]:
            visit_for_cycle(child)
        colors[node_index] = 2

    try:
        for node_index in range(len(nodes)):
            visit_for_cycle(node_index)
    except RecursionError as exc:
        raise GltfVerificationError(
            "glTF node graph exceeds the recursion safety limit"
        ) from exc

    raw_scenes = _array(document, "scenes")
    scene_roots: list[list[int]] = []
    for scene_index, raw in enumerate(raw_scenes):
        scene = _record(raw, name=f"glTF scenes[{scene_index}]")
        raw_roots = scene.get("nodes", [])
        if not isinstance(raw_roots, list):
            raise GltfVerificationError("glTF scene nodes must be an array")
        if len(raw_roots) > _MAX_NODE_REFERENCES:
            raise GltfVerificationError(
                "glTF scene roots exceed the safety limit"
            )
        roots = [
            _index(
                root,
                name=f"glTF scenes[{scene_index}].nodes",
                length=len(nodes),
            )
            for root in raw_roots
        ]
        if len(roots) != len(set(roots)):
            raise GltfVerificationError("glTF scene repeats a root node")
        scene_roots.append(roots)

    if "scene" in document:
        selected = [
            _index(document["scene"], name="glTF scene", length=len(scene_roots))
        ]
    else:
        selected = list(range(len(scene_roots)))

    reachable_nodes: set[int] = set()
    reachable_meshes: set[int] = set()
    scene_node_visits = 0

    for scene_index in selected:
        stack = list(scene_roots[scene_index])
        scene_nodes: set[int] = set()
        while stack:
            scene_node_visits += 1
            if scene_node_visits > _MAX_SCENE_NODE_VISITS:
                raise GltfVerificationError(
                    "glTF scene traversal exceeds the work safety limit"
                )
            node_index = stack.pop()
            if node_index in scene_nodes:
                raise GltfVerificationError(
                    "glTF scene reaches a node through multiple paths"
                )
            scene_nodes.add(node_index)
            reachable_nodes.add(node_index)
            mesh = nodes[node_index].get("mesh")
            if mesh is not None:
                reachable_meshes.add(
                    _index(mesh, name="glTF node mesh", length=mesh_count)
                )
            stack.extend(children_by_node[node_index])
    if not reachable_meshes:
        raise GltfVerificationError("glTF scenes contain no reachable mesh")
    return selected, reachable_nodes, reachable_meshes


def _finite_attribute(
    accessor: _Accessor,
    views: list[_BufferView],
    payloads: list[_Payload],
) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
    if accessor.component_type != 5126:
        return None
    minimum = [math.inf] * accessor.component_count
    maximum = [-math.inf] * accessor.component_count
    for item_index in range(accessor.count):
        values = _decode_accessor(accessor, item_index, views, payloads)
        if any(not math.isfinite(float(value)) for value in values):
            raise GltfVerificationError("glTF attribute contains a non-finite value")
        for component, value in enumerate(values):
            number = float(value)
            minimum[component] = min(minimum[component], number)
            maximum[component] = max(maximum[component], number)
    return tuple(minimum), tuple(maximum)


def _nondegenerate_triangle(
    first: tuple[float, float, float],
    second: tuple[float, float, float],
    third: tuple[float, float, float],
) -> None:
    if first == second or second == third or third == first:
        raise GltfVerificationError("glTF triangle repeats a position")
    left = tuple(second[index] - first[index] for index in range(3))
    right = tuple(third[index] - first[index] for index in range(3))
    scale = max(abs(value) for value in (*left, *right))
    if not math.isfinite(scale) or scale == 0.0:
        raise GltfVerificationError("glTF triangle is degenerate")
    left = tuple(value / scale for value in left)
    right = tuple(value / scale for value in right)
    cross = (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )
    limit = 64.0 * math.ulp(1.0) * math.hypot(*left) * math.hypot(*right)
    if not math.isfinite(math.hypot(*cross)) or math.hypot(*cross) <= limit:
        raise GltfVerificationError("glTF triangle is degenerate")


def _mesh_measurements(
    document: dict[str, object],
    *,
    payloads: list[_Payload],
    views: list[_BufferView],
    accessors: list[_Accessor],
    selected_scenes: list[int],
    reachable_nodes: int,
    reachable_meshes: set[int],
) -> GltfMeshMeasurements:
    raw_meshes = _array(document, "meshes")
    primitive_count = 0
    triangle_count = 0
    decoded_components = 0
    measured_attributes: dict[
        int, tuple[tuple[float, ...], tuple[float, ...]] | None
    ] = {}
    for mesh_index in sorted(reachable_meshes):
        mesh = _record(raw_meshes[mesh_index], name=f"glTF meshes[{mesh_index}]")
        primitives = mesh.get("primitives")
        if not isinstance(primitives, list) or not primitives:
            raise GltfVerificationError("reachable glTF mesh has no primitives")
        for primitive_index, raw in enumerate(primitives):
            primitive = _record(
                raw,
                name=f"glTF meshes[{mesh_index}].primitives[{primitive_index}]",
            )
            primitive_count += 1
            if primitive_count > _MAX_PRIMITIVE_COUNT:
                raise GltfVerificationError(
                    "glTF primitive count exceeds the safety limit"
                )
            extensions = primitive.get("extensions", {})
            if not isinstance(extensions, dict):
                raise GltfVerificationError("glTF primitive extensions must be an object")
            if _UNSUPPORTED_COMPRESSION.intersection(extensions):
                raise GltfVerificationError("compressed glTF primitives are unsupported")
            mode = primitive.get("mode", 4)
            if isinstance(mode, bool) or mode != 4:
                raise GltfVerificationError("reachable glTF primitives must use TRIANGLES")
            if "targets" in primitive:
                raise GltfVerificationError("glTF morph targets are unsupported")
            attributes = primitive.get("attributes")
            if not isinstance(attributes, dict) or "POSITION" not in attributes:
                raise GltfVerificationError("glTF primitive must declare POSITION")
            if len(attributes) > _MAX_ATTRIBUTES_PER_PRIMITIVE:
                raise GltfVerificationError(
                    "glTF primitive has too many attributes"
                )
            position_index = _index(
                attributes["POSITION"],
                name="glTF POSITION accessor",
                length=len(accessors),
            )
            position = accessors[position_index]
            if (
                position.component_type != 5126
                or position.value_type != "VEC3"
                or position.normalized
                or position.count < 3
            ):
                raise GltfVerificationError("glTF POSITION accessor is invalid")
            if position.minimum is None or position.maximum is None:
                raise GltfVerificationError(
                    "glTF POSITION accessor must declare min and max"
                )
            for semantic, raw_accessor_index in attributes.items():
                if not isinstance(semantic, str):
                    raise GltfVerificationError("glTF attribute semantic must be a string")
                accessor_index = _index(
                    raw_accessor_index,
                    name=f"glTF {semantic} accessor",
                    length=len(accessors),
                )
                attribute = accessors[accessor_index]
                if attribute.count != position.count:
                    raise GltfVerificationError(
                        "glTF primitive attribute counts must match POSITION"
                    )
                if semantic == "NORMAL" and (
                    attribute.component_type != 5126
                    or attribute.value_type != "VEC3"
                    or attribute.normalized
                ):
                    raise GltfVerificationError("glTF NORMAL accessor is invalid")
                if views[attribute.buffer_view].target == 34963:
                    raise GltfVerificationError(
                        "glTF attribute cannot use an index bufferView"
                    )
                attribute_view = views[attribute.buffer_view]
                if (attribute_view.byte_offset + attribute.byte_offset) % 4:
                    raise GltfVerificationError(
                        "glTF vertex attribute data must be four-byte aligned"
                    )
                if accessor_index not in measured_attributes:
                    decoded_components += attribute.count * attribute.component_count
                    if decoded_components > _MAX_DECODED_COMPONENTS:
                        raise GltfVerificationError(
                            "glTF decoded data exceeds the work safety limit"
                        )
                    measured_attributes[accessor_index] = _finite_attribute(
                        attribute, views, payloads
                    )

            measured_position = measured_attributes[position_index]
            if measured_position is None:
                raise GltfVerificationError("glTF POSITION accessor is invalid")
            measured_minimum, measured_maximum = measured_position
            if any(
                not math.isclose(declared, measured, rel_tol=1e-6, abs_tol=1e-7)
                for declared, measured in zip(
                    (*position.minimum, *position.maximum),
                    (*measured_minimum, *measured_maximum),
                )
            ):
                raise GltfVerificationError(
                    "glTF POSITION bounds do not match decoded positions"
                )

            indices_raw = primitive.get("indices")
            triangle_indices: list[int]
            if indices_raw is None:
                if position.count % 3:
                    raise GltfVerificationError(
                        "non-indexed glTF POSITION count must be divisible by three"
                    )
                if position.count // 3 > _MAX_TRIANGLE_COUNT:
                    raise GltfVerificationError(
                        "glTF triangle count exceeds the safety limit"
                    )
                triangle_indices = list(range(position.count))
            else:
                index_accessor_index = _index(
                    indices_raw,
                    name="glTF indices accessor",
                    length=len(accessors),
                )
                index_accessor = accessors[index_accessor_index]
                if (
                    index_accessor.value_type != "SCALAR"
                    or index_accessor.component_type not in _UNSIGNED_INDEX_COMPONENTS
                    or index_accessor.normalized
                    or index_accessor.count < 3
                    or index_accessor.count % 3
                ):
                    raise GltfVerificationError("glTF indices accessor is invalid")
                index_view = views[index_accessor.buffer_view]
                if index_view.byte_stride is not None or index_view.target == 34962:
                    raise GltfVerificationError(
                        "glTF indices accessor uses an invalid bufferView"
                    )
                if index_accessor.count // 3 > _MAX_TRIANGLE_COUNT:
                    raise GltfVerificationError(
                        "glTF triangle count exceeds the safety limit"
                    )
                decoded_components += index_accessor.count
                if decoded_components > _MAX_DECODED_COMPONENTS:
                    raise GltfVerificationError(
                        "glTF decoded data exceeds the work safety limit"
                    )
                triangle_indices = []
                for item_index in range(index_accessor.count):
                    value = _decode_accessor(
                        index_accessor, item_index, views, payloads
                    )[0]
                    if not isinstance(value, int) or value >= position.count:
                        raise GltfVerificationError("glTF index exceeds POSITION count")
                    triangle_indices.append(value)

            primitive_triangles = len(triangle_indices) // 3
            triangle_count += primitive_triangles
            if triangle_count > _MAX_TRIANGLE_COUNT:
                raise GltfVerificationError("glTF triangle count exceeds the safety limit")
            decoded_components += len(triangle_indices) * 3
            if decoded_components > _MAX_DECODED_COMPONENTS:
                raise GltfVerificationError(
                    "glTF decoded data exceeds the work safety limit"
                )
            for offset in range(0, len(triangle_indices), 3):
                points: list[tuple[float, float, float]] = []
                for index_value in triangle_indices[offset : offset + 3]:
                    raw_point = _decode_accessor(position, index_value, views, payloads)
                    point = tuple(float(value) for value in raw_point)
                    if len(point) != 3 or any(not math.isfinite(value) for value in point):
                        raise GltfVerificationError(
                            "glTF POSITION contains a non-finite value"
                        )
                    points.append(point)  # type: ignore[arg-type]
                _nondegenerate_triangle(points[0], points[1], points[2])

    if not primitive_count or not triangle_count:
        raise GltfVerificationError("glTF contains no reachable triangles")
    return GltfMeshMeasurements(
        scene_count=len(selected_scenes),
        node_count=reachable_nodes,
        reachable_mesh_count=len(reachable_meshes),
        primitive_count=primitive_count,
        triangle_count=triangle_count,
    )


def _verify_stable_bundle(
    directory_descriptor: int,
    *,
    document_name: str,
    document_identity: tuple[int, ...],
    directory_identity: tuple[int, ...],
    cache: dict[str, _StablePayload],
) -> None:
    identities: dict[tuple[int, int], str] = {
        (document_identity[0], document_identity[1]): document_name
    }
    _require_entry_identity(
        directory_descriptor,
        document_name,
        document_identity,
        role="glTF JSON",
    )
    for name in sorted(cache):
        stable = cache[name]
        inode_key = (stable.identity[0], stable.identity[1])
        previous = identities.setdefault(inode_key, name)
        if previous != name:
            raise GltfVerificationError(
                "glTF resources must not be hard-link aliases"
            )
        _require_entry_identity(
            directory_descriptor,
            name,
            stable.identity,
            role="glTF resource",
        )
    directory_failure: tuple[str, BaseException] | None = None
    try:
        current_directory = os.fstat(directory_descriptor)
    except OSError as exc:
        directory_failure = (
            _safe_exception_kind(exc),
            _sanitized_cause(exc),
        )
    if directory_failure is not None:
        kind, cause = directory_failure
        raise GltfVerificationError(
            f"cannot recheck glTF bundle directory: {kind}"
        ) from cause
    if _identity(current_directory) != directory_identity:
        raise GltfVerificationError(
            "glTF bundle directory changed during verification"
        )


def _verify_original_path_binding(
    path: str | os.PathLike[str],
    *,
    document_name: str,
    document_identity: tuple[int, ...],
    directory_identity: tuple[int, ...],
    cache: dict[str, _StablePayload],
) -> None:
    rebound_descriptor, rebound_name, rebound_directory = (
        _open_bundle_directory(path)
    )
    try:
        if rebound_name != document_name or rebound_directory != directory_identity:
            raise GltfVerificationError(
                "glTF path binding changed during verification"
            )
        _require_entry_identity(
            rebound_descriptor,
            rebound_name,
            document_identity,
            role="glTF JSON",
        )
        for name in sorted(cache):
            _require_entry_identity(
                rebound_descriptor,
                name,
                cache[name].identity,
                role="glTF resource",
            )
    finally:
        try:
            os.close(rebound_descriptor)
        except OSError:
            pass


def verify_gltf_mesh(
    path: str | os.PathLike[str],
) -> GltfVerificationResult:
    """Verify one literal glTF 2.0 file, its resources, and reachable triangles."""

    directory_descriptor, document_name, directory_identity = (
        _open_bundle_directory(path)
    )
    try:
        document, document_identity = _parse_document(
            directory_descriptor, document_name
        )
        _unsupported_extensions(document)
        stem = PurePosixPath(document_name).stem
        reserved_names = {
            document_name,
            "compilation_metadata.json",
            f"{stem}.step",
            f"{stem}.stl",
        }
        payloads, local_resources, cache = _load_buffers(
            document, directory_descriptor, reserved_names
        )
        views = _buffer_views(document, payloads)
        accessors = _accessors(document, views)
        _images(
            document,
            directory_descriptor=directory_descriptor,
            payloads=payloads,
            views=views,
            local_resources=local_resources,
            cache=cache,
            reserved_names=reserved_names,
        )
        raw_meshes = _array(document, "meshes")
        selected_scenes, reachable_nodes, reachable_meshes = _node_graph(
            document, len(raw_meshes)
        )
        measurements = _mesh_measurements(
            document,
            payloads=payloads,
            views=views,
            accessors=accessors,
            selected_scenes=selected_scenes,
            reachable_nodes=len(reachable_nodes),
            reachable_meshes=reachable_meshes,
        )
        _verify_stable_bundle(
            directory_descriptor,
            document_name=document_name,
            document_identity=document_identity,
            directory_identity=directory_identity,
            cache=cache,
        )
        _verify_original_path_binding(
            path,
            document_name=document_name,
            document_identity=document_identity,
            directory_identity=directory_identity,
            cache=cache,
        )
        return GltfVerificationResult(frozenset(local_resources), measurements)
    finally:
        try:
            os.close(directory_descriptor)
        except OSError:
            pass


__all__ = [
    "GltfMeshMeasurements",
    "GltfVerificationError",
    "GltfVerificationResult",
    "verify_gltf_mesh",
]
