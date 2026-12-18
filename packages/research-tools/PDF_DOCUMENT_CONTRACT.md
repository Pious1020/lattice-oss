# PDF document contract v1

The PDF lane turns one explicitly authorized source into bounded, page-addressable,
untrusted evidence. It does not crawl, follow links embedded in documents, execute PDF
actions, extract attachments, or transmit local bytes to a provider.

## Public seam

`DocumentService.capabilities()` reports configuration separately from operational
availability. In particular, the exact parser dependency, operation governor, and
network-denied bounded process runner must all be operational before `read()` claims
document-read availability.

`DocumentService.read()` accepts a `DocumentRequest` containing exactly one tagged source:

- `RemoteDocumentSource.url` is the only acquisition candidate. Search-provider canonical
  URLs, landing URLs, titles, snippets, and media hints are discovery metadata, never fetch
  authority. Every candidate and redirect is independently revalidated.
- `LocalAttachmentSource` contains ownership-bound immutable bytes, an expected SHA-256,
  an opaque owner capability, and a leaf display name. It has no path and structurally
  denies network and external transmission.

Remote reads require `EXPLICIT_PUBLIC_HTTPS`. Local reads require network denial. Remote
OCR and external transmission are unsupported and denied in every request.

An injected operation governor reserves capacity before acquisition or parsing. An injected
bounded child runner must enforce the absolute deadline, cancellation, CPU, memory, output,
open-file and process-count limits, deny network, restrict readable paths to the private stage,
provide no writable paths, and kill the complete process tree. Parser preflight happens before
remote acquisition, so unavailable containment or parser dependencies spend no network bytes.

## Acquisition and provenance

Remote acquisition permits public HTTPS only and uses manual redirects, public-address DNS
validation before and after request headers and again after the body, an attested connected
peer pinned to the selected address, identity encoding, strict Content-Length parsing, streaming
byte limits, PDF magic and MIME evidence, private temporary storage, and streaming SHA-256.
No cookies, credentials, proxies, or ambient authorization headers are used.

Local attachment parsing makes no network call. Temporary data is an exact private file in a
fresh directory and is removed when the read finishes. Public outcomes never include a local
path, attachment bytes, or owner capability.

The exact raw-byte `document_sha256` is distinct from:

- the versioned canonical page-text `extraction_sha256`;
- each exact page-text hash;
- deterministic single-page chunk identities and hashes; and
- exact excerpt hashes and offsets.

Same bytes acquired from different URLs retain distinct source identities. Same titles with
different bytes retain distinct document and chunk identities.

## Parsing and citations

The primary parser is exactly `pypdf 6.14.2`, invoked only in the injected bounded child.
It preserves physical one-based pages, uses conservative NFC/line normalization, retains
hyphenation, bounds pages/objects/text/output, and records parser and policy versions. Active
content is untrusted metadata only. Image-only pages contain no invented text.

OCR has no bundled backend. `if_available` and `required` therefore report page-level
`ocr_unavailable` when embedded text is absent. Mixed documents preserve useful embedded text
as `partial`; a document with no useful text is `unavailable` (or `failed` when OCR is explicitly
disabled).

A citation can be created only from an admitted chunk. Validation rechecks source identity,
document/extraction/parser/page/chunk hashes, the chunk's exact page substring, excerpt offsets
and bytes, retrieval time, and OCR status. Flattened provider text cannot claim PDF page numbers.

Terminal statuses are `complete`, `partial`, `unavailable`, `failed`, and `canceled`. Typed
issues and usage accompany every outcome; one unavailable optional capability is never reported
as successful parsing.
