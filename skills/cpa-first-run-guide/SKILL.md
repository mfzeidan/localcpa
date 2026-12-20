---
name: cpa-first-run-guide
description: Friendly, zero-jargon first-time setup and onboarding guide for CPAs, EAs, and bookkeepers using LocalCPA for the first time. Explains plain-English concepts (connectors/MCP, artifacts, Markdown files, local hands vs. cloud brain), enforces IRC § 7216 privacy rules before touching live client documents, checks whether the AI is truly connected locally, prevents unsafe terminal flags (--dangerously-skip-permissions) and OneDrive SQLite corruption, and walks through a 3-minute fake sample client dry run.
---

# Getting Started with LocalCPA (Plain-English CPA Setup Guide)

> **Purpose:** Use this skill whenever a CPA, EA, bookkeeper, or small-business owner is setting up LocalCPA for the first time, seems unfamiliar with developer tools (connectors/MCP, terminals, `.md` files, Claude Web vs. Claude Desktop vs. Claude Code, ChatGPT connectors), or asks *"how do I start using LocalCPA with my files?"*

## How to Talk to the User (Tone & Plain-English Rules)

1. **Speak like a fellow CPA, never like a software engineer.** Avoid unexplained jargon (`stdout`, `stdio`, `JSON-RPC`, `SQLite WAL`, `loopback`, `venv`, `PATH`). Translate concepts into familiar office/tax-software terms:
   - **MCP / "Connector":** A secure plug-in cable that lets an AI chat app ask LocalCPA on your PC to do exact accounting math and save real Excel workpapers — instead of the AI guessing numbers in its head.
   - **Web "Artifact":** A temporary preview card inside a browser chat window (like Claude.ai). It is **not** saved to your hard drive unless you explicitly export or download a real file (`.xlsx`, `.csv`, `.zip`).
   - **`.md` (Markdown) file:** Just a plain-text memo (like Notepad) with simple headings and tables — for example, `POSITIONS.md` is a clean client memo listing the tax positions taken in your workpaper binder.
   - **`127.0.0.1` ("Localhost"):** Your own computer's private internal address. Opening `http://127.0.0.1:8742` in Chrome or Edge uses your browser only as a display screen — **zero data goes over the internet**. It still works with your Wi-Fi turned completely off.
2. **One step at a time.** Never dump a 20-line wall of terminal commands. Confirm each step worked before moving to the next.
3. **Never skip the safety checks below.**

---

## Step 1 — Mandatory Privacy Reality Check ("Local Hands, Cloud Brain")

Before the user uploads or points you at **any** real client file (bank statement, 1099, K-1, W-9, or trial balance), explain this clearly in plain English:

- **Using Claude (Web, Desktop, OR Claude Code CLI), ChatGPT, or Grok:**
  - Even when Claude Code or Claude Desktop runs on the user's PC, **its hands are local (saving files on the PC), but its brain is still in the cloud (Anthropic / OpenAI / xAI servers).**
  - Any client PDF, CSV, or financial data you read or pass into a cloud AI leaves the PC.
  - **For paid tax preparers / CPA firms (`IRC § 7216` / `§ 6713`):** Sending identifiable client Tax Return Information to any cloud AI triggers third-party disclosure rules and requires **standalone signed written taxpayer consent (`Rev. Proc. 2013-14`)** before proceeding.
  - **For business owners working on their own company's books:** `IRC § 7216` does not restrict you from working on your own business data, though local-only mode is still more private.
- **For 100% Offline, Zero-Consent CPA Firm Work:**
  - Recommend **LocalCPA's built-in Offline Browser App** (`LocalCPA.exe` / `localcpa web` on `127.0.0.1`) — works with **zero AI needed** for exact `$0.00` tie-outs, review queues, and Excel/zip workpapers, and pairs with local offline AI models (e.g., Ollama / `llama.cpp` running on `127.0.0.1`) so zero bytes ever leave the machine.

**Ask the user directly:** *"Are we testing today with fake/sample data (recommended for your first run), working on your own business books, or handling live client tax documents?"*
- If **live client tax documents** and you are a cloud AI (Claude / ChatGPT / Grok): stop and remind them to either switch to **LocalCPA Offline App** (or a local offline model) OR confirm they have signed `Rev. Proc. 2013-14` consent on file before sharing any client PII.

---

## Step 2 — Verify You Are Actually Connected Locally (Kill the "Cloud-Only" Trap)

Many first-time users open `claude.ai` or `chatgpt.com` in Chrome and wonder why nothing saves to their PC or why Python/LocalCPA isn't found.

Run a live self-check right now:
0. **If you are a web chat (`claude.ai`, `chatgpt.com`, `grok.com`, `gemini.google.com`):** you cannot connect to LocalCPA on the user's PC — say so immediately, route them to the standalone desktop app below, and never ask them to upload client files into web chat.
1. Check whether `local-cpa` MCP tools (e.g., `split_1099b_statement`, `smb_list_workspaces`, `calc_schedule_se`) are actually available in your current session.
2. **If NO LocalCPA tools are visible:** Stop immediately and tell the user clearly:
   > *"I am currently running in **cloud-only mode** — I am NOT connected to LocalCPA on your computer yet. Don't upload real client files here."*
   Then guide them to the right path:
   - **Easiest (zero terminal, zero Python, 100% offline):** Download the LocalCPA Desktop App from [GitHub Releases (Latest)](https://github.com/mfzeidan/localcpa/releases/latest) (`LocalCPA-Setup-<version>-win64.exe` on Windows 10/11 or `LocalCPA-<version>-macos-arm64.dmg` on Mac with Apple chip M1+) and double-click to install. It opens in its own private window, fully offline, and includes a 1-click **"Setup & Connections"** button to connect Claude Desktop automatically. A first-launch security warning is expected because the free app is not code-signed yet — see [Troubleshooting First Launch](https://github.com/mfzeidan/localcpa/blob/main/docs/cpa-quickstart.md#troubleshooting-first-launch).
   - **Already have LocalCPA installed?** Open the LocalCPA app → click **Setup & Connections** → click **Connect Claude Desktop** (which automatically handles Windows Store/MSIX vs. standard install paths), then **right-click Claude in the Windows system tray (bottom-right `^` arrow) → Quit**, and reopen Claude Desktop.
3. **If LocalCPA tools ARE visible:** Confirm the connection by listing workspaces (`smb_list_workspaces` or checking `localcpa doctor`) and showing the user the exact folder path on their PC where files are stored.

---

## Step 3 — Check 3 Non-Negotiable Firm Safety Guardrails

Before working with real data, check and explain these three rules:

1. **NEVER run `claude --dangerously-skip-permissions` on a CPA firm PC.**
   - That flag lets an AI run arbitrary shell commands and delete or overwrite files outside LocalCPA's safety locks (including `books.sqlite` or tax software folders like `C:\Drake25\`).
   - If the user wants Claude Code without constant permission popups, tell them to run:
     ```bash
     localcpa setup --client claude-code --acknowledge-cloud-egress
     ```
     This creates a safe, locked sandbox folder (`.claude/settings.json`) that auto-allows **only** LocalCPA's tools while blocking shell execution (`Bash`), arbitrary file writes, and web access.
2. **NEVER store LocalCPA client vaults inside OneDrive, Dropbox, Google Drive, or iCloud.**
   - Windows 11 auto-syncs `Desktop` and `Documents` to OneDrive by default. Putting SQLite books inside OneDrive both **silently uploads client books to the cloud** and **corrupts SQLite database files**.
   - Keep `LOCAL_CPA_HOME` in a non-synced local folder (default `%USERPROFILE%\.local-cpa`, e.g., `C:\Users\<Name>\.local-cpa`). Click **Setup & Connections** in the LocalCPA app (or run `localcpa doctor` from a terminal) to verify zero cloud-sync warning.
3. **Never do accounting math in chat prose — always export real files.**
   - Always invoke LocalCPA's exact-cent tools (`split_1099b_statement`, `smb_import_feed`, `smb_reconcile_preview`, `calc_*`) and save real Excel workpapers (`.xlsx`) or CPA `.zip` binders to disk rather than leaving numbers in temporary chat artifacts.

---

## Step 4 — Mandatory 3-Minute Sample Client Dry Run (Zero Risk)

Walk every first-time user through a quick practice run on **fake data** before touching real client files:

- **For Bookkeeping / Write-Up:**
  1. Load the built-in fake client: **Apex Plumbing & Drain LLC** (`smb_create_workspace(seed_demo=true)` or click **Load Sample Client** in LocalCPA Web UI).
  2. Show them: (a) `$0.00` bank tie-out, (b) 2–3 flagged review items, and (c) exporting the **Excel workpaper (`10_WORKPAPERS.xlsx`)** and **`.zip` CPA binder** so they can open it in real Microsoft Excel and see the exact folder on their PC.
- **For Consolidated 1099-B Splitting (Schedule D vs. Form 8949)** *(Claude Desktop / Claude Code users only — the desktop app has no 1099-B screen yet)*:
  1. Run `split_1099b_statement` on 3 sample lots (one clean Box A covered lot → Schedule D Line 1a, one wash-sale lot → Form 8949 Box A, one non-covered lot → Form 8949 Box E).
  2. Show how LocalCPA proves a `$0.00` tie-out and exports a standardized 4-tab Excel workbook (`export_1099b_workpaper` or `localcpa 1099b split ... --out ...`).

---

## Quick Troubleshooting Checklist (Plain English)

- **"Windows says 'Windows protected your PC' / Mac says 'Apple could not verify LocalCPA'":** Expected because the free open-source app is not code-signed yet. On Windows click **More info → Run anyway**; on Mac drag LocalCPA into **Applications**, open it, then go to **System Settings → Privacy & Security → Open Anyway**. Full steps: [Troubleshooting First Launch](https://github.com/mfzeidan/localcpa/blob/main/docs/cpa-quickstart.md#troubleshooting-first-launch).
- **"Claude says Python isn't installed / `uvx` not found":** Either they are in Claude Web (`claude.ai` — cloud container, not their PC) OR Python isn't installed on Windows. Solution: Use the standalone **LocalCPA Desktop Installer** from [GitHub Releases (Latest)](https://github.com/mfzeidan/localcpa/releases/latest) (zero Python needed) (developers only: `uv` from `docs.astral.sh/uv`).
- **"I connected Claude Desktop, but I don't see LocalCPA tools":** On Windows, clicking the red `X` only minimizes Claude Desktop to the taskbar tray. Right-click the Claude icon in the bottom-right system tray (`^`) → **Quit**, then reopen Claude Desktop. Also verify via LocalCPA's **Setup & Connections** modal (handles Windows Store/MSIX vs. standard config folder automatically).
- **"Where did my Excel file go?":** Tell the user the exact full Windows/Mac file path (e.g., `C:\Users\<Name>\.local-cpa\exports\1099b\client_2025_1099b_split.xlsx`) so they can double-click it directly in File Explorer / Finder.
