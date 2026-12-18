# research-tools

Bounded, provenance-first search and PDF document handling for engineering
research. The keyed search adapter uses Z.AI Web Search, while policy v1 adds a
small disclosed query plan, local hard-filter enforcement, deterministic
ranking and domain diversity, conservative URL deduplication, bounded retries,
typed partial results, and a privacy-partitioned TTL cache. Tests inject every
provider and transport boundary.

The package treats retrieved content as untrusted evidence. Facts remain
candidates with claim-level citations; no result is silently promoted to a
verified dimension, shop capability, feed/speed, cost, safety decision, or
manufacturing approval.

## Public API

- `ZAIResearchProvider`: environment-keyed provider adapter that requires a
  governed `Router`. Search work is reserved and hash-audited through that
  boundary. The remote reader remains unavailable in production because the
  provider does not return the exact connected peer for every hop.
- `SafeResearchClient.search_reliable`: versioned search planning and execution
  through `SearchRequestV1`, `SearchBudgetV1`, and
  `ReliableSearchOutcomeV1`. Provider canonical and landing URLs remain
  unverified metadata; only the validated candidate URL may be fetched or
  cited.
- `DocumentService`: one governed `DocumentRequest` at a time through a
  mandatory operation governor, exact-byte acquisition, and an injected
  network-denied bounded child-process runner. Remote reads admit only public
  HTTPS PDF candidates; local attachments accept owned bytes, never paths, and
  structurally deny network and external transmission.
- `PypdfDocumentParser`: exact `pypdf 6.14.2` born-digital extraction with
  physical page boundaries, parser/policy identity, conservative normalization,
  page-local chunks, and independently hashed document, extraction, page,
  chunk, and excerpt identities.
- `citation_for_chunk` / `validate_citation`: construct and revalidate citations
  only from exact admitted page substrings and offsets.
- `extract_candidate_facts`: deterministic candidate extraction with citations.
- `compare_sources`: provenance-aware agreement/conflict reporting.

OCR is not bundled. Image-only pages report `ocr_unavailable`; mixed PDFs keep
useful embedded text as partial evidence. HTML/text page reading remains behind
the existing connected-peer-attestation contract and is not claimed by the PDF
service. See [`PDF_DOCUMENT_CONTRACT.md`](PDF_DOCUMENT_CONTRACT.md) for the
full trust and limitation contract.

The provider follows the official endpoint contracts:

- <https://docs.z.ai/api-reference/tools/web-search>
- <https://docs.z.ai/api-reference/tools/web-reader>

## Testing

```bash
uv run pytest -q packages/research-tools
```
