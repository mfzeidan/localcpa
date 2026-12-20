# CPA Firm Quickstart (Windows & Mac — No Coding Required)

> **Plain-English Guide for CPAs, EAs, Bookkeepers & Firm Owners.**  
> No Python knowledge, terminal expertise, Claude account, or GitHub account required to get started.
>
> **Tip if you asked Claude or ChatGPT to help you install this:** You do **not** need to "point Claude at GitHub or PyPI" — `claude.ai` in a browser cannot install apps or save workpapers to your PC. Download the standalone Windows/Mac Desktop App below first (takes 60 seconds, works 100% offline), and if you want Claude Desktop connected later, click **Setup & Connections** inside the app.

---

## 1. The 30-Second Privacy Map: "Where Does My Client's Data Go?"

Before connecting *any* AI assistant to tax or accounting files, know the difference between **where the app sits** and **where the AI brain runs**:

| Tool | Where the App Runs | Where Your Files & Chat Go | Sends Client Data to the Cloud? |
|---|---|---|---|
| **LocalCPA Desktop App (`127.0.0.1`)** | On your PC (native desktop window, or local browser fallback) | Stays 100% on your hard drive | **NO — 100% Offline (`IRC § 7216`-Safe)** |
| **LocalCPA + Local Offline AI** *(Ollama / `llama.cpp`)* | On your PC (`127.0.0.1`) | Stays 100% on your hard drive | **NO — 100% Offline (`IRC § 7216`-Safe)** |
| **Claude.ai / ChatGPT.com (Website)** | In your web browser | Uploaded to Anthropic / OpenAI servers | **YES** *(and nothing saves to your PC automatically)* |
| **Claude Desktop / Claude Code CLI / Grok / Codex** | Installed on your PC (**local hands**) | **Streamed to Anthropic / xAI / OpenAI cloud APIs (cloud brain)** | **YES — triggers `IRC § 7216` for paid preparers** |

> **Critical `IRC § 7216` / `§ 6713` Rule for Paid Preparers:**  
> Under `Treas. Reg. § 301.7216-1(b)(5)`, sending identifiable client Tax Return Information (bank statements, 1099s, W-9s, K-1s, trial balances) to **any** cloud AI (Claude, ChatGPT, or Grok — even via a local CLI!) is a third-party disclosure requiring **standalone signed written taxpayer consent (`Rev. Proc. 2013-14`)**.  
> - **Want zero cloud consent headaches?** Use **Track 1 (LocalCPA Offline App)** — zero AI is required for `$0.00` bank tie-outs, review queues, 1099-B splitting, and Excel/zip workpapers.  
> - **Closing your own company's books (not a paid preparer)?** `IRC § 7216` does not restrict your own business data, though local-only mode is still more private.

---

## 2. Plain-English Translator (4 Tech Words You Might Hear)

- **Connector / "MCP":** A secure plug-in bridge that lets Claude/ChatGPT hand numbers to LocalCPA on your PC for exact cent-for-cent math and real Excel files — instead of the AI guessing totals in its head.
- **Artifact:** A temporary preview panel inside a web chat (like `claude.ai`). It is **not** saved on your computer until you export a real file (`.xlsx`, `.csv`, `.zip`).
- **`.md` (Markdown) file:** A clean, lightweight text memo (readable in Notepad or any viewer) — e.g., `POSITIONS.md` summarizes the tax positions taken in your year-end workpaper binder.
- **`http://127.0.0.1:8742`:** Your own computer's private internal address. Opening it in Chrome or Edge does **not** put your data on the internet — unplug your Wi-Fi and it still works.

---

## 3. Pick Your Starting Track

### Track 1 (Recommended Default — Zero Coding, 100% Offline)
*Best for CPA firms wanting zero `IRC § 7216` third-party cloud exposure and zero terminal commands.*

1. **Install LocalCPA:**
   - **Windows / Mac Desktop App (Zero Python, Zero Terminal, No GitHub Account Required):** Download the latest installer from **[GitHub Releases (Latest)](https://github.com/mfzeidan/localcpa/releases/latest)**:
     - **Windows 10/11:** `LocalCPA-Setup-*-win64.exe` (standard per-user installer — no admin prompt needed)
     - **Mac:** `LocalCPA-*-macos-*.dmg` (open and drag **LocalCPA** into Applications)
   - *(Or if you already have Python / `uv` installed: run `uvx localcpa web` or `pip install localcpa && localcpa web`.)*
2. **Run the 3-Minute Fake Client Test Drive (Before Any Real Client Data):**
   - Double-click **LocalCPA** — it opens in a native desktop app window with a green **`Offline · On This PC Only`** badge (unplug Wi-Fi and it still works).
   - Click **Load Sample Client (Apex Plumbing Demo)**.
   - Review the flagged items, inspect the `$0.00` tie-out, and export **`10_WORKPAPERS.xlsx`** to open in Microsoft Excel.
3. **Optional Local Offline AI (Still 100% Offline):**
   - Download [Ollama](https://ollama.com/download) (standard Windows/Mac installer) to run an offline open-weight model strictly on `127.0.0.1`. LocalCPA detects it automatically.

---

### Track 2 (Guided Claude Desktop + LocalCPA Connector)
*Best for users who already pay for Claude Desktop and want conversational Q&A + standardized Excel workpapers (use synthetic data first, or ensure `Rev. Proc. 2013-14` consent for live client files).*

1. Install **LocalCPA** (Track 1) and install the official **[Claude Desktop app](https://claude.ai/download)** — **not** `claude.ai` in Chrome.
2. Open LocalCPA in your browser → click **Setup & Connections** in the top bar → check the `IRC § 7216` acknowledgement box → click **Connect Claude Desktop**.
   - LocalCPA automatically detects both standard Windows installs (`%APPDATA%\Claude`) and Microsoft Store / MSIX installs (`LocalCache\Roaming\Claude`) and wires all 72 tools cleanly (zero manual JSON editing!).
   - *(Upstream reference if you want to inspect Anthropic's connector docs: [Model Context Protocol User Quickstart](https://modelcontextprotocol.io/quickstart/user).)*
3. **Crucial Windows Step:** Clicking the `X` on Claude Desktop only minimizes it to the taskbar tray. **Right-click the Claude icon in the bottom-right Windows System Tray (`^`) → Quit**, then reopen Claude Desktop.
4. **Paste this 10-Second Local Check Prompt into Claude Desktop:**
   > *"Before we look at any files, check whether you have LocalCPA tools connected (`smb_list_workspaces` or `split_1099b_statement`) and tell me the exact folder path on my PC where LocalCPA stores data. Do NOT make up an answer or create a web artifact. If you do not see LocalCPA tools, stop and tell me: 'NOT CONNECTED — running in cloud-only mode.'"*

---

### Track 3 (Power Users: Safe Claude Code Sandbox — No `--dangerously-skip-permissions`)
*For tech-savvy partners or IT admins automating workflows via Claude Code CLI.*

Never run `claude --dangerously-skip-permissions` on a workstation holding client tax files — it bypasses LocalCPA's write-gating and lets prompt injections or typos delete `books.sqlite` or touch tax software folders.

Instead, generate a locked LocalCPA sandbox folder:

```bash
localcpa setup --client claude-code --acknowledge-cloud-egress
```

This creates a dedicated sandbox directory with `.mcp.json` (draft-only default) and `.claude/settings.json` that **auto-allows only LocalCPA's tools** while **blocking `Bash`, arbitrary `Write`/`Edit`, and web access** — zero nagging popups *and* zero unrestricted shell access.

---

## 4. Three Firm Safety Rules (Red Box)

1. **Test on fake data first:** Always run the 3-minute **Apex Plumbing Demo** (or 3 fake 1099-B lots) before touching a real client's statements.
2. **Keep LocalCPA out of OneDrive / Dropbox / Google Drive:** Windows 11 auto-syncs `Desktop` and `Documents` to OneDrive. Storing SQLite client vaults inside a cloud-synced folder both leaks client data to the cloud and corrupts SQLite files. Keep data in the default non-synced local folder (`C:\Users\<YourName>\.local-cpa`) and check **Setup & Connections** (or `localcpa doctor`) for a green check.
3. **Verify `$0.00` tie-outs every time:** Never trust mental math from any AI chat. LocalCPA's deterministic engine proves `$0.00` tie-outs on bank statements and consolidated 1099-Bs and refuses to hide variances.
