"""Static, non-executing metadata extraction for candidate recipe scripts.

The dataset ingestion path must be able to describe a candidate before it is
allowed anywhere near the execution verifier.  This module deliberately uses
only :mod:`ast`: imports, decorators, annotations, and default expressions are
never evaluated.
"""

from __future__ import annotations

import ast
import math
from dataclasses import dataclass, replace
from typing import Literal, TypeAlias


MAX_SOURCE_BYTES = 256 * 1024
MAX_AST_NODES = 50_000
MAX_LITERAL_DEPTH = 16
MAX_LITERAL_ITEMS = 1_024

JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
ValueKind: TypeAlias = Literal[
    "integer",
    "number",
    "boolean",
    "string",
    "array",
    "object",
    "null",
    "cadquery_shape",
    "unknown",
]
ParameterKind: TypeAlias = Literal[
    "module",
    "positional_only",
    "positional_or_keyword",
    "keyword_only",
    "var_positional",
    "var_keyword",
]


class AstExtractionError(ValueError):
    """Raised when source cannot be safely and boundedly analyzed."""


@dataclass(frozen=True, slots=True)
class ExtractedParameter:
    """One statically visible module or function parameter."""

    name: str
    kind: ValueKind
    annotation: str | None
    default: JsonValue = None
    required: bool = True
    parameter_kind: ParameterKind = "positional_or_keyword"
    source: str = "module"
    has_default: bool = False
    default_expression: str | None = None
    line_number: int = 0
    statement_index: int = -1

    def to_schema(self) -> dict[str, JsonValue]:
        """Return the JSON-safe representation stored in ``parameter_schema``."""

        schema: dict[str, JsonValue] = {
            "type": self.kind,
            "required": self.required,
        }
        if self.annotation is not None:
            schema["annotation"] = self.annotation
        if self.has_default:
            if self.default_expression is None:
                schema["default"] = self.default
            else:
                schema["default_expression"] = self.default_expression
        return schema

    def to_dict(self) -> dict[str, JsonValue]:
        """Return signature metadata, including identity and calling convention."""

        return {
            "name": self.name,
            "parameter_kind": self.parameter_kind,
            **self.to_schema(),
        }


@dataclass(frozen=True, slots=True)
class FunctionSignature:
    """A top-level function signature without executable objects."""

    name: str
    parameters: tuple[ExtractedParameter, ...]
    return_annotation: str | None
    return_kind: ValueKind
    is_async: bool
    line_number: int

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "name": self.name,
            "parameters": [parameter.to_dict() for parameter in self.parameters],
            "return_annotation": self.return_annotation,
            "return_type": self.return_kind,
            "is_async": self.is_async,
        }


@dataclass(frozen=True, slots=True)
class ScriptAnalysis:
    """Bounded AST metadata for one Python candidate."""

    module_parameters: tuple[ExtractedParameter, ...]
    functions: tuple[FunctionSignature, ...]

    def parameter_schema(self) -> dict[str, dict[str, JsonValue]]:
        """Build a deterministic flat schema for ingestion.

        Literal module configuration is the baseline.  Only parameters on the
        top-level ``build`` entrypoint are recipe inputs and they override
        same-named module configuration.  Other top-level functions remain in
        ``functions`` as signature metadata, but helper arguments are not part
        of the stored recipe contract.  Variadic parameters and conventional
        method receivers are also omitted from this flat view.
        """

        selected = {parameter.name: parameter for parameter in self.module_parameters}
        build = next((function for function in self.functions if function.name == "build"), None)
        if build is not None:
            for parameter in build.parameters:
                if parameter.parameter_kind in {"var_positional", "var_keyword"}:
                    continue
                if parameter.name in {"self", "cls"}:
                    continue
                selected[parameter.name] = parameter

        return {
            name: selected[name].to_schema()
            for name in sorted(selected, key=lambda value: (value.casefold(), value))
        }

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "parameters": self.parameter_schema(),
            "functions": [function.to_dict() for function in self.functions],
        }


def analyze_source(source: str, *, filename: str = "<dataset-script>") -> ScriptAnalysis:
    """Parse ``source`` and return metadata without importing or executing it."""

    if not isinstance(source, str):
        raise AstExtractionError("source must be text")
    try:
        size_bytes = len(source.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise AstExtractionError("source is not valid UTF-8 text") from exc
    if size_bytes > MAX_SOURCE_BYTES:
        raise AstExtractionError(
            f"source exceeds the {MAX_SOURCE_BYTES}-byte AST extraction limit"
        )

    try:
        tree = ast.parse(source, filename=filename, type_comments=True)
    except SyntaxError as exc:
        location = f"line {exc.lineno}"
        if exc.offset is not None:
            location += f", column {exc.offset}"
        raise AstExtractionError(f"invalid Python source at {location}: {exc.msg}") from exc
    except (RecursionError, ValueError) as exc:
        raise AstExtractionError(f"Python source could not be parsed: {exc}") from exc

    for index, _node in enumerate(ast.walk(tree), start=1):
        if index > MAX_AST_NODES:
            raise AstExtractionError(
                f"source exceeds the {MAX_AST_NODES}-node AST extraction limit"
            )

    return ScriptAnalysis(
        module_parameters=_extract_module_parameters(tree),
        functions=tuple(
            _extract_function(node)
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ),
    )


def extract_parameter_schema(source: str) -> dict[str, dict[str, JsonValue]]:
    """Convenience wrapper returning only the JSON-safe flat parameter schema."""

    return analyze_source(source).parameter_schema()


def extract_function_signatures(source: str) -> tuple[FunctionSignature, ...]:
    """Convenience wrapper returning top-level function signatures."""

    return analyze_source(source).functions


def extract_module_parameters_from_tree(
    tree: ast.Module,
) -> tuple[ExtractedParameter, ...]:
    """Return effective literal module bindings from an already bounded tree.

    Normalization and metadata extraction must agree about which assignment is
    effective.  This narrow helper avoids parsing a 170k-row dataset twice;
    callers are responsible for applying their normal AST node/depth budgets
    before passing an untrusted tree.
    """

    if not isinstance(tree, ast.Module):
        raise TypeError("tree must be an ast.Module")
    return _extract_module_parameters(tree)


def _extract_module_parameters(tree: ast.Module) -> tuple[ExtractedParameter, ...]:
    parameters: dict[str, ExtractedParameter] = {}
    annotations: dict[str, ast.expr] = {}

    for statement_index, statement in enumerate(tree.body):
        if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
            name = statement.target.id
            annotations[name] = statement.annotation
            if statement.value is None:
                existing = parameters.get(name)
                if existing is not None:
                    annotation_kind = _infer_annotation_kind(statement.annotation)
                    parameters[name] = replace(
                        existing,
                        annotation=_render_expression(statement.annotation),
                        kind=(
                            existing.kind
                            if annotation_kind == "unknown"
                            else annotation_kind
                        ),
                    )
                continue
            parameter = _make_parameter(
                name=name,
                annotation=statement.annotation,
                default_node=statement.value,
                has_default=statement.value is not None,
                required=statement.value is None,
                parameter_kind="module",
                source="module",
                line_number=statement.lineno,
                statement_index=statement_index,
                require_literal=statement.value is not None,
            )
            if parameter is not None and parameter.kind != "cadquery_shape":
                parameters[name] = parameter
            else:
                parameters.pop(name, None)
            assert statement.value is not None
            for mutated_name in _module_scope_mutated_names(statement.value):
                parameters.pop(mutated_name, None)
            continue

        if isinstance(statement, ast.Assign):
            type_annotation = _parse_annotation_text(statement.type_comment)
            literal_bindings: set[str] = set()
            for target in statement.targets:
                for name, value_node in _assignment_bindings(target, statement.value):
                    literal_bindings.add(name)
                    annotation = type_annotation or annotations.get(name)
                    if type_annotation is not None:
                        annotations[name] = type_annotation
                    parameter = _make_parameter(
                        name=name,
                        annotation=annotation,
                        default_node=value_node,
                        has_default=True,
                        required=False,
                        parameter_kind="module",
                        source="module",
                        line_number=getattr(target, "lineno", statement.lineno),
                        statement_index=statement_index,
                        require_literal=True,
                    )
                    if parameter is None:
                        # The effective value is no longer a literal configuration
                        # value, so do not retain a stale earlier assignment.
                        parameters.pop(name, None)
                    else:
                        parameters[name] = parameter
            for target in statement.targets:
                for name in _assignment_target_names(target) - literal_bindings:
                    parameters.pop(name, None)
            for name in _module_scope_mutated_names(statement.value):
                parameters.pop(name, None)
            continue

        if isinstance(statement, ast.AugAssign) and isinstance(statement.target, ast.Name):
            parameters.pop(statement.target.id, None)
            for name in _module_scope_mutated_names(statement.value):
                parameters.pop(name, None)
        elif isinstance(statement, ast.Delete):
            for target in statement.targets:
                for name in _assignment_target_names(target):
                    parameters.pop(name, None)
        else:
            for name in _module_scope_mutated_names(statement):
                parameters.pop(name, None)

    return tuple(parameters.values())


def _assignment_bindings(
    target: ast.expr,
    value: ast.expr,
) -> tuple[tuple[str, ast.expr], ...]:
    if isinstance(target, ast.Name):
        return ((target.id, value),)
    if (
        isinstance(target, (ast.Tuple, ast.List))
        and isinstance(value, (ast.Tuple, ast.List))
        and len(target.elts) == len(value.elts)
    ):
        bindings: list[tuple[str, ast.expr]] = []
        for child_target, child_value in zip(target.elts, value.elts, strict=True):
            bindings.extend(_assignment_bindings(child_target, child_value))
        return tuple(bindings)
    return ()


def _assignment_target_names(target: ast.AST) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.List, ast.Tuple)):
        return {
            name
            for child in target.elts
            for name in _assignment_target_names(child)
        }
    if isinstance(target, ast.Starred):
        return _assignment_target_names(target.value)
    return set()


def _module_scope_mutated_names(statement: ast.AST) -> set[str]:
    """Conservatively find bindings whose final value is control-flow dependent."""

    names: set[str] = set()
    pending: list[ast.AST] = [statement]
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
            # Function bodies have their own binding scope, but decorators,
            # defaults, and annotations execute while the definition is bound in
            # the enclosing module scope.  In particular, a named expression in
            # a default can replace a prior literal module binding.
            pending.extend(node.decorator_list)
            pending.extend(node.args.defaults)
            pending.extend(
                default for default in node.args.kw_defaults if default is not None
            )
            pending.extend(
                argument.annotation
                for argument in (
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                )
                if argument.annotation is not None
            )
            for argument in (node.args.vararg, node.args.kwarg):
                if argument is not None and argument.annotation is not None:
                    pending.append(argument.annotation)
            if node.returns is not None:
                pending.append(node.returns)
            for type_parameter in getattr(node, "type_params", ()):
                pending.extend(ast.iter_child_nodes(type_parameter))
            continue
        if isinstance(node, ast.ClassDef):
            names.add(node.name)
            # The class body owns a separate namespace.  Bases, keywords,
            # decorators, and generic bounds still execute in the enclosing
            # scope while the class is defined.
            pending.extend(node.decorator_list)
            pending.extend(node.bases)
            pending.extend(keyword.value for keyword in node.keywords)
            for type_parameter in getattr(node, "type_params", ()):
                pending.extend(ast.iter_child_nodes(type_parameter))
            continue
        if isinstance(node, ast.Lambda):
            # Lambda bodies bind in the lambda's local scope; defaults are
            # evaluated immediately in the enclosing scope.
            pending.extend(node.args.defaults)
            pending.extend(
                default for default in node.args.kw_defaults if default is not None
            )
            continue
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            # Comprehension iteration targets are local to the implicit
            # comprehension scope on Python 3.  Their iterables, filters, and
            # element expressions can still contain a named expression that
            # writes through to the enclosing module scope.
            pending.append(node.elt)
            for generator in node.generators:
                pending.append(generator.iter)
                pending.extend(generator.ifs)
            continue
        if isinstance(node, ast.DictComp):
            pending.extend((node.key, node.value))
            for generator in node.generators:
                pending.append(generator.iter)
                pending.extend(generator.ifs)
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    # A wildcard import can replace any prior binding; the
                    # trusted policy rejects it later, while extraction stays
                    # conservative about the names it already knows.
                    continue
                names.add(alias.asname or alias.name.split(".", 1)[0])
            continue
        if isinstance(node, ast.ExceptHandler) and node.name is not None:
            names.add(node.name)
        if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name is not None:
            names.add(node.name)
        if isinstance(node, ast.MatchMapping) and node.rest is not None:
            names.add(node.rest)
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        pending.extend(ast.iter_child_nodes(node))
    return names


def _extract_function(node: ast.FunctionDef | ast.AsyncFunctionDef) -> FunctionSignature:
    type_comment_args, type_comment_return = _function_type_comment(node.type_comment)
    parameters: list[ExtractedParameter] = []
    positional = [*node.args.posonlyargs, *node.args.args]
    defaults_start = len(positional) - len(node.args.defaults)

    for index, argument in enumerate(positional):
        default_node = (
            node.args.defaults[index - defaults_start] if index >= defaults_start else None
        )
        annotation = argument.annotation
        if annotation is None and index < len(type_comment_args):
            annotation = type_comment_args[index]
        parameter = _make_parameter(
            name=argument.arg,
            annotation=annotation,
            default_node=default_node,
            has_default=default_node is not None,
            required=default_node is None,
            parameter_kind=(
                "positional_only" if index < len(node.args.posonlyargs) else "positional_or_keyword"
            ),
            source=node.name,
            line_number=argument.lineno,
        )
        assert parameter is not None
        parameters.append(parameter)

    if node.args.vararg is not None:
        parameters.append(
            _variadic_parameter(node.args.vararg, "var_positional", node.name)
        )

    type_comment_offset = len(positional) + (node.args.vararg is not None)
    for index, (argument, default_node) in enumerate(
        zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True)
    ):
        annotation = argument.annotation
        comment_index = type_comment_offset + index
        if annotation is None and comment_index < len(type_comment_args):
            annotation = type_comment_args[comment_index]
        parameter = _make_parameter(
            name=argument.arg,
            annotation=annotation,
            default_node=default_node,
            has_default=default_node is not None,
            required=default_node is None,
            parameter_kind="keyword_only",
            source=node.name,
            line_number=argument.lineno,
        )
        assert parameter is not None
        parameters.append(parameter)

    if node.args.kwarg is not None:
        parameters.append(_variadic_parameter(node.args.kwarg, "var_keyword", node.name))

    return_annotation_node = node.returns or type_comment_return
    return FunctionSignature(
        name=node.name,
        parameters=tuple(parameters),
        return_annotation=(
            _render_expression(return_annotation_node)
            if return_annotation_node is not None
            else None
        ),
        return_kind=_infer_annotation_kind(return_annotation_node),
        is_async=isinstance(node, ast.AsyncFunctionDef),
        line_number=node.lineno,
    )


def _variadic_parameter(
    argument: ast.arg,
    parameter_kind: Literal["var_positional", "var_keyword"],
    source: str,
) -> ExtractedParameter:
    annotation = argument.annotation
    return ExtractedParameter(
        name=argument.arg,
        kind=_infer_annotation_kind(annotation),
        annotation=_render_expression(annotation) if annotation is not None else None,
        required=False,
        parameter_kind=parameter_kind,
        source=source,
        line_number=argument.lineno,
    )


def _make_parameter(
    *,
    name: str,
    annotation: ast.expr | None,
    default_node: ast.expr | None,
    has_default: bool,
    required: bool,
    parameter_kind: ParameterKind,
    source: str,
    line_number: int,
    statement_index: int = -1,
    require_literal: bool = False,
) -> ExtractedParameter | None:
    literal_ok, default = _literal_json_value(default_node) if has_default else (False, None)
    if require_literal and not literal_ok:
        return None

    annotation_kind = _infer_annotation_kind(annotation)
    kind = annotation_kind
    if kind == "unknown" and literal_ok:
        kind = _infer_value_kind(default)

    return ExtractedParameter(
        name=name,
        kind=kind,
        annotation=_render_expression(annotation) if annotation is not None else None,
        default=default if literal_ok else None,
        required=required,
        parameter_kind=parameter_kind,
        source=source,
        has_default=has_default,
        default_expression=(
            _render_expression(default_node) if has_default and not literal_ok else None
        ),
        line_number=line_number,
        statement_index=statement_index,
    )


def _literal_json_value(node: ast.expr | None) -> tuple[bool, JsonValue]:
    if node is None:
        return False, None
    try:
        budget = [MAX_LITERAL_ITEMS]
        return True, _json_value_from_ast(node, depth=0, budget=budget)
    except (TypeError, ValueError):
        return False, None


def _json_value_from_ast(node: ast.expr, *, depth: int, budget: list[int]) -> JsonValue:
    if depth > MAX_LITERAL_DEPTH:
        raise ValueError("literal nesting is too deep")
    budget[0] -= 1
    if budget[0] < 0:
        raise ValueError("literal contains too many values")

    if isinstance(node, ast.Constant):
        value = node.value
        if value is None or isinstance(value, (str, bool)):
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("non-finite floats are not JSON-safe")
            return value
        raise ValueError(f"unsupported literal type: {type(value).__name__}")
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        operand = _json_value_from_ast(node.operand, depth=depth + 1, budget=budget)
        if isinstance(operand, bool) or not isinstance(operand, (int, float)):
            raise ValueError("unary signs require a number")
        value = operand if isinstance(node.op, ast.UAdd) else -operand
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("non-finite floats are not JSON-safe")
        return value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [
            _json_value_from_ast(item, depth=depth + 1, budget=budget) for item in node.elts
        ]
    if isinstance(node, ast.Dict):
        normalized: dict[str, JsonValue] = {}
        for key_node, item_node in zip(node.keys, node.values, strict=True):
            if key_node is None:
                raise ValueError("dictionary unpacking is not a literal default")
            key = _json_value_from_ast(key_node, depth=depth + 1, budget=budget)
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            normalized[key] = _json_value_from_ast(
                item_node,
                depth=depth + 1,
                budget=budget,
            )
        return normalized
    raise ValueError(f"unsupported default expression: {type(node).__name__}")


def _infer_value_kind(value: JsonValue) -> ValueKind:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "unknown"


def _infer_annotation_kind(annotation: ast.expr | None) -> ValueKind:
    if annotation is None:
        return "unknown"
    if isinstance(annotation, ast.Constant):
        if annotation.value is None:
            return "null"
        if isinstance(annotation.value, str):
            parsed = _parse_annotation_text(annotation.value)
            return _infer_annotation_kind(parsed) if parsed is not None else "unknown"
        return "unknown"
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        return _merge_annotation_kinds(
            (_infer_annotation_kind(annotation.left), _infer_annotation_kind(annotation.right))
        )

    leaf = _annotation_leaf(annotation).casefold()
    direct_kinds: dict[str, ValueKind] = {
        "int": "integer",
        "integer": "integer",
        "float": "number",
        "number": "number",
        "real": "number",
        "decimal": "number",
        "bool": "boolean",
        "boolean": "boolean",
        "str": "string",
        "string": "string",
        "list": "array",
        "tuple": "array",
        "set": "array",
        "frozenset": "array",
        "sequence": "array",
        "iterable": "array",
        "collection": "array",
        "dict": "object",
        "mapping": "object",
        "mutablemapping": "object",
        "none": "null",
        "nonetype": "null",
        "workplane": "cadquery_shape",
        "shape": "cadquery_shape",
        "solid": "cadquery_shape",
        "compound": "cadquery_shape",
        "assembly": "cadquery_shape",
    }
    if leaf in direct_kinds:
        return direct_kinds[leaf]

    if isinstance(annotation, ast.Subscript):
        elements = _subscript_elements(annotation.slice)
        if leaf == "annotated" and elements:
            return _infer_annotation_kind(elements[0])
        if leaf == "optional" and elements:
            return _infer_annotation_kind(elements[0])
        if leaf == "union":
            return _merge_annotation_kinds(
                tuple(_infer_annotation_kind(element) for element in elements)
            )
        if leaf == "literal":
            literal_kinds: list[ValueKind] = []
            for element in elements:
                ok, value = _literal_json_value(element)
                literal_kinds.append(_infer_value_kind(value) if ok else "unknown")
            return _merge_annotation_kinds(tuple(literal_kinds))
        if leaf in {"list", "tuple", "set", "frozenset", "sequence", "iterable"}:
            return "array"
        if leaf in {"dict", "mapping", "mutablemapping"}:
            return "object"
    return "unknown"


def _merge_annotation_kinds(kinds: tuple[ValueKind, ...]) -> ValueKind:
    meaningful = {kind for kind in kinds if kind != "null"}
    if not meaningful:
        return "null" if kinds else "unknown"
    if meaningful == {"integer", "number"}:
        return "number"
    if len(meaningful) == 1:
        return next(iter(meaningful))
    return "unknown"


def _annotation_leaf(annotation: ast.expr) -> str:
    value = annotation.value if isinstance(annotation, ast.Subscript) else annotation
    if isinstance(value, ast.Name):
        return value.id
    if isinstance(value, ast.Attribute):
        return value.attr
    return ""


def _subscript_elements(slice_node: ast.expr) -> tuple[ast.expr, ...]:
    if isinstance(slice_node, ast.Tuple):
        return tuple(slice_node.elts)
    return (slice_node,)


def _parse_annotation_text(annotation: str | None) -> ast.expr | None:
    if not annotation:
        return None
    try:
        parsed = ast.parse(annotation, mode="eval")
    except (SyntaxError, ValueError):
        return None
    return parsed.body


def _function_type_comment(
    type_comment: str | None,
) -> tuple[tuple[ast.expr, ...], ast.expr | None]:
    if not type_comment:
        return (), None
    try:
        parsed = ast.parse(type_comment, mode="func_type")
    except (SyntaxError, ValueError):
        return (), None
    if not isinstance(parsed, ast.FunctionType):
        return (), None
    return tuple(parsed.argtypes), parsed.returns


def _render_expression(node: ast.expr) -> str:
    return ast.unparse(node).strip()


__all__ = [
    "AstExtractionError",
    "ExtractedParameter",
    "FunctionSignature",
    "MAX_AST_NODES",
    "MAX_SOURCE_BYTES",
    "ScriptAnalysis",
    "analyze_source",
    "extract_function_signatures",
    "extract_module_parameters_from_tree",
    "extract_parameter_schema",
]
