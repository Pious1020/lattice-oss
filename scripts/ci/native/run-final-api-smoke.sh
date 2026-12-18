#!/bin/zsh
set -euo pipefail

if [[ "$(uname -s)" != Darwin ]]; then
  print -u2 'final native API smoke requires Darwin'
  exit 2
fi

unset ZAI_API_KEY ANTHROPIC_API_KEY OPENAI_API_KEY

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
target_dir=${CARGO_TARGET_DIR:-"${RUNNER_TEMP:-${TMPDIR:-/tmp}}/lattice-cargo"}
scratch_root=${RUNNER_TEMP:-${TMPDIR:-/tmp}}
scratch_root=${scratch_root%/}
export CARGO_TARGET_DIR="$target_dir"
export MACOSX_DEPLOYMENT_TARGET=26.0
mkdir -p "$target_dir" "$scratch_root"

smoke_root=$(mktemp -d "$scratch_root/lattice-final-api.XXXXXX")
run_index="$smoke_root/state/runs/index.json"
port_file="$smoke_root/api.port"
api_log="$smoke_root/api.log"
api_pid=

process_group_exists() {
  python3 - "$1" <<'PY'
import os
import sys

try:
    os.killpg(int(sys.argv[1]), 0)
except ProcessLookupError:
    raise SystemExit(1)
except PermissionError:
    pass
PY
}

signal_process_group() {
  python3 - "$1" "$2" <<'PY'
import os
import signal
import sys

try:
    os.killpg(int(sys.argv[1]), getattr(signal, sys.argv[2]))
except ProcessLookupError:
    pass
PY
}

process_exists() {
  kill -0 "$1" 2>/dev/null
}

cleanup() {
  local exit_status=$?
  trap - EXIT HUP INT TERM
  if [[ -n "$api_pid" ]]; then
    for _ in {1..20}; do
      process_group_exists "$api_pid" && break
      process_exists "$api_pid" || break
      sleep 0.05
    done
    if process_group_exists "$api_pid"; then
      signal_process_group "$api_pid" SIGTERM
      for _ in {1..100}; do
        process_group_exists "$api_pid" || break
        sleep 0.1
      done
    fi
    if process_group_exists "$api_pid"; then
      signal_process_group "$api_pid" SIGKILL
    elif process_exists "$api_pid"; then
      kill -KILL "$api_pid"
    fi
    wait "$api_pid" 2>/dev/null || true
  fi
  if (( exit_status != 0 )) && [[ -f "$api_log" ]]; then
    print -u2 'final native API smoke server log:'
    tail -n 200 "$api_log" >&2
  fi
  if ! python3 "$repo_root/scripts/ci/safe_remove.py" \
    --target "$smoke_root" \
    --allowed-root "$scratch_root"; then
    print -u2 "WARNING: guarded cleanup left temporary data at $smoke_root"
  fi
  exit "$exit_status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

uv_bin=$(command -v uv 2>/dev/null || true)
if [[ -z "$uv_bin" ]]; then
  uv_bootstrap="$smoke_root/uv-bootstrap"
  python3 -m venv "$uv_bootstrap"
  PIP_CACHE_DIR="$smoke_root/pip-cache" \
    "$uv_bootstrap/bin/python" -m pip install \
    --disable-pip-version-check \
    --no-deps \
    --no-input \
    --only-binary=:all: \
    --require-hashes \
    -r "$repo_root/scripts/ci/supply_chain/uv-tool.lock"
  uv_bin="$uv_bootstrap/bin/uv"
fi

# Bind port zero inside the API process and hand the already-bound socket to
# uvicorn. This removes the usual choose-a-port/launch race while keeping every
# listener and durable file inside this smoke's owned process/state boundary.
server_code=$'import os\nimport socket\nfrom pathlib import Path\n\nhost = "127.0.0.1"\nlistener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\nlistener.bind((host, 0))\nlistener.listen(2048)\nport = listener.getsockname()[1]\nos.environ["LATTICE_API_BIND_HOST"] = host\nos.environ["LATTICE_API_BIND_PORT"] = str(port)\nfrom api.main import app\nimport uvicorn\nPath(os.environ["LATTICE_FINAL_API_PORT_FILE"]).write_text(str(port), encoding="ascii")\nconfig = uvicorn.Config(app, host=host, port=port, workers=1, proxy_headers=False, forwarded_allow_ips="", server_header=False)\nuvicorn.Server(config).run(sockets=[listener])\n'

cd "$repo_root"
env \
  -u ZAI_API_KEY \
  -u ANTHROPIC_API_KEY \
  -u OPENAI_API_KEY \
  -u LATTICE_API_BEARER_TOKEN \
  -u LATTICE_API_SYNC \
  -u LATTICE_DEMO \
  LATTICE_RUNS_INDEX="$run_index" \
  LATTICE_API_RETENTION_ENABLED=false \
  LATTICE_FINAL_API_PORT_FILE="$port_file" \
  NO_PROXY=127.0.0.1,localhost \
  no_proxy=127.0.0.1,localhost \
  python3 -c \
  'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' \
  "$uv_bin" run --isolated --locked --package lattice-api python -c "$server_code" \
  >"$api_log" 2>&1 &
api_pid=$!

deadline=$(( SECONDS + 180 ))
port=
ready=false
while (( SECONDS < deadline )); do
  if [[ -s "$port_file" ]]; then
    port=$(<"$port_file")
    if [[ "$port" == <1-65535> ]]; then
      if python3 - "$port" <<'PY' >/dev/null 2>&1
import json
import socket
import sys

with socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=1) as connection:
    connection.sendall(
        b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
    )
    response = bytearray()
    while True:
        chunk = connection.recv(4096)
        if not chunk:
            break
        response.extend(chunk)
headers, body = bytes(response).split(b"\r\n\r\n", 1)
assert headers.splitlines()[0].startswith(b"HTTP/1.1 200")
assert json.loads(body) == {"status": "ok", "service": "lattice-api"}
PY
      then
        ready=true
        break
      fi
    fi
  fi
  process_group_exists "$api_pid" || process_exists "$api_pid" || {
    print -u2 'actual Lattice API exited before becoming healthy'
    exit 1
  }
  sleep 0.1
done

if [[ "$ready" != true ]]; then
  print -u2 'timed out waiting for the actual Lattice API'
  exit 1
fi

base_url="http://127.0.0.1:$port"
env \
  -u ZAI_API_KEY \
  -u ANTHROPIC_API_KEY \
  -u OPENAI_API_KEY \
  -u LATTICE_API_BEARER_TOKEN \
  LATTICE_FINAL_API_BASE_URL="$base_url" \
  NO_PROXY=127.0.0.1,localhost \
  no_proxy=127.0.0.1,localhost \
  cargo test \
  --manifest-path apps/macos/Cargo.toml \
  --locked \
  --package lattice-swift-bridge \
  --test final_api_smoke \
  exported_bridge_reaches_actual_api \
  -- \
  --exact \
  --ignored \
  --nocapture

process_group_exists "$api_pid" || {
  print -u2 'native bridge shutdown terminated the external API'
  exit 1
}

print 'PASS: exported native bridge reached the actual provider-free local API'
