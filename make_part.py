#!/usr/bin/env python
"""Make any part (or collection of parts) from a plain-English brief.

Usage:
    uv run python make_part.py "a bracket ... overall 60 x 40 x 20 mm"
    uv run python make_part.py --out ~/lattice-parts "two plates ... overall 90 x 40 x 5 mm"

When piping output through ``tail`` or ``tee``, enable shell ``pipefail`` so the
non-zero generator exit status is not replaced by the final pipeline command.

The model writes its own CadQuery code, runs it in the darwin-sandbox
containment profile, and the result is independently re-verified (STEP -> canonical
STL, per-body validity, envelope) before anything is written out.

With vision on (the default), the verified solid's seven canonical views are
then rendered and inspected by the vision model against the brief; any feature
the views do not visibly confirm (or a failed measurement) is fed back to the
author as repair guidance and the part is re-authored until the views confirm
it -- CADAM's render -> look -> rewrite loop. ``--no-vision`` is an
artifact-diagnostics mode only: it omits a mandatory publication adapter, so it
cannot produce a publishable result. The stated "overall N x M x K mm" envelope,
when present, is verified against the produced geometry.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from engineering_workspaces.artifacts import ContentAddressedArtifactStore
from model_router.clients.zai_client import ZAINetworkError
from model_router.router import Ledger, Router

from agent_orchestrator.generated_cad import (
    GeneratedCadExecutionError,
    GeneratedCadExecutor,
    GeneratedCadRequest,
    is_generated_cad_opt_in,
)
from agent_orchestrator.manufacturing import infer_manufacturing_process
from agent_orchestrator.verification_adapters import (
    ArtifactMeasurementRunner,
    ArtifactViewportCapture,
    build_vision_inspector,
)


def _slug(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())[:6]
    return "-".join(words) or "part"


# How many authoring attempts the CLI makes before giving up. Each retry feeds
# the prior failure reason back to the model as repair guidance, mirroring the
# interactive coordinator's verification-driven retry behavior.
MAX_ATTEMPTS = 5
# Provider transport failures are not geometry attempts. Retry them separately,
# but keep a finite outer bound because the provider client has already exhausted
# its own retry policy before the error reaches this CLI.
MAX_INFRASTRUCTURE_FAILURES = 3
# Keep repair feedback strictly under the executor's own limit and NUL-free.
_MAX_FEEDBACK_CHARS = 1900


def _sanitize_feedback(reason: str) -> str:
    """Make a failure reason safe to hand back as repair feedback.

    The executor rejects feedback that contains a NUL byte or exceeds its
    length bound, so strip NULs and truncate to a conservative limit.
    """
    cleaned = reason.replace("\x00", "")
    if len(cleaned) > _MAX_FEEDBACK_CHARS:
        cleaned = cleaned[:_MAX_FEEDBACK_CHARS]
    return cleaned


def _bounded_json(value: object, *, limit: int = 500) -> str:
    """Render strict, deterministic diagnostic data without flooding the prompt."""

    try:
        rendered = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        rendered = repr(value)
    if len(rendered) > limit:
        rendered = rendered[: limit - 3] + "..."
    return rendered.replace("\x00", "")


def _structured_repair_feedback(report: Mapping[str, Any] | None) -> str:
    """Name each observed defect, expected state, measurement, and location.

    Verification reports are the only independent evidence the next author sees.
    Preserve the report's quantitative fields instead of collapsing a failed check
    to its generic message.  When a verifier does not report a source or geometric
    location, say so explicitly rather than pretending the feedback is complete.
    """
    if not isinstance(report, Mapping):
        return ""

    def mapping_items(value: object) -> list[Mapping[str, Any]]:
        if not isinstance(value, (list, tuple)):
            return []
        return [item for item in value if isinstance(item, Mapping)]

    lines = ["Independent CAD verification gaps:"]
    for item in mapping_items(report.get("feature_inspections")):
        if item.get("status") != "fail":
            continue
        feature_id = str(item.get("feature_id") or "unknown-feature")
        note = str(item.get("note") or "visibly contradicted in the canonical views")
        lines.append(
            f"feature {feature_id}: {note}; evidence location=canonical multiview "
            "renders; source location=not reported by verifier"
        )

    for item in mapping_items(report.get("measured_checks")):
        if item.get("status") not in {"fail", "verified_wrong"}:
            continue
        check_id = str(item.get("check_id") or "unknown-check")
        message = str(item.get("message") or item.get("status") or "failed")
        expected = _bounded_json(item.get("expected", {}))
        actual = _bounded_json(item.get("actual", {}))
        location = item.get("failure_location_mm")
        location_text = (
            f"geometry location mm={_bounded_json(location, limit=160)}"
            if location is not None
            else "geometry/source location=not reported by verifier"
        )
        method = str(item.get("method") or item.get("tool_id") or "not reported")
        lines.append(
            f"check {check_id}: {message}; actual={actual}; expected={expected}; "
            f"method={method}; {location_text}"
        )

    if len(lines) == 1:
        return ""
    return _sanitize_feedback("\n".join(lines))


def _exception_chain(exc: BaseException) -> tuple[BaseException, ...]:
    chain: list[BaseException] = []
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or current.__context__
    return tuple(chain)


def _is_provider_transport_failure(exc: BaseException) -> bool:
    """Identify provider-rate-limit failures through their preserved exception chain."""

    return any(
        getattr(current, "provider_rate_limited", False) is True
        or getattr(current, "insufficient_balance", False) is True
        or isinstance(current, ZAINetworkError)
        for current in _exception_chain(exc)
    )


def _is_insufficient_balance(exc: BaseException) -> bool:
    """An unfunded provider account. Infrastructure, and NOT recoverable.

    Distinct from a rate limit: waiting cannot help, so the run must stop and
    say so rather than spending its repair budget or reporting a geometry
    failure. Measured live: Z.AI returns HTTP 429 with body code 1113
    ("Insufficient balance or no resource package"), which reads as a rate
    limit unless the body is inspected.
    """

    return any(
        getattr(current, "insufficient_balance", False) is True
        for current in _exception_chain(exc)
    )


def _is_containment_infrastructure_failure(exc: BaseException) -> bool:
    """Identify stable containment setup failures without masking CAD runtime errors."""

    for current in _exception_chain(exc):
        name = type(current).__name__
        message = str(current).casefold()
        if name in {"ContainmentUnavailable", "LinuxContainmentError"} or any(
            marker in message
            for marker in (
                "setup_error/containmentsetuperror",
                "containment is unavailable",
                "strong containment is unavailable",
            )
        ):
            return True
    return False


def _provider_retry_delay_s(exc: BaseException) -> float:
    """Return bounded provider retry advice, when the preserved cause carries it."""

    for current in _exception_chain(exc):
        value = getattr(current, "retry_after_s", None)
        if (
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and value >= 0.0
        ):
            return min(float(value), 30.0)
    return 0.0


def _default_vision_adapters() -> dict[str, Any]:
    """Build the live render/inspect/measure adapters for the vision loop.

    These are the exact adapters the coordinator wires in production: an
    independent STEP/STL viewport renderer, the Z.AI multiview inspector
    (keyed from ``ZAI_API_KEY``), and the artifact-global measurement runner.
    """
    return {
        "verification_capture": ArtifactViewportCapture(),
        "verification_inspector": build_vision_inspector(),
        "verification_measurements": ArtifactMeasurementRunner(),
    }


def build_executor(
    work: Path,
    *,
    artifact_store: Any,
    router: Any,
    vision: bool,
    adapter_factory: Callable[[], dict[str, Any]] = _default_vision_adapters,
    **executor_overrides: Any,
) -> GeneratedCadExecutor:
    """Construct the executor, wiring the vision self-correction loop when on.

    With ``vision`` enabled the executor renders the seven canonical views of
    the verified solid, has the inspector confirm each requested feature is
    visibly present, and re-authors on any visual or measured gap before it
    finalizes -- the same ``CADVerificationLoop`` the in-app coordinator runs.
    WITH VISION OFF NOTHING IS AUTHORED. An earlier version of this sentence said the
    executor "can run artifact diagnostics", and that is not what this path does: the
    adapter check in `generated_cad` raises before any part is built, so there are no
    artifacts to diagnose. Measured 2026-08-06 -- a 416-piece V8 reported "0/416 parts
    PUBLISHED, 0/416 geometry verified, $0.0000" with zero STEP files on disk, after
    twenty minutes. I read the old sentence, repeated it to the owner as "geometry is
    still measured", and launched the run on it.

    Use `publication_adapters_missing` to decide this where the configuration is chosen.

    ``executor_overrides`` are forwarded verbatim to :class:`GeneratedCadExecutor`
    (e.g. ``generation_loop_factory`` / ``artifact_verifier``) so the loop can be
    exercised with fixtures and no live model; the CLI passes none.
    """
    adapters = adapter_factory() if vision else {}
    return GeneratedCadExecutor(
        work / "gen",
        artifact_store=artifact_store,
        router=router,
        **adapters,
        **executor_overrides,
    )


def _print_verification_report(report: Mapping[str, Any]) -> None:
    """Show the render -> inspect -> measure verdicts the vision loop produced."""

    status = str(report.get("status", "unknown"))
    iteration = report.get("iteration")
    max_iterations = report.get("max_iterations")
    print(
        f"\n  Vision verification: {status.upper()} "
        f"(finalized on iteration {iteration}/{max_iterations})"
    )
    views = report.get("rendered_views") or []
    if views:
        view_ids = ", ".join(str(item.get("view_id")) for item in views)
        print(f"    canonical views rendered + inspected: {view_ids}")
    for feature in report.get("feature_inspections") or []:
        mark = "PASS" if feature.get("status") == "pass" else "FAIL"
        note = str(feature.get("note") or "").strip()
        line = f"    [{mark}] feature {feature.get('feature_id')}"
        print(f"{line}: {note}" if note else line)
    for check in report.get("measured_checks") or []:
        raw = check.get("status")
        mark = "PASS" if raw == "pass" else str(raw).upper()
        message = str(check.get("message") or "").strip()
        line = f"    [{mark}] check {check.get('check_id')}"
        print(f"{line}: {message}" if message else line)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate a part from a brief.")
    parser.add_argument("brief", help="what to make, including 'overall N x M x K mm'")
    parser.add_argument(
        "--out",
        default=str(Path.home() / "lattice-parts"),
        help="output directory (default: ~/lattice-parts)",
    )
    # A vision-mode attempt measures at roughly 220s, so the previous 280s
    # default funded exactly one. Attempt 2 then inherited a ~1.7s contained
    # wall limit and died on it, and attempts 3-5 expired awaiting a workspace.
    # MAX_ATTEMPTS was 5 in name only, which is why visual repair was measured
    # as non-converging: it never received a second real attempt.
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(MAX_ATTEMPTS * 300 + 120),
    )
    parser.add_argument(
        "--vision",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "render the verified part and have the vision model confirm each "
            "requested feature is visibly present, re-authoring until the views "
            "confirm it (default: on; --no-vision is diagnostic-only and cannot "
            "produce a publishable result)"
        ),
    )
    parser.add_argument(
        "--generation",
        default=None,
        help=(
            "pin the generation label instead of stamping wall-clock time. The "
            "workspace id is derived from (request, generation), so a timestamp "
            "makes every run a new workspace -- correct for ordinary use, and the "
            "reason a determinism check can never see two identical bundles. Pin it "
            "to compare runs; leave it alone otherwise."
        ),
    )
    args = parser.parse_args()

    brief = args.brief.strip()
    if not is_generated_cad_opt_in(brief):
        brief = f"Experimental generated CAD: {brief}"

    out_root = Path(args.out).expanduser()
    out_root.mkdir(parents=True, exist_ok=True)
    stamp = args.generation or time.strftime("%Y%m%d-%H%M%S")
    work = Path(os.path.realpath(out_root)) / f".work-{stamp}"
    work.mkdir(parents=True)

    store = ContentAddressedArtifactStore(work / "artifacts")
    router = Router(ledger=Ledger(path=work / "ledger.json"))
    try:
        executor = build_executor(
            work,
            artifact_store=store,
            router=router,
            vision=args.vision,
        )
    except Exception as exc:
        print(f"vision setup error: {exc}", file=sys.stderr)
        print(
            "\nTip: set ZAI_API_KEY for publishable vision verification; "
            "--no-vision is diagnostic-only and cannot publish.",
            file=sys.stderr,
        )
        return 2

    try:
        request = GeneratedCadRequest.from_text(brief)
    except GeneratedCadExecutionError as exc:  # pragma: no cover - defensive
        print(f"request error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"request error: {exc}", file=sys.stderr)
        print(
            "\nTip: state one clear overall envelope, e.g. 'overall 100 x 60 x 20 mm'.",
            file=sys.stderr,
        )
        return 2

    process = infer_manufacturing_process(request.brief)
    print(f"brief : {request.brief}")
    if process.process == "unknown":
        detail = (
            "multiple processes named"
            if process.status == "ambiguous"
            else "not stated"
        )
        print(
            "process: unresolved "
            f"({detail}) — process-specific constraints will be reported as not evaluated"
        )
    else:
        evidence = ", ".join(process.evidence)
        print(f"process: {process.process} (from: {evidence})")
    if request.overall_size_mm is not None:
        print(f"envelope: {request.overall_size_mm[0]} x {request.overall_size_mm[1]} "
              f"x {request.overall_size_mm[2]} mm (verified against the produced solid)")
    else:
        print("envelope: not stated — verified structurally (watertight, printable)")
    if args.vision:
        print("vision  : on — render → inspect → re-author until the views confirm it")
    else:
        print("vision  : off — diagnostic-only; publication remains unavailable")
    print("writing its own CadQuery, running contained, verifying...", flush=True)

    payload = request.to_payload()
    deadline = time.monotonic() + args.timeout
    t0 = time.monotonic()
    result = None
    prior_failure = ""
    last_error = ""
    previous_repairable_error: str | None = None
    last_report: Mapping[str, Any] | None = None
    attempts_made = 0
    infrastructure_failures = 0
    infrastructure_retries_for_attempt = 0
    terminal_nonrepairable = False
    terminal_infrastructure = False
    attempt = 1
    while attempt <= MAX_ATTEMPTS:
        execution_suffix = (
            ""
            if infrastructure_retries_for_attempt == 0
            else f"-infra{infrastructure_retries_for_attempt}"
        )
        try:
            result = executor.execute(
                payload,
                # ``generation`` is hashed into the executor's workspace key, so
                # varying it per attempt handed every retry a BRAND NEW, EMPTY
                # workspace.  That silently disabled repair: each attempt arrived
                # with no existing source, so expected_intent was forced back to
                # "create" and preserve_requirements to [], and the model
                # re-authored the whole part from scratch instead of patching the
                # previous candidate.  Measured consequence across three live
                # runs -- attempt 4 built a correctly filleted crown, attempt 5's
                # fresh source contained no crown construction at all.  Retries
                # could lose features that had already passed, so the loop
                # oscillated between failure classes rather than converging, and
                # it also explains the recurring "PatchBundle intent must be
                # create" rejections.
                #
                # The executor already supports stateful resume when this stays
                # stable (test_executor_resumes_from_retained_failed_source_on_retry);
                # only the CLI was throwing that capability away.  execution_id
                # stays call-specific so provider retries remain separately
                # auditable without changing the logical workspace.
                generation=stamp,
                execution_id=f"cli-{stamp}-a{attempt}{execution_suffix}",
                prior_failure=prior_failure,
                deadline=deadline,
            )
            attempts_made = attempt
            break
        except GeneratedCadExecutionError as exc:
            last_error = str(exc)
            last_report = exc.verification_report
            infrastructure_failure = _is_provider_transport_failure(
                exc
            ) or _is_containment_infrastructure_failure(exc)
            # Show the whole reason, not just its first line: repair feedback is
            # multi-line (a "gaps:" header followed by the per-feature findings
            # and the underlying build error), so printing line one alone hides
            # the actual cause and makes a failed run undiagnosable.
            detail = " | ".join(
                line.strip() for line in last_error.splitlines() if line.strip()
            )
            if len(detail) > 600:
                detail = detail[:600] + " ..."

            if _is_insufficient_balance(exc):
                # Waiting cannot fund an account. Retrying burns the deadline
                # and reports a geometry-shaped failure for a billing problem.
                print(
                    f"  attempt {attempt}/{MAX_ATTEMPTS} not_attempted "
                    f"({time.monotonic() - t0:.1f}s): provider account has "
                    f"insufficient balance -- recharge required, retrying "
                    f"cannot help: {detail}",
                    flush=True,
                )
                terminal_infrastructure = True
                break

            if infrastructure_failure:
                # Provider transport and containment setup say nothing about
                # geometry. Keep any prior feedback for this logical attempt and
                # incrementing ``attempt`` or replacing the feedback with a 429.
                infrastructure_failures += 1
                print(
                    f"  attempt {attempt}/{MAX_ATTEMPTS} not_attempted "
                    f"({time.monotonic() - t0:.1f}s, infrastructure failure "
                    f"{infrastructure_failures}/{MAX_INFRASTRUCTURE_FAILURES}; "
                    f"{attempts_made} repair attempts consumed): {detail}",
                    flush=True,
                )
                print(
                    "    next repair feedback: <unchanged; infrastructure is not a "
                    "geometry diagnosis>"
                )
                if infrastructure_failures >= MAX_INFRASTRUCTURE_FAILURES:
                    terminal_infrastructure = True
                    break
                delay = _provider_retry_delay_s(exc)
                if time.monotonic() + delay >= deadline:
                    terminal_infrastructure = True
                    break
                if delay:
                    time.sleep(delay)
                infrastructure_retries_for_attempt += 1
                continue

            attempts_made = attempt
            structured_feedback = _structured_repair_feedback(last_report)
            prior_failure = structured_feedback or _sanitize_feedback(last_error)
            outcome = (
                "non-repairable; required verification remains failed, stopping retries"
                if not exc.repairable
                else "repairable"
            )
            print(
                f"  attempt {attempt}/{MAX_ATTEMPTS} failed "
                f"({time.monotonic() - t0:.1f}s, {outcome}): {detail}",
                flush=True,
            )
            if exc.repairable:
                print("    next repair feedback:")
                for line in prior_failure.splitlines() or ["<empty>"]:
                    print(f"      {line}")
            if not exc.repairable:
                terminal_nonrepairable = True
                break
            if time.monotonic() >= deadline:
                # The remaining attempts cannot run any geometry; they would
                # return at the elapsed deadline and consume the repair budget
                # while reporting nothing new.
                terminal_infrastructure = True
                break
            if last_error == previous_repairable_error:
                # An identical message means the attempt produced no new
                # information, so further identical retries cannot converge.
                # Measured: a planning capability limit repeated five times in
                # 2.3s, spending the whole repair budget on one verdict.
                print(
                    "    stopping: this failure repeated unchanged, so further "
                    "attempts cannot produce new information",
                    flush=True,
                )
                terminal_nonrepairable = True
                break
            previous_repairable_error = last_error
            attempt += 1
            infrastructure_retries_for_attempt = 0

    if result is None:
        if terminal_infrastructure:
            print(
                f"\nNOT_ATTEMPTED after {infrastructure_failures} infrastructure "
                f"failures ({attempts_made}/{MAX_ATTEMPTS} repair attempts consumed, "
                f"{time.monotonic() - t0:.1f}s):\n  {last_error}",
                file=sys.stderr,
            )
        else:
            final_attempts = attempts_made if terminal_nonrepairable else MAX_ATTEMPTS
            terminal_note = (
                "\n  retries stopped because the executor marked this failure "
                "non-repairable; the part did not pass verification."
                if terminal_nonrepairable
                else ""
            )
            print(
                f"\nFAILED after {final_attempts} attempts "
                f"({time.monotonic() - t0:.1f}s):\n  {last_error}{terminal_note}",
                file=sys.stderr,
            )
        # When vision ran but never confirmed the part, surface the exact
        # per-view / per-feature verdicts so the defect is visible, not hidden.
        if last_report is not None:
            _print_verification_report(last_report)
        return 1

    dt = time.monotonic() - t0
    by_sha = {p.name.rsplit("-", 1)[-1].split(".")[0]: p
              for p in (work / "artifacts").glob("artifact-*") if p.is_file()}

    slug = _slug(request.brief)
    dest = out_root / f"{slug}-{stamp}"
    dest.mkdir()
    written: list[Path] = []
    manifest = None
    for art in result["artifacts"]:
        sha = art.get("sha256", "")
        src = by_sha.get(sha)
        if src is None:
            continue
        kind = art.get("kind")
        suffix = {"step": ".step", "stl": ".stl", "script": ".py",
                  "part_ir": ".json"}.get(kind, src.suffix)
        target = dest / f"{slug}{suffix}" if kind in {"step", "stl"} else dest / f"{kind}{suffix}"
        shutil.copy2(src, target)
        written.append(target)
        if kind == "part_ir":
            manifest = json.loads(src.read_bytes())

    # Retain the EXACT brief alongside the artifacts. `part_ir.json` keeps only
    # `brief_hash` and `request_sha256`, which prove WHICH request produced a part
    # if you already hold it but do not let anyone re-derive its requirements. So a
    # produced part could not be re-verified against what was asked for.
    #
    # Measured consequence: a post-hoc report that reconstructed the request from the
    # output directory name typed a 600 x 400 x 20 plate as 600 x 600 and declared a
    # correct part `verified_wrong`. A reconstructed request is not the request.
    brief_file = dest / "brief.txt"
    brief_file.write_text(request.brief + "\n", encoding="utf-8")
    written.append(brief_file)

    print(f"\nDONE in {dt:.1f}s")
    prov = result["output"]["execution_provenance"]
    cost = sum(u.get("usd", 0.0) for u in prov["model_usage"])
    print(f"  containment: {prov['containment_backend']}   cost: ${cost:.4f}")

    # When vision ran, the part was finalized only because the canonical views
    # confirmed it; show the per-view / per-feature verdicts that gated it.
    vision_report = result["output"].get("verification_report")
    if isinstance(vision_report, Mapping):
        _print_verification_report(vision_report)

    # Independently verified: everything below is measured geometry on the solid
    # that was actually produced (STEP -> canonical STL -> re-measured), not a
    # check of any claim in the brief.
    if manifest:
        facts = manifest.get("measured_facts", {}) or {}
        print("\n  Independently verified (measured on the produced solid):")
        print(f"    bodies: {facts.get('solid_count')}")
        volume = facts.get("volume_mm3")
        if isinstance(volume, (int, float)) and not isinstance(volume, bool):
            print(f"    volume: {volume:.1f} mm^3")
        bb = facts.get("bounding_box_mm") or {}
        if bb:
            print(f"    measured bbox: {bb.get('x_size', 0):.2f} x "
                  f"{bb.get('y_size', 0):.2f} x {bb.get('z_size', 0):.2f} mm")
        wall = facts.get("minimum_wall_thickness_mm")
        if isinstance(wall, (int, float)) and not isinstance(wall, bool):
            print(f"    minimum wall thickness: {wall:.2f} mm")
        watertight = facts.get("watertight")
        if watertight is not None:
            print(f"    watertight: {'yes' if watertight else 'no'}")
        mesh = facts.get("stl_mesh") or {}
        tris = mesh.get("triangle_count")
        if isinstance(tris, int) and not isinstance(tris, bool):
            edges = mesh.get("manifold_edge_count")
            edge_note = f", {edges} manifold edges" if isinstance(edges, int) else ""
            print(f"    canonical mesh: {tris} triangles{edge_note}")

    print(f"\n  files in {dest}:")
    for path in written:
        print(f"    {path.name}")
    # Prune the private working store; keep only the friendly output.
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
