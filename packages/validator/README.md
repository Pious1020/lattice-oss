# validator

Deterministic validation checks mapping component properties and physical features to design requirements.

## Public Modules & Functions

- **`validator.checks`**: Definitions of core check functions and execution context.
  - `CheckContext`: Holds spec, component, facts, joint stacks, and status.
  - `PER_PART_SUITE`, `ASSEMBLY_SUITE`, `RELEASE_SUITE`: Pre-defined lists of checks.
- **`validator.suite`**: Executes check suites and counts results.
  - `run_suite(name, ctx, run_id, start_index)`: Runs named suite.
  - `hard_failures(results)`: Filters hard fails.
  - `summarize(results)`: Counts statuses.
- **`validator.report`**: Formats results to markdown tables or JSON.
  - `results_to_markdown(results, title)`, `results_to_json(results)`.

## Usage

```python
from validator.checks import CheckContext
from validator.suite import run_suite
from validator.report import results_to_markdown

ctx = CheckContext(spec=part_spec, facts=geometry_facts)
results = run_suite("per_part", ctx)
md = results_to_markdown(results)
```

## Testing

```bash
uv run pytest packages/validator/tests -q
```
