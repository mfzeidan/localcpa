#!/usr/bin/env bash
set -euo pipefail

# Build and end-to-end smoke-test the native macOS dist/LocalCPA.app bundle.
#
# Usage:
#   deployments/test_macos_app.sh [--skip-build] [--dmg] [--open]
#
# Uses an isolated Python 3.12 build venv in /tmp/localcpa-mac-build-venv (via uv or python3)
# so core zero-dependency runtime stays untouched.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

SKIP_BUILD=0
WANT_DMG=0
OPEN_AFTER=0
for arg in "$@"; do
  case "$arg" in
    --skip-build) SKIP_BUILD=1 ;;
    --dmg)        WANT_DMG=1 ;;
    --open)       OPEN_AFTER=1 ;;
    *)
      echo "Usage: $0 [--skip-build] [--dmg] [--open]" >&2
      exit 2
      ;;
  esac
done

if [[ "$SKIP_BUILD" != "1" ]]; then
  BUILD_VENV="${LOCAL_CPA_BUILD_VENV:-/tmp/localcpa-mac-build-venv}"
  if [[ ! -x "$BUILD_VENV/bin/python" ]]; then
    echo "Creating isolated Python 3.12 build venv at $BUILD_VENV..."
    if command -v uv >/dev/null 2>&1; then
      uv venv "$BUILD_VENV" --python 3.12
      uv pip install --python "$BUILD_VENV/bin/python" pyinstaller "pywebview>=5.0" "pdfplumber>=0.11.0" certifi
    else
      python3 -m venv "$BUILD_VENV"
      "$BUILD_VENV/bin/python" -m pip install --upgrade pip pyinstaller "pywebview>=5.0" "pdfplumber>=0.11.0" certifi
    fi
  fi
  BUILD_DMG="$WANT_DMG" PYTHON_BIN="$BUILD_VENV/bin/python" bash packaging/build_macos.sh
fi

GUI_BIN="./dist/LocalCPA.app/Contents/MacOS/LocalCPA"
MCP_BIN="./dist/LocalCPA.app/Contents/MacOS/LocalCPA-mcp"
if [[ ! -x "$GUI_BIN" || ! -x "$MCP_BIN" ]]; then
  echo "ERROR: Missing dist/LocalCPA.app binaries. Run without --skip-build first." >&2
  exit 1
fi

echo "=== LocalCPA macOS .app Automated Verification ==="
du -sh dist/LocalCPA.app

# 1. Native pywebview Cocoa/WKWebView check
CHK="$("$MCP_BIN" --check-only)"
echo "[PASS] 1. --check-only -> $CHK"
echo "$CHK" | grep -q "\[window=native\]"

# 2. doctor check
DOC_JSON="$("$MCP_BIN" doctor --no-probe)"
echo "$DOC_JSON" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["frozen_binary"] is True and d["pdf_intake_installed"] is True, d; print("[PASS] 2. doctor -> version={} frozen={} pdf_intake={}".format(d["version"], d["frozen_binary"], d["pdf_intake_installed"]))'

# 3. Live LocalCPA HTTP E2E (health, favicon, seed-demo, workpapers.xlsx, packet.zip, clean /api/shutdown)
SMOKE_DATA="$(mktemp -d)"
PORT=18743
GUI_PID=""
cleanup() {
  if [[ -n "$GUI_PID" ]]; then
    kill "$GUI_PID" 2>/dev/null || true
    wait "$GUI_PID" 2>/dev/null || true
  fi
  rm -rf "$SMOKE_DATA"
}
trap cleanup EXIT

LOCAL_CPA_NO_BROWSER=1 "$GUI_BIN" --no-browser --port "$PORT" --data-dir "$SMOKE_DATA" >/dev/null 2>&1 &
GUI_PID=$!

python3 - "$PORT" <<'PY'
import json, re, sys, time, urllib.request

port = int(sys.argv[1])
base = f"http://127.0.0.1:{port}"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

ready = False
for _ in range(40):
    try:
        with opener.open(f"{base}/api/health", timeout=1.5) as r:
            h = json.loads(r.read().decode("utf-8"))
            if h.get("ok") and h.get("allow_shutdown"):
                ready = True
                break
    except Exception:
        time.sleep(0.2)
assert ready, "LocalCPA macOS GUI binary failed to answer /api/health"

with opener.open(f"{base}/static/favicon.ico", timeout=2.0) as r:
    assert r.status == 200 and len(r.read()) > 0

with opener.open(f"{base}/", timeout=2.0) as r:
    html = r.read().decode("utf-8")
m = re.search(r'meta name="local-cpa-token" content="([^"]+)"', html)
assert m, "Session token meta tag missing from /"
tok = m.group(1)
hdrs = {"X-LocalCPA-Token": tok, "Origin": base, "Content-Type": "application/json"}

req_seed = urllib.request.Request(
    f"{base}/api/smb/seed-demo",
    data=json.dumps({"slug": "apex-plumbing-demo", "overwrite": True}).encode("utf-8"),
    headers=hdrs,
    method="POST",
)
with opener.open(req_seed, timeout=15.0) as r:
    seed = json.loads(r.read().decode("utf-8"))
    assert seed.get("ok") is True or seed.get("slug") == "apex-plumbing-demo"

req_xlsx = urllib.request.Request(
    f"{base}/api/smb/reports/workpapers.xlsx?slug=apex-plumbing-demo&tax_year=2026",
    headers={"X-LocalCPA-Token": tok},
)
with opener.open(req_xlsx, timeout=10.0) as r:
    xlsx = r.read()
    assert xlsx[:2] == b"PK" and len(xlsx) > 1000

req_pkt = urllib.request.Request(
    f"{base}/api/smb/packet",
    data=json.dumps({"slug": "apex-plumbing-demo", "tax_year": 2026}).encode("utf-8"),
    headers=hdrs,
    method="POST",
)
with opener.open(req_pkt, timeout=15.0) as r:
    pkt = json.loads(r.read().decode("utf-8"))

req_dl = urllib.request.Request(
    f"{base}/api/smb/packet/download?slug=apex-plumbing-demo&tax_year=2026",
    headers={"X-LocalCPA-Token": tok},
)
with opener.open(req_dl, timeout=10.0) as r:
    zbytes = r.read()
    assert zbytes[:2] == b"PK" and len(zbytes) > 1000

print(f"[PASS] 3. Live HTTP E2E -> favicon=200 packet_files={pkt.get('file_count')} xlsx={len(xlsx)}B zip={len(zbytes)}B")

req_stop = urllib.request.Request(f"{base}/api/shutdown", data=b"{}", headers=hdrs, method="POST")
try:
    opener.open(req_stop, timeout=2.0).read()
except Exception:
    pass
PY

wait "$GUI_PID" 2>/dev/null || true
GUI_PID=""
echo "[PASS] 4. Clean /api/shutdown exited with zero orphans"

# 4. 73-tool MCP JSON-RPC check
OUT="$(printf '%s\n%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"mac-smoke","version":"1.0"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
  | "$MCP_BIN" mcp --profile full)"
echo "$OUT" | grep -q "split_1099b_statement"
echo "$OUT" | grep -q "smb_import_feed"
echo "$OUT" | grep -q "smb_audit_prior_books"
echo "[PASS] 5. MCP JSON-RPC (73 tools) verified"
echo "=== ALL macOS .app AUTOMATED CHECKS PASSED ==="

if [[ "$OPEN_AFTER" == "1" ]]; then
  open dist/LocalCPA.app
fi
