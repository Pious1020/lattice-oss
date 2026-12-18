"""Inert adaptation audit matrix; generated recipe source is never executed."""

from __future__ import annotations

import ast
import math
from collections.abc import Callable, Mapping
from typing import Any

import pytest
from cad_runner.source_policy import MAX_AST_NODES, MAX_SOURCE_BYTES, validate_source

import recipe_library.adaptation as adaptation_module

from recipe_library import (
    AmbiguousParameterError,
    HardwareResolutionError,
    InvalidParameterError,
    RecipeAdaptationError,
    RecipeAdmissionGate,
    RecipeFeatureConfig,
    RecipeSourcePolicyError,
    UnknownParameterError,
    adapt_recipe,
)

from helpers import approved_recipe, strong_capabilities, verifier_for


def _recipe(body: str) -> str:
    indented = "\n".join(f"    {line}" if line else "" for line in body.splitlines())
    return f'import cadquery as cq\n\n\ndef build(params):\n{indented}\n'


DIRECT_SOURCE = _recipe(
    'value = params["value"]\nreturn cq.Workplane("XY").box(value, 2, 3)'
)


def _adapt_and_check(source: str, /, **kwargs: Any) -> str:
    """Parse and policy-check output, but never import or execute it."""
    output = adapt_recipe(source, **kwargs)
    tree = ast.parse(output, mode="exec", type_comments=True)
    validate_source(output, policy="untrusted_recipe")
    assert not any(isinstance(node, ast.Try) for node in ast.walk(tree))
    assert not any(isinstance(node, ast.Assign) for node in tree.body)
    builds = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "build"
    ]
    assert len(builds) == 1
    assert builds[0].args.args[0].arg == "params"
    return output


SAFE_LITERAL_VALUES = [
    0,
    1,
    -1,
    2,
    7,
    10,
    255,
    1_000,
    2**16,
    2**31 - 1,
    -(2**31),
    2**63 - 1,
    0.0,
    -0.0,
    0.125,
    -2.5,
    1e-12,
    1e-6,
    1e6,
    1e12,
]


@pytest.mark.parametrize("value", SAFE_LITERAL_VALUES, ids=repr)
def test_safe_direct_literal_matrix(value: int | float) -> None:
    output = _adapt_and_check(DIRECT_SOURCE, parameters={"value": value})
    assert not any(
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id == "params"
        for node in ast.walk(ast.parse(output))
    )


AUGMENTED_OPERATORS = ["+=", "-=", "*=", "/=", "//=", "%=", "**=", "|=", "&=", "^=", "<<=", ">>="]


@pytest.mark.parametrize("operator", AUGMENTED_OPERATORS)
def test_safe_augmented_assignment_matrix(operator: str) -> None:
    source = _recipe(
        f"value = 2\nvalue {operator} 1\n"
        'return cq.Workplane("XY").box(value, 2, 3)'
    )
    output = _adapt_and_check(source, parameters={"value": 8})
    assignment = next(
        node
        for node in ast.walk(ast.parse(output))
        if isinstance(node, ast.Assign)
    )
    assert ast.literal_eval(assignment.value) == 8


UNPACK_CASES = [
    ("left", "width, height = (1, 2)", {"width": 7}),
    ("right", "width, height = (1, 2)", {"height": 9}),
    ("both", "width, height = (1, 2)", {"width": 7, "height": 9}),
    ("list", "[width, height] = [1, 2]", {"width": 7, "height": 9}),
    (
        "nested",
        "(width, (depth, height)) = (1, (2, 3))",
        {"width": 7, "depth": 8, "height": 9},
    ),
]


@pytest.mark.parametrize(("case", "assignment", "parameters"), UNPACK_CASES)
def test_safe_tuple_unpacking_matrix(
    case: str, assignment: str, parameters: Mapping[str, int]
) -> None:
    del case
    source = _recipe(
        f"{assignment}\nreturn cq.Workplane(\"XY\").box(width, 2, height)"
    )
    _adapt_and_check(source, parameters=parameters)


CHANNEL_CASES = [
    ("parameters", {"parameters": {"value": 11}}),
    ("dimensions", {"dimensions": {"value": 12}}),
    ("coordinates", {"coordinates": {"value": 13}}),
    ("clearance-map", {"clearances": {"value": 14}}),
    ("strict-false", {"parameters": {"unused": 1}, "strict": False}),
]


@pytest.mark.parametrize(("case", "kwargs"), CHANNEL_CASES)
def test_safe_parameter_channel_matrix(case: str, kwargs: Mapping[str, Any]) -> None:
    del case
    _adapt_and_check(DIRECT_SOURCE, **kwargs)


TRANSFORM_CASES = [
    ("translate-x", {"translation": (1, 0, 0)}),
    ("translate-y", {"translation": (0, 2, 0)}),
    ("translate-z", {"translation": (0, 0, 3)}),
    ("translate-all", {"translation": (1, 2, 3)}),
    ("rotate-90", {"rotation": ((0, 0, 0), (0, 0, 1), 90)}),
    ("rotate-negative", {"rotation": ((0, 0, 0), (0, 1, 0), -90)}),
    ("rotate-noop", {"rotation": ((0, 0, 0), (1, 0, 0), 360)}),
    (
        "rotate-then-translate",
        {
            "rotation": ((0, 0, 0), (0, 0, 1), 45),
            "translation": (1, 2, 3),
        },
    ),
]


@pytest.mark.parametrize(("case", "kwargs"), TRANSFORM_CASES)
def test_safe_transform_matrix(case: str, kwargs: Mapping[str, Any]) -> None:
    del case
    _adapt_and_check(DIRECT_SOURCE, parameters={"value": 4}, **kwargs)


HARDWARE_CASES = [
    ("M3", None, "clearance", 3.4),
    ("m3", "socket-cap", "clear", 3.5),
    (3, "button head", "through", 3.6),
    (3.0, None, "clearance", 3.7),
]


@pytest.mark.parametrize(
    ("screw_size", "fastener_style", "hole_style", "diameter"), HARDWARE_CASES
)
def test_safe_hardware_resolution_matrix(
    screw_size: str | int | float,
    fastener_style: str | None,
    hole_style: str,
    diameter: float,
) -> None:
    source = _recipe(
        'diameter = params["hole_diameter"]\n'
        'return cq.Workplane("XY").box(10, 10, 2).faces(">Z").workplane().hole(diameter)'
    )
    calls: list[tuple[str, str | None, str | None]] = []

    def resolver(
        resolved_size: str,
        resolved_style: str | None,
        resolved_hole: str | None,
    ) -> Mapping[str, Any]:
        calls.append((resolved_size, resolved_style, resolved_hole))
        return {"hole_diameter": diameter}

    _adapt_and_check(
        source,
        screw_size=screw_size,
        fastener_style=fastener_style,
        hole_style=hole_style,
        hardware_resolver=resolver,
    )
    assert calls[0][0] == "M3"


def _unsafe_sources() -> list[tuple[str, str]]:
    return [
        ("module-assignment", 'import cadquery as cq\n\nresult = 1\n\ndef build(params):\n    return cq.Workplane("XY")\n'),
        ("wrong-name", 'import cadquery as cq\n\ndef make(params):\n    return cq.Workplane("XY")\n'),
        ("wrong-signature", 'import cadquery as cq\n\ndef build():\n    return cq.Workplane("XY")\n'),
        ("extra-argument", 'import cadquery as cq\n\ndef build(params, other):\n    return cq.Workplane("XY")\n'),
        ("unsafe-import", 'import os\nimport cadquery as cq\n\ndef build(params):\n    return cq.Workplane("XY")\n'),
        ("try-wrapper", 'import cadquery as cq\n\ndef build(params):\n    try:\n        return cq.Workplane("XY")\n    except Exception:\n        return cq.Workplane("XZ")\n'),
        ("no-return", 'import cadquery as cq\n\ndef build(params):\n    value = 1\n'),
        ("non-cad-return", 'import cadquery as cq\n\ndef build(params):\n    return 1\n'),
        ("decorated", 'import cadquery as cq\n\n@staticmethod\ndef build(params):\n    return cq.Workplane("XY")\n'),
        ("two-builds", 'import cadquery as cq\n\ndef build(params):\n    return cq.Workplane("XY")\n\ndef build(params):\n    return cq.Workplane("XZ")\n'),
    ]


@pytest.mark.parametrize(("case", "source"), _unsafe_sources())
def test_rejects_original_source_outside_policy(case: str, source: str) -> None:
    del case
    with pytest.raises(RecipeSourcePolicyError) as caught:
        adapt_recipe(source)
    assert caught.value.phase == "original"


REJECTED_OPTIONS = [
    ("wrapper", {"wrap_errors": True}),
    ("export", {"export_path": "part.step"}),
    ("format", {"export_format": "STEP"}),
    ("result-variable", {"result_variable": "shape"}),
    ("mirror", {"mirror": "YZ"}),
    ("unknown-transform", {"transforms": {"scale": 2}}),
    ("bad-translation", {"translation": (1, 2)}),
    ("zero-axis", {"rotation": ((0, 0, 0), (0, 0, 0), 90)}),
    (
        "duplicate-translation",
        {"transforms": {"translation": (1, 2, 3)}, "translation": (1, 2, 3)},
    ),
    (
        "duplicate-transform-map",
        {"transform": {"translation": (1, 2, 3)}, "transforms": {}},
    ),
]


@pytest.mark.parametrize(("case", "kwargs"), REJECTED_OPTIONS)
def test_rejects_non_policy_output_options(
    case: str, kwargs: Mapping[str, Any]
) -> None:
    del case
    with pytest.raises(RecipeAdaptationError):
        adapt_recipe(DIRECT_SOURCE, parameters={"value": 4}, **kwargs)


AMBIGUOUS_CASES = [
    (
        "two-local-bindings",
        _recipe('value = 1\nvalue = 2\nreturn cq.Workplane("XY").box(value, 2, 3)'),
        {"value": 3},
    ),
    (
        "chained-assignment",
        _recipe('value = other = 1\nreturn cq.Workplane("XY").box(value, 2, 3)'),
        {"value": 3},
    ),
    (
        "starred-unpack",
        _recipe('value, *rest = [1, 2]\nreturn cq.Workplane("XY").box(value, 2, 3)'),
        {"rest": [4]},
    ),
    (
        "two-keywords",
        _recipe('return cq.Workplane("XY").box(length=1, width=2, height=3).box(length=4, width=5, height=6)'),
        {"length": 7},
    ),
]


@pytest.mark.parametrize(("case", "source", "parameters"), AMBIGUOUS_CASES)
def test_rejects_ambiguous_build_bindings(
    case: str, source: str, parameters: Mapping[str, Any]
) -> None:
    del case
    with pytest.raises(AmbiguousParameterError):
        adapt_recipe(source, parameters=parameters)


INVALID_PARAMETER_CASES = [
    ("unknown", {"missing": 1}, UnknownParameterError),
    ("keyword-name", {"class": 1}, InvalidParameterError),
    ("empty-name", {"": 1}, InvalidParameterError),
    ("too-long-name", {"x" * 257: 1}, InvalidParameterError),
    ("unsupported-object", {"value": object()}, InvalidParameterError),
    ("nan", {"value": math.nan}, InvalidParameterError),
    ("positive-zero", {"width": 0}, InvalidParameterError),
    ("negative-clearance", {"clearance": -0.1}, InvalidParameterError),
]


@pytest.mark.parametrize(("case", "parameters", "error"), INVALID_PARAMETER_CASES)
def test_rejects_invalid_parameter_matrix(
    case: str,
    parameters: Mapping[str, Any],
    error: type[RecipeAdaptationError],
) -> None:
    del case
    with pytest.raises(error):
        adapt_recipe(DIRECT_SOURCE, parameters=parameters)


HARDWARE_REJECTIONS: list[
    tuple[str, Mapping[str, Any], Callable[..., object] | None]
] = [
    ("missing-resolver", {"screw_size": "M3"}, None),
    ("missing-screw", {"hole_style": "clearance"}, lambda *args: {}),
    ("non-mapping", {"screw_size": "M3"}, lambda *args: 3.4),
    ("no-dimensions", {"screw_size": "M3"}, lambda *args: {}),
    (
        "contradiction",
        {"screw_size": "M3", "hole_diameter": 3.4},
        lambda *args: {"hole_diameter": 3.5},
    ),
]


@pytest.mark.parametrize(("case", "parameters", "resolver"), HARDWARE_REJECTIONS)
def test_rejects_invalid_hardware_matrix(
    case: str,
    parameters: Mapping[str, Any],
    resolver: Callable[..., object] | None,
) -> None:
    del case
    with pytest.raises(HardwareResolutionError):
        adapt_recipe(
            DIRECT_SOURCE,
            parameters=parameters,
            hardware_resolver=resolver,  # type: ignore[arg-type]
        )


BOUNDARY_VALUES = [
    -(2**127),
    2**127 - 1,
    -(2**255),
    2**255 - 1,
    5e-324,
    -5e-324,
    2.2250738585072014e-308,
    1.7976931348623157e308,
]


@pytest.mark.parametrize("value", BOUNDARY_VALUES, ids=repr)
def test_safe_numeric_boundary_matrix(value: int | float) -> None:
    _adapt_and_check(DIRECT_SOURCE, parameters={"value": value})


def _source_with_exact_utf8_size(size: int) -> str:
    prefix = "import cadquery as cq\n"
    suffix = '\n\ndef build(params):\n    return cq.Workplane("XY").box(1, 2, 3)\n'
    comment_size = size - len(prefix.encode()) - len(suffix.encode())
    assert comment_size >= 2
    return prefix + "#" + ("x" * (comment_size - 2)) + "\n" + suffix


def test_source_at_policy_256_kib_boundary_is_accepted() -> None:
    source = _source_with_exact_utf8_size(256 * 1024)
    assert len(source.encode("utf-8")) == 256 * 1024
    _adapt_and_check(source)


def test_adapter_complexity_caps_track_source_policy() -> None:
    assert adaptation_module._MAX_SOURCE_CHARACTERS == MAX_SOURCE_BYTES
    assert adaptation_module._MAX_SOURCE_NODES == MAX_AST_NODES


def test_source_over_policy_256_kib_boundary_is_rejected() -> None:
    source = _source_with_exact_utf8_size(256 * 1024 + 1)
    with pytest.raises(RecipeSourcePolicyError) as caught:
        adapt_recipe(source)
    assert caught.value.code == "source_too_large"


def test_literal_item_boundary_stays_inside_policy() -> None:
    source = _recipe(
        'values = [0]\nreturn cq.Workplane("XY").box(len(values), 2, 3)'
    )
    _adapt_and_check(source, parameters={"values": [0] * 9_998})


def test_literal_item_boundary_rejects_overflow() -> None:
    with pytest.raises(InvalidParameterError, match="item limit"):
        adapt_recipe(DIRECT_SOURCE, parameters={"value": [0] * 10_000})


def test_admission_rechecks_the_exact_adapted_source() -> None:
    recipe = approved_recipe()
    adapted = _adapt_and_check(
        recipe.source.text,
        parameters={"length_mm": 40, "width_mm": 30, "height_mm": 20},
    )
    gate = RecipeAdmissionGate(capability_detector=strong_capabilities)
    admitted = gate.evaluate(
        recipe,
        adapted_source=adapted,
        feature=RecipeFeatureConfig(enabled=True),
        verifier=verifier_for(recipe),
    )
    assert admitted.admitted

    rejected = gate.evaluate(
        recipe,
        adapted_source='import os\n\ndef build(params):\n    return params\n',
        feature=RecipeFeatureConfig(enabled=True),
        verifier=verifier_for(recipe),
    )
    assert "adapted_source_policy_import_not_allowed" in rejected.reasons
    assert not rejected.admitted


def test_public_package_exports_adapt_recipe() -> None:
    from recipe_library import adapt_recipe as package_adapt_recipe

    assert package_adapt_recipe is adapt_recipe
