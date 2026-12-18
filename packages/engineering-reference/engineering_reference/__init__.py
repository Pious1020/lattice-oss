"""Open, hash-bound candidate engineering reference facts."""

from .build import build_corpus
from .contracts import FactConflict, QuarantineRecord, ReferenceFact, SourceCitation
from .lookup import (
    AmbiguousThreadDesignationError,
    CorpusCoverage,
    EngineeringReferenceCorpus,
    EngineeringReferenceLookupError,
    HoleDiameterReference,
    MalformedThreadDesignationError,
    ReferenceDataNotInCorpusError,
    RetrievedFact,
    ThreadDesignationNotInCorpusError,
    ThreadReference,
    corpus_coverage,
    default_corpus,
    lookup_clearance_hole,
    lookup_tapped_hole,
    lookup_thread,
    resolve_thread_designation,
)

__all__ = [
    "AmbiguousThreadDesignationError",
    "CorpusCoverage",
    "EngineeringReferenceCorpus",
    "EngineeringReferenceLookupError",
    "FactConflict",
    "HoleDiameterReference",
    "MalformedThreadDesignationError",
    "QuarantineRecord",
    "ReferenceDataNotInCorpusError",
    "ReferenceFact",
    "RetrievedFact",
    "SourceCitation",
    "ThreadDesignationNotInCorpusError",
    "ThreadReference",
    "build_corpus",
    "corpus_coverage",
    "default_corpus",
    "lookup_clearance_hole",
    "lookup_tapped_hole",
    "lookup_thread",
    "resolve_thread_designation",
]
