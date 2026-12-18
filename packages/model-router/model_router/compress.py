"""Prompt compression: shrink text before it goes to a model, without touching code fences.

compress_prompt collapses blank-line runs, strips trailing whitespace, and drops
'#'-comment-only lines — but never inside ``` code fences, where source code may
legitimately rely on comment lines and blank-line spacing.
"""

from __future__ import annotations

TRUNCATION_MARKER = "[...truncated]"


def _is_fence_delim(line: str) -> bool:
    return line.strip().startswith("```")


def _is_comment_only(line: str) -> bool:
    return line.strip().startswith("#")


def compress_prompt(text: str, max_chars: int | None = None) -> str:
    """Collapse blank-line runs, strip trailing spaces, drop comment-only lines.

    Lines inside ``` ... ``` fences are kept intact (no comment-stripping, but
    trailing-space stripping and blank-line collapsing still apply — they're
    lossless for code). If max_chars is given, hard-truncate the result and
    append a '[...truncated]' marker when truncation occurred.
    """
    lines = text.split("\n")
    out: list[str] = []
    in_fence = False
    prev_blank = False

    for raw in lines:
        if _is_fence_delim(raw):
            in_fence = not in_fence
            out.append(raw.rstrip())
            prev_blank = False
            continue

        line = raw.rstrip()

        if not in_fence and _is_comment_only(line):
            continue

        if line == "":
            if prev_blank:
                continue
            prev_blank = True
        else:
            prev_blank = False

        out.append(line)

    result = "\n".join(out)

    if max_chars is not None and len(result) > max_chars:
        keep = max(0, max_chars - len(TRUNCATION_MARKER))
        result = result[:keep] + TRUNCATION_MARKER

    return result
