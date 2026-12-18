"""Lattice CLI.

    lattice run <example-dir> [--break] [--run-id run-001]
    lattice validate <run-dir>
    lattice package <run-dir>
    lattice api [--port 8000]
    lattice env

`run` loads <dir>/state_builder.py (build_state() -> entities, joint_stacks) and
executes the generic DesignRunController — the CLI has no per-example logic.
`--break` asks the example dir for its demo fault (BREAK_FAULTS in state_builder,
falling back to the module's run.py behavior being unavailable -> error).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

from .controller import DesignRunController
from .recipe_selection import OrchestratorConfig


def _load_state_builder(example_dir: Path):
    sb = example_dir / "state_builder.py"
    if not sb.exists():
        raise SystemExit(f"no state_builder.py in {example_dir}")
    spec = importlib.util.spec_from_file_location(f"sb_{example_dir.name}", sb)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def cmd_run(args) -> int:
    example_dir = Path(args.target).resolve()
    mod = _load_state_builder(example_dir)
    entities, stacks = mod.build_state()
    faults = {}
    if args.inject_break:
        faults = getattr(mod, "BREAK_FAULTS", None) or {}
        if not faults:
            raise SystemExit(f"{example_dir.name} defines no BREAK_FAULTS in state_builder.py")
        print(f"fault(s) injected: { {k: [f.kind for f in v] for k, v in faults.items()} }")
    project = next((e.id for e in entities if e.type == "project"), example_dir.name)
    config = OrchestratorConfig()
    if args.enable_recipes:
        if args.recipe_store is None:
            raise SystemExit("--enable-recipes requires --recipe-store")
        from recipe_library import RecipeFeatureConfig, RecipeStore

        config = OrchestratorConfig(
            recipe_feature=RecipeFeatureConfig(enabled=True),
            recipe_store=RecipeStore(args.recipe_store),
        )
    ctrl = DesignRunController(
        run_id=args.run_id, project_id=project, entities=entities,
        out_dir=example_dir / "runs" / args.run_id,
        joint_stacks=stacks, faults=faults, config=config,
    )
    result = ctrl.execute()
    print(f"state: {result.state}  checks: {result.summary}")
    for r in result.results:
        if r.status == "fail":
            print(f"  FAIL {r.check}: {r.message}")
    print(f"run dir: {result.run_dir}")
    if result.package_path:
        print(f"package: {result.package_path}")
    return 0 if result.passed else 1


def cmd_validate(args) -> int:
    run_dir = Path(args.target).resolve()
    entities_dir = run_dir / "state" / "entities"
    if not entities_dir.exists():
        raise SystemExit(f"not a run dir (no state/entities): {run_dir}")
    results = [json.loads(p.read_text()) for p in sorted(entities_dir.glob("vr-*.json"))]
    fails = [r for r in results if r["severity"] == "hard" and r["status"] == "fail"]
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(f"validation results: {counts}")
    for f in fails:
        print(f"  FAIL {f['check']}: {f['message']}")
    return 1 if fails else 0


def cmd_package(args) -> int:
    from common.rundir import RunDir
    from design_state import DesignRun, StateStore
    from package_builder import build_run_package

    run_dir = Path(args.target).resolve()
    store = StateStore(run_dir / "state")
    runs = [e for e in store.all_entities() if isinstance(e, DesignRun)]
    run = runs[0] if runs else DesignRun(id="run-adhoc", project="prj-adhoc")
    pkg = build_run_package(RunDir(run_dir), run, store)
    print(f"package: {pkg}")
    return 0


def cmd_preview(args) -> int:
    from virtual_cad import write_viewer

    scene = Path(args.target).resolve()
    if scene.is_dir():  # accept a run dir
        scene = scene / "artifacts" / "scene.json"
    if not scene.exists():
        raise SystemExit(f"no scene.json at {scene}")
    out = write_viewer(scene)
    print(f"viewer: {out}")
    if not args.no_open:
        import webbrowser

        webbrowser.open(out.as_uri())
    return 0


def cmd_api(args) -> int:
    import uvicorn

    uvicorn.run("api.main:app", host="127.0.0.1", port=args.port)
    return 0


def cmd_env(_args) -> int:
    import os

    keys = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ONSHAPE_ACCESS_KEY", "ONSHAPE_SECRET_KEY"]
    for k in keys:
        print(f"{k}: {'set' if os.environ.get(k) else 'MISSING (see .env.example)'}")
    try:
        import cadquery
        print(f"cadquery: {cadquery.__version__}")
    except ImportError:
        print("cadquery: MISSING — run `uv sync --extra cad`")
    return 0


def _json_value(value: str):
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def cmd_clarifications(args) -> int:
    from .clarification_service import ClarificationService

    service = ClarificationService(args.state)
    if args.action == "inspect":
        payload = [
            question.model_dump(mode="json")
            for question in service.inspect(generation=args.generation)
        ]
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    if args.action in {"answer", "revise"}:
        if not args.question or args.value is None:
            raise SystemExit(f"clarifications {args.action} requires --question and --value")
        updated, answer, version = service.answer(
            args.question,
            _json_value(args.value),
            generation=args.generation,
            provenance=_json_value(args.provenance),
        )
        print(
            json.dumps(
                {
                    "question": updated.id,
                    "answer": answer.id,
                    "revision": answer.revision,
                    "state_version": version,
                },
                sort_keys=True,
            )
        )
        return 0
    if args.action == "reject-assumption":
        if not args.assumption:
            raise SystemExit("clarifications reject-assumption requires --assumption")
        assumption, version = service.reject_assumption(
            args.assumption,
            generation=args.generation,
            provenance=_json_value(args.provenance),
        )
        print(
            json.dumps(
                {
                    "assumption": assumption.id,
                    "status": assumption.status,
                    "revision": assumption.revision,
                    "state_version": version,
                },
                sort_keys=True,
            )
        )
        return 0
    status = service.resume_status(generation=args.generation)
    print(json.dumps(status, indent=2, sort_keys=True))
    return 0 if status["ready"] else 2


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="lattice", description="Lattice design-run engine")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="execute a design run from an example dir")
    r.add_argument("target")
    r.add_argument("--break", dest="inject_break", action="store_true")
    r.add_argument("--run-id", default="run-001")
    r.add_argument("--enable-recipes", action="store_true")
    r.add_argument("--recipe-store", type=Path)
    r.set_defaults(fn=cmd_run)
    v = sub.add_parser("validate", help="summarize validation results of a run dir")
    v.add_argument("target")
    v.set_defaults(fn=cmd_validate)
    k = sub.add_parser("package", help="(re)build package.zip for a run dir")
    k.add_argument("target")
    k.set_defaults(fn=cmd_package)
    pv = sub.add_parser("preview", help="build + open the 3D viewer for a run dir")
    pv.add_argument("target")
    pv.add_argument("--no-open", action="store_true")
    pv.set_defaults(fn=cmd_preview)
    a = sub.add_parser("api", help="start the API server")
    a.add_argument("--port", type=int, default=8000)
    a.set_defaults(fn=cmd_api)
    e = sub.add_parser("env", help="check environment/credentials")
    e.set_defaults(fn=cmd_env)
    c = sub.add_parser("clarifications", help="inspect or update clarification state")
    c.add_argument(
        "action",
        choices=["inspect", "answer", "revise", "reject-assumption", "resume"],
    )
    c.add_argument("--state", type=Path, required=True)
    c.add_argument("--generation", required=True)
    c.add_argument("--question")
    c.add_argument("--assumption")
    c.add_argument("--value")
    c.add_argument("--provenance", default='{"actor":"user","source":"cli"}')
    c.set_defaults(fn=cmd_clarifications)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
