import json
from pathlib import Path
import pytest

from design_state.models import parse_entity
from validator.checks import CheckContext
from validator.suite import run_suite, hard_failures

# Find all JSON fixture files
FIXTURES_DIR = Path(__file__).parent / "fixtures"
fixture_paths = sorted(list(FIXTURES_DIR.glob("*.json")))


@pytest.mark.parametrize("fixture_path", fixture_paths, ids=lambda p: p.name)
def test_golden_fixture(fixture_path: Path, tmp_path: Path):
    with open(fixture_path) as f:
        data = json.load(f)

    # Parse spec
    spec_data = data.get("spec")
    spec = parse_entity(spec_data) if spec_data else None

    # Parse interfaces
    interfaces_data = data.get("interfaces", {})
    interfaces = {k: parse_entity(v) for k, v in interfaces_data.items()}

    # Extract and modify facts to have valid exports (relative to tmp_path)
    facts = data.get("facts", {})
    if "exports" in facts:
        # Create a copy so we don't mutate the loaded JSON in place (though it's loaded per test)
        exports = dict(facts["exports"])
        for key, filename in list(exports.items()):
            p = tmp_path / filename
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("dummy export content")
            exports[key] = str(p)
        facts["exports"] = exports

    # Build CheckContext
    ctx = CheckContext(
        spec=spec,
        interfaces=interfaces,
        facts=facts,
    )

    # Run per_part suite
    results = run_suite("per_part", ctx)

    # Get set of actual hard-failure check names
    fails = hard_failures(results)
    actual_failed_checks = {f.check for f in fails}

    # Expectation
    expected_failed_checks = set(data.get("expect_hard_fail_checks", []))

    assert actual_failed_checks == expected_failed_checks
