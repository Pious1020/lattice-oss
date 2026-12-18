"""Traceable, page-level source metadata used by findings.

Only concise paraphrases are stored; no personal filesystem paths are embedded.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class SourceReference:
    source: str
    page: int | None
    paraphrase: str
    locator: str = ""


_PARAPHRASES = (
    "Concurrent DFM/DFA reasoning considers design and manufacturing together.",
    "Geometry, tolerance, material, process, volume, and cost interact.",
    "Simplify designs; use standard parts/materials and the widest functional tolerance.",
    "Reduce parts, choose an assembly method, and account for production volume.",
    "Automation uses suitable hardware, fixtures, and handling features.",
    "Manual efficiency uses 3 times theoretical minimum parts divided by total time.",
    "Assembly analysis weighs handling and insertion effort and repeatability.",
    "Three minimum-part questions ask about relative motion, different material, and service separation.",
    "The baseline piston example identifies part-count and assembly-time improvement opportunities.",
    "The redesigned piston example shows the same theoretical minimum with fewer operations.",
    "Minimize part count, fastener varieties, and use multifunctional or near-net parts.",
    "Eliminate adjustments and provide self-location and alignment features.",
    "Self-location supports assembly; provide access and visibility for each operation.",
    "Provide access; prevent nesting and tangling; address sharp, flexible, and misoriented parts.",
    "Prefer single-axis assembly; use symmetry or deliberate asymmetry to prevent errors.",
)

SOURCE_REFERENCES = tuple(
    SourceReference("IELM 317 DFM/DFA lecture notes", page, text, f"p. {page}")
    for page, text in enumerate(_PARAPHRASES, start=1)
) + (
    SourceReference(
        "Quality-One DFM/DFA guidance (owner-provided requirements)",
        None,
        "Owner requirements cover handling, process capability, fastener reduction, serviceability, and automation checks.",
        "owner-provided Goal requirements",
    ),
)


def source_metadata() -> tuple[dict[str, object], ...]:
    """Return serializable source records for audit logs and API responses."""
    return tuple({"source": s.source, "page": s.page, "locator": s.locator, "paraphrase": s.paraphrase} for s in SOURCE_REFERENCES)


SOURCE_METADATA = source_metadata()
