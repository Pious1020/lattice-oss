"""Actionable diagnostics for runtime failures in model-authored CAD recipes."""

from __future__ import annotations

import ast
import math
import os
import struct
from pathlib import Path

from cad_runner.stl_verifier import _validated_vertex as _welded_vertex


CADQUERY_WORKPLANE_ERROR_TYPE = "CadQueryWorkplaneSelectionError"
CADQUERY_EMPTY_BOOLEAN_OPERAND_ERROR_TYPE = "CadQueryEmptyBooleanOperandError"
_CADQUERY_EMPTY_UNION_WORKPLANE_ERROR = (
    "Workplane object must have at least one solid on the stack to union!"
)
_CADQUERY_MULTIFACE_WORKPLANE_ERROR = (
    "If multiple objects selected, they all must be planar faces."
)
_STL_NON_MANIFOLD_EDGE_ERROR = "STL edge is shared by more than two triangles"
_STL_NON_MANIFOLD_EDGE_ERROR_TYPE = "StlNonManifoldEdgeError"
_BINARY_STL_HEADER_BYTES = 84
_BINARY_STL_TRIANGLE_BYTES = 50
_BINARY_STL_TRIANGLE = struct.Struct("<12fH")
_MAX_STL_TRIANGLES_FOR_DIAGNOSTICS = 500_000
_Vertex = tuple[float, float, float]
_Edge = tuple[_Vertex, _Vertex]


def _exception_chain(exc: BaseException):
    """Yield an exception and its explicit causal chain without looping."""
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def _non_manifold_edge_from_traceback(exc: BaseException) -> _Edge | None:
    """Recover the exact verifier edge from its live traceback frame."""
    for failure in _exception_chain(exc):
        if not str(failure).startswith(_STL_NON_MANIFOLD_EDGE_ERROR):
            continue
        traceback = failure.__traceback__
        while traceback is not None:
            frame = traceback.tb_frame
            if (
                frame.f_code.co_name == "_record_edge"
                and frame.f_globals.get("__name__") == "cad_runner.stl_verifier"
            ):
                value = frame.f_locals.get("edge")
                if (
                    isinstance(value, tuple)
                    and len(value) == 2
                    and all(
                        isinstance(vertex, tuple)
                        and len(vertex) == 3
                        and all(
                            isinstance(coordinate, (int, float))
                            and not isinstance(coordinate, bool)
                            and math.isfinite(float(coordinate))
                            for coordinate in vertex
                        )
                        for vertex in value
                    )
                ):
                    return tuple(
                        tuple(float(coordinate) for coordinate in vertex)
                        for vertex in value
                    )  # type: ignore[return-value]
            traceback = traceback.tb_next
    return None


def _stl_path_from_traceback(exc: BaseException) -> str | bytes | None:
    """Recover the verifier's input path without ever including it in output."""
    for failure in _exception_chain(exc):
        traceback = failure.__traceback__
        while traceback is not None:
            frame = traceback.tb_frame
            if (
                frame.f_code.co_name == "verify_stl_mesh"
                and frame.f_globals.get("__name__") == "cad_runner.stl_verifier"
            ):
                path = frame.f_locals.get("raw_path")
                if isinstance(path, (str, bytes)):
                    return path
            traceback = traceback.tb_next
    return None


def _canonical_edge(start: _Vertex, end: _Vertex) -> _Edge:
    # THE SAME VERTEX KEY THE VERIFIER USED, IMPORTED RATHER THAN REPEATED.
    #
    # `edge` here is read out of `_record_edge`'s live frame in `cad_runner.stl_verifier`,
    # so it carries that module's welded coordinates. This counter re-reads the raw
    # float32 from the file, and if it keys them differently it is answering a question
    # about a different mesh: measured 2026-08-03, the incident triangle count went from 4
    # to 0 the moment the verifier welded near-coincident vertices, because the two keys
    # stopped describing the same edge. The count was right only while both happened to
    # normalise nothing.
    normalized = tuple(
        _welded_vertex(vertex, triangle_index=0) for vertex in (start, end)
    )
    first, second = normalized
    return (first, second) if first < second else (second, first)


def _binary_stl_edge_incidence(path: str | bytes, edge: _Edge) -> int | None:
    """Count an exact edge in a bounded binary STL retained during diagnosis."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except (OSError, ValueError):
        return None
    try:
        with os.fdopen(descriptor, "rb", closefd=True) as stream:
            header = stream.read(_BINARY_STL_HEADER_BYTES)
            if len(header) != _BINARY_STL_HEADER_BYTES:
                return None
            count = struct.unpack_from("<I", header, 80)[0]
            if count > _MAX_STL_TRIANGLES_FOR_DIAGNOSTICS:
                return None
            if os.fstat(stream.fileno()).st_size != (
                _BINARY_STL_HEADER_BYTES + count * _BINARY_STL_TRIANGLE_BYTES
            ):
                return None
            incidence = 0
            for _ in range(count):
                record = stream.read(_BINARY_STL_TRIANGLE_BYTES)
                if len(record) != _BINARY_STL_TRIANGLE_BYTES:
                    return None
                values = _BINARY_STL_TRIANGLE.unpack(record)
                vertices = (
                    (values[3], values[4], values[5]),
                    (values[6], values[7], values[8]),
                    (values[9], values[10], values[11]),
                )
                for start, end in zip(vertices, vertices[1:] + vertices[:1]):
                    if _canonical_edge(start, end) == edge:
                        incidence += 1
            return incidence
    except (OSError, ValueError, struct.error):
        return None


def _format_vertex(vertex: _Vertex) -> str:
    return "(" + ",".join(format(coordinate, ".12g") for coordinate in vertex) + ")"


def _diagnose_stl_non_manifold_edge(exc: BaseException) -> tuple[str, str] | None:
    """Explain a rejected non-manifold edge without changing STL acceptance."""
    for failure in _exception_chain(exc):
        if (
            type(failure).__name__ == "ExportIntegrityError"
            and type(failure).__module__ == "cad_runner.topology_exporter"
            and str(failure).startswith("STL non-manifold edge from ")
        ):
            # The exporter rendered this while the private STL still existed.
            # Preserve that measured count after rollback removes the private file.
            return _STL_NON_MANIFOLD_EDGE_ERROR_TYPE, str(failure)
    edge = _non_manifold_edge_from_traceback(exc)
    if edge is None:
        return None
    path = _stl_path_from_traceback(exc)
    incidence = None if path is None else _binary_stl_edge_incidence(path, edge)
    count = str(incidence) if incidence is not None else "at least 3"
    error = (
        f"STL non-manifold edge from {_format_vertex(edge[0])} to "
        f"{_format_vertex(edge[1])}; incident triangle count={count}. "
        "Likely tangent or coincident Boolean contact. Additive solids must overlap "
        "by positive volume; subtractive cutters must cross the target boundary. "
        "Do not use face-, edge-, point-, or tangent-only contact."
    )
    return _STL_NON_MANIFOLD_EDGE_ERROR_TYPE, error


def _recipe_traceback_line(exc: BaseException, recipe_path: Path) -> int | None:
    """Return the innermost recipe line that led to an exception."""

    line: int | None = None
    expected_filename = os.fspath(recipe_path)
    traceback = exc.__traceback__
    while traceback is not None:
        if traceback.tb_frame.f_code.co_filename == expected_filename:
            line = traceback.tb_lineno
        traceback = traceback.tb_next
    return line


def _call_label(source: str, call: ast.Call) -> str:
    """Render a bounded method call without evaluating recipe objects."""

    arguments: list[str] = []
    for argument in call.args:
        segment = ast.get_source_segment(source, argument)
        arguments.append(segment.strip() if segment else "...")
    for keyword in call.keywords:
        segment = ast.get_source_segment(source, keyword.value)
        value = segment.strip() if segment else "..."
        arguments.append(
            f"{keyword.arg}={value}" if keyword.arg is not None else f"**{value}"
        )
    attribute = call.func
    assert isinstance(attribute, ast.Attribute)
    rendered = f".{attribute.attr}({', '.join(arguments)})"
    if len(rendered) > 160:
        return rendered[:157] + "..."
    return rendered


def _workplane_source_context(recipe_path: Path, line: int) -> str:
    """Identify the selector feeding the workplane call that actually failed."""

    source = recipe_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=os.fspath(recipe_path))
    candidates: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        end_line = node.end_lineno if node.end_lineno is not None else node.lineno
        if node.func.attr == "workplane" and node.lineno <= line <= end_line:
            candidates.append(node)
    if not candidates:
        return "face selection"

    operation = min(
        candidates,
        key=lambda node: (
            (node.end_lineno or node.lineno) - node.lineno,
            abs(node.lineno - line),
        ),
    )
    face_selectors = [
        node
        for node in ast.walk(operation.func.value)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "faces"
    ]
    if face_selectors:
        selector = max(
            face_selectors,
            key=lambda node: (node.lineno, node.col_offset),
        )
        return f"selector `{_call_label(source, selector)}`"

    receiver = ast.get_source_segment(source, operation.func.value)
    if receiver:
        compact_receiver = " ".join(receiver.split())
        if len(compact_receiver) > 160:
            compact_receiver = compact_receiver[:157] + "..."
        return f"selection `{compact_receiver}`"
    return "face selection"


def _cadquery_failure_frame(failure: BaseException, method: str):
    traceback = failure.__traceback__
    while traceback is not None:
        frame = traceback.tb_frame
        if (
            frame.f_code.co_name == method
            and frame.f_globals.get("__name__") == "cadquery.cq"
        ):
            return frame
        traceback = traceback.tb_next
    return None


def _boolean_source_context(
    recipe_path: Path,
    line: int,
    operation: str,
) -> tuple[str, str]:
    """Locate the measured failing Boolean call in the authored recipe AST."""

    source = recipe_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=os.fspath(recipe_path))
    candidates: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        end_line = node.end_lineno if node.end_lineno is not None else node.lineno
        if node.func.attr == operation and node.lineno <= line <= end_line:
            candidates.append(node)
    if not candidates:
        return f".{operation}(...)", f"{recipe_path.name}:{line}"

    call = min(
        candidates,
        key=lambda node: (
            (node.end_lineno or node.lineno) - node.lineno,
            abs(node.lineno - line),
            node.col_offset,
        ),
    )
    call_line = call.func.end_lineno or call.lineno
    call_column = call.func.end_col_offset or call.col_offset
    return _call_label(source, call), f"{recipe_path.name}:{call_line}:{call_column}"


def _diagnose_empty_boolean_operand(
    exc: BaseException,
    recipe_path: str | os.PathLike[str] | None,
) -> tuple[str, str] | None:
    """Explain only runtime-proven empty CadQuery Boolean operands/stacks."""

    for failure in _exception_chain(exc):
        operation: str | None = None
        condition: str | None = None
        repair: str | None = None
        if (
            type(failure) is ValueError
            and failure.args == (_CADQUERY_EMPTY_UNION_WORKPLANE_ERROR,)
        ):
            frame = _cadquery_failure_frame(failure, "union")
            operand = None if frame is None else frame.f_locals.get("toUnion")
            new_solids = None if frame is None else frame.f_locals.get("newS")
            if (
                frame is not None
                and type(operand).__module__ == "cadquery.cq"
                and type(operand).__name__ == "Workplane"
                and new_solids == []
            ):
                operation = "union"
                condition = "received a Workplane containing zero solids"
                repair = (
                    "Do not pass an empty `cq.Workplane(...)` accumulator. Create the "
                    "first solid before the loop or initialize from the first generated "
                    "solid, then union subsequent solids; handle a zero-item branch explicitly."
                )
        elif type(failure) is IndexError and failure.args == ("pop from empty list",):
            frame = _cadquery_failure_frame(failure, "combine")
            items = None if frame is None else frame.f_locals.get("items")
            if frame is not None and items == []:
                operation = "combine"
                condition = "has no solids on its stack"
                repair = (
                    "Create or add at least one solid before `.combine()`; if a loop can "
                    "produce zero solids, handle that branch explicitly."
                )
        elif type(failure) is IndexError and failure.args == ("list index out of range",):
            frame = _cadquery_failure_frame(failure, "union")
            operand = None if frame is None else frame.f_locals.get("toUnion")
            new_solids = None if frame is None else frame.f_locals.get("newS")
            if frame is not None and operand is None and new_solids == []:
                operation = "union"
                condition = "received `None` instead of a solid or populated Workplane"
                repair = (
                    "Build and validate the Boolean operand before `.union(...)`; handle "
                    "a branch that produces no solid explicitly."
                )
        if operation is None or condition is None or repair is None:
            continue

        call = f".{operation}(...)"
        location = "the recipe"
        if recipe_path is not None:
            try:
                path = Path(recipe_path)
                line = _recipe_traceback_line(failure, path)
                if line is not None:
                    call, location = _boolean_source_context(path, line, operation)
            except (OSError, SyntaxError, TypeError, UnicodeError, ValueError):
                pass
        return (
            CADQUERY_EMPTY_BOOLEAN_OPERAND_ERROR_TYPE,
            f"CadQuery empty Boolean operand at {location}: call `{call}` {condition}. "
            f"Repair: {repair}",
        )
    return None


def diagnose_cadquery_exception(
    exc: BaseException,
    recipe_path: str | os.PathLike[str] | None,
) -> tuple[str, str] | None:
    """Return a precise repair diagnostic for a recognized CadQuery failure.

    Recognition is dynamic and fail-specific: each classifier requires an exact
    exception plus owning CadQuery or verifier traceback state. The recipe AST is
    consulted only after that runtime proof, to label the responsible call and
    source location; this does not statically reject or alter recipe code.
    """

    stl_diagnostic = _diagnose_stl_non_manifold_edge(exc)
    if stl_diagnostic is not None:
        return stl_diagnostic

    empty_boolean_diagnostic = _diagnose_empty_boolean_operand(exc, recipe_path)
    if empty_boolean_diagnostic is not None:
        return empty_boolean_diagnostic

    if (
        type(exc) is not ValueError
        or len(exc.args) != 1
        or type(exc.args[0]) is not str
        or exc.args[0] != _CADQUERY_MULTIFACE_WORKPLANE_ERROR
    ):
        return None
    traceback = exc.__traceback__
    raised_by_cadquery_workplane = False
    while traceback is not None:
        frame = traceback.tb_frame
        if (
            frame.f_code.co_name == "workplane"
            and frame.f_globals.get("__name__") == "cadquery.cq"
        ):
            raised_by_cadquery_workplane = True
            break
        traceback = traceback.tb_next
    if not raised_by_cadquery_workplane:
        return None

    selector = "face selection"
    location = "the recipe"
    if recipe_path is not None:
        try:
            path = Path(recipe_path)
            line = _recipe_traceback_line(exc, path)
            if line is not None:
                location = f"{path.name}:{line}"
                selector = _workplane_source_context(path, line)
        except (OSError, SyntaxError, TypeError, UnicodeError, ValueError):
            pass

    error = (
        f"CadQuery workplane selection error at {location}: {selector} feeding "
        "`.workplane()` contains multiple selected objects, and at least one is "
        "not a planar face. Repair: narrow the selection to one intended planar "
        "face, for example `.faces(\"%PLANE and >Z\").first().workplane()`. "
        "If the intended surface is a dome, cylinder, sphere, or other curved "
        "face, do not use it to define `.workplane()`; create an explicit datum "
        "plane instead, for example "
        "`cq.Workplane(\"XY\", origin=(0, 0, z)).add(part.val())`, then sketch "
        "or cut from that plane."
    )
    return CADQUERY_WORKPLANE_ERROR_TYPE, error
