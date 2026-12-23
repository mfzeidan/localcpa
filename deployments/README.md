# LocalCPA Desktop Deployment & VM Verification Standard

This folder contains modular, repeatable scripts for building and verifying LocalCPA desktop releases (macOS `.app`/`.dmg` and Windows Inno Setup `.exe`) **before** publishing a GitHub Release.

## Standard Pre-Release Verification Order

Every release that touches desktop packaging, Web UI static assets, MCP/CLI entrypoints, or onboarding must pass all 4 gates:

### 1. Core Python Unit Test Suite (Zero Third-Party Dependencies)
```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### 2. Local Native macOS `.app` & `.dmg` Build + Automated E2E Smoke Test
Builds `dist/LocalCPA.app` (and `dist/LocalCPA-*-macos-arm64.dmg` with `--dmg`) inside an isolated Python 3.12 venv (with `pyinstaller`, `pywebview>=5.0`, and MIT `pdfplumber`) and verifies `[window=native]`, `doctor`, live `/api/health`, `/static/favicon.ico`, `/api/smb/seed-demo`, `/api/smb/reports/workpapers.xlsx`, `/api/smb/packet`, clean `/api/shutdown`, and 73-tool MCP JSON-RPC:
```bash
deployments/test_macos_app.sh --dmg
# Optional: also launch the native window interactively
deployments/test_macos_app.sh --skip-build --open
```

### 3. Pre-Release Windows & macOS CI Build (Before Tagging Release)
Trigger `release-desktop.yml` via `workflow_dispatch` on your branch/commit and download the freshly built `LocalCPA-Setup-*-win64.exe` locally (pass `--skip-macos-arm64` when `arm64` `.dmg` was just built and verified locally on Apple Silicon in Step 2 so GitHub's congested `macos-latest` `arm64` hosted queue never drops the CI run with a Red X):
```bash
deployments/fetch_ci_desktop_artifacts.sh --trigger --ref main --skip-macos-arm64
```

### 4. Real Zero-Python Windows 11 Verification in Local UTM VM
Requires the local `Windows 11` ARM UTM VM to be started with UTM Guest Tools (QEMU Guest Agent) installed (`utmctl status "Windows 11"` → `started`):
```bash
deployments/test_windows_utm.sh /tmp/localcpa-ci-artifacts/localcpa-windows-desktop/LocalCPA-Setup-*-win64.exe --require-native --launch-gui
```

What `test_windows_utm.sh` + `win_guest_verify.ps1` verify automatically inside Windows 11:
- **Zero Python installed** & Edge WebView2 Runtime detected
- **User-scope Inno Setup install** (`%LOCALAPPDATA%\Programs\LocalCPA`, zero UAC prompt) in the interactive user's session
- **Desktop & Start Menu shortcuts** created
- **`LocalCPA-mcp.exe --check-only`** passes (and enforces `[window=native]` with `--require-native`)
- **`LocalCPA-mcp.exe doctor --no-probe`** reports `frozen_binary=true` & `pdf_intake_installed=true`
- **Raw UTF-8 smart-quote (`U+2014` + `U+2019`) MCP JSON-RPC** returns 73+ tools with exit code `0` (proves Windows `cp1252` safety without Python)
- **Real windowed `LocalCPA.exe` (`console=False`)** answers `/api/health`, `/static/favicon.ico`, `/api/smb/seed-demo`, `/api/smb/reports/workpapers.xlsx` (`PK` magic), `/api/smb/packet/download` (`PK` magic), and exits cleanly on `/api/shutdown` with **zero orphan processes**
- Optional `--test-uninstall` flag verifies silent uninstall removes `LocalCPA.exe` cleanly
- Optional `--launch-gui` flag launches `LocalCPA.exe` in the interactive Windows desktop session for visual/Save-dialog click-through

## Files
- [test_macos_app.sh](test_macos_app.sh) — Isolated macOS `.app` build & automated HTTP/MCP smoke harness
- [test_windows_utm.sh](test_windows_utm.sh) — macOS host driver that transfers an installer over the local UTM vmnet bridge (SHA-256 verified) and executes `win_guest_verify.ps1` inside the VM via `utmctl`
- [win_guest_verify.ps1](win_guest_verify.ps1) — Zero-Python PowerShell end-to-end verification suite (runs inside UTM or on any physical Windows 10/11 PC)
- [fetch_ci_desktop_artifacts.sh](fetch_ci_desktop_artifacts.sh) — Triggers/downloads GitHub Actions desktop installer builds via `gh`
