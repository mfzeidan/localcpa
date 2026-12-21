#!/usr/bin/env bash
set -euo pipefail

# Build reproducible macOS LocalCPA.app (and optional signed .dmg) using PyInstaller.
# Requires a build-only venv with PyInstaller installed (never added to runtime deps).
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON_BIN:-python3}"
APP_VERSION="$("$PYTHON_BIN" -c "import sys; sys.path.insert(0, 'src'); import local_cpa; print(local_cpa.__version__)")"
ARCH="$(uname -m)"
echo "Building LocalCPA v${APP_VERSION} for macOS (${ARCH})..."

"$PYTHON_BIN" -m PyInstaller --clean --noconfirm packaging/local_cpa.spec

APP_PATH="dist/LocalCPA.app"
echo "Built $APP_PATH"

# Smoke-test loopback startup and MCP CLI without opening a browser
"$APP_PATH/Contents/MacOS/LocalCPA-mcp" --check-only
"$APP_PATH/Contents/MacOS/LocalCPA-mcp" 1099b --help >/dev/null

if [[ -n "${CODESIGN_IDENTITY:-}" ]]; then
  codesign --deep --force --options runtime --timestamp \
    --sign "$CODESIGN_IDENTITY" "$APP_PATH"
  codesign --verify --deep --strict --verbose=2 "$APP_PATH"
fi

if [[ "${BUILD_DMG:-0}" == "1" ]]; then
  DMG_PATH="dist/LocalCPA-${APP_VERSION}-macos-${ARCH}.dmg"
  STAGE_DIR="dist/dmg-stage"
  rm -rf "$STAGE_DIR"
  mkdir -p "$STAGE_DIR"
  cp -R "$APP_PATH" "$STAGE_DIR/"
  ln -s /Applications "$STAGE_DIR/Applications"
  sync
  DMG_OK=0
  for attempt in 1 2 3 4 5; do
    rm -f "$DMG_PATH"
    if hdiutil create -volname "LocalCPA" -srcfolder "$STAGE_DIR" -ov -format UDZO "$DMG_PATH"; then
      DMG_OK=1
      break
    fi
    echo "WARN: hdiutil create failed on attempt ${attempt}/5 (transient Spotlight/XProtect lock); retrying in $((attempt * 2))s..." >&2
    sleep $((attempt * 2))
  done
  if [[ "$DMG_OK" != "1" ]]; then
    echo "ERROR: hdiutil create failed after 5 attempts." >&2
    exit 1
  fi
  rm -rf "$STAGE_DIR"
  shasum -a 256 "$DMG_PATH"
fi
