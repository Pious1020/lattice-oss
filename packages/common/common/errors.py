"""Lattice error taxonomy. Raise these, not bare Exceptions, in engine code."""


class LatticeError(Exception):
    """Base for all engine errors."""


class StateError(LatticeError):
    """Invalid or inconsistent design state (dangling refs, bad ids)."""


class SolveError(LatticeError):
    """Assembly mate solving failed (over/under-constrained, cycles)."""


class GenerationError(LatticeError):
    """CAD IR or code generation failed."""


class ExecutionError(LatticeError):
    """CAD subprocess execution failed structurally (not a validation failure)."""


class ValidationFailed(LatticeError):
    """Run-level: hard checks failed after repair attempts exhausted."""

    def __init__(self, message: str, failures: list | None = None):
        super().__init__(message)
        self.failures = failures or []


class BudgetError(LatticeError):
    """Cost cap would be exceeded."""


class PackagingError(LatticeError):
    """Export package could not be assembled."""
