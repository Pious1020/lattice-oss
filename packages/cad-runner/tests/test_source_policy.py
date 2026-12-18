"""Executable contract for the CAD source-policy boundary.

The policy is intentionally narrower than Python.  ``trusted_codegen`` means
that Lattice authored the source; it does not mean that the subprocess may use
network, filesystem, dynamic-code, or export APIs.  ``untrusted_recipe`` is the
future recipe-library boundary and additionally requires one parameterized
``build(params)`` entry point.
"""

from __future__ import annotations

import pytest

from cad_generation import generate_script
from cad_ir import BasePlate, PartIR
from cad_runner.source_policy import SourcePolicyError, validate_source


POLICIES = ("trusted_codegen", "untrusted_recipe")
SENSITIVE_MODULES = (
    "base64",
    "builtins",
    "ctypes",
    "importlib",
    "io",
    "marshal",
    "os",
    "pathlib",
    "pickle",
    "requests",
    "shutil",
    "socket",
    "subprocess",
    "sys",
    "urllib",
)


def _recipe(body: str, *, prelude: str = "import cadquery as cq") -> str:
    indented = "\n".join(f"    {line}" if line else "" for line in body.splitlines())
    return f"{prelude}\n\n\ndef build(params):\n{indented}\n"


def _assert_rejected(source: str, code: str, *, policy: str) -> SourcePolicyError:
    with pytest.raises(SourcePolicyError) as caught:
        validate_source(source, policy=policy)
    assert caught.value.code == code
    assert code in str(caught.value)
    return caught.value


def test_trusted_policy_accepts_current_deterministic_codegen():
    ir = PartIR(
        part_id="cmp-source-policy",
        spec_id="spec-source-policy",
        name="source policy plate",
        frame="local",
        features=[
            BasePlate(
                id="base",
                size_x_mm=40,
                size_y_mm=30,
                thickness_mm=3,
                corner_fillet_mm=2,
            )
        ],
    )

    source = generate_script(ir)

    assert validate_source(source, policy="trusted_codegen") is None


def test_untrusted_policy_accepts_minimal_parameterized_recipe():
    source = _recipe(
        """width = params["width_mm"]
length = params["length_mm"]
thickness = params["thickness_mm"]
part = cq.Workplane("XY").box(width, length, thickness)
return part"""
    )

    assert validate_source(source, policy="untrusted_recipe") is None


@pytest.mark.parametrize("policy", POLICIES)
def test_safe_cadquery_math_and_typing_imports_support_real_recipe_shapes(policy):
    source = """\
import cadquery as cq
import math
import typing


def build(params: typing.Mapping[str, float]) -> cq.Workplane:
    radius = typing.cast(float, params["radius_mm"])
    sides = max(3, int(math.ceil(params["sides"])))
    points = [
        (
            radius * math.cos((2 * math.pi * index) / sides),
            radius * math.sin((2 * math.pi * index) / sides),
        )
        for index in range(sides)
    ]
    return cq.Workplane("XY").polyline(points).close().extrude(params["height_mm"])
"""

    assert validate_source(source, policy=policy) is None


def test_trusted_policy_accepts_one_build_plus_named_helpers():
    source = """\
import cadquery as cq
import math
import typing


def polygon_points(radius: float, sides: int) -> typing.List[typing.Tuple[float, float]]:
    return [
        (
            radius * math.cos((2 * math.pi * index) / sides),
            radius * math.sin((2 * math.pi * index) / sides),
        )
        for index in range(sides)
    ]


def build():
    return cq.Workplane("XY").polyline(polygon_points(10.0, 6)).close().extrude(2.0)
"""

    assert validate_source(source, policy="trusted_codegen") is None


def test_generated_dataset_class_body_cannot_run_implicit_protocols():
    source = """\
import cadquery as cq


def build(params):
    def _dataset_entry(_dataset_params):
        events = []

        class PartFactory:
            events += [1]

        return cq.Workplane("XY").box(len(events) + 1, 1, 1)

    return _dataset_entry(params)
"""

    _assert_rejected(
        source,
        "invalid_recipe_structure",
        policy="trusted_codegen",
    )


def test_trusted_policy_accepts_generated_dataset_entry_helpers_and_classes():
    source = """\
import cadquery as cq


def build(params):
    def _dataset_entry(_dataset_params):
        width = _dataset_params.get("width", 2)

        def make_box(height):
            return cq.Workplane("XY").box(width, 3, height)

        class PartFactory:
            def make(self, height):
                return make_box(height)

        return PartFactory().make(4)

    return _dataset_entry(params)
"""

    assert validate_source(source, policy="trusted_codegen") is None


def test_generated_dataset_entry_never_weakens_untrusted_recipe_policy():
    source = """\
import cadquery as cq


def build(params):
    def _dataset_entry(_dataset_params):
        return cq.Workplane("XY").box(1, 2, 3)

    return _dataset_entry(params)
"""

    _assert_rejected(source, "node_not_allowed", policy="untrusted_recipe")


def test_trusted_policy_rejects_non_generated_nested_functions():
    source = """\
import cadquery as cq


def build(params):
    def helper():
        return cq.Workplane("XY").box(1, 2, 3)

    return helper()
"""

    _assert_rejected(source, "node_not_allowed", policy="trusted_codegen")


def test_generated_dataset_entry_still_rejects_definition_time_class_hooks():
    source = """\
import cadquery as cq


def build(params):
    def _dataset_entry(_dataset_params):
        @decorate
        class PartFactory:
            pass

        return cq.Workplane("XY").box(1, 2, 3)

    return _dataset_entry(params)
"""

    _assert_rejected(
        source,
        "invalid_recipe_structure",
        policy="trusted_codegen",
    )


def test_generated_dataset_nested_annotations_cannot_invoke_alias_protocols():
    source = """\
import cadquery as cq


def build(params):
    def _dataset_entry(_dataset_params):
        type_aliases = {"width": float}

        def make_box(width: type_aliases["width"]):
            return cq.Workplane("XY").box(width, 1, 1)

        return make_box(2)

    return _dataset_entry(params)
"""

    _assert_rejected(
        source,
        "invalid_recipe_structure",
        policy="trusted_codegen",
    )


def test_untrusted_policy_accepts_clean_cadquery_translate_recipe():
    source = _recipe(
        "offset = (1, 2, 3)\n"
        "return cq.Workplane('XY').box(4, 5, 6).translate(offset)"
    )

    assert validate_source(source, policy="untrusted_recipe") is None


def test_auxiliary_cadquery_values_remain_usable_by_approved_cad_apis():
    source = _recipe(
        "offset = cq.Vector(1, 2, 3)\n"
        "length = cq.Vector(3, 4, 0).Length()\n"
        "return cq.Workplane('XY').box(length, 2, 3).translate(offset)"
    )

    assert validate_source(source, policy="untrusted_recipe") is None


@pytest.mark.parametrize(
    "body",
    [
        "vector = cq.Vector(1, 2, 3)\n"
        "enabled = bool(vector)\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "vector = cq.Vector(1, 2, 3)\n"
        "if vector:\n"
        "    width = 2\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "vector = cq.Vector(1, 2, 3)\n"
        "same = vector == cq.Vector(1, 2, 3)\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "vector = cq.Vector(1, 2, 3)\n"
        "values = {vector}\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "vector = cq.Vector(1, 2, 3)\n"
        "for component in vector:\n"
        "    pass\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "vector = cq.Vector(1, 2, 3)\n"
        "x, y, z = vector\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "vector = cq.Vector(1, 2, 3)\n"
        "values = [vector]\n"
        "count = len(values)\n"
        "return cq.Workplane('XY').box(count, 1, 1)",
    ],
)
def test_auxiliary_cadquery_values_cannot_invoke_python_protocols(body):
    _assert_rejected(
        _recipe(body),
        "implicit_protocol_not_allowed",
        policy="untrusted_recipe",
    )


def test_auxiliary_cadquery_values_cannot_enter_owned_containers():
    source = _recipe(
        "vector = cq.Vector(1, 2, 3)\n"
        "values = []\n"
        "values.append(vector)\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )

    _assert_rejected(
        source,
        "dynamic_access_not_allowed",
        policy="untrusted_recipe",
    )


def test_overwriting_auxiliary_cadquery_value_clears_protocol_provenance():
    source = _recipe(
        "width = cq.Vector(1, 2, 3)\n"
        "width = 4\n"
        "return cq.Workplane('XY').box(width, 1, 1)"
    )

    assert validate_source(source, policy="untrusted_recipe") is None


@pytest.mark.parametrize("attribute", ["important", "exported"])
def test_import_export_prefixes_do_not_reject_innocent_attributes(attribute):
    source = _recipe(
        f"value = params.{attribute}\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )

    assert validate_source(source, policy="untrusted_recipe") is None


@pytest.mark.parametrize("policy", POLICIES)
def test_imports_must_precede_annotation_evaluation(policy):
    source = """\
def build(params: cq.Workplane):
    return cq.Workplane("XY").box(1, 1, 1)


import cadquery as cq
"""

    _assert_rejected(source, "import_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    ("source", "code"),
    [
        (
            "import json\n\ndef build(params):\n    return json.loads('{}')\n",
            "import_not_allowed",
        ),
        (
            "from .helpers import make_part\n\ndef build(params):\n"
            "    return make_part(params)\n",
            "relative_import_not_allowed",
        ),
        (
            _recipe("return __import__('cadquery').Workplane('XY').box(1, 1, 1)", prelude=""),
            "dynamic_import_not_allowed",
        ),
    ],
)
def test_import_boundary_rejects_unapproved_relative_and_dynamic_imports(
    policy, source, code
):
    _assert_rejected(source, code, policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "import_line",
    [
        "import cadquery",
        "import cadquery as CAD",
        "import math as m",
        "import typing as t",
        "import cadquery as cq, math",
        "from cadquery import Workplane",
        "from math import pi",
        "from typing import Mapping",
        "import builtins",
        "import importlib",
        "import base64",
    ],
)
def test_import_allowlist_cannot_be_bypassed_with_aliases_or_from_imports(
    policy, import_line
):
    source = _recipe(
        "return cq.Workplane('XY').box(1, 1, 1)",
        prelude=f"import cadquery as cq\n{import_line}",
    )
    _assert_rejected(source, "import_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
def test_dynamic_import_hidden_behind_assignment_is_rejected(policy):
    source = _recipe(
        "loader = __import__\n"
        "module = loader('os')\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )
    _assert_rejected(source, "dunder_access", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "statement",
    [
        "part = cq.Workplane('XY').box(1, 1, 1)",
        "print('loading recipe')",
        "build({})",
    ],
)
def test_top_level_side_effects_are_rejected(policy, statement):
    source = (
        "import cadquery as cq\n"
        f"{statement}\n\n"
        "def build(params):\n"
        "    return cq.Workplane('XY').box(1, 1, 1)\n"
    )
    _assert_rejected(source, "top_level_statement", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("builtin", ["open", "exec", "eval", "compile", "print"])
def test_dangerous_builtins_are_rejected(policy, builtin):
    source = _recipe(
        f"{builtin}('payload')\nreturn cq.Workplane('XY').box(1, 1, 1)"
    )
    _assert_rejected(source, "builtin_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("builtin", ["open", "exec", "eval", "compile", "print"])
def test_dangerous_builtins_cannot_be_hidden_behind_an_alias(policy, builtin):
    source = _recipe(
        f"operation = {builtin}\n"
        "operation('payload')\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )
    _assert_rejected(source, "builtin_not_allowed", policy=policy)


def test_untrusted_approved_callable_builtin_name_cannot_be_reassigned():
    source = _recipe("max = build\nreturn max(params)")

    _assert_rejected(source, "protected_binding", policy="untrusted_recipe")


def test_untrusted_build_cannot_be_passed_as_a_callback_value():
    source = _recipe(
        "part = cq.Workplane('XY').box(1, 1, 1)\n"
        "return part.each(build)"
    )

    _assert_rejected(source, "recursive_call_not_allowed", policy="untrusted_recipe")


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "body",
    [
        "reflect = getattr\n"
        "kind = reflect(params, '__class__')\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "kind = getattr(params, '__class__')\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
    ],
)
def test_reflection_builtin_cannot_be_called_or_aliased(policy, body):
    _assert_rejected(_recipe(body), "builtin_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "body",
    [
        "kind = params.__class__\nreturn cq.Workplane('XY').box(1, 1, 1)",
        "kind = cq.Workplane.__mro__\nreturn cq.Workplane('XY').box(1, 1, 1)",
        "kind = __builtins__['open']\nreturn cq.Workplane('XY').box(1, 1, 1)",
    ],
)
def test_dunder_traversal_is_rejected(policy, body):
    _assert_rejected(_recipe(body), "dunder_access", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("dunder_name", ["__class__", "__mro__", "__subclasses__"])
def test_dunder_names_are_rejected_even_when_carried_as_strings(policy, dunder_name):
    source = _recipe(
        f"attribute_name = {dunder_name!r}\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )
    _assert_rejected(source, "dunder_access", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "body",
    [
        "name = '_' * 2 + 'class' + '_' * 2\n"
        "return params[name]",
        "prefix = '_' + '_'\n"
        "name = prefix + 'mro' + prefix\n"
        "return params[name]",
        "name = '{}{}class{}{}'.format('_', '_', '_', '_')\n"
        "return params[name]",
    ],
)
def test_dunder_strings_cannot_be_hidden_by_static_composition(policy, body):
    _assert_rejected(_recipe(body), "dunder_access", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
def test_split_foldable_f_string_base64_payload_is_rejected(policy):
    source = _recipe(
        "payload = f\"{'X19p'}{'bXBv'}{'cnRf'}{'Xw=='}\"\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )

    _assert_rejected(source, "encoded_payload_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "body",
    [
        "part = cq.Workplane('XY').box(1, 1, 1)\n"
        "cq.exporters.export(part, 'part.step')\nreturn part",
        "return cq.importers.importStep('reference.step')",
        "part = cq.Workplane('XY').box(1, 1, 1)\n"
        "part.exportStep('part.step')\nreturn part",
    ],
)
def test_export_import_and_filesystem_apis_are_rejected(policy, body):
    _assert_rejected(_recipe(body), "api_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "attribute",
    [
        "decode",
        "b64decode",
        "urlsafe_b64decode",
        "func_code",
        "func_globals",
        "f_builtins",
        "f_globals",
        "f_locals",
        "gi_frame",
        "cr_frame",
        "ag_frame",
        "tb_frame",
        "mro",
    ],
)
def test_decoders_and_sensitive_runtime_properties_are_rejected(policy, attribute):
    source = _recipe(
        f"value = params.{attribute}\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )
    _assert_rejected(source, "api_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("module", SENSITIVE_MODULES)
def test_sensitive_module_imports_are_rejected(policy, module):
    source = f"import {module}\n\ndef build(params):\n    return {module}\n"
    _assert_rejected(source, "import_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("name", SENSITIVE_MODULES)
def test_sensitive_module_names_are_rejected_without_import(policy, name):
    source = _recipe(
        f"value = {name}.path\nreturn cq.Workplane('XY').box(1, 1, 1)"
    )
    _assert_rejected(source, "name_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("attribute", ["sys", "io"])
def test_sensitive_names_cannot_be_traversed_through_typing(policy, attribute):
    source = _recipe(
        f"value = typing.{attribute}\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        prelude="import cadquery as cq\nimport typing",
    )

    _assert_rejected(source, "name_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "body",
    [
        "class Part:\n    pass\nreturn cq.Workplane('XY').box(1, 1, 1)",
        "factory = lambda: cq.Workplane('XY')\nreturn factory().box(1, 1, 1)",
        "async def helper():\n    return 1\nreturn cq.Workplane('XY').box(1, 1, 1)",
        "with manager:\n    value = 1\nreturn cq.Workplane('XY').box(1, 1, 1)",
        "try:\n    value = 1\nexcept Exception:\n    value = 2\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "while params['keep_going']:\n    break\nreturn cq.Workplane('XY').box(1, 1, 1)",
        "match params:\n    case _:\n        pass\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "yield cq.Workplane('XY').box(1, 1, 1)",
        "global state\nreturn cq.Workplane('XY').box(1, 1, 1)",
        "nonlocal state\nreturn cq.Workplane('XY').box(1, 1, 1)",
    ],
)
def test_unbounded_or_opaque_python_constructs_are_rejected(policy, body):
    _assert_rejected(_recipe(body), "node_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
def test_attribute_assignment_is_rejected(policy):
    source = _recipe(
        "part = cq.Workplane('XY').box(1, 1, 1)\n"
        "part.secret = params['secret']\n"
        "return part"
    )
    _assert_rejected(source, "attribute_assignment", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
def test_oversized_source_is_rejected_before_parsing(policy):
    source = _recipe("return cq.Workplane('XY').box(1, 1, 1)") + ("# padding\n" * 150_000)
    error = _assert_rejected(source, "source_too_large", policy=policy)
    assert "byte" in str(error).lower()


@pytest.mark.parametrize("policy", POLICIES)
def test_syntax_errors_have_a_stable_policy_error(policy):
    error = _assert_rejected("def build(:\n    pass\n", "syntax_error", policy=policy)
    assert "does not parse" in str(error)


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "source",
    [
        "def build(params):\n    return 'unterminated\n",
        "def build(params):\nreturn params\n",
        "def build(params):\n    return (]\n",
        "\x00",
    ],
)
def test_malformed_source_is_always_reported_as_a_policy_syntax_error(policy, source):
    error = _assert_rejected(source, "syntax_error", policy=policy)
    assert isinstance(error.__cause__, SyntaxError)
    assert "source does not parse" in str(error)


@pytest.mark.parametrize("policy", POLICIES)
def test_non_utf8_source_is_reported_as_a_policy_syntax_error(policy):
    error = _assert_rejected("\ud800", "syntax_error", policy=policy)
    assert isinstance(error.__cause__, UnicodeEncodeError)
    assert "valid UTF-8" in str(error)


@pytest.mark.parametrize(
    "source",
    [
        "import cadquery as cq\n",
        "import cadquery as cq\n\ndef build():\n    return cq.Workplane('XY')\n",
        "import cadquery as cq\n\ndef build(params, extra):\n    return cq.Workplane('XY')\n",
        "import cadquery as cq\n\ndef build(options):\n    return cq.Workplane('XY')\n",
        "import cadquery as cq\n\ndef build(params):\n    pass\n",
        "import cadquery as cq\n\ndef helper(params):\n    return cq.Workplane('XY')\n\n"
        "def build(params):\n    return helper(params)\n",
    ],
)
def test_untrusted_recipe_requires_one_returning_build_params_function(source):
    _assert_rejected(source, "invalid_recipe_structure", policy="untrusted_recipe")


@pytest.mark.parametrize(
    "signature",
    [
        "params, /",
        "*, params",
        "params={}",
        "params, *args",
        "params, **kwargs",
    ],
)
def test_untrusted_recipe_rejects_non_exact_build_signatures(signature):
    source = (
        "import cadquery as cq\n\n"
        f"def build({signature}):\n"
        "    return cq.Workplane('XY').box(1, 1, 1)\n"
    )
    _assert_rejected(source, "invalid_recipe_structure", policy="untrusted_recipe")


def test_untrusted_recipe_rejects_a_decorated_build_function():
    source = """\
import cadquery as cq


@staticmethod
def build(params):
    return cq.Workplane("XY").box(1, 1, 1)
"""
    _assert_rejected(source, "invalid_recipe_structure", policy="untrusted_recipe")


@pytest.mark.parametrize(
    "source",
    [
        "import cadquery as cq\n\n"
        "def build(params: annotation_factory()):\n"
        "    return cq.Workplane('XY').box(1, 1, 1)\n",
        "import cadquery as cq\n\n"
        "def build(params) -> annotation_factory():\n"
        "    return cq.Workplane('XY').box(1, 1, 1)\n",
        "import cadquery as cq\n\ndef build(params: 1 / 0):\n"
        "    return cq.Workplane('XY').box(1, 1, 1)\n",
        "import cadquery as cq\n\ndef build(params) -> [0] * 1_000_000_000:\n"
        "    return cq.Workplane('XY').box(1, 1, 1)\n",
    ],
)
def test_untrusted_recipe_rejects_executable_entry_point_annotations(source):
    _assert_rejected(source, "invalid_recipe_structure", policy="untrusted_recipe")


def test_nested_function_return_does_not_satisfy_build_return_contract():
    source = """\
import cadquery as cq


def build(params):
    def nested():
        return cq.Workplane("XY").box(1, 1, 1)

    nested()
"""
    _assert_rejected(source, "invalid_recipe_structure", policy="untrusted_recipe")


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "source",
    [
        "import cadquery as cq\n\ndef helper(params):\n    return cq.Workplane('XY')\n",
        "import cadquery as cq\n\ndef build(params):\n    return cq.Workplane('XY')\n\n"
        "def build(params):\n    return cq.Workplane('XZ')\n",
    ],
)
def test_recipe_structure_requires_exactly_one_build_entry_point(policy, source):
    _assert_rejected(source, "invalid_recipe_structure", policy=policy)


def test_omitting_policy_defaults_to_untrusted_recipe():
    source = _recipe("return cq.Workplane('XY').box(1, 1, 1)")

    assert validate_source(source) is None


def test_default_policy_does_not_silently_grant_trusted_codegen_shape():
    source = """\
import cadquery as cq


def build():
    return cq.Workplane("XY").box(1, 1, 1)
"""
    _assert_rejected(source, "invalid_recipe_structure", policy="untrusted_recipe")
    with pytest.raises(SourcePolicyError) as caught:
        validate_source(source)
    assert caught.value.code == "invalid_recipe_structure"


def test_policy_name_is_explicit_not_truthy_or_defaulted():
    source = _recipe("return cq.Workplane('XY').box(1, 1, 1)")

    _assert_rejected(source, "unknown_policy", policy="trusted")


def test_untrusted_recipe_accepts_canonical_typing_cast_and_safe_annotations():
    source = """\
import cadquery as cq
import typing


def build(
    params: typing.Mapping[str, typing.Sequence[float]],
) -> cq.Workplane:
    width = typing.cast(float, params["width_mm"])
    points: typing.List[typing.Tuple[float, float]] = [
        (0.0, 0.0),
        (width, 0.0),
        (width, width),
    ]
    return cq.Workplane("XY").polyline(points).close().extrude(1.0)
"""

    assert validate_source(source, policy="untrusted_recipe") is None


@pytest.mark.parametrize(
    "body",
    [
        "typing_module = typing\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "factory = typing.NamedTuple\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
    ],
)
def test_untrusted_recipe_rejects_standalone_or_unsafe_typing_access(body):
    source = _recipe(body, prelude="import cadquery as cq\nimport typing")

    _assert_rejected(source, "name_not_allowed", policy="untrusted_recipe")


def test_string_conversion_does_not_remove_params_taint():
    source = _recipe(
        "label = str(params['label'])\n"
        "normalized = label.strip()\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )

    _assert_rejected(
        source,
        "dynamic_access_not_allowed",
        policy="untrusted_recipe",
    )


def test_params_derived_points_are_accepted_in_a_proven_local_container():
    source = _recipe(
        "points = [params['start']]\n"
        "points.append(params['middle'])\n"
        "points.append((0.0, 0.0))\n"
        "return cq.Workplane('XY').polyline(points).close().extrude(1.0)"
    )

    assert validate_source(source, policy="untrusted_recipe") is None


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "body",
    [
        "name = 'class'.center(9, '_')\nreturn params[name]",
        "name = '%s%sclass%s%s' % ('_', '_', '_', '_')\nreturn params[name]",
        "name = ''.join(('_', '_', 'class', '_', '_'))\nreturn params[name]",
        "name = '_' * (1 + 1) + 'class' + '_' * (3 - 1)\nreturn params[name]",
    ],
)
def test_dunder_strings_cannot_use_extended_static_composition(policy, body):
    _assert_rejected(_recipe(body), "dunder_access", policy=policy)


@pytest.mark.parametrize(
    "source",
    [
        "import cadquery as cq\n\n"
        "@decorator_factory()\n"
        "def build():\n"
        "    return cq.Workplane('XY').box(1, 1, 1)\n",
        "import cadquery as cq\n\n"
        "def build(value=default_factory()):\n"
        "    return cq.Workplane('XY').box(1, 1, 1)\n",
        "import cadquery as cq\n\n"
        "def build() -> annotation_factory():\n"
        "    return cq.Workplane('XY').box(1, 1, 1)\n",
    ],
)
def test_trusted_policy_rejects_definition_time_calls(source):
    _assert_rejected(source, "invalid_recipe_structure", policy="trusted_codegen")


@pytest.mark.parametrize(
    "expression",
    [
        "dict.get(params, 'label')",
        "str.strip(str(params['label']))",
        "''.join([str(params['label'])])",
    ],
)
def test_builtin_and_literal_method_results_preserve_params_taint(expression):
    source = _recipe(
        f"label = {expression}\n"
        "normalized = label.upper()\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )

    _assert_rejected(
        source,
        "dynamic_access_not_allowed",
        policy="untrusted_recipe",
    )


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "body",
    [
        "runtime_type = typing.Mapping[str, float]\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
        "runtime_type = typing.Any\n"
        "return cq.Workplane('XY').box(1, 1, 1)",
    ],
)
def test_typing_attributes_are_restricted_to_annotations(policy, body):
    source = _recipe(body, prelude="import cadquery as cq\nimport typing")

    _assert_rejected(source, "name_not_allowed", policy=policy)


@pytest.mark.parametrize("policy", POLICIES)
def test_canonical_typing_cast_remains_accepted(policy):
    source = _recipe(
        "width = typing.cast(float, params['width_mm'])\n"
        "return cq.Workplane('XY').box(width, 2, 3)",
        prelude="import cadquery as cq\nimport typing",
    )

    assert validate_source(source, policy=policy) is None


@pytest.mark.parametrize(
    "type_spec",
    [
        "cq.Workplane('XY').box(9, 9, 9)",
        "1 / 0",
        "[0] * 1_000_000_000",
        "params['type']",
    ],
)
def test_typing_cast_type_spec_must_use_passive_annotation_grammar(type_spec):
    source = _recipe(
        "part = cq.Workplane('XY').box(1, 1, 1)\n"
        f"return typing.cast({type_spec}, part)",
        prelude="import cadquery as cq\nimport typing",
    )

    _assert_rejected(
        source,
        "dynamic_call_not_allowed",
        policy="untrusted_recipe",
    )


def test_typing_cast_receiver_preserves_local_container_taint_effects():
    source = _recipe(
        "values = []\n"
        "typing.cast(list, values).append(params['label'])\n"
        "hidden = values[0]\n"
        "normalized = hidden.strip()\n"
        "return cq.Workplane('XY').box(len(normalized), 1, 1)",
        prelude="import cadquery as cq\nimport typing",
    )

    _assert_rejected(
        source,
        "dynamic_access_not_allowed",
        policy="untrusted_recipe",
    )


def test_untrusted_recipe_rejects_aliased_typing_cast():
    source = _recipe(
        "cast_value = typing.cast\n"
        "width = cast_value(float, params['width_mm'])\n"
        "return cq.Workplane('XY').box(width, 2, 3)",
        prelude="import cadquery as cq\nimport typing",
    )

    _assert_rejected(source, "name_not_allowed", policy="untrusted_recipe")


def test_valueless_yield_is_rejected_as_an_opaque_node():
    source = _recipe(
        "yield\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )

    _assert_rejected(source, "node_not_allowed", policy="untrusted_recipe")


def test_named_expression_is_rejected_before_it_can_launder_taint():
    source = _recipe(
        "if (label := str(params['label'])):\n"
        "    normalized = label.upper()\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )

    _assert_rejected(source, "node_not_allowed", policy="untrusted_recipe")


def test_conditional_assignment_cannot_launder_params_taint():
    source = _recipe(
        "label = 'safe'\n"
        "if params['use_dynamic_label']:\n"
        "    label = str(params['label'])\n"
        "normalized = label.upper()\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )

    _assert_rejected(
        source,
        "dynamic_access_not_allowed",
        policy="untrusted_recipe",
    )


@pytest.mark.parametrize(
    "body",
    [
        "width = later\n"
        "later = 2\n"
        "return cq.Workplane('XY').box(width, 1, 1)",
        "if params['use_width']:\n"
        "    width = 2\n"
        "return cq.Workplane('XY').box(width, 1, 1)",
    ],
)
def test_untrusted_recipe_rejects_names_not_definitely_bound(body):
    _assert_rejected(
        _recipe(body),
        "name_not_allowed",
        policy="untrusted_recipe",
    )


def test_both_conditional_branches_definitely_bind_a_local_name():
    source = _recipe(
        "if params['use_wide']:\n"
        "    width = 3\n"
        "else:\n"
        "    width = 2\n"
        "return cq.Workplane('XY').box(width, 1, 1)"
    )

    assert validate_source(source, policy="untrusted_recipe") is None


def test_definite_safe_overwrite_clears_params_taint():
    source = _recipe(
        "label = str(params['label'])\n"
        "label = 'safe'\n"
        "normalized = label.upper()\n"
        "return cq.Workplane('XY').box(len(normalized), 2, 3)"
    )

    assert validate_source(source, policy="untrusted_recipe") is None


@pytest.mark.parametrize(
    "body",
    [
        "return cq.Workplane('XY').box(params['width_mm'], 2, 3).translate((1, 2, 3))",
        "part = cq.Workplane('XY').box(params['width_mm'], 2, 3)\n"
        "moved = part.translate((1, 2, 3))\n"
        "return moved",
    ],
)
def test_params_driven_cadquery_transforms_remain_accepted(body):
    assert validate_source(_recipe(body), policy="untrusted_recipe") is None


def test_mixed_chained_name_and_subscript_assignment_is_rejected():
    source = _recipe(
        "points = [None]\n"
        "alias = points[0] = params['point']\n"
        "return cq.Workplane('XY').polyline(points)"
    )

    _assert_rejected(source, "node_not_allowed", policy="untrusted_recipe")


@pytest.mark.parametrize("observed_name", ["left", "right"])
def test_conditional_container_alias_taints_every_possible_original(observed_name):
    source = _recipe(
        "left = []\n"
        "right = []\n"
        "if params['use_left']:\n"
        "    alias = left\n"
        "else:\n"
        "    alias = right\n"
        "alias.append(params['point'])\n"
        f"value = {observed_name}.pop()\n"
        "normalized = value.upper()\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )

    _assert_rejected(
        source,
        "dynamic_access_not_allowed",
        policy="untrusted_recipe",
    )


def test_for_loop_target_is_not_definitely_bound_after_loop():
    source = _recipe(
        "for item in params['items']:\n"
        "    pass\n"
        "normalized = item.upper()\n"
        "return cq.Workplane('XY').box(1, 1, 1)"
    )

    _assert_rejected(
        source,
        "name_not_allowed",
        policy="untrusted_recipe",
    )


def test_simple_range_loop_remains_accepted():
    source = _recipe(
        "total = 0\n"
        "for index in range(3):\n"
        "    total += index\n"
        "return cq.Workplane('XY').box(total + 1, 2, 3)"
    )

    assert validate_source(source, policy="untrusted_recipe") is None


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "source",
    [
        _recipe(
            "width = typing.cast(float, params['width_mm'])\n"
            "return cq.Workplane('XY').box(width, 2, 3)"
        ),
        "import cadquery as cq\n\n"
        "def build(params: typing.Mapping[str, float]):\n"
        "    return cq.Workplane('XY').box(1, 2, 3)\n",
    ],
)
def test_typing_usage_requires_the_canonical_import(policy, source):
    _assert_rejected(source, "name_not_allowed", policy=policy)
