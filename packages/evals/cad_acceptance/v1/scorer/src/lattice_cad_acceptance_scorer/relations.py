"""Closed, bounded expression language for independent acceptance relations."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .artifacts import ArtifactStore
from .protocol import ScorerError

MAX_EXPRESSION_DEPTH = 32
MAX_EXPRESSION_NODES = 512
MAX_COLLECTION_ITEMS = 10_000
MAX_ABSOLUTE_NUMBER = 1.0e100


@dataclass
class _Budget:
    nodes: int = 0


def evaluate_expression(expression: Any, artifacts: ArtifactStore) -> Any:
    """Evaluate one oracle-owned AST without executing generator-provided code."""

    result = _evaluate(expression, artifacts, _Budget(), depth=0)
    _validate_result(result)
    return result


def _evaluate(expression: Any, artifacts: ArtifactStore, budget: _Budget, *, depth: int) -> Any:
    budget.nodes += 1
    if budget.nodes > MAX_EXPRESSION_NODES or depth > MAX_EXPRESSION_DEPTH:
        raise ScorerError("oracle_limit", "oracle expression exceeds evaluation limits")
    if not isinstance(expression, dict) or len(expression) != 1:
        raise ScorerError("invalid_oracle", "expression must contain exactly one node")
    if "const" in expression:
        value = expression["const"]
        _validate_result(value)
        return value
    if "artifact" in expression:
        leaf = expression["artifact"]
        if not isinstance(leaf, dict) or set(leaf) != {"artifact_id", "parser", "path"}:
            raise ScorerError("invalid_oracle", "artifact expression schema is invalid")
        artifact_id = _bounded_name(leaf["artifact_id"], "artifact_id")
        parser = _bounded_name(leaf["parser"], "parser")
        path = leaf["path"]
        if not isinstance(path, list) or len(path) > 32:
            raise ScorerError("invalid_oracle", "artifact path must be a bounded array")
        value = artifacts.parse(artifact_id, parser)
        return _walk(value, path)
    if "op" in expression:
        call = expression["op"]
        if not isinstance(call, dict) or set(call) != {"name", "args"}:
            raise ScorerError("invalid_oracle", "operation expression schema is invalid")
        name = _bounded_name(call["name"], "operation")
        args = call["args"]
        if not isinstance(args, list) or len(args) > 64:
            raise ScorerError("invalid_oracle", "operation args must be a bounded array")
        values = [_evaluate(arg, artifacts, budget, depth=depth + 1) for arg in args]
        return _apply(name, values)
    raise ScorerError("invalid_oracle", "unknown expression node")


def _apply(name: str, args: list[Any]) -> Any:
    if name == "add":
        return sum(_numbers(args, minimum=1))
    if name == "sub":
        first, second = _arity_numbers(args, 2)
        return first - second
    if name == "mul":
        values = _numbers(args, minimum=1)
        return math.prod(values)
    if name == "div":
        numerator, denominator = _arity_numbers(args, 2)
        if denominator == 0:
            raise ScorerError("oracle_math", "division by zero")
        return numerator / denominator
    if name == "pow":
        base, exponent = _arity_numbers(args, 2)
        if abs(exponent) > 32:
            raise ScorerError("oracle_math", "exponent exceeds bound")
        try:
            return base**exponent
        except (OverflowError, ValueError, ZeroDivisionError) as exc:
            raise ScorerError("oracle_math", "invalid power operation") from exc
    if name == "sqrt":
        (value,) = _arity_numbers(args, 1)
        if value < 0:
            raise ScorerError("oracle_math", "square root of negative value")
        return math.sqrt(value)
    if name == "sin":
        (value,) = _arity_numbers(args, 1)
        return math.sin(value)
    if name == "abs":
        (value,) = _arity_numbers(args, 1)
        return abs(value)
    if name == "min":
        return min(_numbers(args, minimum=1))
    if name == "max":
        return max(_numbers(args, minimum=1))
    if name == "sum":
        _arity(args, 1)
        return sum(_number(value) for value in _collection(args[0]))
    if name == "length":
        _arity(args, 1)
        return len(_collection(args[0]))
    if name in {"eq", "lt", "lte", "gt", "gte"}:
        _arity(args, 2)
        if name == "eq":
            return args[0] == args[1]
        first = _number(args[0])
        second = _number(args[1])
        return {
            "lt": first < second,
            "lte": first <= second,
            "gt": first > second,
            "gte": first >= second,
        }[name]
    if name == "contains":
        _arity(args, 2)
        collection = _collection(args[0])
        return args[1] in collection
    if name == "and":
        return all(_boolean(value) for value in args)
    if name == "or":
        return any(_boolean(value) for value in args)
    if name == "not":
        _arity(args, 1)
        return not _boolean(args[0])
    if name == "chain_pitch_diameter":
        pitch_mm, teeth = _arity_numbers(args, 2)
        if pitch_mm <= 0 or not float(teeth).is_integer() or teeth < 3:
            raise ScorerError("oracle_math", "chain geometry inputs are invalid")
        return pitch_mm / math.sin(math.pi / teeth)
    if name == "chain_pitch_from_pitch_diameter":
        pitch_diameter_mm, teeth = _arity_numbers(args, 2)
        if pitch_diameter_mm <= 0 or not float(teeth).is_integer() or teeth < 3:
            raise ScorerError("oracle_math", "chain geometry inputs are invalid")
        return pitch_diameter_mm * math.sin(math.pi / teeth)
    if name == "chain_length_mm":
        n1, n2, center_mm, pitch_mm = _arity_numbers(args, 4)
        if (
            not float(n1).is_integer()
            or not float(n2).is_integer()
            or min(n1, n2) < 3
            or center_mm <= 0
            or pitch_mm <= 0
        ):
            raise ScorerError("oracle_math", "chain length inputs are invalid")
        tooth_delta = n2 - n1
        return (
            2.0 * center_mm
            + pitch_mm * (n1 + n2) / 2.0
            + pitch_mm**2 * tooth_delta**2 / (4.0 * math.pi**2 * center_mm)
        )
    if name == "sheet_bend_allowance":
        angle_deg, radius_mm, thickness_mm, k_factor = _arity_numbers(args, 4)
        if (
            not 0 < angle_deg <= 360
            or radius_mm < 0
            or thickness_mm <= 0
            or not 0 <= k_factor <= 1
        ):
            raise ScorerError("oracle_math", "sheet bend inputs are invalid")
        return math.radians(angle_deg) * (radius_mm + k_factor * thickness_mm)
    if name == "analysis_static_sanity":
        return _analysis_static_sanity(args)
    raise ScorerError("invalid_oracle", f"unsupported operation {name!r}")


def _analysis_static_sanity(args: list[Any]) -> bool:
    _arity(args, 9)
    converged = _boolean(args[0])
    displacement = _number(args[1])
    stress = _number(args[2])
    node_count = _number(args[3])
    element_count = _number(args[4])
    minimum_quality = _number(args[5])
    applied = [_number(value) for value in _vector(args[6])]
    reaction = [_number(value) for value in _vector(args[7])]
    relative_tolerance = _number(args[8])
    if not converged or displacement < 0 or stress < 0:
        return False
    if not float(node_count).is_integer() or not float(element_count).is_integer():
        return False
    if node_count < 4 or element_count < 1 or not 0 < minimum_quality <= 1:
        return False
    if not 0 <= relative_tolerance <= 1:
        return False
    imbalance = math.sqrt(sum((load + force) ** 2 for load, force in zip(applied, reaction, strict=True)))
    scale = max(math.sqrt(sum(load**2 for load in applied)), 1.0e-12)
    return imbalance <= scale * relative_tolerance


def _walk(value: Any, path: list[Any]) -> Any:
    current = value
    for component in path:
        if isinstance(current, dict) and isinstance(component, str) and component in current:
            current = current[component]
        elif (
            isinstance(current, list)
            and isinstance(component, int)
            and not isinstance(component, bool)
            and 0 <= component < len(current)
        ):
            current = current[component]
        else:
            raise ScorerError("evidence_path_missing", f"evidence path component {component!r} is absent")
    _validate_result(current)
    return current


def _validate_result(value: Any, *, depth: int = 0) -> None:
    if depth > 32:
        raise ScorerError("oracle_limit", "expression result exceeds nesting limit")
    if isinstance(value, bool) or value is None or isinstance(value, str):
        if isinstance(value, str) and len(value) > 100_000:
            raise ScorerError("oracle_limit", "string expression result exceeds limit")
        return
    if isinstance(value, (int, float)):
        _number(value)
        return
    if isinstance(value, (list, tuple)):
        if len(value) > MAX_COLLECTION_ITEMS:
            raise ScorerError("oracle_limit", "collection expression result exceeds limit")
        for child in value:
            _validate_result(child, depth=depth + 1)
        return
    if isinstance(value, dict):
        if len(value) > MAX_COLLECTION_ITEMS:
            raise ScorerError("oracle_limit", "mapping expression result exceeds limit")
        for key, child in value.items():
            if not isinstance(key, str):
                raise ScorerError("oracle_type", "mapping keys must be strings")
            _validate_result(child, depth=depth + 1)
        return
    raise ScorerError("oracle_type", "expression produced an unsupported value")


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ScorerError("oracle_type", "numeric value required")
    result = float(value)
    if not math.isfinite(result) or abs(result) > MAX_ABSOLUTE_NUMBER:
        raise ScorerError("oracle_math", "numeric value is non-finite or outside bounds")
    return result


def _numbers(values: list[Any], *, minimum: int) -> list[float]:
    if len(values) < minimum:
        raise ScorerError("invalid_oracle", "operation has too few arguments")
    return [_number(value) for value in values]


def _arity_numbers(values: list[Any], count: int) -> tuple[float, ...]:
    _arity(values, count)
    return tuple(_number(value) for value in values)


def _arity(values: list[Any], count: int) -> None:
    if len(values) != count:
        raise ScorerError("invalid_oracle", f"operation requires exactly {count} arguments")


def _boolean(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ScorerError("oracle_type", "boolean value required")
    return value


def _collection(value: Any) -> list[Any] | tuple[Any, ...] | dict[str, Any] | str:
    if not isinstance(value, (list, tuple, dict, str)):
        raise ScorerError("oracle_type", "collection value required")
    if len(value) > MAX_COLLECTION_ITEMS:
        raise ScorerError("oracle_limit", "collection exceeds limit")
    return value


def _vector(value: Any) -> list[Any] | tuple[Any, ...]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ScorerError("oracle_type", "three-component vector required")
    return value


def _bounded_name(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise ScorerError("invalid_oracle", f"{field} must be a bounded string")
    return value
