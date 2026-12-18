"""The CadQuery API as the installed library actually defines it.

WHY THIS EXISTS
The authoring model invents method signatures, and the only defence was prose. A real
bench failure, measured 2026-07-31:

    contained CAD execution failed (exec_error/TypeError):
    Workplane.extrude() got an unexpected keyword argument 'centered'

The authoring guidance already prohibited exactly that, in words -- "extrude() takes NO
'centered' kwarg" -- and the same guidance demonstrates `.box(..., centered=(True, True,
False))` a hundred lines earlier. Both statements are true: `box` really does take
`centered` and `extrude` really does not. Generalising from one to the other is the
obvious inference, and no amount of additional prose prevents it, because the prose is
not where the truth lives.

The truth lives in the installed package. `source_policy` already enumerates every
method an authored script may call, and it validates purely lexically -- it imports no
cadquery at all, so it cannot see that a keyword does not exist. This module closes that
gap by reading the signatures off the real objects.

WHAT IT REFUSES TO DO
It never guesses. A name that cannot be resolved, or a callable whose signature cannot
be read, is simply absent from the result rather than being described approximately. An
approximate API reference is worse than none: it would license a call that does not
exist, which is the failure being fixed.
"""

from __future__ import annotations

import inspect
from functools import lru_cache
from typing import Any

# Every class an authored script builds geometry on. Ordered, because a name defined on
# more than one of them resolves to the first -- `Workplane` is the fluent surface
# almost all authored code uses, so it wins.
_API_CLASS_NAMES: tuple[str, ...] = ("Workplane", "Sketch", "Assembly")


def _api_classes() -> tuple[Any, ...]:
    try:
        import cadquery as cq
    except Exception:  # noqa: BLE001 - no cadquery, no reference; never a hard failure
        return ()
    found = []
    for name in _API_CLASS_NAMES:
        obj = getattr(cq, name, None)
        if isinstance(obj, type):
            found.append(obj)
    return tuple(found)


@lru_cache(maxsize=1)
def cadquery_api_signatures() -> tuple[tuple[str, str], ...]:
    """``(method_name, signature)`` for every allowlisted method that resolves.

    Keyed off `source_policy`'s allowlist so the reference cannot drift from what the
    policy permits: a method the author is allowed to call is a method it is entitled
    to see the signature of, and one it may not call has no business being advertised.
    """

    from .source_policy import _ALLOWED_CAD_METHODS

    classes = _api_classes()
    if not classes:
        return ()
    resolved: list[tuple[str, str]] = []
    for name in sorted(_ALLOWED_CAD_METHODS):
        for owner in classes:
            attribute = getattr(owner, name, None)
            if not callable(attribute):
                continue
            try:
                signature = inspect.signature(attribute)
            except (TypeError, ValueError):
                break  # Unreadable here; do not fall through to a different class.
            text = str(signature)
            # `self` is noise in a reference the author reads as fluent calls.
            for prefix in ("(self: ~T, ", "(self, "):
                if text.startswith(prefix):
                    text = "(" + text[len(prefix) :]
                    break
            else:
                for exact in ("(self: ~T)", "(self)"):
                    if text.startswith(exact):
                        text = "()" + text[len(exact) :]
                        break
            resolved.append((name, text))
            break
    return tuple(resolved)


@lru_cache(maxsize=1)
def cadquery_keyword_arguments() -> tuple[tuple[str, frozenset[str], bool], ...]:
    """``(method, accepted_keywords, accepts_arbitrary_keywords)`` per method.

    `accepts_arbitrary_keywords` is the honesty valve: a method carrying ``**kwargs``
    accepts names this cannot enumerate, so no caller may treat an absent name as
    proof of a mistake.
    """

    from .source_policy import _ALLOWED_CAD_METHODS

    classes = _api_classes()
    if not classes:
        return ()
    out: list[tuple[str, frozenset[str], bool]] = []
    for name in sorted(_ALLOWED_CAD_METHODS):
        for owner in classes:
            attribute = getattr(owner, name, None)
            if not callable(attribute):
                continue
            try:
                signature = inspect.signature(attribute)
            except (TypeError, ValueError):
                break
            accepted = {
                parameter.name
                for parameter in signature.parameters.values()
                if parameter.kind
                in (
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.KEYWORD_ONLY,
                )
                and parameter.name != "self"
            }
            arbitrary = any(
                parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in signature.parameters.values()
            )
            out.append((name, frozenset(accepted), arbitrary))
            break
    return tuple(out)


def cadquery_api_reference(*, methods: int = 0) -> str:
    """The signature block to put in front of the authoring model.

    Returns an empty string when nothing resolves, so a caller can interpolate it
    unconditionally and a missing cadquery degrades to the previous behaviour rather
    than emitting a header promising a reference that is not there.
    """

    signatures = cadquery_api_signatures()
    if not signatures:
        return ""
    if methods > 0:
        signatures = signatures[:methods]
    lines = [
        "CADQUERY API, READ FROM THE INSTALLED LIBRARY. These are the real signatures.",
        "A keyword that does not appear here does not exist, and calling it raises",
        "TypeError and discards the whole candidate. Do not infer a keyword from a",
        "sibling method: `box` takes `centered`, `extrude` does not.",
        "",
    ]
    lines.extend(f"  {name}{signature}" for name, signature in signatures)
    return "\n".join(lines)
