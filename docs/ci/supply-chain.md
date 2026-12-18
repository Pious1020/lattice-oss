# Supply-chain evidence

The `Supply chain` workflow is intentionally separate from product test lanes. It
performs locked `uv` synchronization, exact-version Python (`pip-audit`) and Rust
(`cargo-audit`) vulnerability checks, and builds a Linux Rust release evidence
artifact with an external runner target directory. That artifact proves the
locked graph builds in the audit environment; it is not represented as the
shippable macOS dylib or app bundle. The uv bootstrap wheel and complete
`pip-audit` environment are installed from committed hash-locked requirement
sets. The auditor runs under the exact managed Python version used by the
workflow. The isolated PEP 517 build environment is constrained by a committed
hash-locked Hatchling closure; that closure receives its own vulnerability
report and SPDX document and is included in provenance. Python product audit input is a locked export with
workspace editables omitted. JavaScript auditing is run only for committed npm
`package-lock.json` files, using exact Node.js and npm versions. A committed
Yarn or pnpm lock fails with an explicit unsupported-tool diagnostic instead of
being misreported as audited; this repository currently has no JavaScript lock.

The workflow emits deterministic SPDX 2.3 dependency documents and a
`lattice-provenance-v1` statement. Python registry packages carry their locked
source-distribution URL and SHA-256, every permitted wheel or build-tool hash is
retained, and registry packages carry package URLs. Python and Rust documents
include exact dependency relationships from `uv.lock` and Cargo's resolved
metadata graph. Source-qualified identities prevent same-name/version records
from collapsing, while workspace Cargo IDs and checkout paths are normalized
out of the evidence. The documents are validated against the official SPDX 2.3
JSON schema. The deterministic creation time comes from the source commit.
Provenance records the source commit, runner
and toolchain, commands, lockfile hashes, artifact hashes, and SBOM hashes. It
does not claim a SLSA level. Machine-readable audit reports are staged before
the audit decision is enforced, so red vulnerability runs retain their
evidence. Evidence is uploaded with a seven-day retention period and immutable
action references. Cargo's JSON report records the RustSec database revision
used for the decision.
