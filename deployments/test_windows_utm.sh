#!/usr/bin/env bash
set -euo pipefail

# Host macOS driver for automated zero-Python Windows 11 testing in a local UTM VM.
#
# Usage:
#   deployments/test_windows_utm.sh <path-to-LocalCPA-Setup.exe> [--require-native] [--launch-gui] [--test-uninstall]
#
# Environment overrides:
#   UTM_VM_NAME   Name or UUID of the UTM Windows VM (default: "Windows 11")
#   UTM_WIN_USER  Windows guest username (default: auto-detected from C:\Users)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GUEST_SCRIPT="$SCRIPT_DIR/win_guest_verify.ps1"
VM_NAME="${UTM_VM_NAME:-Windows 11}"
WIN_USER="${UTM_WIN_USER:-}"

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <path-to-LocalCPA-Setup.exe> [--require-native] [--launch-gui] [--test-uninstall]" >&2
  exit 2
fi

INSTALLER_PATH="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
shift

if [[ ! -f "$INSTALLER_PATH" ]]; then
  echo "ERROR: Installer file not found: $INSTALLER_PATH" >&2
  exit 1
fi

EXTRA_PS_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --require-native) EXTRA_PS_ARGS+=("-RequireNative") ;;
    --launch-gui)     EXTRA_PS_ARGS+=("-LaunchGuiAfter") ;;
    --test-uninstall) EXTRA_PS_ARGS+=("-TestUninstall") ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
  shift
done

if ! command -v utmctl >/dev/null 2>&1; then
  echo "ERROR: utmctl not found in PATH. Install UTM CLI tools or ensure /opt/homebrew/bin is on PATH." >&2
  exit 1
fi

STATUS="$(utmctl status "$VM_NAME" 2>/dev/null || true)"
if [[ "$STATUS" != "started" ]]; then
  echo "ERROR: UTM VM '$VM_NAME' is not running (status: '${STATUS:-unknown}'). Start it first: utmctl start \"$VM_NAME\"" >&2
  exit 1
fi

GUEST_IP="$(utmctl ip-address "$VM_NAME" | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1 || true)"
if [[ -z "$GUEST_IP" ]]; then
  echo "ERROR: Could not query IPv4 address from '$VM_NAME'. Ensure UTM Guest Tools (QEMU Guest Agent) are installed." >&2
  exit 1
fi
# Derive macOS vmnet host bridge IP (e.g. 192.168.64.2 -> 192.168.64.1)
HOST_BRIDGE_IP="${GUEST_IP%.*}.1"
INSTALLER_NAME="$(basename "$INSTALLER_PATH")"
EXPECTED_SHA="$(shasum -a 256 "$INSTALLER_PATH" | awk '{print $1}')"

echo "UTM VM:          $VM_NAME (guest=$GUEST_IP, host_bridge=$HOST_BRIDGE_IP)"
echo "Installer:       $INSTALLER_NAME (sha256=${EXPECTED_SHA:0:16}...)"

# Stage both installer + PowerShell verifier in a temporary directory and serve them strictly
# on the local UTM vmnet bridge interface (zero external exposure) for fast 1-second transfer.
STAGE_DIR="$(mktemp -d)"
PORT_FILE="$STAGE_DIR/port.txt"
SRV_PID=""
cleanup() {
  if [[ -n "$SRV_PID" ]]; then
    kill "$SRV_PID" 2>/dev/null || true
    wait "$SRV_PID" 2>/dev/null || true
  fi
  rm -rf "$STAGE_DIR"
}
trap cleanup EXIT

cp "$INSTALLER_PATH" "$STAGE_DIR/$INSTALLER_NAME"
cp "$GUEST_SCRIPT" "$STAGE_DIR/win_guest_verify.ps1"

python3 - "$HOST_BRIDGE_IP" "$STAGE_DIR" "$PORT_FILE" <<'PY' &
import http.server, os, socketserver, sys
host, root, port_file = sys.argv[1], sys.argv[2], sys.argv[3]
os.chdir(root)
class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args): pass
class ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True
with ReusableTCPServer((host, 0), QuietHandler) as httpd:
    with open(port_file, "w", encoding="utf-8") as fh:
        fh.write(str(httpd.server_address[1]))
    httpd.serve_forever()
PY
SRV_PID=$!

for _ in $(seq 1 40); do
  [[ -s "$PORT_FILE" ]] && break
  sleep 0.1
done
BRIDGE_PORT="$(cat "$PORT_FILE")"
if [[ -z "$BRIDGE_PORT" ]]; then
  echo "ERROR: Local vmnet transfer server failed to bind on $HOST_BRIDGE_IP" >&2
  exit 1
fi

# Stage inside C:\Users\Public so BOTH SYSTEM (utmctl exec) and the non-admin interactive user can read/execute
WIN_STAGE_DIR='C:\Users\Public\LocalCPA-VM'
WIN_INSTALLER_PATH="${WIN_STAGE_DIR}\\${INSTALLER_NAME}"
WIN_SCRIPT_PATH="${WIN_STAGE_DIR}\\win_guest_verify.ps1"

echo "Transferring installer & verifier script over local vmnet bridge ($HOST_BRIDGE_IP:$BRIDGE_PORT)..."
utmctl exec "$VM_NAME" --cmd powershell.exe -NoProfile -Command "\$ErrorActionPreference='Stop'; \$ProgressPreference='SilentlyContinue'; New-Item -ItemType Directory -Force -Path '$WIN_STAGE_DIR' | Out-Null; Invoke-WebRequest -Uri 'http://$HOST_BRIDGE_IP:$BRIDGE_PORT/$INSTALLER_NAME' -OutFile '$WIN_INSTALLER_PATH'; Invoke-WebRequest -Uri 'http://$HOST_BRIDGE_IP:$BRIDGE_PORT/win_guest_verify.ps1' -OutFile '$WIN_SCRIPT_PATH'; \$h=(Get-FileHash -Algorithm SHA256 '$WIN_INSTALLER_PATH').Hash.ToLower(); if (\$h -ne '$EXPECTED_SHA') { throw \"SHA256 mismatch: \$h != $EXPECTED_SHA\" }; Write-Host 'Transfer + SHA-256 verified OK.'"

# Stop transfer server before running guest verification
kill "$SRV_PID" 2>/dev/null || true
wait "$SRV_PID" 2>/dev/null || true
SRV_PID=""

PS_CMD=(
  powershell.exe -NoProfile -ExecutionPolicy Bypass
  -File "$WIN_SCRIPT_PATH"
  -InstallerPath "$WIN_INSTALLER_PATH"
)
if [[ -n "$WIN_USER" ]]; then
  PS_CMD+=("-TargetUser" "$WIN_USER")
fi
if [[ ${#EXTRA_PS_ARGS[@]} -gt 0 ]]; then
  PS_CMD+=("${EXTRA_PS_ARGS[@]}")
fi

echo "Running zero-Python Windows verification suite inside '$VM_NAME'..."
utmctl exec "$VM_NAME" --cmd "${PS_CMD[@]}"
