# Product evidence records

This directory separates retained evidence from the current product-status
decision in [`../status/product-status.v1.json`](../status/product-status.v1.json).

- `historical/` contains dated observations from earlier commits. Historical
  results never become current capability claims automatically.
- `schemas/` defines the import contract for later independent downstream and
  physical evidence.

There are no current print, inspection, supplier, downstream-CAD, load-test, or
manufacturing-approval records. Missing evidence stays missing. An importer
must validate a record against the schema, bind it to exact generation/input
and artifact hashes, and then update the status source through review. Lattice
does not self-approve manufacturing evidence.
