import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Settings:
    runs_dir: Path
    max_run_cost_usd: float
    api_port: int
    anthropic_key: str | None
    onshape_keys: tuple | None


def load_settings(env=os.environ) -> Settings:
    """Load settings from the environment dictionary."""
    runs_dir_val = env.get("LATTICE_RUNS_DIR")
    if runs_dir_val is None:
        runs_dir = Path.cwd() / "runs"
    else:
        runs_dir = Path(runs_dir_val)

    max_cost_val = env.get("LATTICE_MAX_RUN_COST_USD")
    if max_cost_val is None:
        max_run_cost_usd = 25.0
    else:
        max_run_cost_usd = float(max_cost_val)

    port_val = env.get("LATTICE_API_PORT")
    if port_val is None:
        api_port = 8000
    else:
        api_port = int(port_val)

    anthropic_key = env.get("ANTHROPIC_API_KEY")
    if not anthropic_key:  # Treat empty string or None as None
        anthropic_key = None

    access_key = env.get("ONSHAPE_ACCESS_KEY")
    secret_key = env.get("ONSHAPE_SECRET_KEY")
    if access_key and secret_key:
        onshape_keys = (access_key, secret_key)
    else:
        onshape_keys = None

    return Settings(
        runs_dir=runs_dir,
        max_run_cost_usd=max_run_cost_usd,
        api_port=api_port,
        anthropic_key=anthropic_key,
        onshape_keys=onshape_keys,
    )
