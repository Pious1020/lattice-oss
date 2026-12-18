"""Electronics enclosure — thin client of the generic engine.

    uv run python examples/electronics_enclosure/run.py            # normal run
    uv run python examples/electronics_enclosure/run.py --break    # drop lid holes at IR
                                                                   # level -> caught -> repaired
"""

import argparse
import sys
from pathlib import Path

from agent_orchestrator import DesignRunController

sys.path.insert(0, str(Path(__file__).parent))
from state_builder import BREAK_FAULTS, build_state  # noqa: E402

HERE = Path(__file__).parent


def main(inject_fault: bool = False, out_dir: str | Path | None = None) -> int:
    entities, stacks = build_state()
    faults = {}
    if inject_fault:
        faults = BREAK_FAULTS
        print("!! fault injected at IR level: lid mounting holes silently dropped")
    run_dir = Path(out_dir) if out_dir is not None else HERE / "runs" / "run-001"
    ctrl = DesignRunController(
        run_id="run-001", project_id="prj-enclosure-01", entities=entities,
        out_dir=run_dir, joint_stacks=stacks, faults=faults,
    )
    result = ctrl.execute()
    print(f"state: {result.state}  checks: {result.summary}")
    for r in result.results:
        if r.status == "fail":
            print(f"  FAIL {r.check}: {r.message}")
    if result.package_path:
        print(f"package: {result.package_path}")
    return 0 if result.passed else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--break", dest="inject_fault", action="store_true")
    parser.add_argument("--out-dir", type=Path)
    args = parser.parse_args()
    raise SystemExit(main(inject_fault=args.inject_fault, out_dir=args.out_dir))
