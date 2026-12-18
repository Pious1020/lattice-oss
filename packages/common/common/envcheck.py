import os


def capability_report(env=os.environ) -> dict:
    """Assess the environment capabilities and return status and notes."""
    live_models = bool(env.get("ZAI_API_KEY"))

    access_key = env.get("ONSHAPE_ACCESS_KEY")
    secret_key = env.get("ONSHAPE_SECRET_KEY")
    onshape_live = bool(access_key and secret_key)

    try:
        import cadquery  # noqa: F401
        cad_kernel = True
    except ImportError:
        cad_kernel = False

    notes = []
    if not live_models:
        notes.append("Missing ZAI_API_KEY for optional live generation (MB-01)")
    if not onshape_live:
        notes.append("Missing ONSHAPE_ACCESS_KEY and/or ONSHAPE_SECRET_KEY for Onshape (MB-02)")
    if not cad_kernel:
        notes.append("cadquery is not importable, CAD kernel capability unavailable (MB-05)")

    return {
        "live_models": live_models,
        "live_model_provider": "zai" if live_models else None,
        "onshape_live": onshape_live,
        "cad_kernel": cad_kernel,
        "notes": notes,
    }
