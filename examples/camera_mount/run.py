"""Camera mount — thin client of the generic engine.

    uv run python examples/camera_mount/run.py            # normal run
    uv run python examples/camera_mount/run.py --break    # inject IR fault -> validator
                                                          # catches -> repair regenerates

All CAD is generated from design state via cad_ir + cad_generation; there is no
hand-written geometry here. See state_builder.py for the design state (input data).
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
        print("!! fault injected at IR level: camera insert holes shifted +3mm X")
    run_dir = Path(out_dir) if out_dir is not None else HERE / "runs" / "run-001"
    ctrl = DesignRunController(
        run_id="run-001", project_id="prj-cam-mount-01", entities=entities,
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
