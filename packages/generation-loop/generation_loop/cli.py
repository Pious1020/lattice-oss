"""Thin command-line wrapper around the reusable generation library."""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Sequence
from pathlib import Path

from .engine import GenerationLoop
from .models import PartBrief, PartResult, Verdict


def load_briefs(
    brief_dir: str | Path,
    *,
    output_root: str | Path,
    recipe_db_path: str | Path | None = None,
) -> tuple[PartBrief, ...]:
    """Load JSON objects or arrays from a brief-bank directory."""

    root = Path(brief_dir)
    if not root.is_dir():
        raise ValueError(f"briefs path is not a directory: {root}")
    loaded: list[PartBrief] = []
    for path in sorted(root.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        entries = payload if isinstance(payload, list) else [payload]
        if not all(isinstance(entry, dict) for entry in entries):
            raise ValueError(f"{path} must contain a brief object or array of brief objects")
        loaded.extend(
            PartBrief.from_mapping(
                entry,
                output_root=output_root,
                recipe_db_path=recipe_db_path,
            )
            for entry in entries
        )
    if not loaded:
        raise ValueError(f"no JSON briefs found in {root}")
    ids = [brief.brief_id for brief in loaded]
    if len(ids) != len(set(ids)):
        raise ValueError("brief bank contains duplicate brief_id values")
    return tuple(loaded)


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def write_scoreboard(results: Iterable[PartResult], output_root: str | Path) -> Path:
    """Write per-brief outcomes and aggregate pass rate."""

    result_list = list(results)
    output = Path(output_root)
    output.mkdir(parents=True, exist_ok=True)
    scoreboard = output / "scoreboard.md"
    pass_count = sum(result.verdict is Verdict.PASS for result in result_list)
    repairable_count = sum(
        result.verdict is Verdict.REPAIRABLE for result in result_list
    )
    fail_count = sum(result.verdict is Verdict.FAIL for result in result_list)
    total = len(result_list)
    pass_rate = pass_count / total if total else 0.0
    lines = [
        "# Generation Loop Scoreboard",
        "",
        f"- Briefs: {total}",
        f"- PASS: {pass_count}",
        f"- REPAIRABLE: {repairable_count}",
        f"- FAIL: {fail_count}",
        f"- Aggregate pass rate: {pass_rate:.1%}",
        "",
        "| Brief | Verdict | Attempts | Failure reasons | STEP | STL |",
        "|---|---:|---:|---|---|---|",
    ]
    for result in result_list:
        reasons = "; ".join(result.failure_reasons) or "—"
        step = str(result.step_path) if result.step_path is not None else "—"
        stl = str(result.stl_path) if result.stl_path is not None else "—"
        lines.append(
            "| "
            + " | ".join(
                _cell(value)
                for value in (
                    result.brief_id,
                    result.verdict.value,
                    result.attempt_count,
                    reasons,
                    step,
                    stl,
                )
            )
            + " |"
        )
    scoreboard.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return scoreboard


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m generation_loop",
        description="Generate, contain, measure, and admit mechanical part recipes.",
    )
    parser.add_argument("--briefs", type=Path, required=True, help="JSON brief-bank directory")
    parser.add_argument("--out", type=Path, required=True, help="run and scoreboard directory")
    parser.add_argument(
        "--recipe-db",
        type=Path,
        help="recipe database path (defaults to <out>/recipes.db)",
    )
    parser.add_argument(
        "--model-id",
        default=None,
        help="Z.AI model id (default: glm-5.2 or LATTICE_GENERATION_MODEL)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="process only the first N briefs (useful for smoke runs)",
    )
    return parser


def run_cli(
    args: argparse.Namespace,
    *,
    engine: GenerationLoop | None = None,
) -> tuple[PartResult, ...]:
    output = args.out.resolve()
    database = (args.recipe_db or (output / "recipes.db")).resolve()
    briefs = load_briefs(args.briefs, output_root=output, recipe_db_path=database)
    if args.limit is not None:
        if args.limit <= 0:
            raise ValueError("--limit must be positive")
        briefs = briefs[: args.limit]
    active_engine = engine or GenerationLoop.from_environment(model_id=args.model_id)
    results = tuple(active_engine.generate_part(brief) for brief in briefs)
    write_scoreboard(results, output)
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        run_cli(args)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    return 0
