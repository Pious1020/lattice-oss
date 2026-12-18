"""Public CAD runner API with isolation-safe lazy imports.

Contained entrypoints are launched with ``python -m cad_runner.<entrypoint>``.
Keeping this package initializer inert prevents those processes from importing
the measurement runner before they execute their narrowly scoped module.
"""

from __future__ import annotations

from importlib import import_module

_RUNNER_EXPORTS = {
    "CadResult",
    "run_generated_part_source",
    "run_interference",
    "run_part_script",
    "run_reference_step_facts",
    "verify_generated_step_artifact",
    "verify_generated_step_artifact_with_declared_structure",
}
_COMPILER_EXPORTS = {
    "CompilationResult",
    "CompilerInputError",
    "DEFAULT_COMPILATION_TIMEOUT_S",
    "compile_recipe",
}
_VERIFIER_EXPORTS = {
    "VerificationRunResult",
    "VerifierValidatorError",
    "verify_run",
}
__all__ = sorted(_RUNNER_EXPORTS | _COMPILER_EXPORTS | _VERIFIER_EXPORTS)


def __getattr__(name: str):
    if name in _RUNNER_EXPORTS:
        module_name = ".runner"
    elif name in _COMPILER_EXPORTS:
        module_name = ".compiler"
    elif name in _VERIFIER_EXPORTS:
        module_name = ".verifier_validator"
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
