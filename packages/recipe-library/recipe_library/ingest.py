"""Streaming Text-to-CadQuery JSONL parsing and ingestion orchestration."""

from __future__ import annotations

import ast
import json
import os
import re
import secrets
import stat
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import BinaryIO, Literal, Protocol

from cad_runner.source_policy import SourcePolicyError, validate_source as validate_cad_source

from .ast_extract import (
    MAX_AST_NODES as EXTRACTION_MAX_AST_NODES,
    MAX_SOURCE_BYTES as EXTRACTION_MAX_SOURCE_BYTES,
    extract_module_parameters_from_tree,
)
from .database import (
    CURRENT_PRODUCTION_ATTESTATION_CONTRACT_VERSION,
    CURRENT_PRODUCTION_ATTESTATION_ID,
    DEFAULT_DATABASE_PATH,
    IngestionAttestation,
    IngestedRecipe,
    InsertResult,
    RecipeDatabase,
    _PRODUCTION_ATTESTATION_CAPABILITY,
    _canonicalize_tags,
    _validate_attestation_write,
    compute_recipe_id,
    validate_attestation_identity,
    validate_attestation_contract_version,
)
from .script_store_lock import script_store_lock


DEFAULT_CHUNK_SIZE = 500
DEFAULT_CHUNK_BYTES = 16 * 1024 * 1024
MAX_JSONL_ROW_BYTES = 512 * 1024
MAX_REPORTED_REJECTIONS = 20
MAX_REPORTED_REJECTIONS_HARD = 100
MAX_REJECTION_REASON_BYTES = 2 * 1024
MAX_JSON_VALUES = 100_000
MAX_JSON_DEPTH = 100
MAX_SOURCE_BYTES = EXTRACTION_MAX_SOURCE_BYTES
MAX_AST_NODES = EXTRACTION_MAX_AST_NODES
MAX_AST_DEPTH = 100

# Bump this identity whenever either the exact production screening contract or
# the untrusted_recipe source policy changes in a way that requires revalidation.
CURRENT_VALIDATOR_ATTESTATION = CURRENT_PRODUCTION_ATTESTATION_ID
CURRENT_VALIDATOR_CONTRACT_VERSION = (
    CURRENT_PRODUCTION_ATTESTATION_CONTRACT_VERSION
)
_DEFAULT_TEST_VALIDATOR_ATTESTATION = "test-only-validator/v1"
_DEFAULT_TEST_VALIDATOR_CONTRACT_VERSION = 1

_AST_RESOURCE_ERRORS = (MemoryError, RecursionError, OverflowError)
_AST_COMPLEXITY_SYNTAX_MARKERS = (
    "maximum recursion depth",
    "too many levels of indentation",
    "too many nested parentheses",
    "too many statically nested blocks",
)

_DESCRIPTION_FIELDS = (
    "intent_description",
    "description",
    "prompt",
    "instruction",
    "query",
    "text",
)
_SOURCE_FIELDS = (
    "source_code",
    "cadquery_code",
    "code",
    "script",
    "completion",
    "response",
    "output",
)
_RESULT_NAMES = ("result", "model", "part", "shape", "solid", "assembly")
_TAG_PATTERN = re.compile(r"[a-z][a-z0-9_-]{2,}")
_TAG_STOP_WORDS = frozenset(
    {
        "and",
        "create",
        "design",
        "for",
        "from",
        "into",
        "make",
        "that",
        "the",
        "this",
        "using",
        "with",
    }
)


class DatasetIngestionError(ValueError):
    """Base error for deterministic dataset parsing failures."""


class DatasetPathError(DatasetIngestionError):
    """Raised when the requested JSONL path cannot be read safely."""


class DatasetRowError(DatasetIngestionError):
    """Raised when one JSONL row is malformed or lacks required fields."""

    def __init__(self, line_number: int, reason: str) -> None:
        self.line_number = line_number
        self.reason = reason
        super().__init__(f"line {line_number}: {reason}")


class ScriptPersistenceError(DatasetIngestionError):
    """Raised when an accepted source cannot own its immutable script path."""


def _bounded_reason(value: object) -> str:
    text = str(value or "row rejected")
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= MAX_REJECTION_REASON_BYTES:
        return encoded.decode("utf-8")
    suffix = b"..."
    return (encoded[: MAX_REJECTION_REASON_BYTES - len(suffix)] + suffix).decode(
        "utf-8",
        errors="ignore",
    )


def _require_utf8(value: object, *, label: str, line_number: int) -> str:
    if not isinstance(value, str):
        raise DatasetRowError(line_number, f"{label} must be a string")
    if "\x00" in value:
        raise DatasetRowError(line_number, f"{label} contains a NUL byte")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise DatasetRowError(line_number, f"{label} is not valid UTF-8 text") from exc
    return value


@dataclass(frozen=True, slots=True)
class DatasetRow:
    """A normalized dataset row ready for AST analysis and execution validation."""

    line_number: int
    intent_description: str
    source_code: str
    tags: tuple[str, ...] = ()
    analysis_source_code: str | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.line_number, bool)
            or not isinstance(self.line_number, int)
            or self.line_number < 1
        ):
            raise ValueError("line_number must be a positive integer")
        _require_utf8(
            self.intent_description,
            label="description",
            line_number=self.line_number,
        )
        _require_utf8(self.source_code, label="source code", line_number=self.line_number)
        if self.analysis_source_code is not None:
            _require_utf8(
                self.analysis_source_code,
                label="analysis source code",
                line_number=self.line_number,
            )
        if not isinstance(self.tags, tuple):
            raise DatasetRowError(self.line_number, "tags must be a tuple")
        for tag in self.tags:
            _require_utf8(tag, label="tag", line_number=self.line_number)

    @property
    def id(self) -> str:
        return compute_recipe_id(self.intent_description, self.source_code)

    @property
    def extraction_source(self) -> str:
        return self.analysis_source_code or self.source_code


@dataclass(frozen=True, slots=True)
class RejectedRow:
    line_number: int
    stage: Literal["parse", "analysis", "validation"]
    reason: str
    recipe_id: str | None = None


@dataclass(frozen=True, slots=True)
class IngestionStats:
    rows_seen: int
    parsed: int
    validated: int
    rejected_parse: int
    rejected_analysis: int
    rejected_validation: int
    attempted: int
    inserted: int
    existing: int
    batches: int

    @property
    def rejected(self) -> int:
        return self.rejected_parse + self.rejected_analysis + self.rejected_validation


@dataclass(frozen=True, slots=True)
class IngestionReport:
    input_path: Path
    database_path: Path
    stats: IngestionStats
    rejections: tuple[RejectedRow, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "database_path": str(self.database_path),
            "input_path": str(self.input_path),
            "omitted_rejections": max(0, self.stats.rejected - len(self.rejections)),
            "rejections": [asdict(rejection) for rejection in self.rejections],
            "stats": {**asdict(self.stats), "rejected": self.stats.rejected},
        }


class ValidationResultLike(Protocol):
    accepted: bool
    status: str
    error: str | None
    error_type: str | None


class ValidatorLike(Protocol):
    def validate(
        self,
        source_code: str,
        parameters: Mapping[str, object] | None = None,
        candidate_id: str | None = None,
    ) -> ValidationResultLike: ...


class DatabaseLike(Protocol):
    path: Path

    def initialize(self) -> None: ...

    def get_many(
        self, recipe_ids: Iterable[str]
    ) -> tuple[IngestedRecipe | None, ...]: ...

    def get_attestation_records(
        self, recipe_ids: Iterable[str]
    ) -> tuple[IngestionAttestation | None, ...]: ...

    def insert_many(
        self,
        recipes: Iterable[IngestedRecipe],
        *,
        attestation_id: str | None = None,
        attestation_contract_version: int | None = None,
        _production_attestation_capability: object | None = None,
    ) -> InsertResult: ...


ParameterExtractor = Callable[[str], dict[str, object]]


@dataclass(slots=True)
class _MutableStats:
    rows_seen: int = 0
    parsed: int = 0
    validated: int = 0
    rejected_parse: int = 0
    rejected_analysis: int = 0
    rejected_validation: int = 0
    attempted: int = 0
    inserted: int = 0
    existing: int = 0
    batches: int = 0

    def freeze(self) -> IngestionStats:
        return IngestionStats(**asdict(self))


@dataclass(slots=True)
class _ReportCollector:
    limit: int
    rejections: list[RejectedRow] = field(default_factory=list)

    def add(self, rejection: RejectedRow) -> None:
        if len(self.rejections) < self.limit:
            self.rejections.append(
                replace(rejection, reason=_bounded_reason(rejection.reason))
            )


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key {key!r}")
        value[key] = item
    return value


def _validate_json_text(value: object, line_number: int) -> None:
    """Reject malformed text anywhere in one bounded decoded JSON value."""

    child_stack: list[
        tuple[str, int, Iterator[tuple[str | int, object]], bool]
    ] = []
    current: tuple[str, object, int] | None = ("row", value, 1)
    visited = 0
    while current is not None:
        path, item, depth = current
        visited += 1
        if visited > MAX_JSON_VALUES:
            raise DatasetRowError(
                line_number,
                f"row exceeds {MAX_JSON_VALUES} nested JSON values",
            )
        if depth > MAX_JSON_DEPTH:
            raise DatasetRowError(
                line_number,
                f"row exceeds {MAX_JSON_DEPTH} nested JSON depth",
            )
        if isinstance(item, str):
            _require_utf8(item, label=path, line_number=line_number)
        elif isinstance(item, dict):
            child_stack.append((path, depth, iter(item.items()), True))
        elif isinstance(item, list):
            child_stack.append((path, depth, iter(enumerate(item)), False))

        current = None
        while child_stack:
            parent_path, parent_depth, children, is_object = child_stack[-1]
            try:
                locator, child = next(children)
            except StopIteration:
                child_stack.pop()
                continue
            if visited >= MAX_JSON_VALUES:
                raise DatasetRowError(
                    line_number,
                    f"row exceeds {MAX_JSON_VALUES} nested JSON values",
                )
            if is_object:
                key = _require_utf8(
                    locator,
                    label=f"{parent_path} key",
                    line_number=line_number,
                )
                child_path = f"{parent_path}.{key}"
            else:
                child_path = f"{parent_path}[{locator}]"
            current = (child_path, child, parent_depth + 1)
            break


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-standard JSON constant {value}")


def _pick_text_field(
    row: Mapping[str, object],
    fields: Sequence[str],
    *,
    label: str,
    line_number: int,
) -> str:
    matches = [(field_name, row[field_name]) for field_name in fields if field_name in row]
    if not matches:
        raise DatasetRowError(line_number, f"missing {label} field")
    values: list[str] = []
    for field_name, value in matches:
        if not isinstance(value, str):
            raise DatasetRowError(line_number, f"{field_name} must be a string")
        normalized = value.strip()
        if not normalized:
            raise DatasetRowError(line_number, f"{field_name} must not be blank")
        values.append(normalized)
    if len(set(values)) != 1:
        names = ", ".join(field_name for field_name, _ in matches)
        raise DatasetRowError(line_number, f"ambiguous {label} fields: {names}")
    return values[0]


def _conversation_fields(
    row: Mapping[str, object], line_number: int
) -> tuple[str, str] | None:
    messages = row.get("messages")
    if messages is None:
        return None
    if not isinstance(messages, list):
        raise DatasetRowError(line_number, "messages must be a JSON array")
    pending_user: str | None = None
    completed_pair: tuple[str, str] | None = None
    for message in messages:
        if not isinstance(message, Mapping):
            raise DatasetRowError(line_number, "each message must be a JSON object")
        role = message.get("role")
        content = message.get("content")
        if role not in {"system", "user", "assistant"} or not isinstance(content, str):
            raise DatasetRowError(line_number, "messages require string role/content fields")
        normalized = content.strip()
        if not normalized or role == "system":
            continue
        if role == "user":
            # A later user turn supersedes an unanswered earlier one, so the
            # nearest user is paired with the next assistant response.
            pending_user = normalized
            continue
        if pending_user is None:
            raise DatasetRowError(
                line_number,
                "assistant content has no pending user message",
            )
        completed_pair = (pending_user, normalized)
        pending_user = None
    if pending_user is not None:
        raise DatasetRowError(line_number, "messages end with an unmatched user message")
    if completed_pair is None:
        raise DatasetRowError(line_number, "messages require a completed user/assistant pair")
    return completed_pair


def _strip_code_fence(source_code: str, line_number: int) -> str:
    source = source_code.strip()
    if not source.startswith("```"):
        return source
    lines = source.splitlines()
    if len(lines) < 3 or lines[-1].strip() != "```":
        raise DatasetRowError(line_number, "unterminated Markdown code fence")
    opening = lines[0].strip().casefold()
    if opening not in {"```", "```py", "```python", "```cadquery"}:
        raise DatasetRowError(line_number, "unsupported Markdown code fence language")
    unwrapped = "\n".join(lines[1:-1]).strip()
    if not unwrapped:
        raise DatasetRowError(line_number, "source code fence is empty")
    return unwrapped


def _assigned_result_name(tree: ast.Module, line_number: int) -> str | None:
    assigned: set[str] = set()
    for statement in tree.body:
        targets: tuple[ast.expr, ...]
        if isinstance(statement, ast.Assign):
            targets = tuple(statement.targets)
        elif isinstance(statement, ast.AnnAssign):
            targets = (statement.target,)
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                assigned.add(target.id)
    candidates = tuple(name for name in _RESULT_NAMES if name in assigned)
    if len(candidates) > 1:
        raise DatasetRowError(
            line_number,
            "source ambiguously assigns multiple result variables: "
            + ", ".join(candidates),
        )
    return candidates[0] if candidates else None


def _validate_ast_limits(tree: ast.AST, line_number: int) -> None:
    """Bound normalization work without recursively traversing an untrusted AST."""

    nodes_seen = 0
    pending: list[tuple[ast.AST, int]] = [(tree, 1)]
    while pending:
        node, depth = pending.pop()
        nodes_seen += 1
        if nodes_seen > MAX_AST_NODES:
            raise DatasetRowError(
                line_number,
                f"source AST exceeds maximum node count ({MAX_AST_NODES})",
            )
        if depth > MAX_AST_DEPTH:
            raise DatasetRowError(
                line_number,
                f"source AST exceeds maximum depth ({MAX_AST_DEPTH})",
            )
        pending.extend((child, depth + 1) for child in ast.iter_child_nodes(node))


def _canonical_build(function: ast.FunctionDef) -> bool:
    arguments = function.args
    return (
        not arguments.posonlyargs
        and len(arguments.args) == 1
        and arguments.args[0].arg == "params"
        and arguments.vararg is None
        and not arguments.kwonlyargs
        and arguments.kwarg is None
    )


def _canonical_arguments(parameter_name: str = "params") -> ast.arguments:
    return ast.arguments(
        posonlyargs=[],
        args=[ast.arg(arg=parameter_name)],
        vararg=None,
        kwonlyargs=[],
        kw_defaults=[],
        kwarg=None,
        defaults=[],
    )


def _render_policy_module(
    imports: Sequence[ast.stmt],
    build: ast.FunctionDef,
    line_number: int,
) -> str:
    module = ast.Module(body=[*imports, build], type_ignores=[])
    try:
        _validate_ast_limits(module, line_number)
        ast.fix_missing_locations(module)
        normalized = ast.unparse(module).rstrip() + "\n"
        normalized_size = len(normalized.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise DatasetRowError(
            line_number,
            "normalized source code is not valid UTF-8 text",
        ) from exc
    except (MemoryError, RecursionError, OverflowError, ValueError) as exc:
        raise DatasetRowError(
            line_number,
            "source AST rendering exceeded resource limits",
        ) from exc
    if normalized_size > MAX_SOURCE_BYTES:
        raise DatasetRowError(
            line_number,
            f"normalized source code exceeds {MAX_SOURCE_BYTES} encoded bytes",
        )
    try:
        validate_cad_source(normalized, policy="trusted_codegen")
    except SourcePolicyError as exc:
        raise DatasetRowError(
            line_number,
            f"normalized source violates trusted_codegen policy ({exc.code}): {exc}",
        ) from exc
    return normalized


def _validated_default(default: ast.expr, name: str, line_number: int) -> ast.expr:
    try:
        value = ast.literal_eval(default)
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise DatasetRowError(
            line_number,
            f"build parameter {name!r} requires a finite JSON-literal default",
        ) from exc
    return default


def _parameter_initializers(
    function: ast.FunctionDef,
    line_number: int,
    runtime_parameter_name: str,
) -> list[ast.Assign]:
    arguments = function.args
    if arguments.vararg is not None or arguments.kwarg is not None:
        raise DatasetRowError(
            line_number,
            "build must not use *args or **kwargs parameters",
        )
    positional = (*arguments.posonlyargs, *arguments.args)
    positional_defaults: list[ast.expr | None] = [None] * (
        len(positional) - len(arguments.defaults)
    ) + list(arguments.defaults)
    parameter_defaults = [
        *zip(positional, positional_defaults, strict=True),
        *zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True),
    ]
    required = tuple(argument.arg for argument, default in parameter_defaults if default is None)
    if required:
        raise DatasetRowError(
            line_number,
            "non-canonical build has required parameters without dataset defaults: "
            + ", ".join(required),
        )
    if any(argument.arg == "params" for argument, _ in parameter_defaults):
        raise DatasetRowError(
            line_number,
            "non-canonical build cannot use params as a dataset parameter",
        )
    initializers: list[ast.Assign] = []
    for argument, default in parameter_defaults:
        assert default is not None
        default = _validated_default(default, argument.arg, line_number)
        initializers.append(
            ast.Assign(
                targets=[ast.Name(id=argument.arg, ctx=ast.Store())],
                value=ast.Call(
                    func=ast.Attribute(
                        value=ast.Name(id=runtime_parameter_name, ctx=ast.Load()),
                        attr="get",
                        ctx=ast.Load(),
                    ),
                    args=[ast.Constant(value=argument.arg), default],
                    keywords=[],
                ),
            )
        )
    return initializers


def _bound_identifiers(tree: ast.Module) -> set[str]:
    """Collect source identifiers so generated closure names cannot capture them."""

    identifiers: set[str] = {"build", "params"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            identifiers.add(node.id)
        elif isinstance(node, ast.arg):
            identifiers.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            identifiers.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            identifiers.update(node.names)
        elif isinstance(node, ast.alias):
            if node.asname is not None:
                identifiers.add(node.asname)
            elif node.name != "*":
                identifiers.add(node.name.split(".", 1)[0])
        elif isinstance(node, ast.ExceptHandler) and node.name is not None:
            identifiers.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name is not None:
            identifiers.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest is not None:
            identifiers.add(node.rest)
    return identifiers


def _fresh_identifier(base: str, identifiers: set[str]) -> str:
    candidate = base
    suffix = 0
    while candidate in identifiers:
        suffix += 1
        candidate = f"{base}_{suffix}"
    identifiers.add(candidate)
    return candidate


def _reject_irreducible_global_scope(tree: ast.Module, line_number: int) -> None:
    global_names = sorted(
        {name for node in ast.walk(tree) if isinstance(node, ast.Global) for name in node.names}
    )
    if global_names:
        raise DatasetRowError(
            line_number,
            "source uses global scope mutation that cannot be preserved: "
            + ", ".join(global_names),
        )


def _build_parameter_names(function: ast.FunctionDef | None) -> frozenset[str]:
    if function is None:
        return frozenset()
    arguments = function.args
    return frozenset(
        argument.arg
        for argument in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        )
    )


def _module_overrides(
    tree: ast.Module,
    *,
    build_parameter_names: frozenset[str],
    runtime_parameter_name: str,
) -> dict[int, tuple[ast.Assign, ...]]:
    """Create overrides only for extraction's final effective literal bindings."""

    by_statement: dict[int, list[ast.Assign]] = {}
    for parameter in extract_module_parameters_from_tree(tree):
        if (
            not parameter.has_default
            or parameter.statement_index < 0
            or parameter.name in build_parameter_names
        ):
            continue
        by_statement.setdefault(parameter.statement_index, []).append(
            ast.Assign(
                targets=[ast.Name(id=parameter.name, ctx=ast.Store())],
                value=ast.Call(
                    func=ast.Attribute(
                        value=ast.Name(id=runtime_parameter_name, ctx=ast.Load()),
                        attr="get",
                        ctx=ast.Load(),
                    ),
                    args=[
                        ast.Constant(value=parameter.name),
                        ast.Name(id=parameter.name, ctx=ast.Load()),
                    ],
                    keywords=[],
                ),
            )
        )
    return {index: tuple(assignments) for index, assignments in by_statement.items()}


def _normalize_existing_build(
    function: ast.FunctionDef,
    line_number: int,
    runtime_parameter_name: str,
) -> None:
    if function.decorator_list or getattr(function, "type_params", ()):
        raise DatasetRowError(line_number, "build decorators and type parameters are unsupported")
    original_body = list(function.body)
    canonical = _canonical_build(function)
    initializers = (
        []
        if canonical
        else _parameter_initializers(function, line_number, runtime_parameter_name)
    )
    function.args = _canonical_arguments(
        "params" if canonical else runtime_parameter_name
    )
    function.decorator_list = []
    function.returns = None
    function.type_comment = None
    function.body = [*initializers, *original_body]


def _normalize_module(
    tree: ast.Module,
    *,
    function: ast.FunctionDef | None,
    result_name: str | None,
    line_number: int,
) -> str:
    _reject_irreducible_global_scope(tree, line_number)
    identifiers = _bound_identifiers(tree)
    entry_name = _fresh_identifier("_dataset_entry", identifiers)
    runtime_parameter_name = _fresh_identifier("_dataset_params", identifiers)
    build_parameter_names = _build_parameter_names(function)
    overrides = _module_overrides(
        tree,
        build_parameter_names=build_parameter_names,
        runtime_parameter_name=runtime_parameter_name,
    )

    if function is not None:
        _normalize_existing_build(function, line_number, runtime_parameter_name)

    imports: list[ast.stmt] = []
    entry_body: list[ast.stmt] = []
    for statement_index, statement in enumerate(tree.body):
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            imports.append(statement)
            continue
        entry_body.append(statement)
        entry_body.extend(overrides.get(statement_index, ()))

    if function is not None:
        entry_result = ast.Call(
            func=ast.Name(id=function.name, ctx=ast.Load()),
            args=[ast.Name(id=runtime_parameter_name, ctx=ast.Load())],
            keywords=[],
        )
    else:
        assert result_name is not None
        entry_result = ast.Name(id=result_name, ctx=ast.Load())
    entry_body.append(ast.Return(value=entry_result))

    entry = ast.FunctionDef(
        name=entry_name,
        args=_canonical_arguments(runtime_parameter_name),
        body=entry_body,
        decorator_list=[],
        returns=None,
        type_comment=None,
    )
    build = ast.FunctionDef(
        name="build",
        args=_canonical_arguments(),
        body=[
            entry,
            ast.Return(
                value=ast.Call(
                    func=ast.Name(id=entry_name, ctx=ast.Load()),
                    args=[ast.Name(id="params", ctx=ast.Load())],
                    keywords=[],
                )
            ),
        ],
        decorator_list=[],
        returns=None,
        type_comment=None,
    )
    return _render_policy_module(imports, build, line_number)


def normalize_source_code(source_code: str, line_number: int) -> str:
    """Produce the narrow top-level ``build(params)`` contract expected by cad-runner."""

    source = _strip_code_fence(source_code, line_number)
    _require_utf8(source, label="source code", line_number=line_number)
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise DatasetRowError(
            line_number,
            f"source code exceeds {MAX_SOURCE_BYTES} encoded bytes",
        )
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        if any(marker in exc.msg.casefold() for marker in _AST_COMPLEXITY_SYNTAX_MARKERS):
            raise DatasetRowError(
                line_number,
                "source AST exceeds parser nesting limits",
            ) from exc
        # AST extraction owns stable syntax diagnostics; preserve the source for that stage.
        return source
    except (MemoryError, RecursionError, OverflowError, ValueError) as exc:
        raise DatasetRowError(
            line_number,
            "source AST parsing exceeded resource limits",
        ) from exc
    try:
        _validate_ast_limits(tree, line_number)
        try:
            # Wrapping module statements in the generated entry function must
            # not turn invalid module code (for example, a top-level ``return``
            # or an unbound ``nonlocal``) into executable code with different
            # semantics.  Compilation performs Python's scope checks without
            # executing any dataset-controlled statements.
            compile(tree, "<text-to-cadquery-row>", "exec", dont_inherit=True)
        except SyntaxError as exc:
            raise DatasetRowError(
                line_number,
                f"source does not compile: {exc.msg}",
            ) from exc
        build_functions = tuple(
            statement
            for statement in tree.body
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef))
            and statement.name == "build"
        )
        if len(build_functions) > 1:
            raise DatasetRowError(line_number, "source defines build more than once")
        if build_functions:
            function = build_functions[0]
            if isinstance(function, ast.AsyncFunctionDef):
                raise DatasetRowError(line_number, "build must be a synchronous function")
            return _normalize_module(
                tree,
                function=function,
                result_name=None,
                line_number=line_number,
            )
        result_name = _assigned_result_name(tree, line_number)
        if result_name is None:
            raise DatasetRowError(
                line_number,
                "source must define build(params) or assign one of: "
                + ", ".join(_RESULT_NAMES),
            )
        return _normalize_module(
            tree,
            function=None,
            result_name=result_name,
            line_number=line_number,
        )
    except _AST_RESOURCE_ERRORS as exc:
        raise DatasetRowError(
            line_number,
            "source AST normalization exceeded resource limits",
        ) from exc


def _parse_tags(value: object, line_number: int) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        raw = value.split(",")
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        raw = value
    else:
        raise DatasetRowError(line_number, "tags must be a string or string array")
    normalized: set[str] = set()
    for item in raw:
        cleaned = item.strip().casefold()
        if not cleaned:
            continue
        _require_utf8(cleaned, label="tag", line_number=line_number)
        normalized.add(cleaned)
    return tuple(sorted(normalized))


def extract_tags(description: str, *, limit: int = 12) -> tuple[str, ...]:
    """Extract small deterministic search tags when the source row supplies none."""

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("tag limit must be a positive integer")
    tags: list[str] = []
    for match in _TAG_PATTERN.finditer(description.casefold()):
        token = match.group(0)
        if token in _TAG_STOP_WORDS or token in tags:
            continue
        tags.append(token)
        if len(tags) == limit:
            break
    return tuple(tags)


def parse_dataset_row(row: object, line_number: int) -> DatasetRow:
    if isinstance(line_number, bool) or not isinstance(line_number, int) or line_number < 1:
        raise ValueError("line_number must be a positive integer")
    if not isinstance(row, Mapping):
        raise DatasetRowError(line_number, "row must be a JSON object")
    conversation = _conversation_fields(row, line_number)
    if conversation is None:
        description = _pick_text_field(
            row,
            _DESCRIPTION_FIELDS,
            label="description",
            line_number=line_number,
        )
        source = _pick_text_field(
            row,
            _SOURCE_FIELDS,
            label="source code",
            line_number=line_number,
        )
    else:
        if any(field in row for field in (*_DESCRIPTION_FIELDS, *_SOURCE_FIELDS)):
            raise DatasetRowError(line_number, "messages cannot be mixed with direct text fields")
        description, source = conversation
    _require_utf8(description, label="description", line_number=line_number)
    tags = _parse_tags(row.get("tags"), line_number) or extract_tags(description)
    analysis_source = _strip_code_fence(source, line_number)
    _require_utf8(analysis_source, label="source code", line_number=line_number)
    return DatasetRow(
        line_number=line_number,
        intent_description=description,
        source_code=normalize_source_code(analysis_source, line_number),
        tags=tags,
        analysis_source_code=analysis_source,
    )


def _decode_json_line(payload: bytes, line_number: int) -> object:
    if len(payload) > MAX_JSONL_ROW_BYTES:
        raise DatasetRowError(
            line_number,
            f"row exceeds {MAX_JSONL_ROW_BYTES} encoded bytes",
        )
    try:
        text = payload.decode("utf-8-sig" if line_number == 1 else "utf-8")
    except UnicodeDecodeError as exc:
        raise DatasetRowError(line_number, "row is not valid UTF-8") from exc
    try:
        decoded = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
        _validate_json_text(decoded, line_number)
        return decoded
    except DatasetRowError:
        raise
    except (MemoryError, RecursionError) as exc:
        raise DatasetRowError(
            line_number,
            "invalid JSON: decoding exceeded resource limits",
        ) from exc
    except (json.JSONDecodeError, ValueError) as exc:
        raise DatasetRowError(line_number, f"invalid JSON: {exc}") from exc


def _iter_bounded_physical_lines(stream: BinaryIO) -> Iterator[tuple[int, bytes, bool]]:
    """Read physical lines without ever retaining more than MAX+1 bytes."""

    line_number = 0
    while True:
        payload = stream.readline(MAX_JSONL_ROW_BYTES + 1)
        if not payload:
            return
        line_number += 1
        overlong = len(payload) > MAX_JSONL_ROW_BYTES
        terminated = payload.endswith(b"\n")
        if overlong or not terminated:
            while not terminated:
                remainder = stream.readline(MAX_JSONL_ROW_BYTES + 1)
                if not remainder:
                    break
                terminated = remainder.endswith(b"\n")
                if not overlong:
                    payload += remainder
                    overlong = len(payload) > MAX_JSONL_ROW_BYTES
            if overlong:
                yield line_number, b"", True
                continue
        yield line_number, payload, False


def iter_dataset_events(path: str | Path) -> Iterator[DatasetRow | RejectedRow]:
    """Stream normalized rows and parse rejections without retaining the dataset."""

    dataset_path = Path(path)
    if not dataset_path.exists():
        raise DatasetPathError(f"dataset does not exist: {dataset_path}")
    if not dataset_path.is_file():
        raise DatasetPathError(f"dataset is not a regular file: {dataset_path}")
    try:
        with dataset_path.open("rb") as stream:
            for line_number, payload, overlong in _iter_bounded_physical_lines(stream):
                if overlong:
                    yield RejectedRow(
                        line_number=line_number,
                        stage="parse",
                        reason=f"row exceeds {MAX_JSONL_ROW_BYTES} encoded bytes",
                    )
                    continue
                if not payload.strip():
                    continue
                try:
                    row = _decode_json_line(payload, line_number)
                    yield parse_dataset_row(row, line_number)
                except DatasetRowError as exc:
                    yield RejectedRow(
                        line_number=line_number,
                        stage="parse",
                        reason=exc.reason,
                    )
    except OSError as exc:
        raise DatasetPathError(f"cannot read dataset {dataset_path}: {exc}") from exc


def iter_dataset_rows(path: str | Path) -> Iterator[DatasetRow]:
    """Strict parser view that raises at the first rejected JSONL row."""

    for event in iter_dataset_events(path):
        if isinstance(event, RejectedRow):
            raise DatasetRowError(event.line_number, event.reason)
        yield event


def chunked(rows: Iterable[DatasetRow], chunk_size: int) -> Iterator[tuple[DatasetRow, ...]]:
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size < 1:
        raise ValueError("chunk_size must be a positive integer")
    chunk: list[DatasetRow] = []
    for row in rows:
        chunk.append(row)
        if len(chunk) == chunk_size:
            yield tuple(chunk)
            chunk.clear()
    if chunk:
        yield tuple(chunk)


def _validation_reason(result: ValidationResultLike) -> str:
    for value in (result.error_type, result.error, result.status):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "validator rejected candidate"


def _script_directory(database: DatabaseLike) -> Path:
    return Path(database.path).parent / "scripts"


def _inode_identity(metadata: os.stat_result) -> tuple[int, int]:
    return metadata.st_dev, metadata.st_ino


def _stable_file_metadata(metadata: os.stat_result) -> tuple[int, ...]:
    """Metadata that must remain stable across one immutable-file read."""

    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _require_owned_regular_file(metadata: os.stat_result, path: Path) -> None:
    if not stat.S_ISREG(metadata.st_mode):
        raise ScriptPersistenceError(f"script path must be a regular file: {path}")
    if metadata.st_nlink != 1:
        raise ScriptPersistenceError(
            f"script path must have exactly one hard link: {path}"
        )


def _relative_stat(directory_fd: int, name: str, path: Path) -> os.stat_result:
    try:
        return os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except OSError as exc:
        raise ScriptPersistenceError(f"cannot inspect script path {path}: {exc}") from exc


def _verify_directory_identity(
    scripts_dir: Path,
    directory_fd: int,
    opened_metadata: os.stat_result,
) -> None:
    try:
        descriptor_metadata = os.fstat(directory_fd)
        path_metadata = os.stat(scripts_dir, follow_symlinks=False)
    except OSError as exc:
        raise ScriptPersistenceError(
            f"cannot verify scripts directory {scripts_dir}: {exc}"
        ) from exc
    if not stat.S_ISDIR(descriptor_metadata.st_mode) or not stat.S_ISDIR(
        path_metadata.st_mode
    ):
        raise ScriptPersistenceError(
            f"scripts path must remain a directory: {scripts_dir}"
        )
    expected = _inode_identity(opened_metadata)
    if (
        _inode_identity(descriptor_metadata) != expected
        or _inode_identity(path_metadata) != expected
    ):
        raise ScriptPersistenceError(
            f"scripts directory was replaced while persisting: {scripts_dir}"
        )


def _read_existing_script(
    directory_fd: int,
    name: str,
    path: Path,
    *,
    maximum_bytes: int,
) -> bytes | None:
    flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NONBLOCK"):
        # Inspect the opened descriptor before trusting its type; opening a
        # hostile FIFO read-only must not block ingestion waiting for a writer.
        flags |= os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(name, flags, dir_fd=directory_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ScriptPersistenceError(f"cannot open script path {path}: {exc}") from exc
    try:
        before = os.fstat(descriptor)
        _require_owned_regular_file(before, path)
        named_before = _relative_stat(directory_fd, name, path)
        _require_owned_regular_file(named_before, path)
        if _inode_identity(named_before) != _inode_identity(before):
            raise ScriptPersistenceError(
                f"script path changed while it was opened: {path}"
            )

        # Read no more than one byte beyond the expected immutable payload.  A
        # malicious sparse or concurrently replaced file cannot force an
        # unbounded allocation here.
        remaining = maximum_bytes + 1
        chunks: list[bytes] = []
        while remaining:
            chunk = os.read(descriptor, min(64 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)

        after = os.fstat(descriptor)
        named_after = _relative_stat(directory_fd, name, path)
        if _stable_file_metadata(after) != _stable_file_metadata(before):
            raise ScriptPersistenceError(
                f"script file changed while it was being read: {path}"
            )
        _require_owned_regular_file(after, path)
        _require_owned_regular_file(named_after, path)
        if _inode_identity(named_after) != _inode_identity(after):
            raise ScriptPersistenceError(
                f"script path changed while it was being read: {path}"
            )
        payload = b"".join(chunks)
        if after.st_size != len(payload):
            raise ScriptPersistenceError(
                f"script path exceeds the bounded expected size: {path}"
            )
        return payload
    except OSError as exc:
        raise ScriptPersistenceError(f"cannot read script path {path}: {exc}") from exc
    finally:
        os.close(descriptor)


def _unlink_owned_temporary(
    directory_fd: int,
    temporary_name: str,
    temporary_fd: int,
    temporary_path: Path,
) -> None:
    named = _relative_stat(directory_fd, temporary_name, temporary_path)
    opened = os.fstat(temporary_fd)
    if _inode_identity(named) != _inode_identity(opened):
        raise ScriptPersistenceError(
            f"temporary script path changed before cleanup: {temporary_path}"
        )
    try:
        os.unlink(temporary_name, dir_fd=directory_fd)
    except OSError as exc:
        raise ScriptPersistenceError(
            f"cannot remove temporary script {temporary_path}: {exc}"
        ) from exc


def _persist_script(scripts_dir: Path, recipe: IngestedRecipe) -> tuple[Path, bool]:
    if scripts_dir.exists() and scripts_dir.is_symlink():
        raise ScriptPersistenceError(f"scripts directory must not be a symlink: {scripts_dir}")
    try:
        scripts_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ScriptPersistenceError(f"cannot create scripts directory {scripts_dir}: {exc}") from exc
    if not scripts_dir.is_dir():
        raise ScriptPersistenceError(f"scripts path must be a directory: {scripts_dir}")
    target = scripts_dir / f"recipe_{recipe.id}.py"
    target_name = target.name
    payload = recipe.source_code.encode("utf-8")
    directory_flags = os.O_RDONLY
    if hasattr(os, "O_CLOEXEC"):
        directory_flags |= os.O_CLOEXEC
    if hasattr(os, "O_DIRECTORY"):
        directory_flags |= os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        directory_flags |= os.O_NOFOLLOW

    directory_fd = -1
    temporary_fd = -1
    temporary_name: str | None = None
    try:
        directory_fd = os.open(scripts_dir, directory_flags)
        directory_metadata = os.fstat(directory_fd)
        _verify_directory_identity(scripts_dir, directory_fd, directory_metadata)

        existing = _read_existing_script(
            directory_fd,
            target_name,
            target,
            maximum_bytes=len(payload),
        )
        if existing is not None:
            if existing != payload:
                raise ScriptPersistenceError(
                    f"script hash path already contains different bytes: {target}"
                )
            _verify_directory_identity(scripts_dir, directory_fd, directory_metadata)
            return target, False

        temporary_name = f".{target.name}.{secrets.token_hex(8)}.tmp"
        temporary = scripts_dir / temporary_name
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        temporary_fd = os.open(
            temporary_name,
            flags,
            0o600,
            dir_fd=directory_fd,
        )
        view = memoryview(payload)
        written = 0
        while written < len(payload):
            count = os.write(temporary_fd, view[written:])
            if count < 1:
                raise OSError("zero-byte write while persisting script")
            written += count
        os.fsync(temporary_fd)

        temporary_metadata = os.fstat(temporary_fd)
        _require_owned_regular_file(temporary_metadata, temporary)
        named_temporary = _relative_stat(directory_fd, temporary_name, temporary)
        _require_owned_regular_file(named_temporary, temporary)
        if (
            _inode_identity(named_temporary) != _inode_identity(temporary_metadata)
            or temporary_metadata.st_size != len(payload)
        ):
            raise ScriptPersistenceError(
                f"temporary script changed before publication: {temporary}"
            )

        try:
            os.link(
                temporary_name,
                target_name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
            created = True
        except FileExistsError:
            _unlink_owned_temporary(
                directory_fd,
                temporary_name,
                temporary_fd,
                temporary,
            )
            temporary_name = None
            os.fsync(directory_fd)
            existing = _read_existing_script(
                directory_fd,
                target_name,
                target,
                maximum_bytes=len(payload),
            )
            if existing != payload:
                raise ScriptPersistenceError(
                    f"script hash path was concurrently populated with different bytes: {target}"
                )
            created = False

        if created:
            published = _relative_stat(directory_fd, target_name, target)
            named_temporary = _relative_stat(
                directory_fd,
                temporary_name,
                temporary,
            )
            opened_temporary = os.fstat(temporary_fd)
            published_identity = _inode_identity(published)
            if (
                published_identity != _inode_identity(named_temporary)
                or published_identity != _inode_identity(opened_temporary)
                or not stat.S_ISREG(published.st_mode)
                or published.st_nlink != 2
                or named_temporary.st_nlink != 2
                or opened_temporary.st_nlink != 2
                or published.st_size != len(payload)
            ):
                raise ScriptPersistenceError(
                    f"temporary script was not published atomically: {target}"
                )
            _unlink_owned_temporary(
                directory_fd,
                temporary_name,
                temporary_fd,
                temporary,
            )
            temporary_name = None
            os.fsync(directory_fd)
            published_payload = _read_existing_script(
                directory_fd,
                target_name,
                target,
                maximum_bytes=len(payload),
            )
            if published_payload != payload:
                raise ScriptPersistenceError(
                    f"published script does not contain expected bytes: {target}"
                )

        _verify_directory_identity(scripts_dir, directory_fd, directory_metadata)
        return target, created
    except ScriptPersistenceError:
        raise
    except OSError as exc:
        raise ScriptPersistenceError(f"cannot persist script {target}: {exc}") from exc
    finally:
        if temporary_name is not None and directory_fd >= 0 and temporary_fd >= 0:
            try:
                _unlink_owned_temporary(
                    directory_fd,
                    temporary_name,
                    temporary_fd,
                    scripts_dir / temporary_name,
                )
                os.fsync(directory_fd)
            except (OSError, ScriptPersistenceError):
                pass
        if temporary_fd >= 0:
            os.close(temporary_fd)
        if directory_fd >= 0:
            os.close(directory_fd)


def _persist_batch(
    database: DatabaseLike,
    candidates: Sequence[IngestedRecipe],
    *,
    attestation_id: str,
    attestation_contract_version: int,
    production_attestation_capability: object | None,
) -> InsertResult:
    with script_store_lock(database.path, required=False):
        unique_candidates = {candidate.id: candidate for candidate in candidates}
        for candidate in unique_candidates.values():
            _persist_script(_script_directory(database), candidate)
        # Hash-addressed orphans are safe to prune later. Never unlink here: another
        # process may have inserted the same recipe after observing the immutable file.
        return database.insert_many(
            candidates,
            attestation_id=attestation_id,
            attestation_contract_version=attestation_contract_version,
            _production_attestation_capability=production_attestation_capability,
        )


def _process_chunk(
    rows: Sequence[DatasetRow],
    *,
    database: DatabaseLike,
    validator: ValidatorLike,
    attestation_id: str,
    attestation_contract_version: int,
    production_attestation_capability: object | None,
    parameter_extractor: ParameterExtractor,
    stats: _MutableStats,
    collector: _ReportCollector,
) -> None:
    candidates: list[IngestedRecipe] = []
    current_scripts: dict[str, IngestedRecipe] = {}
    grouped: dict[str, list[DatasetRow]] = {}
    for row in rows:
        grouped.setdefault(row.id, []).append(row)
    recipe_ids = tuple(grouped)
    stored_records = database.get_many(recipe_ids)
    stored_attestations = database.get_attestation_records(recipe_ids)

    for recipe_id, stored, stored_attestation in zip(
        recipe_ids,
        stored_records,
        stored_attestations,
        strict=True,
    ):
        group = grouped[recipe_id]
        representative = group[0]
        group_tags = _canonicalize_tags(
            *(",".join(row.tags) for row in group)
        )
        merged_tags = (
            group_tags
            if stored is None
            else _canonicalize_tags(stored.tags, group_tags)
        )
        if (
            stored is not None
            and stored_attestation
            == IngestionAttestation(
                attestation_id=attestation_id,
                contract_version=attestation_contract_version,
            )
        ):
            if merged_tags == stored.tags:
                current_scripts[recipe_id] = stored
                stats.attempted += len(group)
                stats.existing += len(group)
            else:
                # The database remains the transactional union authority.  A
                # tag-only resume needs no AST extraction or CadQuery run, but
                # still flows through insert_many so a concurrent writer's
                # disjoint tags cannot be overwritten by this stale pre-read.
                candidate = replace(stored, tags=merged_tags)
                candidates.extend(candidate for _ in group)
            continue
        if stored is None:
            try:
                extracted = parameter_extractor(representative.extraction_source)
                if not isinstance(extracted, dict):
                    raise TypeError("parameter extractor must return a JSON object")
                parameter_schema = dict(extracted)
                # ``params`` is cad-runner's framework context, not a recipe input.
                parameter_schema.pop("params", None)
            except Exception as exc:
                stats.rejected_analysis += len(group)
                for row in group:
                    collector.add(
                        RejectedRow(
                            line_number=row.line_number,
                            stage="analysis",
                            reason=f"{type(exc).__name__}: {exc}",
                            recipe_id=recipe_id,
                        )
                    )
                continue
            validation_source = representative.source_code
        else:
            parameter_schema = stored.parameter_schema
            validation_source = stored.source_code
        try:
            result = validator.validate(
                validation_source,
                candidate_id=recipe_id,
            )
        except Exception as exc:
            stats.rejected_validation += len(group)
            for row in group:
                collector.add(
                    RejectedRow(
                        line_number=row.line_number,
                        stage="validation",
                        reason=f"{type(exc).__name__}: {exc}",
                        recipe_id=recipe_id,
                    )
                )
            continue
        if not result.accepted:
            stats.rejected_validation += len(group)
            for row in group:
                collector.add(
                    RejectedRow(
                        line_number=row.line_number,
                        stage="validation",
                        reason=_validation_reason(result),
                        recipe_id=recipe_id,
                    )
                )
            continue
        stats.validated += len(group)
        candidate = stored or IngestedRecipe(
            id=recipe_id,
            intent_description=representative.intent_description,
            tags=group_tags,
            parameter_schema=parameter_schema,
            source_code=representative.source_code,
        )
        if stored is not None:
            candidate = replace(stored, tags=merged_tags)
        candidates.extend(candidate for _ in group)
    if current_scripts:
        # Even the zero-database-write resume path may recreate a missing script;
        # coordinate that mutation with destructive maintenance once per chunk.
        with script_store_lock(database.path, required=False):
            for stored in current_scripts.values():
                _persist_script(_script_directory(database), stored)
    if not candidates:
        return
    result = _persist_batch(
        database,
        candidates,
        attestation_id=attestation_id,
        attestation_contract_version=attestation_contract_version,
        production_attestation_capability=production_attestation_capability,
    )
    stats.batches += 1
    stats.attempted += result.attempted
    stats.inserted += result.inserted
    stats.existing += result.existing


def _row_buffer_bytes(row: DatasetRow) -> int:
    return sum(
        len(value.encode("utf-8"))
        for value in (
            row.intent_description,
            row.source_code,
            row.extraction_source,
            *row.tags,
        )
    )


def ingest_dataset(
    path: str | Path,
    *,
    database_path: str | Path = DEFAULT_DATABASE_PATH,
    database: DatabaseLike | None = None,
    validator: ValidatorLike | None = None,
    parameter_extractor: ParameterExtractor | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    max_chunk_bytes: int = DEFAULT_CHUNK_BYTES,
    max_retries: int = 5,
    retry_delay_seconds: float = 0.05,
    max_reported_rejections: int = MAX_REPORTED_REJECTIONS,
    _allow_test_validator: bool = False,
    _test_attestation_identity: str | None = None,
    _test_attestation_contract_version: int | None = None,
) -> IngestionReport:
    """Analyze, validate, and atomically persist accepted JSONL candidates in chunks."""

    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size < 1:
        raise ValueError("chunk_size must be a positive integer")
    if (
        isinstance(max_chunk_bytes, bool)
        or not isinstance(max_chunk_bytes, int)
        or max_chunk_bytes < 1
    ):
        raise ValueError("max_chunk_bytes must be a positive integer")
    if (
        isinstance(max_reported_rejections, bool)
        or not isinstance(max_reported_rejections, int)
        or max_reported_rejections < 0
        or max_reported_rejections > MAX_REPORTED_REJECTIONS_HARD
    ):
        raise ValueError(
            "max_reported_rejections must be an integer in "
            f"[0, {MAX_REPORTED_REJECTIONS_HARD}]"
        )
    if not isinstance(_allow_test_validator, bool):
        raise TypeError("_allow_test_validator must be boolean")

    from .validation import CadQueryValidator

    if validator is None:
        validator = CadQueryValidator(timeout_seconds=2.0)
    is_production_validator = (
        isinstance(validator, CadQueryValidator)
        and type(validator) is CadQueryValidator
        and validator.uses_production_runner
    )
    if not _allow_test_validator and not is_production_validator:
        raise ValueError(
            "production ingestion requires CadQueryValidator backed by the exact "
            "cad_runner.runner.run_part_script; custom validators require the private "
            "_allow_test_validator=True test opt-in"
        )
    if is_production_validator:
        if (
            _test_attestation_identity is not None
            or _test_attestation_contract_version is not None
        ):
            raise ValueError(
                "production CadQueryValidator attestation contract cannot be overridden"
            )
        attestation_id = CURRENT_VALIDATOR_ATTESTATION
        attestation_contract_version = CURRENT_VALIDATOR_CONTRACT_VERSION
        production_attestation_capability: object | None = (
            _PRODUCTION_ATTESTATION_CAPABILITY
        )
    else:
        attestation_id = validate_attestation_identity(
            _DEFAULT_TEST_VALIDATOR_ATTESTATION
            if _test_attestation_identity is None
            else _test_attestation_identity
        )
        attestation_contract_version = validate_attestation_contract_version(
            _DEFAULT_TEST_VALIDATOR_CONTRACT_VERSION
            if _test_attestation_contract_version is None
            else _test_attestation_contract_version
        )
        production_attestation_capability = None
        _validate_attestation_write(
            attestation_id,
            attestation_contract_version,
            production_capability=None,
        )

    if database is None:
        database = RecipeDatabase(
            database_path,
            max_retries=max_retries,
            retry_delay_seconds=retry_delay_seconds,
        )
    elif Path(database_path) != DEFAULT_DATABASE_PATH:
        raise ValueError("database and database_path are mutually exclusive")
    if is_production_validator and type(database) is not RecipeDatabase:
        raise ValueError(
            "production ingestion requires the exact RecipeDatabase implementation"
        )
    if parameter_extractor is None:
        from .ast_extract import extract_parameter_schema

        parameter_extractor = extract_parameter_schema

    database.initialize()
    stats = _MutableStats()
    collector = _ReportCollector(max_reported_rejections)
    pending: list[DatasetRow] = []
    pending_bytes = 0
    for event in iter_dataset_events(path):
        stats.rows_seen += 1
        if isinstance(event, RejectedRow):
            stats.rejected_parse += 1
            collector.add(event)
            continue
        stats.parsed += 1
        row_bytes = _row_buffer_bytes(event)
        if pending and pending_bytes + row_bytes > max_chunk_bytes:
            _process_chunk(
                pending,
                database=database,
                validator=validator,
                attestation_id=attestation_id,
                attestation_contract_version=attestation_contract_version,
                production_attestation_capability=production_attestation_capability,
                parameter_extractor=parameter_extractor,
                stats=stats,
                collector=collector,
            )
            pending.clear()
            pending_bytes = 0
        pending.append(event)
        pending_bytes += row_bytes
        if len(pending) == chunk_size:
            _process_chunk(
                pending,
                database=database,
                validator=validator,
                attestation_id=attestation_id,
                attestation_contract_version=attestation_contract_version,
                production_attestation_capability=production_attestation_capability,
                parameter_extractor=parameter_extractor,
                stats=stats,
                collector=collector,
            )
            pending.clear()
            pending_bytes = 0
    if pending:
        _process_chunk(
            pending,
            database=database,
            validator=validator,
            attestation_id=attestation_id,
            attestation_contract_version=attestation_contract_version,
            production_attestation_capability=production_attestation_capability,
            parameter_extractor=parameter_extractor,
            stats=stats,
            collector=collector,
        )
    return IngestionReport(
        input_path=Path(path),
        database_path=Path(database.path),
        stats=stats.freeze(),
        rejections=tuple(collector.rejections),
    )


__all__ = [
    "DEFAULT_CHUNK_BYTES",
    "DEFAULT_CHUNK_SIZE",
    "CURRENT_VALIDATOR_ATTESTATION",
    "CURRENT_VALIDATOR_CONTRACT_VERSION",
    "MAX_JSONL_ROW_BYTES",
    "MAX_AST_DEPTH",
    "MAX_AST_NODES",
    "MAX_JSON_DEPTH",
    "MAX_REJECTION_REASON_BYTES",
    "MAX_REPORTED_REJECTIONS_HARD",
    "MAX_SOURCE_BYTES",
    "DatasetIngestionError",
    "DatasetPathError",
    "DatasetRow",
    "DatasetRowError",
    "IngestionReport",
    "IngestionStats",
    "RejectedRow",
    "ScriptPersistenceError",
    "chunked",
    "extract_tags",
    "ingest_dataset",
    "iter_dataset_events",
    "iter_dataset_rows",
    "normalize_source_code",
    "parse_dataset_row",
]
