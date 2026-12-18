#!/usr/bin/env bash
# Lattice dev environment setup (MB-05 fallback if the automated install failed)
set -euo pipefail
cd "$(dirname "$0")/.."
command -v uv >/dev/null || { echo "install uv first: https://docs.astral.sh/uv/"; exit 1; }
uv python install 3.12
uv sync --extra cad
uv run python -c "import cadquery; print('cadquery OK:', cadquery.__version__)"
uv run pytest -q
echo "environment ready"
