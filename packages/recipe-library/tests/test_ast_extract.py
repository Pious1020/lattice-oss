from __future__ import annotations

import json

import pytest

from recipe_library.ast_extract import (
    MAX_SOURCE_BYTES,
    AstExtractionError,
    analyze_source,
    extract_function_signatures,
    extract_parameter_schema,
)


def test_extracts_json_safe_module_configuration_without_executing_code() -> None:
    source = """
import cadquery as cq

length = 40
width: float = -12.5
enabled = True
labels = ("front", "back")
options = {"draft": 2.0}
result = cq.Workplane("XY").box(length, width, 3)
typed_result: cq.Workplane = cq.Workplane("XY")
"""

    analysis = analyze_source(source)
    schema = analysis.parameter_schema()

    assert schema == {
        "enabled": {"default": True, "required": False, "type": "boolean"},
        "labels": {
            "default": ["front", "back"],
            "required": False,
            "type": "array",
        },
        "length": {"default": 40, "required": False, "type": "integer"},
        "options": {
            "default": {"draft": 2.0},
            "required": False,
            "type": "object",
        },
        "width": {
            "annotation": "float",
            "default": -12.5,
            "required": False,
            "type": "number",
        },
    }
    assert json.loads(json.dumps(analysis.to_dict()))["parameters"] == schema


def test_extracts_complete_function_signature_and_return_annotation() -> None:
    source = """
import cadquery as cq

def build(
    length: float,
    count: int = 2,
    /,
    label: str = "part",
    *profiles: tuple[float, float],
    centered: bool = True,
    tolerance: float | None = None,
    **metadata: object,
) -> cq.Workplane:
    return cq.Workplane("XY")
"""

    signature = extract_function_signatures(source)[0]

    assert signature.name == "build"
    assert signature.return_annotation == "cq.Workplane"
    assert signature.return_kind == "cadquery_shape"
    assert signature.is_async is False
    assert [parameter.name for parameter in signature.parameters] == [
        "length",
        "count",
        "label",
        "profiles",
        "centered",
        "tolerance",
        "metadata",
    ]
    assert [parameter.parameter_kind for parameter in signature.parameters] == [
        "positional_only",
        "positional_only",
        "positional_or_keyword",
        "var_positional",
        "keyword_only",
        "keyword_only",
        "var_keyword",
    ]
    assert signature.parameters[0].required is True
    assert signature.parameters[1].default == 2
    assert signature.parameters[5].default is None
    assert signature.parameters[5].has_default is True
    serialized_parameters = signature.to_dict()["parameters"]
    assert isinstance(serialized_parameters, list)
    assert serialized_parameters[0]["name"] == "length"
    assert serialized_parameters[0]["parameter_kind"] == "positional_only"


def test_flat_schema_uses_build_only_and_omits_variadics() -> None:
    source = """
length = 10
finish = "matte"

def build(length: float = 20.0, *profiles, height: int, **metadata):
    return length, height

def helper(length: str = "not-the-entrypoint", helper_scale: float = 3.0):
    return length, helper_scale

def _private(secret: int = 4):
    return secret
"""

    analysis = analyze_source(source)

    assert analysis.parameter_schema() == {
        "finish": {
            "default": "matte",
            "required": False,
            "type": "string",
        },
        "height": {"annotation": "int", "required": True, "type": "integer"},
        "length": {
            "annotation": "float",
            "default": 20.0,
            "required": False,
            "type": "number",
        },
    }
    assert [function.name for function in analysis.functions] == [
        "build",
        "helper",
        "_private",
    ]
    assert [parameter.name for parameter in analysis.functions[0].parameters] == [
        "length",
        "profiles",
        "height",
        "metadata",
    ]
    assert [parameter.name for parameter in analysis.functions[1].parameters] == [
        "length",
        "helper_scale",
    ]
    assert [parameter.name for parameter in analysis.functions[2].parameters] == ["secret"]


def test_non_literal_function_default_is_recorded_but_never_evaluated() -> None:
    source = """
def explode():
    raise AssertionError("must not execute")

def build(radius: float = explode()) -> float:
    return radius
"""

    schema = extract_parameter_schema(source)

    assert schema["radius"] == {
        "annotation": "float",
        "default_expression": "explode()",
        "required": False,
        "type": "number",
    }


def test_destructuring_type_comments_forward_annotations_and_async_returns() -> None:
    source = """
width, height = (10, 20.5)
count = 3  # type: int

async def build(size: "float", mode: Literal["a", "b"] = "a") -> list[int]:
    return [int(size)]
"""

    analysis = analyze_source(source)
    signature = analysis.functions[0]

    assert {item.name: item.kind for item in analysis.module_parameters} == {
        "width": "integer",
        "height": "number",
        "count": "integer",
    }
    assert signature.is_async is True
    assert signature.return_kind == "array"
    assert signature.parameters[0].kind == "number"
    assert signature.parameters[1].kind == "string"


def test_function_type_comment_supplies_input_and_return_types() -> None:
    source = """
def build(length, count=2):
    # type: (float, int) -> Workplane
    return length, count
"""

    signature = extract_function_signatures(source)[0]

    assert [parameter.kind for parameter in signature.parameters] == ["number", "integer"]
    assert signature.return_annotation == "Workplane"
    assert signature.return_kind == "cadquery_shape"


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("def broken(:\n    pass\n", "line 1"),
        ("\ud800", "UTF-8"),
        ("x = 1\n" + "#" * MAX_SOURCE_BYTES, "byte AST extraction limit"),
    ],
)
def test_analysis_errors_are_normalized(source: str, message: str) -> None:
    with pytest.raises(AstExtractionError, match=message):
        analyze_source(source)


def test_helper_without_build_stays_signature_metadata_not_recipe_input() -> None:
    source = """
def outer(length: float = 2.0):
    def nested(width: float = 3.0):
        return width
    return nested(length)
"""

    analysis = analyze_source(source)

    assert [function.name for function in analysis.functions] == ["outer"]
    assert [parameter.name for parameter in analysis.functions[0].parameters] == ["length"]
    assert analysis.parameter_schema() == {}


def test_ast_node_budget_rejects_pathological_but_small_source() -> None:
    source = "x = 0\n" * 13_000

    with pytest.raises(AstExtractionError, match="node AST extraction limit"):
        analyze_source(source)


def test_module_parameter_tracks_only_its_final_effective_literal_binding() -> None:
    source = """
def calculate_width():
    return 30

width = 10
height = calculate_width()
width = calculate_width()
height = 20
depth = 5
depth: float
mode = "solid"
def mode():
    return "function"
radius = 9
radius, count = calculate_pair()
"""

    analysis = analyze_source(source)

    assert analysis.parameter_schema() == {
        "depth": {
            "annotation": "float",
            "default": 5,
            "required": False,
            "type": "number",
        },
        "height": {"default": 20, "required": False, "type": "integer"}
    }
    assert [(item.name, item.statement_index) for item in analysis.module_parameters] == [
        ("height", 4),
        ("depth", 5),
    ]


def test_definition_time_expression_invalidates_prior_literal_binding() -> None:
    source = """
width = 2

def helper(value=(width := 3)):
    return value

result = width
"""

    analysis = analyze_source(source)

    assert analysis.parameter_schema() == {}


def test_comprehension_targets_do_not_invalidate_module_bindings_but_walrus_does() -> None:
    source = """
width = 2
height = 4
widths = [width for width in range(3)]
heights = [(height := item) for item in range(2)]
result = width
"""

    analysis = analyze_source(source)

    assert analysis.parameter_schema() == {
        "width": {"default": 2, "required": False, "type": "integer"}
    }
