---
name: desktop-release-ship
description: >-
  Deterministic end-to-end LocalCPA desktop and package release workflow.
  Use when bumping LocalCPA's version, cutting a new release, verifying macOS .app
  and zero-Python Windows 11 UTM VM installers via deployments/, publishing to
  GitHub Releases / PyPI / Official MCP Registry, or chaining into end-of-session handoff.
---

# LocalCPA Desktop Release & Ship Workflow

Follow these gates strictly in order. Never tag or publish a GitHub Release before Gates 1–4 are green.

## Step 1: Synchronize All 8 Version Files
Update the version string `X.Y.Z` across every canonical file:
1. `src/local_cpa/__init__.py` (`__version__`)
2. `pyproject.toml` (`version`; confirm `dependencies = []` remains empty)
3. `server.json` (both top-level `version` and `packages[0].version`)
4. `.claude-plugin/plugin.json` (`version`)
5. `.claude-plugin/marketplace.json` (`metadata.version` and `plugins[0].version`)
6. `packaging/localcpa_windows.iss` (`#define AppVersion`)
7. `tests/test_v03_m1_foundation.py`
8. `tests/test_v05_m4_packaging.py`

Verify no stale previous-version strings remain in code/manifests:
```bash
rg -n "<prev_version>" pyproject.toml src/ packaging/ server.json .claude-plugin/ tests/
```

## Step 2: Gate 1 — Core Pure-Stdlib Unit Test Suite
```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
Confirm zero failures and that `test_strict_csp_zero_inline_handlers_and_node_syntax_check` passes.

## Step 3: Gate 2 — Local Native macOS `.app` & `.dmg` Smoke Test
```bash
deployments/test_macos_app.sh --dmg
```
Verify output includes `[window=native]`, `frozen=True`, `pdf_intake=True`, `favicon=200`, valid `xlsx` & `zip` bytes, clean `/api/shutdown`, 73 MCP tools, and `dist/LocalCPA-X.Y.Z-macos-arm64.dmg`.

## Step 4: Gate 3 — Pre-Release Windows & Intel macOS CI Build
Commit and push to `main` (or release branch) **without tagging yet**, verify `CI` passes green on `main`, then trigger and download the desktop artifacts (passing `--skip-macos-arm64` when built on an Apple Silicon Mac in Gate 2 so GitHub's congested `macos-latest` `arm64` hosted queue never cancels the run):
```bash
deployments/fetch_ci_desktop_artifacts.sh --trigger --ref main --skip-macos-arm64 --out-dir /tmp/localcpa-ci-artifacts
```
Verify `Windows x64 Installer (PyInstaller + Inno Setup)` and `macOS x86_64 App & DMG (PyInstaller)` pass `[window=native]` and `pdf_intake_installed=True`. (When releasing from a non-Apple-Silicon host, omit `--skip-macos-arm64`; `fetch_ci_desktop_artifacts.sh` automatically retries unacquired hosted runners.)

## Step 5: Gate 4 — Real Zero-Python Windows 11 Verification in UTM VM
Confirm the local UTM VM is running (`utmctl status "Windows 11"` → `started`), then run:
```bash
deployments/test_windows_utm.sh /tmp/localcpa-ci-artifacts/localcpa-windows-desktop/LocalCPA-Setup-*-win64.exe --require-native --launch-gui
```
Verify all 7 checks pass inside Windows 11 (`Python Present: False`, user-scope install with zero UAC, `[window=native]`, `doctor`, 72-tool UTF-8 MCP JSON-RPC, live HTTP/XLSX/ZIP E2E, clean `/api/shutdown` with zero orphans) and confirm `LocalCPA.exe` launches with `msedgewebview2`.

*(If any bug is found in Gates 3–4, fix it, re-run from Gate 1, and never tag a broken commit.)*

## Step 6: Publish GitHub Release & Verify All Live Channels
Release notes **MUST** start with this plain-English download block (filled in with the real `X.Y.Z` version):
```markdown
## ⬇ Which file do I download?
| Your computer | Click |
|---|---|
| Windows 10/11 | `LocalCPA-Setup-X.Y.Z-win64.exe` |
| Mac with Apple chip (M1+) | `LocalCPA-X.Y.Z-macos-arm64.dmg` |
| Mac with Intel processor | `LocalCPA-X.Y.Z-macos-x86_64.dmg` |

Ignore "Source code" and `portable.zip` (IT admins only). First launch shows a security warning because the app isn't code-signed yet — click-through steps: https://github.com/mozap01/localcpa/blob/main/docs/cpa-quickstart.md#troubleshooting-first-launch
```

Create the GitHub Release, **pre-attaching `dist/LocalCPA-X.Y.Z-macos-arm64.dmg`** built in Gate 2 (`release-desktop.yml` auto-detects the pre-attached `arm64` DMG, skips GitHub's congested `macos-latest` queue, builds Windows x64 + Intel macOS `x86_64`, includes the `arm64` DMG in `SHA256SUMS.txt`, and finishes 100% green):
```bash
gh release create vX.Y.Z dist/LocalCPA-X.Y.Z-macos-arm64.dmg --target main --title "LocalCPA vX.Y.Z — <Summary>" --notes "<Release Notes>"
```
Watch BOTH triggered runs (`Publish to PyPI & MCP Registry` and `Build Desktop Installers`) plus `CI` on `main` with `gh run watch <run_id> --exit-status`, verify all 5 release assets are attached, and **verify `HEAD` on `main` shows a 100% green checkmark (`0` failed/cancelled check-runs on the GitHub repo homepage)**:
```bash
gh release view vX.Y.Z --json tagName,url,assets --jq '{tag: .tagName, url: .url, assets: [.assets[] | {name: .name, size: .size}]}'
gh api repos/mozap01/localcpa/commits/HEAD/check-runs --jq '[.check_runs[] | select(.conclusion != "success" and .conclusion != "skipped") | {name, status, conclusion}]'
```
Expected assets: `LocalCPA-Setup-X.Y.Z-win64.exe`, `LocalCPA-X.Y.Z-win64-portable.zip`, `LocalCPA-X.Y.Z-macos-arm64.dmg`, `LocalCPA-X.Y.Z-macos-x86_64.dmg`, `SHA256SUMS.txt`, and `[]` (`0` non-green check-runs on `HEAD`).

## Step 7: Chain Into End-of-Session Handoff
After publishing, activate and run the `end-of-session-handoff` skill (`.agents/skills/end-of-session-handoff/SKILL.md`) to clean temporary files, check repo hygiene, update `AGENTS.md` for any newly discovered quirks, and write a handoff artifact.
