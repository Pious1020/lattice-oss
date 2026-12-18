"""Public, network-gated engineering research API."""

from .client import ResearchPolicy, SafeResearchClient
from .contracts import (
    CandidateFact,
    ClaimCitation,
    ReliableSearchOutcomeV1,
    ReadDocument,
    SearchBudgetV1,
    SearchCapabilitiesV1,
    SearchRequestV1,
    SearchResponse,
    SearchResult,
    SourceComparison,
)
from .document_acquisition import CancellationToken, SafeDocumentAcquirer
from .document_chunks import citation_for_chunk, validate_citation
from .document_contracts import (
    DOCUMENT_CHUNK_POLICY_VERSION,
    DOCUMENT_NORMALIZATION_VERSION,
    DOCUMENT_PARSE_POLICY_VERSION,
    DocumentCapabilities,
    DocumentIssue,
    DocumentIssueCode,
    DocumentLimits,
    DocumentOutcome,
    DocumentOutcomeStatus,
    DocumentPermissions,
    DocumentRequest,
    LocalAttachmentSource,
    NetworkPermission,
    OCRMode,
    ParsedDocument,
    RemoteDocumentSource,
)
from .document_parser import (
    SUPPORTED_PYPDF_VERSION,
    BoundedProcessRequest,
    BoundedProcessResult,
    BoundedProcessRunner,
    PypdfDocumentParser,
)
from .document_service import (
    DocumentOperationGovernor,
    DocumentReservationFailure,
    DocumentService,
)
from .facts import compare_sources, extract_candidate_facts
from .provider import (
    MissingResearchKeyError,
    ResearchProvider,
    ResearchProviderError,
    ZAIResearchProvider,
)
from .tool_provider import ResearchToolProvider
from .urls import UnsafeDestinationError

__all__ = [
    "CandidateFact",
    "CancellationToken",
    "ClaimCitation",
    "DOCUMENT_CHUNK_POLICY_VERSION",
    "DOCUMENT_NORMALIZATION_VERSION",
    "DOCUMENT_PARSE_POLICY_VERSION",
    "DocumentCapabilities",
    "DocumentIssue",
    "DocumentIssueCode",
    "DocumentLimits",
    "DocumentOperationGovernor",
    "DocumentOutcome",
    "DocumentOutcomeStatus",
    "DocumentPermissions",
    "DocumentRequest",
    "DocumentReservationFailure",
    "DocumentService",
    "LocalAttachmentSource",
    "MissingResearchKeyError",
    "NetworkPermission",
    "OCRMode",
    "ParsedDocument",
    "PypdfDocumentParser",
    "ReliableSearchOutcomeV1",
    "ReadDocument",
    "RemoteDocumentSource",
    "ResearchPolicy",
    "ResearchProvider",
    "ResearchProviderError",
    "ResearchToolProvider",
    "SafeResearchClient",
    "SafeDocumentAcquirer",
    "SearchBudgetV1",
    "SearchCapabilitiesV1",
    "SearchRequestV1",
    "SearchResponse",
    "SearchResult",
    "SourceComparison",
    "UnsafeDestinationError",
    "ZAIResearchProvider",
    "SUPPORTED_PYPDF_VERSION",
    "BoundedProcessRequest",
    "BoundedProcessResult",
    "BoundedProcessRunner",
    "citation_for_chunk",
    "compare_sources",
    "extract_candidate_facts",
    "validate_citation",
]
