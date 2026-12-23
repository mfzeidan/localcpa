# AGENTS.md — LocalCPA Engineering & Product Guide

> **End users / AI assistants helping an accountant explore or use LocalCPA:** follow the "For AI assistants" block at the top of `README.md` (welcome exploring with Claude on the built-in `Apex Plumbing Demo` / per firm policy, or using the standalone desktop app offline). This file is for maintainers developing LocalCPA.

This file captures the strategic positioning, architectural invariants, and competitive guardrails for agents working in this repository.

## 1. Strategic Positioning (What to Build vs. What Not to Build)

- **Core Wedge (`v0.3` → `v0.5`):** LocalCPA is the **open-source, `IRC § 7216`-safe write-up, audit, and tax-planning workbench for Small Business CPAs** (and the only open-source deterministic toolset for GASB governmental fund accounting & `2 CFR Part 200` Single Audits). See `docs/smb-product-architecture-design.md` and `docs/competitive-eval.md`.
- **DO build & sharpen:**
  - Upstream write-up loop: messy client bank/card statements → exact `opening + Σ = closing` tie-outs → transfer/draw/`1099-K`/`1099-NEC`/split-payee guardrails → payee-grouped review UX → reconciled double-entry books → Schedule C Lead Sheet, `1099-NEC` prep worksheet, `1040-ES` safe-harbor planning worksheet, and immutable year-end CPA workpaper packets.
  - Deterministic GAAP, GASB, Single Audit, and AU-C 240/500/530 audit tooling.
  - Machine-verifiable statutory citations and derivation/audit hashes on workpaper outputs.
  - Strict missing-input refusal (`NEEDS_FACTS`-style) when ambiguous tax/accounting facts cross statutory thresholds (e.g., never silently assume `is_sstb=False` above the § 199A threshold or mortgage debt `<= $750k`).
- **DO NOT drift into full Form 1040 / state tax return filing:**
  - Dedicated open-source engines (`@invaro/opentax`, `filedcom/opentax`) already maintain 200–770+ Form 1040 nodes, 25+ state returns, and IRS MeF XML under BSL 1.1 / AGPL-3.0.
  - LocalCPA is **complementary** to tax-filing software (Drake, Lacerte, ProConnect, UltraTax, or open tax engines). Keep tax calculators focused on verified federal planning math and always state explicit scope boundaries (e.g., IRS Tax Table `$50` midpoints `<$100k` TI, whole-dollar SE rounding, TY2026 IRC § 68 omission).

## 2. Non-Negotiable Architectural Invariants

1. **Zero third-party core dependencies:** Core library, CLI, MCP server, ledger, RAG, and web UI must remain pure Python stdlib (`pyproject.toml`). Optional extras (e.g., PDF parsing) must stay strictly optional.
2. **Apache-2.0 & zero cloud egress (`IRC § 7216`):** Never add default telemetry, external CDNs, or non-loopback LLM API calls. Preserve loopback DNS validation, proxy bypass, redirect blocking, CSRF token checks, and `0600` path-confined SQLite storage.
3. **Exact math only:** Use `Decimal` or integer cents / basis points (`10000 = 100%`). Never use floating-point arithmetic for monetary totals, tie-outs, or tax brackets.
4. **Ledger Schema v2 compatibility:** Preserve `SCHEMA_VERSION = "2"` hash-chain compatibility (`verify_chain`) and append-only triggers. New SMB workflow state belongs in sidecar tables inside the per-client `books.sqlite` (and never name a sidecar table `documents` due to RAG DB detection in `open_ledger()`).
5. **Preserve within-statement repeat vs. cross-batch duplicate separation:** Both `src/local_cpa/intake.py` (`audit_bank_csv`) and `src/local_cpa/smb_intake.py` (`import_bank_csv`) separate legitimate same-day repeat charges (`duplicate_ordinal` / `within_batch_repeat`, non-blocking) from cross-batch duplicates (`cross_batch_duplicate`, excluded) so `opening + Σ == closing` `$0.00` tie-outs never deadlock draft posting.
6. **Small-model (`4B–8B`) ergonomics:** Keep `SMB_ASK_TOOLS` (`src/local_cpa/smb_chat_tools.py`) compact (`<= 8` read-only tools, `<900` schema tokens, `slug`/`db_path` bound server-side) and preserve Ollama native `/api/chat` (`think: false`, `"reason"` ordered before `"choice"` in `classifier.py`) so 16 GB laptops run accurately in seconds.
7. **Native desktop window & bridge security (`v0.5.6+`):**
   - Never pass `js_api=api` directly to `webview.create_window(...)` (`pywebview`'s `js_bridge_call` traverses `window._js_api` without blocking `_`-prefixed attributes). Always pass `js_api=None` and expose only plain closure wrappers (no `self` param) via `window.expose(...)`, enforce BOTH `X-LocalCPA-Token` (`hmac.compare_digest`) AND `http://127.0.0.1:<port>` origin checks, and set `ALLOW_FILE_URLS = False`.
   - Route every Web UI file download through `saveBlobFile()` in `src/local_cpa/static/app.js` (zero inline `style=`/`on*=`/`<script>` per `STRICT_CSP`, validated by `node --check`).
   - Preserve `_configure_utf8_stdio()` (Windows `cp1252` fix), `SO_EXCLUSIVEADDRUSE` (Windows port safety), and keeping `distutils`/`setuptools` un-excluded in `packaging/local_cpa.spec` whenever `webview` is bundled (Windows PyInstaller `hook-distutils` + `pythonnet`).
   - Preserve `--only-binary=cryptography "cryptography<49"` on `macos-15-intel` (`x86_64`) desktop builds in `.github/workflows/release-desktop.yml`: `cryptography>=49` dropped prebuilt macOS `x86_64`/`universal2` wheels on PyPI, and compiling from source dynamically links runner Homebrew OpenSSL (`/usr/local/opt/openssl@3/lib/libssl.3.dylib`), breaking `pdf_intake_installed` inside the frozen Intel `.app`.
   - Keep `skills/` strictly for **end-user CPA skills**; place **repo-maintainer/developer skills** in `.agents/skills/`.
8. **Local model suite, offline voice-to-split ASR, & LAN server tiers — MANDATORY joint manual review gate:**
   - Any product integration or default model wiring for the LocalCPA model suite (`LocalCPA-8B` `~4.9 GB` default 16 GB laptop model, `LocalCPA-14B` `~8.8 GB` 32 GB laptop tier, optional `Parakeet` `~356 MB` offline voice-note ASR sidecar [NVIDIA Open Model License — must remain strictly optional/non-core], or `LocalCPA-35B-A3B` / `Basalt` `NVFP4` firm LAN server tier) **MUST NOT be auto-shipped, auto-enabled, or merged as "done" based on automated benchmarks alone**.
   - Future agents MUST pause after wiring any of these model features into LocalCPA (`local_llm_runtime.py`, `setup_wizard.py`, `web.py`, CLI, or desktop packaging) and walk through **heavy interactive manual testing and review together with the maintainer** across real CPA workflows (bank `$0.00` tie-outs, spoken/typed split-payee drafting, zero-jargon client chasers, `NEEDS_FACTS` statutory abstentions, sycophancy refusal, and strict `never auto-post` ledger safety) before considering the feature approved or release-ready.
   - For `v0.1`→`v0.3.4` post-training laws (Pure-BF16 Sparse `UOPD`, Hindsight Rescue, `IntraGPTQ-d10`/`Tacita-SeqGPTQ-d10`), the `8B` vs. `Qwen3.5-9B` product verdict, and the `--reasoning-budget 512` `llama-server` anti-ramble finding, read [`docs/post-training-and-9b-verdict-2026-12-22.md`](docs/post-training-and-9b-verdict-2026-12-22.md).
   - For candidate model-carving (`Qwen4-35B-A3B` → stock-`llama.cpp` uniform `11B–15B` MoE), Gated-DeltaNet `Tacita-SeqGPTQ` bit-protection laws, and `Self-Prior Hijack` (`think` vs. `fast`) tool-fidelity diagnostics, read [`docs/model-compression-research-2026-12-22.md`](docs/model-compression-research-2026-12-22.md) before starting model compression work.

## 3. Verification & Desktop Deployment Standard

Run the full test suite before finishing any code change:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Before releasing any desktop packaging, Web UI, onboarding, or MCP/CLI update, also run the modular verification scripts in `deployments/` (see `deployments/README.md`):

1. **macOS native `.app` & `.dmg` smoke test:** `deployments/test_macos_app.sh --dmg`
2. **Pre-release Windows & Intel macOS CI build:** `deployments/fetch_ci_desktop_artifacts.sh --trigger --ref <branch> --skip-macos-arm64` *(when `arm64` `.dmg` was built locally on Apple Silicon in Step 1, pre-attach `dist/LocalCPA-X.Y.Z-macos-arm64.dmg` during `gh release create` so GitHub's congested `macos-latest` `arm64` hosted queue never drops the workflow with a cancelled Red `X`)*
3. **Zero-Python Windows 11 VM verification (UTM):** `deployments/test_windows_utm.sh <path-to-LocalCPA-Setup.exe> --require-native --launch-gui`
4. **Green GitHub homepage badge invariant:** Keep `.github/workflows/ci.yml` Darwin stdlib tests on `macos-15-intel` (reliable instant runner acquisition) and always verify `gh run watch` / `commits/HEAD/check-runs` finishes 100% green after pushing to `main` or cutting a release — never leave `origin/main` with a Red `X`.

## 4. Release Version Sync & Maintainer Skill Chain

Every version bump must stay synchronized across all 8 files:
1. `src/local_cpa/__init__.py` (`__version__`)
2. `pyproject.toml` (`version`)
3. `server.json` (both top-level `version` and `packages[0].version`)
4. `.claude-plugin/plugin.json` (`version`)
5. `.claude-plugin/marketplace.json` (`metadata.version` and `plugins[0].version`)
6. `packaging/localcpa_windows.iss` (`#define AppVersion`)
7. `tests/test_v03_m1_foundation.py`
8. `tests/test_v05_m4_packaging.py`

Additional CI & platform invariants (`v0.5.8+`):
- **MCP tool-count sync (`47` core + `26` SMB = `73` total):** Whenever adding or removing MCP tools, keep `README.md`, `llms.txt`, `pyproject.toml`, `server.json` (`description` strictly `<= 100` chars for Official MCP Registry validation), `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `.github/workflows/ci.yml`, `.github/workflows/release-desktop.yml`, `deployments/`, and `skills/` synchronized (enforced by `TestReadmeSync` in `tests/test_audit_fixes_benchmarks.py` and `TestCounts` in `tests/test_boomer_proof_docs.py`).
- **Windows HTTP early-error body drain (`WinError 10053`):** In `BaseHTTPRequestHandler` servers (`src/local_cpa/agent_mcp.py`), drain small (`<= 64 KiB`) unread `Content-Length` request bodies before closing connections on `4xx`/`5xx` so Windows Winsock sends `FIN` rather than `RST`.
- **macOS `hdiutil create` retry (`packaging/build_macos.sh`):** Preserve the 5-attempt retry backoff around `hdiutil create` so transient Spotlight/XProtect scans on `macos-15-intel` (`x86_64`) runners never fail DMG creation with `Resource busy`.
- **Windows 11 ARM64 (`24H2+`) Prism emulation & `0xC0000409` CLR guard (`v0.6.0+`):**
  - Keep `_probe_windows_clr_webview_safe()` (`--probe-webview` child check) + Microsoft Edge `--app=` fallback in `packaging/desktop_launcher.py`, and Win32 `ctypes.windll.kernel32.GlobalMemoryStatusEx` RAM detection in `src/local_cpa/local_llm_runtime.py`: on Windows 11 ARM64 `24H2+`, x64 `.NET Framework v4.0.30319` (`pythonnet` / `powershell.exe`) can abort at the OS kernel level with `0xC0000409` (`__fastfail`).
  - Keep out-of-process `llama-server.exe` selecting native `windows_arm64_cpu` on ARM64 Windows hosts while in-process `ctypes.CDLL` (`transcribe.dll` in `src/local_cpa/local_voice_runtime.py`) matches the running Python interpreter ABI (`"amd64" in sys.version.lower()`) and registers sibling DLL directories via `os.add_dll_directory()`.
  - Keep `certifi` bundled in `packaging/local_cpa.spec` (optional build-time CA data) plus the verified OS `curl` TLS fallback (with hop-by-hop `_validate_https_download_url` allowlist enforcement and pinned SHA-256 checks) so fresh Windows 11 / macOS machines never fail 1-click bundle downloads with `CERTIFICATE_VERIFY_FAILED`.

Use the workspace maintainer skills in `.agents/skills/` for repeatable release and wrap-up discipline:
- **`desktop-release-ship`** (`.agents/skills/desktop-release-ship/SKILL.md`): End-to-end 8-file bump → 4-gate verification (`unittest`, macOS `.app`, CI build, Windows 11 UTM VM) → GitHub Release + PyPI/MCP/Desktop asset watch.
- **`end-of-session-handoff`** (`.agents/skills/end-of-session-handoff/SKILL.md`): End-of-session repo hygiene (git status, stale worktrees, orphan processes), test proof, `AGENTS.md` drift audit, and structured handoff artifact for the next agent.
