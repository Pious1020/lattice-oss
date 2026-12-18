from __future__ import annotations

from typing import Any

from validator.checks import PROCESS_MIN_WALL_MM, CheckContext, _res, _target


def chk_printability(
    ctx: CheckContext, build_plate_mm: tuple[float, float] = (220.0, 220.0)
) -> list[Any]:
    if ctx.spec is None:
        return []
    if ctx.spec.process == "unknown":
        return [
            _res(
                "chk-printability",
                "soft",
                "not_evaluated",
                _target(ctx),
                {"process": "unknown"},
                "printability was not evaluated because the manufacturing process is unresolved",
            )
        ]
    if ctx.spec.process not in {"FDM", "SLA"}:
        return [
            _res(
                "chk-printability",
                "soft",
                "not_applicable",
                _target(ctx),
                {"process": ctx.spec.process},
                f"build-plate printability does not apply to {ctx.spec.process}",
            )
        ]
    bb = ctx.facts.get("bbox_mm")
    if not bb:
        return [_res("chk-printability", "soft", "skip", _target(ctx), {}, "no bbox facts")]

    dx = bb["max"][0] - bb["min"][0]
    dy = bb["max"][1] - bb["min"][1]
    dz = bb["max"][2] - bb["min"][2]

    warnings = []
    part_xy = sorted([dx, dy])
    plate_xy = sorted(build_plate_mm)
    if part_xy[0] > plate_xy[0] or part_xy[1] > plate_xy[1]:
        warnings.append(
            f"footprint {dx:.1f}x{dy:.1f} exceeds plate {build_plate_mm[0]}x{build_plate_mm[1]}"
        )

    if dz > 250.0:
        warnings.append(f"z-height {dz:.1f} > 250mm")

    min_xy = min(dx, dy)
    if min_xy > 0 and dz / min_xy > 5.0:
        warnings.append(f"aspect ratio dz/min(dx,dy) = {dz/min_xy:.1f} > 5 (tip-over risk)")

    ok = not warnings
    return [
        _res(
            "chk-printability",
            "soft",
            "pass" if ok else "warn",
            _target(ctx),
            {"dx": dx, "dy": dy, "dz": dz},
            "printability ok" if ok else "; ".join(warnings),
        )
    ]


def chk_overbuilt(ctx: CheckContext) -> list[Any]:
    if not ctx.spec:
        return []
    min_wall = PROCESS_MIN_WALL_MM.get(ctx.spec.process)
    if min_wall is None:
        return [
            _res(
                "chk-overbuilt",
                "soft",
                "not_evaluated",
                _target(ctx),
                {"process": ctx.spec.process, "max_allowed_mm": None},
                "overbuilt-wall guidance was not evaluated because no process baseline applies",
            )
        ]
    limit = 3.0 * min_wall
    thick = {
        k: v
        for k, v in ctx.spec.parameters.items()
        if ("wall" in k or "thickness" in k) and v > limit
    }
    ok = not thick
    return [
        _res(
            "chk-overbuilt",
            "soft",
            "pass" if ok else "warn",
            _target(ctx),
            {"max_allowed_mm": limit, "violations": thick},
            "no overbuilt walls"
            if ok
            else f"parameters exceed 3x process minimum ({limit}mm): {thick}",
        )
    ]


def chk_cost_estimate(ctx: CheckContext, budget_usd: float | None = None) -> list[Any]:
    vol = ctx.facts.get("volume_mm3", 0.0)
    fastener_count = len(ctx.fasteners)
    cost = vol * 0.00005 + fastener_count * 0.08

    ok = True
    warnings = []
    if budget_usd is not None and cost > budget_usd:
        ok = False
        warnings.append(f"cost ${cost:.2f} exceeds budget ${budget_usd:.2f}")

    return [
        _res(
            "chk-cost-estimate",
            "soft",
            "pass" if ok else "warn",
            _target(ctx),
            {"volume_mm3": vol, "fastener_count": fastener_count, "cost_usd": cost},
            f"cost ${cost:.2f} within budget" if ok else "; ".join(warnings),
        )
    ]
