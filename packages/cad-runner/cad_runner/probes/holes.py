"""Circular-edge and cylindrical-hole probes for CadQuery-backed shapes."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import atan2, cos, isfinite, radians, sin, sqrt, tau
from typing import Any, Iterable

Vector3 = tuple[float, float, float]
_FaceSample = tuple[Any, Vector3, tuple[float, float] | None]
_FaceSamples = tuple[_FaceSample, ...]
_TopologyProtocol = tuple[int, str, str]
_TopologyKey = tuple[_TopologyProtocol, int]
_MISSING = object()
_DEFAULT_ANGULAR_TOLERANCE_DEGREES = 0.025
_DEFAULT_NORMAL_ALIGNMENT_EPSILON = 1e-7
_MIN_ANGULAR_EPSILON_RADIANS = 1e-9


@dataclass(frozen=True)
class CircularEdgeFeature:
    """Geometry extracted from one circular topological edge."""

    edge_index: int
    center: Vector3
    diameter: float
    axis: Vector3
    edge: Any = field(repr=False, compare=False)
    is_closed: bool | None = None
    sweep_radians: float | None = None

    @property
    def original_edge(self) -> Any:
        """Return the backend edge without including it in value comparisons."""

        return self.edge


@dataclass(frozen=True)
class HoleFeature:
    """A deduplicated inward-facing cylindrical surface."""

    center: Vector3
    diameter: float
    axis: Vector3
    length: float | None
    face_indices: tuple[int, ...]


@dataclass(frozen=True)
class _AngularArc:
    start_ray: Vector3
    end_ray: Vector3
    sweep_radians: float


@dataclass(frozen=True)
class _CylinderCandidate:
    face_index: int
    line_point: Vector3
    origin_projection: float
    axis: Vector3
    radius: float
    axial_min: float | None
    axial_max: float | None
    u_interval: tuple[float, float] | None
    angular_arc: _AngularArc | None
    _owner_identity: int | None = field(default=None, repr=False, compare=False)
    _owner_index: int | None = field(default=None, repr=False, compare=False)


def _read(obj: Any, name: str, *args: Any) -> Any:
    try:
        value = getattr(obj, name)
        return value(*args) if callable(value) else value
    except Exception:
        return _MISSING


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None


def _boolean(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    return None


def _xyz(value: Any) -> Vector3 | None:
    if value is None or value is _MISSING or isinstance(value, (str, bytes)):
        return None
    for name in ("toTuple", "Coord", "XYZ"):
        converted = _read(value, name)
        if converted is not _MISSING and converted is not value:
            result = _xyz(converted)
            if result is not None:
                return result
    for names in (("x", "y", "z"), ("X", "Y", "Z")):
        values = tuple(_number(_read(value, name)) for name in names)
        if None not in values:
            return values  # type: ignore[return-value]
    try:
        values = tuple(_number(item) for item in value)
    except Exception:
        return None
    if len(values) == 3 and None not in values:
        return values  # type: ignore[return-value]
    return None


def _first_xyz(value: Any) -> Vector3 | None:
    result = _xyz(value)
    if result is not None:
        return result
    if isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        for item in value:
            result = _xyz(item)
            if result is not None:
                return result
    return None


def _unit(value: Vector3 | None) -> Vector3 | None:
    if value is None:
        return None
    magnitude = sqrt(sum(component * component for component in value))
    if not isfinite(magnitude) or magnitude == 0.0:
        return None
    return tuple(component / magnitude for component in value)  # type: ignore[return-value]


def _canonical_axis(value: Vector3 | None) -> Vector3 | None:
    axis = _unit(value)
    if axis is None:
        return None
    dominant = max(range(3), key=lambda index: abs(axis[index]))
    return axis if axis[dominant] >= 0.0 else tuple(-part for part in axis)


def _dot(left: Vector3, right: Vector3) -> float:
    return sum(a * b for a, b in zip(left, right))


def _cross(left: Vector3, right: Vector3) -> Vector3:
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


def _subtract(left: Vector3, right: Vector3) -> Vector3:
    return tuple(a - b for a, b in zip(left, right))  # type: ignore[return-value]


def _add_scaled(point: Vector3, axis: Vector3, scale: float) -> Vector3:
    return tuple(  # type: ignore[return-value]
        value + scale * direction for value, direction in zip(point, axis)
    )


def _shape_candidates(shape: Any) -> tuple[Any, ...]:
    value = _read(shape, "val")
    return (shape,) if value is _MISSING or value is shape else (shape, value)


def _entities(shape: Any, direct_name: str, selector_name: str) -> tuple[Any, ...]:
    for candidate in _shape_candidates(shape):
        for name in (direct_name, selector_name):
            selected = _read(candidate, name)
            if selected is _MISSING:
                continue
            values = _read(selected, "vals")
            if values is not _MISSING:
                selected = values
            try:
                return tuple(selected)
            except Exception:
                continue
    return ()


def _same_topology(left: Any, right: Any) -> bool:
    """Best-effort topological identity without retaining backend handles."""

    if left is right:
        return True
    for source, target in ((left, right), (right, left)):
        if _boolean(_read(source, "isSame", target)) is True:
            return True

    left_wrapped = _read(left, "wrapped")
    right_wrapped = _read(right, "wrapped")
    if left_wrapped is _MISSING or right_wrapped is _MISSING:
        return False
    if left_wrapped is right_wrapped:
        return True
    return any(
        _boolean(_read(source, "IsSame", target)) is True
        for source, target in (
            (left_wrapped, right_wrapped),
            (right_wrapped, left_wrapped),
        )
    )


def _topology_keys(shape: Any) -> tuple[_TopologyKey, ...]:
    """Return protocol-qualified hashes suitable only for candidate lookup."""

    def integer_key(value: Any) -> int | None:
        if value is _MISSING or isinstance(value, bool):
            return None
        try:
            return int(value)
        except Exception:
            return None

    keys: list[_TopologyKey] = []

    def read_hash_member(receiver: Any, name: str, *args: Any) -> Any:
        try:
            member = getattr(receiver, name)
        except Exception:
            return _MISSING
        if callable(member):
            try:
                return member(*args)
            except Exception:
                return _MISSING
        return _MISSING if args else member

    def protocol_identity(
        receiver: Any, name: str, overload: str
    ) -> _TopologyProtocol:
        receiver_type = type(receiver)
        for owner_type in receiver_type.__mro__:
            descriptor = vars(owner_type).get(name, _MISSING)
            if descriptor is not _MISSING:
                return (id(descriptor), name, overload)
        return (id(receiver_type), name, overload)

    def add_key(receiver: Any, name: str, overload: str, *args: Any) -> None:
        key = integer_key(read_hash_member(receiver, name, *args))
        if key is None:
            return
        protocol = protocol_identity(receiver, name, overload)
        candidate = (protocol, key)
        if candidate not in keys:
            keys.append(candidate)

    add_key(shape, "hashCode", "()")

    wrapped = _read(shape, "wrapped")
    if wrapped is _MISSING or wrapped is None:
        return tuple(keys)

    for overload, args in (
        ("()", ()),
        ("(upper_bound)", (0x7FFFFFFF,)),
    ):
        add_key(wrapped, "HashCode", overload, *args)
    return tuple(keys)


def _face_owner_metadata(
    shape: Any, faces: tuple[Any, ...]
) -> tuple[tuple[int | None, int | None], ...]:
    """Map globally enumerated faces to private solid identity/index pairs."""

    solids = _entities(shape, "Solids", "solids")
    if not solids:
        return tuple((None, None) for _face in faces)

    solid_faces = tuple(
        (index, id(solid), _entities(solid, "Faces", "faces"))
        for index, solid in enumerate(solids)
    )
    owned_entries: list[tuple[int, int, Any, frozenset[_TopologyProtocol]]] = []
    keyed_owned_faces: dict[_TopologyKey, list[int]] = {}
    protocol_owned_faces: dict[frozenset[_TopologyProtocol], list[int]] = {}
    for index, identity, owned_faces in solid_faces:
        for owned_face in owned_faces:
            keys = _topology_keys(owned_face)
            protocols = frozenset(protocol for protocol, _key in keys)
            entry_index = len(owned_entries)
            entry = (index, identity, owned_face, protocols)
            owned_entries.append(entry)
            for key in keys:
                keyed_owned_faces.setdefault(key, []).append(entry_index)
            protocol_owned_faces.setdefault(protocols, []).append(entry_index)

    def matching_owner_indices(
        face: Any, candidate_indices: Iterable[int]
    ) -> set[int]:
        matches: set[int] = set()
        for entry_index in candidate_indices:
            index, _identity, owned_face, _protocols = owned_entries[entry_index]
            if index not in matches and _same_topology(face, owned_face):
                matches.add(index)
        return matches

    owners: list[tuple[int | None, int | None]] = []
    for face_index, face in enumerate(faces):
        keys = _topology_keys(face)
        protocols = frozenset(protocol for protocol, _key in keys)
        candidate_indices = {
            entry_index
            for key in keys
            for entry_index in keyed_owned_faces.get(key, ())
        }
        candidate_indices.update(
            entry_index
            for entry_protocols, entry_indices in protocol_owned_faces.items()
            if entry_protocols.isdisjoint(protocols)
            for entry_index in entry_indices
        )
        matched_indices = matching_owner_indices(face, sorted(candidate_indices))

        # A zero-match compatibility fallback checks only entries not already
        # verified. After any match, comparable protocols with different hash
        # values stay excluded under the normal hash/equality contract; do not
        # add an arbitrary broken-hash exhaustive scan.
        if (
            keys
            and not matched_indices
            and len(candidate_indices) < len(owned_entries)
        ):
            matched_indices = matching_owner_indices(
                face,
                (
                    entry_index
                    for entry_index in range(len(owned_entries))
                    if entry_index not in candidate_indices
                ),
            )

        if len(matched_indices) == 1:
            owner_index = next(iter(matched_indices))
            owners.append((solid_faces[owner_index][1], owner_index))
        else:
            # Quarantine unresolved faces individually so they cannot become a
            # transitive bridge between known owners (or each other).
            owners.append((id(face), -(face_index + 1)))
    return tuple(owners)


def _geometry_type(entity: Any) -> str:
    for name in ("geomType", "GeomType", "geometryType", "surfaceType"):
        value = _read(entity, name)
        if value is _MISSING:
            continue
        value = getattr(value, "name", getattr(value, "value", value))
        normalized = str(value).upper().replace("::", ".").rsplit(".", 1)[-1]
        return normalized.removeprefix("GEOMABS_")
    return ""


def _adaptor_geometry(entity: Any, geometry_name: str) -> Any:
    adaptor = _geometry_adaptor(entity)
    return _read(adaptor, geometry_name) if adaptor is not _MISSING else _MISSING


def _geometry_adaptor(entity: Any) -> Any:
    adaptor = _read(entity, "_geomAdaptor")
    if adaptor is _MISSING:
        adaptor = _read(entity, "geomAdaptor")
    return adaptor


def _parameter_interval(adaptor: Any, parameter: str) -> tuple[float, float] | None:
    first = _number(_read(adaptor, f"First{parameter}Parameter"))
    last = _number(_read(adaptor, f"Last{parameter}Parameter"))
    if first is None or last is None:
        return None
    return first, last


def _surface_parameter_interval(
    face: Any, adaptor: Any, parameter: str
) -> tuple[float, float] | None:
    """Read trimmed face bounds across CadQuery/OCP adaptor variants."""

    interval = _parameter_interval(adaptor, parameter)
    if interval is not None:
        return interval

    bounds = _read(face, "uvBounds")
    try:
        values = tuple(_number(value) for value in bounds)
    except Exception:
        return None
    if len(values) != 4 or None in values:
        return None
    offset = 0 if parameter == "U" else 2 if parameter == "V" else None
    if offset is None:
        return None
    return values[offset], values[offset + 1]  # type: ignore[return-value]


def _cylinder_angular_arc(
    cylinder: Any,
    interval: tuple[float, float] | None,
    canonical_axis: Vector3,
) -> _AngularArc | None:
    if interval is None:
        return None
    position = _read(cylinder, "Position")
    x_direction = _unit(_xyz(_read(position, "XDirection")))
    y_direction = _unit(_xyz(_read(position, "YDirection")))
    if x_direction is None or y_direction is None:
        return None

    start, end = interval
    raw_width = end - start
    if abs(raw_width) >= tau - _MIN_ANGULAR_EPSILON_RADIANS:
        width = tau
    else:
        width = raw_width if raw_width >= 0.0 else raw_width % tau
    if width <= _MIN_ANGULAR_EPSILON_RADIANS:
        return None

    def radial(parameter: float) -> Vector3:
        return tuple(  # type: ignore[return-value]
            cos(parameter) * x_component + sin(parameter) * y_component
            for x_component, y_component in zip(x_direction, y_direction)
        )

    start_ray = radial(start)
    end_ray = radial(start + width)
    handedness = _dot(_cross(x_direction, y_direction), canonical_axis)
    if handedness < 0.0:
        start_ray, end_ray = end_ray, start_ray
    return _AngularArc(start_ray, end_ray, width)


def _axis_geometry(geometry: Any) -> tuple[Vector3, Vector3] | None:
    axis_object = _read(geometry, "Axis")
    if axis_object is _MISSING:
        position = _read(geometry, "Position")
        axis_object = _read(position, "Axis")
    origin = _xyz(_read(axis_object, "Location"))
    direction = _canonical_axis(_xyz(_read(axis_object, "Direction")))
    if origin is None or direction is None:
        return None
    return origin, direction


def _edge_circle(edge: Any) -> tuple[Vector3, Vector3, float] | None:
    circle = _adaptor_geometry(edge, "Circle")
    radius = _number(_read(circle, "Radius"))
    axis = _axis_geometry(circle)
    if radius is None:
        for name in ("radius", "Radius"):
            radius = _number(_read(edge, name))
            if radius is not None:
                break
    if axis is None:
        center = _xyz(_read(edge, "Center"))
        direction = _canonical_axis(_xyz(_read(edge, "normal")))
        if center is not None and direction is not None:
            axis = center, direction
    if radius is None or axis is None:
        return None
    return axis[0], axis[1], radius


def _edge_curve_metadata(edge: Any) -> tuple[bool | None, float | None]:
    adaptor = _geometry_adaptor(edge)
    wrapped = _read(edge, "wrapped")
    sources = tuple(
        source for source in (edge, wrapped, adaptor) if source is not _MISSING
    )

    is_closed: bool | None = None
    for source in sources:
        for name in ("isClosed", "IsClosed", "Closed"):
            is_closed = _boolean(_read(source, name))
            if is_closed is not None:
                break
        if is_closed is not None:
            break

    sweep: float | None = None
    for source in sources:
        first = None
        last = None
        for name in ("FirstParameter", "firstParameter"):
            first = _number(_read(source, name))
            if first is not None:
                break
        for name in ("LastParameter", "lastParameter"):
            last = _number(_read(source, name))
            if last is not None:
                break
        if first is not None and last is not None:
            sweep = abs(last - first)
            break

    if is_closed is None and sweep is not None:
        angular_error = abs(sweep - tau)
        if angular_error <= _MIN_ANGULAR_EPSILON_RADIANS:
            is_closed = True
        elif sweep < tau:
            is_closed = False
    return is_closed, sweep


def extract_circular_edges(
    shape: Any, tolerance: float = 1e-7
) -> tuple[CircularEdgeFeature, ...]:
    """Return center, diameter, and axis metadata for every circular edge."""

    threshold = _number(tolerance)
    if threshold is None or threshold < 0.0:
        return ()
    features: list[CircularEdgeFeature] = []
    for index, edge in enumerate(_entities(shape, "Edges", "edges")):
        if _geometry_type(edge) not in {"CIRCLE", "CIRCULAR"}:
            continue
        circle = _edge_circle(edge)
        if circle is None:
            continue
        center, axis, radius = circle
        if radius <= threshold:
            continue
        is_closed, sweep = _edge_curve_metadata(edge)
        features.append(
            CircularEdgeFeature(
                edge_index=index,
                center=center,
                diameter=2.0 * radius,
                axis=axis,
                edge=edge,
                is_closed=is_closed,
                sweep_radians=sweep,
            )
        )
    return tuple(features)


def get_edge_coordinates(
    shape: Any, tolerance: float = 1e-7
) -> tuple[CircularEdgeFeature, ...]:
    """Compatibility name for structured circular-edge coordinates."""

    return extract_circular_edges(shape, tolerance=tolerance)


def _surface_position(
    face: Any,
    adaptor: Any,
    native_uv: tuple[float, float],
    normalized_uv: tuple[float, float],
) -> tuple[Any, Vector3] | None:
    """Resolve CadQuery versions using native or normalized ``positionAt`` UVs."""

    expected = _xyz(_read(adaptor, "Value", *native_uv))
    candidates: list[tuple[Any, Vector3]] = []
    argument_sets = (
        (native_uv,) if native_uv == normalized_uv else (native_uv, normalized_uv)
    )
    for arguments in argument_sets:
        raw = _read(face, "positionAt", *arguments)
        point = _xyz(raw)
        if point is not None:
            candidates.append((raw, point))
    if not candidates:
        return None
    if expected is None:
        return candidates[0]
    return min(
        candidates,
        key=lambda candidate: sum(
            (component - target) ** 2
            for component, target in zip(candidate[1], expected)
        ),
    )


def _face_samples(
    face: Any,
) -> _FaceSamples:
    """Return raw backend points with XYZ values and optional source UVs."""

    samples: list[tuple[Any, Vector3, tuple[float, float] | None]] = []
    adaptor = _geometry_adaptor(face)
    u_interval = _surface_parameter_interval(face, adaptor, "U")
    v_interval = _surface_parameter_interval(face, adaptor, "V")
    if u_interval is not None and v_interval is not None:
        first_u, last_u = u_interval
        first_v, last_v = v_interval
        u_span = last_u - first_u
        v_span = last_v - first_v
        middle_u = first_u + 0.5 * u_span
        middle_v = first_v + 0.5 * v_span
        sample_parameters = (
            ((middle_u, middle_v), (0.5, 0.5)),
            ((first_u + 0.25 * u_span, middle_v), (0.25, 0.5)),
            ((first_u + 0.75 * u_span, middle_v), (0.75, 0.5)),
            ((middle_u, first_v), (0.5, 0.0)),
            ((middle_u, last_v), (0.5, 1.0)),
        )
    else:
        # Minimal protocol doubles often expose positionAt without an OCC adaptor.
        sample_parameters = tuple(
            (parameters, parameters)
            for parameters in (
                (0.5, 0.5),
                (0.25, 0.5),
                (0.75, 0.5),
                (0.5, 0.25),
                (0.5, 0.75),
            )
        )

    for native_uv, normalized_uv in sample_parameters:
        resolved = _surface_position(
            face, adaptor, native_uv, normalized_uv
        )
        if resolved is not None:
            raw, point = resolved
            samples.append((raw, point, native_uv))
    raw_center = _read(face, "Center")
    center = _xyz(raw_center)
    if center is not None:
        samples.append((raw_center, center, None))
    for vertex in _entities(face, "Vertices", "vertices"):
        raw = _read(vertex, "Center")
        if raw is _MISSING:
            raw = vertex
        point = _xyz(raw)
        if point is not None:
            samples.append((raw, point, None))
    return tuple(samples)


def _face_points(
    face: Any, samples: _FaceSamples | None = None
) -> tuple[Vector3, ...]:
    if samples is None:
        samples = _face_samples(face)
    points = [point for _, point, _ in samples]
    for edge in _entities(face, "Edges", "edges"):
        circle = _edge_circle(edge)
        if circle is not None:
            points.append(circle[0])
    return tuple(points)


def _face_normal(face: Any, raw_point: Any) -> Vector3 | None:
    attempts: list[tuple[Any, ...]] = []
    if raw_point is not _MISSING:
        attempts.append((raw_point,))
    attempts.append(())
    for args in attempts:
        normal = _unit(_first_xyz(_read(face, "normalAt", *args)))
        if normal is not None:
            return normal
    return None


def _is_internal_cylinder(
    face: Any,
    origin: Vector3,
    axis: Vector3,
    normal_alignment_epsilon: float,
    samples: _FaceSamples | None = None,
) -> bool | None:
    if samples is None:
        samples = _face_samples(face)
    signs: set[bool] = set()
    for raw_point, point, _uv in samples:
        offset = _subtract(point, origin)
        radial = _subtract(offset, tuple(_dot(offset, axis) * part for part in axis))
        radial = _unit(radial)
        if radial is None:
            continue
        normal = _face_normal(face, raw_point)
        if normal is None:
            continue
        alignment = _dot(normal, radial)
        if alignment < -normal_alignment_epsilon:
            signs.add(True)
        elif alignment > normal_alignment_epsilon:
            signs.add(False)
    return next(iter(signs)) if len(signs) == 1 else None


def _cylinder_candidate(
    face: Any,
    face_index: int,
    tolerance: float,
    normal_alignment_epsilon: float,
    include_external: bool,
    owner_identity: int | None = None,
    owner_index: int | None = None,
) -> _CylinderCandidate | None:
    if _geometry_type(face) not in {"CYLINDER", "CYLINDRICAL"}:
        return None
    adaptor = _geometry_adaptor(face)
    cylinder = _read(adaptor, "Cylinder")
    radius = _number(_read(cylinder, "Radius"))
    axis_geometry = _axis_geometry(cylinder)
    if radius is None or radius <= tolerance or axis_geometry is None:
        return None
    origin, axis = axis_geometry
    samples = _face_samples(face)
    internal = _is_internal_cylinder(
        face,
        origin,
        axis,
        normal_alignment_epsilon,
        samples=samples,
    )
    if internal is None or (not include_external and internal is not True):
        return None

    line_point = _add_scaled(origin, axis, -_dot(origin, axis))
    projections = [
        _dot(point, axis) for point in _face_points(face, samples=samples)
    ]
    axial_min = min(projections) if projections else None
    axial_max = max(projections) if projections else None
    u_interval = _surface_parameter_interval(face, adaptor, "U")
    return _CylinderCandidate(
        face_index=face_index,
        line_point=line_point,
        origin_projection=_dot(origin, axis),
        axis=axis,
        radius=radius,
        axial_min=axial_min,
        axial_max=axial_max,
        u_interval=u_interval,
        angular_arc=_cylinder_angular_arc(cylinder, u_interval, axis),
        _owner_identity=owner_identity,
        _owner_index=owner_index,
    )


def _same_cylinder(
    left: _CylinderCandidate,
    right: _CylinderCandidate,
    tolerance: float,
    axis_cosine_threshold: float,
) -> bool:
    left_owner = (left._owner_identity, left._owner_index)
    right_owner = (right._owner_identity, right._owner_index)
    if (
        None not in left_owner
        and None not in right_owner
        and left_owner != right_owner
    ):
        return False
    if abs(left.radius - right.radius) > tolerance:
        return False
    if abs(_dot(left.axis, right.axis)) < axis_cosine_threshold:
        return False
    if sqrt(
        sum(
            component * component
            for component in _subtract(left.line_point, right.line_point)
        )
    ) > tolerance:
        return False

    left_range = _aligned_axial_range(left, left.axis)
    right_range = _aligned_axial_range(right, left.axis)
    if left_range is not None and right_range is not None:
        return max(left_range[0], right_range[0]) <= min(
            left_range[1], right_range[1]
        ) + tolerance
    return abs(
        left.origin_projection
        - _aligned_origin_projection(right, left.axis)
    ) <= tolerance


def _aligned_axial_range(
    candidate: _CylinderCandidate, reference_axis: Vector3
) -> tuple[float, float] | None:
    if candidate.axial_min is None or candidate.axial_max is None:
        return None
    if _dot(candidate.axis, reference_axis) >= 0.0:
        return candidate.axial_min, candidate.axial_max
    return -candidate.axial_max, -candidate.axial_min


def _aligned_origin_projection(
    candidate: _CylinderCandidate, reference_axis: Vector3
) -> float:
    if _dot(candidate.axis, reference_axis) >= 0.0:
        return candidate.origin_projection
    return -candidate.origin_projection


def _interval_segments(
    interval: tuple[float, float], angular_epsilon: float
) -> tuple[tuple[float, float], ...]:
    start, end = interval
    raw_width = end - start
    if abs(raw_width) >= tau - angular_epsilon:
        return ((0.0, tau),)
    width = raw_width if raw_width >= 0.0 else raw_width % tau
    if width <= angular_epsilon:
        return ()

    normalized_start = start % tau
    normalized_end = normalized_start + width
    if normalized_end <= tau:
        return ((normalized_start, normalized_end),)
    return (
        (normalized_start, tau),
        (0.0, normalized_end - tau),
    )


def _intervals_have_full_coverage(
    intervals: list[tuple[float, float]], angular_epsilon: float
) -> bool:
    segments = sorted(
        segment
        for interval in intervals
        for segment in _interval_segments(interval, angular_epsilon)
    )
    if not segments:
        return False

    merged: list[list[float]] = []
    for start, end in segments:
        if not merged or start > merged[-1][1] + angular_epsilon:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    coverage = sum(end - start for start, end in merged)
    return coverage >= tau - angular_epsilon


def _world_angle(ray: Vector3, reference_axis: Vector3) -> float:
    helper = (
        (1.0, 0.0, 0.0)
        if abs(reference_axis[0]) < 0.9
        else (0.0, 1.0, 0.0)
    )
    first_basis = _unit(_cross(helper, reference_axis))
    if first_basis is None:
        return 0.0
    second_basis = _cross(reference_axis, first_basis)
    return atan2(_dot(ray, second_basis), _dot(ray, first_basis)) % tau


def _candidate_angular_interval(
    candidate: _CylinderCandidate, reference_axis: Vector3
) -> tuple[float, float] | None:
    arc = candidate.angular_arc
    if arc is None:
        return None
    start_ray = (
        arc.start_ray
        if _dot(candidate.axis, reference_axis) >= 0.0
        else arc.end_ray
    )
    start = _world_angle(start_ray, reference_axis)
    return start, start + arc.sweep_radians


def _candidates_have_full_coverage(
    candidates: list[_CylinderCandidate],
    reference_axis: Vector3,
    angular_epsilon: float,
) -> bool:
    intervals = [
        _candidate_angular_interval(candidate, reference_axis)
        for candidate in candidates
    ]
    if any(interval is None for interval in intervals):
        return False
    return _intervals_have_full_coverage(
        [interval for interval in intervals if interval is not None],
        angular_epsilon,
    )


def _has_full_angular_coverage(
    group: list[_CylinderCandidate],
    angular_epsilon: float,
    linear_tolerance: float,
) -> bool:
    reference_axis = group[0].axis
    ranges = [_aligned_axial_range(item, reference_axis) for item in group]
    if not all(item_range is not None for item_range in ranges):
        return all(
            _candidates_have_full_coverage(
                [item], reference_axis, angular_epsilon
            )
            for item in group
        )

    known_ranges = [
        item_range for item_range in ranges if item_range is not None
    ]
    if known_ranges:
        breakpoints = sorted(
            {endpoint for item_range in known_ranges for endpoint in item_range}
        )
        checked_slab = False
        for lower, upper in zip(breakpoints, breakpoints[1:]):
            if upper - lower <= linear_tolerance:
                continue
            midpoint = (lower + upper) / 2.0
            active_candidates = [
                candidate
                for candidate, item_range in zip(group, known_ranges)
                if item_range[0] - linear_tolerance
                <= midpoint
                <= item_range[1] + linear_tolerance
            ]
            if not _candidates_have_full_coverage(
                active_candidates, reference_axis, angular_epsilon
            ):
                return False
            checked_slab = True
        if checked_slab:
            return True

    return _candidates_have_full_coverage(
        group, reference_axis, angular_epsilon
    )


def _merge_candidates(
    candidates: tuple[_CylinderCandidate, ...],
    tolerance: float,
    axis_cosine_threshold: float,
    angular_epsilon: float,
) -> tuple[HoleFeature, ...]:
    groups: list[list[_CylinderCandidate]] = []
    for candidate in candidates:
        matching = [
            index
            for index, existing in enumerate(groups)
            if any(
                _same_cylinder(
                    member, candidate, tolerance, axis_cosine_threshold
                )
                for member in existing
            )
        ]
        if not matching:
            groups.append([candidate])
            continue

        merged = [candidate]
        for index in reversed(matching):
            merged.extend(groups.pop(index))
        groups.append(merged)

    holes: list[HoleFeature] = []
    for group in groups:
        if not _has_full_angular_coverage(
            group, angular_epsilon, tolerance
        ):
            continue
        first = group[0]
        aligned_ranges = [
            _aligned_axial_range(item, first.axis) for item in group
        ]
        minimums = [
            item_range[0]
            for item_range in aligned_ranges
            if item_range is not None
        ]
        maximums = [
            item_range[1]
            for item_range in aligned_ranges
            if item_range is not None
        ]
        if aligned_ranges and all(
            item_range is not None for item_range in aligned_ranges
        ):
            axial_min, axial_max = min(minimums), max(maximums)
            midpoint = (axial_min + axial_max) / 2.0
            length: float | None = max(0.0, axial_max - axial_min)
        else:
            midpoint = sum(
                _aligned_origin_projection(item, first.axis) for item in group
            ) / len(group)
            length = None
        holes.append(
            HoleFeature(
                center=_add_scaled(first.line_point, first.axis, midpoint),
                diameter=2.0 * first.radius,
                axis=first.axis,
                length=length,
                face_indices=tuple(sorted(item.face_index for item in group)),
            )
        )
    return tuple(holes)


def extract_cylindrical_holes(
    shape: Any,
    tolerance: float = 1e-7,
    include_external: bool = False,
    angular_tolerance_degrees: float | None = None,
    normal_alignment_epsilon: float | None = None,
) -> tuple[HoleFeature, ...]:
    """Return deduplicated inward-facing cylindrical surfaces as hole features.

    ``tolerance`` applies to linear dimensions, while axis grouping and
    radial-normal classification use their independently configurable angular
    and alignment thresholds.
    """

    threshold = _number(tolerance)
    if threshold is None or threshold < 0.0:
        return ()
    angular_tolerance = (
        _DEFAULT_ANGULAR_TOLERANCE_DEGREES
        if angular_tolerance_degrees is None
        else _number(angular_tolerance_degrees)
    )
    normal_epsilon = (
        _DEFAULT_NORMAL_ALIGNMENT_EPSILON
        if normal_alignment_epsilon is None
        else _number(normal_alignment_epsilon)
    )
    if (
        angular_tolerance is None
        or angular_tolerance < 0.0
        or angular_tolerance > 90.0
        or normal_epsilon is None
        or not 0.0 <= normal_epsilon <= 1.0
    ):
        return ()
    angular_epsilon = max(
        radians(angular_tolerance), _MIN_ANGULAR_EPSILON_RADIANS
    )
    axis_cosine_threshold = cos(radians(angular_tolerance))
    faces = _entities(shape, "Faces", "faces")
    face_owners = _face_owner_metadata(shape, faces)
    candidates = tuple(
        candidate
        for index, (face, (owner_identity, owner_index)) in enumerate(
            zip(faces, face_owners)
        )
        if (
            candidate := _cylinder_candidate(
                face,
                index,
                threshold,
                normal_epsilon,
                include_external=include_external,
                owner_identity=owner_identity,
                owner_index=owner_index,
            )
        )
        is not None
    )
    return _merge_candidates(
        candidates,
        max(threshold, 1e-12),
        axis_cosine_threshold,
        angular_epsilon,
    )


__all__ = [
    "CircularEdgeFeature",
    "HoleFeature",
    "extract_circular_edges",
    "extract_cylindrical_holes",
    "get_edge_coordinates",
]
