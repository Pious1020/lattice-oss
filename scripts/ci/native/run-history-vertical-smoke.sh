#!/bin/zsh
set -euo pipefail

if [[ "$(uname -s)" != Darwin ]]; then
  print -u2 'native history vertical smoke requires Darwin'
  exit 2
fi

unset ZAI_API_KEY ANTHROPIC_API_KEY OPENAI_API_KEY
unset LATTICE_API_BEARER_TOKEN LATTICE_API_SYNC LATTICE_DEMO
unset GIT_ASKPASS SSH_ASKPASS GIT_SSH_COMMAND GIT_SSH
unset GIT_CONFIG_GLOBAL GIT_CONFIG_SYSTEM GIT_CONFIG_NOSYSTEM GIT_CONFIG_COUNT
unset GIT_CONFIG_PARAMETERS
unset GIT_DIR GIT_WORK_TREE GIT_CEILING_DIRECTORIES GIT_ALTERNATE_OBJECT_DIRECTORIES
for git_config_parameter in ${(k)parameters}; do
  if [[ "$git_config_parameter" == GIT_CONFIG_KEY_* || \
        "$git_config_parameter" == GIT_CONFIG_VALUE_* ]]; then
    unset "$git_config_parameter"
  fi
done
unset git_config_parameter

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
target_dir=${CARGO_TARGET_DIR:-"${RUNNER_TEMP:-${TMPDIR:-/tmp}}/lattice-cargo"}
scratch_root=${RUNNER_TEMP:-${TMPDIR:-/tmp}}
scratch_root=${scratch_root%/}
export CARGO_TARGET_DIR="$target_dir"
export MACOSX_DEPLOYMENT_TARGET=26.0
mkdir -p "$target_dir" "$scratch_root"
scratch_root=$(CDPATH= cd -- "$scratch_root" && pwd -P)

evidence_root="$scratch_root/lattice-native-history-evidence"
if [[ -e "$evidence_root" || -L "$evidence_root" ]]; then
  python3 "$repo_root/scripts/ci/safe_remove.py" \
    --target "$evidence_root" \
    --allowed-root "$scratch_root" \
    >/dev/null
fi
mkdir -m 0700 "$evidence_root"

smoke_root=$(mktemp -d "$scratch_root/lattice-history-vertical.XXXXXX")
smoke_root=$(CDPATH= cd -- "$smoke_root" && pwd -P)
run_index="$smoke_root/state/runs/index.json"
remote_root="$smoke_root/remote-peer"
port_file="$smoke_root/api.port"
request_journal="$smoke_root/request-journal.jsonl"
api_log="$smoke_root/api.log"
sandbox_profile="$smoke_root/no-public-network.sb"
egress_guard_root="$smoke_root/python-no-public-network"
egress_guard="$egress_guard_root/sitecustomize.py"
egress_guard_journal="$smoke_root/python-egress-guard-pids"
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

api_is_healthy() {
  python3 - "$1" <<'PY' >/dev/null 2>&1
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
      # The API's normal shutdown deadline is 30 seconds. Give it a bounded
      # interval beyond that deadline before escalating to SIGKILL.
      for _ in {1..350}; do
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
    print -u2 'native history vertical API log:'
    tail -n 200 "$api_log" >&2
  fi
  if [[ -e "$smoke_root" || -L "$smoke_root" ]]; then
    if ! python3 "$repo_root/scripts/ci/safe_remove.py" \
      --target "$smoke_root" \
      --allowed-root "$scratch_root" \
      >/dev/null; then
      print -u2 "WARNING: guarded cleanup left temporary data at $smoke_root"
      exit_status=1
    fi
  fi
  exit "$exit_status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

uv_bin=$(command -v uv 2>/dev/null || true)
if [[ -z "$uv_bin" || ! -x "$uv_bin" ]]; then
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
if [[ ! -x /usr/bin/sandbox-exec ]]; then
  print -u2 'native history vertical smoke requires macOS sandbox-exec'
  exit 2
fi

python3 - "$sandbox_profile" <<'PY'
from pathlib import Path
import sys

Path(sys.argv[1]).write_text(
    '(version 1)\n'
    '(allow default)\n'
    '(deny network-outbound (require-not (remote ip "localhost:*")))\n',
    encoding="ascii",
)
PY
chmod 0600 "$sandbox_profile"

mkdir -m 0700 "$egress_guard_root"
python3 - "$egress_guard" <<'PY'
from pathlib import Path
import sys

Path(sys.argv[1]).write_text(
    '''from __future__ import annotations

import errno
import ipaddress
import os
import socket
import stat
import sys


def _loopback_host(host):
    if host is None:
        return True
    if isinstance(host, bytes):
        try:
            host = host.decode("ascii")
        except UnicodeDecodeError:
            return False
    if not isinstance(host, str):
        return False
    if host.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _loopback_address(address):
    if isinstance(address, str):
        return True
    return isinstance(address, tuple) and bool(address) and _loopback_host(address[0])


def _require_loopback(address):
    if not _loopback_address(address):
        raise PermissionError(errno.EACCES, "public network disabled by native history proof")


_original_connect = socket.socket.connect
_original_connect_ex = socket.socket.connect_ex
_original_send = socket.socket.send
_original_sendall = socket.socket.sendall
_original_sendto = socket.socket.sendto
_original_sendmsg = getattr(socket.socket, "sendmsg", None)
_original_sendfile = socket.socket.sendfile
_original_getpeername = socket.socket.getpeername
_original_getaddrinfo = socket.getaddrinfo
_original_gethostbyname = socket.gethostbyname
_original_gethostbyname_ex = socket.gethostbyname_ex
_original_gethostbyaddr = socket.gethostbyaddr
_original_getnameinfo = socket.getnameinfo


def _connect(self, address):
    _require_loopback(address)
    return _original_connect(self, address)


def _connect_ex(self, address):
    if not _loopback_address(address):
        return errno.EACCES
    return _original_connect_ex(self, address)


def _require_connected_loopback(sock):
    try:
        peer = _original_getpeername(sock)
    except OSError as exc:
        raise PermissionError(
            errno.EACCES,
            "unverified socket peer disabled by native history proof",
        ) from exc
    _require_loopback(peer)


def _send(self, data, *args):
    _require_connected_loopback(self)
    return _original_send(self, data, *args)


def _sendall(self, data, *args):
    _require_connected_loopback(self)
    return _original_sendall(self, data, *args)


def _sendto(self, data, *args):
    if not args:
        raise PermissionError(errno.EACCES, "unverified datagram peer disabled by native history proof")
    _require_loopback(args[-1])
    return _original_sendto(self, data, *args)


def _sendmsg(self, buffers, ancdata=(), flags=0, address=None):
    if address is None:
        _require_connected_loopback(self)
        return _original_sendmsg(self, buffers, ancdata, flags)
    _require_loopback(address)
    return _original_sendmsg(self, buffers, ancdata, flags, address)


def _sendfile(self, file, offset=0, count=None):
    _require_connected_loopback(self)
    return _original_sendfile(self, file, offset, count)


def _getaddrinfo(host, *args, **kwargs):
    if not _loopback_host(host):
        raise PermissionError(errno.EACCES, "public name resolution disabled by native history proof")
    return _original_getaddrinfo(host, *args, **kwargs)


def _gethostbyname(host):
    if not _loopback_host(host):
        raise PermissionError(errno.EACCES, "public name resolution disabled by native history proof")
    return _original_gethostbyname(host)


def _gethostbyname_ex(host):
    if not _loopback_host(host):
        raise PermissionError(errno.EACCES, "public name resolution disabled by native history proof")
    return _original_gethostbyname_ex(host)


def _gethostbyaddr(host):
    if not _loopback_host(host):
        raise PermissionError(errno.EACCES, "public reverse resolution disabled by native history proof")
    return _original_gethostbyaddr(host)


def _getnameinfo(address, flags):
    _require_loopback(address)
    return _original_getnameinfo(address, flags)


def _audit(event, args):
    if event == "socket.connect" and len(args) >= 2:
        _require_loopback(args[1])
    elif (
        event in {"socket.sendto", "socket.sendmsg"}
        and len(args) >= 2
        and args[1] is not None
    ):
        _require_loopback(args[1])
    elif event in {
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.gethostbyaddr",
    } and args:
        if not _loopback_host(args[0]):
            raise PermissionError(errno.EACCES, "public name resolution disabled by native history proof")
    elif event == "socket.getnameinfo" and args:
        _require_loopback(args[0])


socket.socket.connect = _connect
socket.socket.connect_ex = _connect_ex
socket.socket.send = _send
socket.socket.sendall = _sendall
socket.socket.sendto = _sendto
if _original_sendmsg is not None:
    socket.socket.sendmsg = _sendmsg
socket.socket.sendfile = _sendfile
socket.getaddrinfo = _getaddrinfo
socket.gethostbyname = _gethostbyname
socket.gethostbyname_ex = _gethostbyname_ex
socket.gethostbyaddr = _gethostbyaddr
socket.getnameinfo = _getnameinfo
socket._lattice_no_public_network = True
sys.addaudithook(_audit)

journal = os.environ.get("LATTICE_EGRESS_GUARD_JOURNAL")
if journal:
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(journal, flags, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
            raise RuntimeError("Python egress guard journal is unsafe")
        os.write(descriptor, f"{os.getpid()}\\n".encode("ascii"))
    finally:
        os.close(descriptor)
''',
    encoding="ascii",
)
PY
chmod 0600 "$egress_guard"

# Fail closed unless the evidence sandbox itself rejects a non-loopback
# TEST-NET connection with an authorization error. A timeout or route error is
# not sufficient evidence that the sandbox policy is active.
/usr/bin/sandbox-exec -f "$sandbox_profile" python3 - <<'PY'
import errno
import socket

try:
    with socket.create_connection(("192.0.2.1", 9), timeout=1):
        pass
except PermissionError:
    raise SystemExit(0)
except OSError as exc:
    if exc.errno in {errno.EACCES, errno.EPERM}:
        raise SystemExit(0)
    raise SystemExit(
        f"non-loopback sandbox preflight failed without an authorization denial: {exc.errno}"
    ) from exc
raise SystemExit("non-loopback sandbox preflight unexpectedly connected")
PY

env \
  PYTHONPATH="$egress_guard_root" \
  LATTICE_EGRESS_GUARD_JOURNAL="$egress_guard_journal" \
  python3 - <<'PY'
import socket

assert getattr(socket, "_lattice_no_public_network", False)
assert socket.getaddrinfo("127.0.0.1", 1)
assert socket.gethostbyname("localhost")
for label, resolve in (
    ("getaddrinfo", lambda: socket.getaddrinfo("example.invalid", 9)),
    ("gethostbyname", lambda: socket.gethostbyname("example.invalid")),
    ("gethostbyname_ex", lambda: socket.gethostbyname_ex("example.invalid")),
    ("gethostbyaddr", lambda: socket.gethostbyaddr("192.0.2.1")),
    ("getnameinfo", lambda: socket.getnameinfo(("192.0.2.1", 9), 0)),
):
    try:
        resolve()
    except PermissionError:
        pass
    else:
        raise SystemExit(f"Python {label} guard unexpectedly allowed public resolution")
try:
    socket.create_connection(("192.0.2.1", 9), timeout=1)
except PermissionError:
    pass
else:
    raise SystemExit("Python non-loopback egress guard unexpectedly connected")

with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as datagram:
    try:
        datagram.sendto(b"guard-preflight", ("192.0.2.1", 9))
    except PermissionError:
        pass
    else:
        raise SystemExit("Python non-loopback UDP egress guard unexpectedly sent")

if hasattr(socket.socket, "sendmsg"):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as datagram:
        try:
            datagram.sendmsg([b"guard-preflight"], [], 0, ("192.0.2.1", 9))
        except PermissionError:
            pass
        else:
            raise SystemExit("Python non-loopback sendmsg guard unexpectedly sent")
PY

# Bind port zero inside the owned API process. The middleware journals only a
# bounded method/path projection so the bridge test can prove that runtime
# creation and launch perform no POST or sync action before explicit commands.
# The API process intentionally stays outside this proof's outer sandbox-exec:
# generated CAD applies CAD Runner's own nested macOS sandbox, and macOS rejects
# applying that child profile from an already-sandboxed parent. The generated
# sitecustomize guard fails closed for normal Python socket APIs in the API and
# its Python workers; the native bridge and controlled peer remain under the
# outer loopback-only OS sandbox below.
server_code=$'import json\nimport os\nimport socket\nfrom pathlib import Path\n\nhost = "127.0.0.1"\nlistener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\nlistener.bind((host, 0))\nlistener.listen(2048)\nport = listener.getsockname()[1]\nos.environ["LATTICE_API_BIND_HOST"] = host\nos.environ["LATTICE_API_BIND_PORT"] = str(port)\nfrom api.main import app\nimport uvicorn\njournal = Path(os.environ["LATTICE_HISTORY_REQUEST_JOURNAL"])\n@app.middleware("http")\nasync def record_request(request, call_next):\n    line = json.dumps({"method": request.method, "path": request.url.path}, ensure_ascii=True, separators=(",", ":"))\n    if len(line) > 1024:\n        raise RuntimeError("request journal projection exceeded its bound")\n    with journal.open("a", encoding="ascii") as stream:\n        stream.write(line + "\\n")\n    return await call_next(request)\nPath(os.environ["LATTICE_HISTORY_API_PORT_FILE"]).write_text(str(port), encoding="ascii")\nconfig = uvicorn.Config(app, host=host, port=port, workers=1, proxy_headers=False, forwarded_allow_ips="", server_header=False)\nuvicorn.Server(config).run(sockets=[listener])\n'
server_code=$'import socket\nassert getattr(socket, "_lattice_no_public_network", False)\n'"$server_code"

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
  LATTICE_HISTORY_API_PORT_FILE="$port_file" \
  LATTICE_HISTORY_REQUEST_JOURNAL="$request_journal" \
  LATTICE_EGRESS_GUARD_JOURNAL="$egress_guard_journal" \
  PYTHONPATH="$egress_guard_root" \
  UV_OFFLINE=1 \
  CARGO_NET_OFFLINE=true \
  GIT_ALLOW_PROTOCOL=file \
  HTTP_PROXY=http://127.0.0.1:9 \
  HTTPS_PROXY=http://127.0.0.1:9 \
  ALL_PROXY=http://127.0.0.1:9 \
  NO_PROXY=127.0.0.1,localhost \
  http_proxy=http://127.0.0.1:9 \
  https_proxy=http://127.0.0.1:9 \
  all_proxy=http://127.0.0.1:9 \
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
      if api_is_healthy "$port"; then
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
  -u LATTICE_API_SYNC \
  -u LATTICE_DEMO \
  LATTICE_HISTORY_API_BASE_URL="$base_url" \
  LATTICE_HISTORY_REQUEST_JOURNAL="$request_journal" \
  LATTICE_HISTORY_REMOTE_ROOT="$remote_root" \
  LATTICE_HISTORY_LOCAL_STORAGE_ROOT="$smoke_root/state/runs/design-history" \
  LATTICE_HISTORY_EVIDENCE_DIR="$evidence_root" \
  LATTICE_HISTORY_REPO_ROOT="$repo_root" \
  LATTICE_HISTORY_UV_BIN="$uv_bin" \
  UV_OFFLINE=1 \
  CARGO_NET_OFFLINE=true \
  GIT_ALLOW_PROTOCOL=file \
  HTTP_PROXY=http://127.0.0.1:9 \
  HTTPS_PROXY=http://127.0.0.1:9 \
  ALL_PROXY=http://127.0.0.1:9 \
  NO_PROXY=127.0.0.1,localhost \
  http_proxy=http://127.0.0.1:9 \
  https_proxy=http://127.0.0.1:9 \
  all_proxy=http://127.0.0.1:9 \
  no_proxy=127.0.0.1,localhost \
  /usr/bin/sandbox-exec -f "$sandbox_profile" \
  "$uv_bin" run --isolated --locked --package lattice-api \
  cargo test \
  --manifest-path apps/macos/Cargo.toml \
  --locked \
  --package lattice-swift-bridge \
  --test history_vertical_smoke \
  exported_bridge_completes_provider_free_history_vertical \
  -- \
  --exact \
  --ignored \
  --nocapture

for evidence in restored.stl history-transcript.json; do
  [[ ! -L "$evidence_root/$evidence" && -s "$evidence_root/$evidence" ]] || {
    print -u2 "native history evidence is missing or unsafe: $evidence"
    exit 1
  }
done

process_group_exists "$api_pid" || {
  print -u2 'native bridge shutdown terminated the external API'
  exit 1
}
api_is_healthy "$port" || {
  print -u2 'external API stopped serving loopback health after native bridge shutdown'
  exit 1
}

python3 - "$egress_guard_journal" <<'PY'
import os
import stat
import sys

path = sys.argv[1]
descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0))
try:
    info = os.fstat(descriptor)
    assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 65536
    lines = os.read(descriptor, 65537).decode("ascii").splitlines()
finally:
    os.close(descriptor)
assert len(set(lines)) >= 4
assert all(line.isascii() and line.isdecimal() for line in lines)
PY

print 'PASS: provider-free native history vertical wrote bounded restore evidence'
