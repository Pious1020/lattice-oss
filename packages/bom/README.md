# bom

Generates the Bill of Materials for purchased and printed parts and provides a
deterministic, sourced fastener catalog.

## Fastener standards

`bom.standards` is the canonical API. Its frozen records cover:

- metric M2, M2.5, M3, M4, M5, M6, M8, M10, and M12;
- representative unified-inch UNC and UNF sizes from #4 through 3/8 inch;
- close, normal, and loose clearance; tap drills; head, recess, and driver
  envelopes; pitch, hand, class, and engagement policy;
- source-standard metadata and original units alongside normalized millimetres.

Normative ISO/ASME fields and Lattice manufacturing-policy fields are labeled
separately. Unsupported threads, fits, classes, hands, and product standards
raise typed errors; catalog resolution never chooses a nearby screw.

```python
from bom import get_clearance, get_fastener_standard, resolve_thread

record = get_fastener_standard("1/4-28 UNF")
hole_mm = get_clearance(record.thread.designation, "loose").mm
callout = resolve_thread(
    record.thread.designation,
    hand="LH",
    external_class="2A",
    internal_class="2B",
)
```

`bom.fasteners` and `bom.imperial` retain read-only tuple views and scalar
wrappers for existing consumers. Those views are generated from the canonical
catalog, and invalid fit names now fail instead of falling back to normal.

## Other public modules

- `bom.builder`: `build_bom`, `to_csv`, and `to_markdown`.
- `bom.graph_bom`: state-derived BOM generation and consistency checks.
- `bom.select`: immutable typed selection results plus the legacy dictionary
  wrapper `select_fastener`.

## Testing

```bash
uv run pytest -q packages/bom
uv run ruff check packages/bom
```
