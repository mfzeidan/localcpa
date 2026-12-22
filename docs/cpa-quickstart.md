# CPA Firm Quickstart (Windows & Mac — No Coding Required)

> **Plain-English Guide for CPAs, EAs, Bookkeepers & Firm Owners.**  
> No Python knowledge, terminal expertise, Claude account, or GitHub account required to get started.
>
> **Tip if you asked Claude or ChatGPT to help you explore this:** Feel free to chat with Claude about LocalCPA or walk through synthetic examples! Just note that `claude.ai` in a web browser cannot install apps or save workpapers to your PC. Download the standalone Windows/Mac Desktop App below (takes 60 seconds), then either **click Setup & Connections → Connect Claude Desktop** to explore conversationally with Claude on the built-in fake **Apex Plumbing Demo**, or use LocalCPA 100% offline on its own.

---

## 1. The 30-Second Privacy Map: "Where Does My Client's Data Go?"

Before connecting *any* AI assistant to tax or accounting files, know the difference between **where the app sits** and **where the AI brain runs**:

| Tool | Where the App Runs | Where Your Files & Chat Go | Sends Client Data to the Cloud? |
|---|---|---|---|
| **LocalCPA Desktop App (`127.0.0.1`)** | On your PC (native desktop window, or local browser fallback) | Stays 100% on your hard drive | **NO — 100% Offline (`IRC § 7216`-Safe)** |
| **LocalCPA + Local Offline AI** *(Ollama / `llama.cpp`)* | On your PC (`127.0.0.1`) | Stays 100% on your hard drive | **NO — 100% Offline (`IRC § 7216`-Safe)** |
| **Claude.ai / ChatGPT.com (Website)** | In your web browser | Uploaded to Anthropic / OpenAI servers | **YES** *(and nothing saves to your PC automatically)* |
| **Claude Desktop / Claude Code CLI / Grok / Codex** | Installed on your PC (**local hands**) | **Streamed to Anthropic / xAI / OpenAI cloud APIs (cloud brain)** | **YES — triggers `IRC § 7216` for paid preparers** |

> **Privacy & Firm Policy (`IRC § 7216` / `§ 6713`):**  
> - **Exploring with Claude on dummy data (`Apex Plumbing Demo`)?** Zero real client data is involved — go ahead and explore freely!  
> - **Closing your own company's books (not a paid preparer)?** `IRC § 7216` does not restrict your own business data, so use Claude or offline mode whichever you prefer.  
> - **Paid tax preparers handling live client files:** Under `Treas. Reg. § 301.7216-1(b)(5)`, sending identifiable client Tax Return Information (bank statements, 1099s, W-9s, K-1s, trial balances) to **any** cloud AI (Claude, ChatGPT, or Grok — even via a local CLI!) is a third-party disclosure that generally requires **standalone signed written taxpayer consent (`Rev. Proc. 2013-14`)** or following your firm's AI policy. Want zero cloud consent headaches? **Track 1 (LocalCPA Offline App)** runs `$0.00` bank tie-outs, review queues, and Excel/.zip workpapers with zero AI required.

---

## 2. Plain-English Translator (4 Tech Words You Might Hear)

- **Connector / "MCP":** A secure plug-in bridge that lets Claude/ChatGPT hand numbers to LocalCPA on your PC for exact cent-for-cent math and real Excel files — instead of the AI guessing totals in its head.
- **Artifact:** A temporary preview panel inside a web chat (like `claude.ai`). It is **not** saved on your computer until you export a real file (`.xlsx`, `.csv`, `.zip`).
- **`.md` (Markdown) file:** A clean, lightweight text memo (readable in Notepad or any viewer) — e.g., `POSITIONS.md` summarizes the tax positions taken in your year-end workpaper binder.
- **`http://127.0.0.1:8742`:** Your own computer's private internal address. Opening it in Chrome or Edge does **not** put your data on the internet — unplug your Wi-Fi and it still works.

---

## 3. Pick Your Starting Track

### Track 1 (100% Offline Standalone App — Zero Coding)
*Great for CPA firms wanting zero `IRC § 7216` third-party cloud exposure and zero terminal commands.*

1. **Install LocalCPA:**
   - **Windows / Mac Desktop App (Zero Python, Zero Terminal, No GitHub Account Required):** Download the latest installer from [**GitHub Releases (Latest)**](https://github.com/mozap01/localcpa/releases/latest) below:
     - **Windows 10/11:** `LocalCPA-Setup-*-win64.exe` (standard per-user installer — no admin prompt needed)
     - **Mac with Apple chip (M1 or newer):** `LocalCPA-*-macos-arm64.dmg` (open it and drag **LocalCPA** into Applications, then open it from Applications)
     - **Mac with Intel processor:** `LocalCPA-*-macos-x86_64.dmg` (open it and drag **LocalCPA** into Applications, then open it from Applications)
   - Seeing a security warning on first launch? That's expected — see [Troubleshooting First Launch](#troubleshooting-first-launch).
   - *(Or if you already have Python / `uv` installed: run `uvx localcpa web` or `pip install localcpa && localcpa web`.)*
2. **Run the 3-Minute Fake Client Test Drive (Before Any Real Client Data):**
   - Double-click **LocalCPA** — it opens in a native desktop app window with a green **`Offline · On This PC Only`** badge (unplug Wi-Fi and it still works).
   - Click **Load Sample Client (Apex Plumbing Demo)**.
   - Review the flagged items, inspect the `$0.00` tie-out, and export **`10_WORKPAPERS.xlsx`** to open in Microsoft Excel.
3. **Optional Local Offline AI — Which Computer / Model Fits My Desk? (Still 100% Offline):**
   - **Remember:** LocalCPA needs **zero AI** for `$0.00` bank tie-outs, transfer matching, review queues, reconciliations, and Excel/.zip tax lead sheets (runs in `<1 second` on any 8 GB+ Windows or Mac office computer).
   - If you want 100% offline payee suggestions and `Ask` Q&A (`IRC § 7216`-safe, zero cloud uploads), install [Ollama](https://ollama.com/download) and run the one-line command matching your computer in **Terminal** (Mac) or **PowerShell** (Windows) — LocalCPA detects it automatically:

   | Computer on Your Desk | Best Offline Model *(Download Size)* | One-Line Ollama Command |
   |---|---|---|
   | **Standard Windows Office Laptop** *(Lenovo ThinkPad, Dell Latitude, HP EliteBook — no NVIDIA graphics card)* **or Older 8 GB Mac** | `qwen3:4b` (`2.5 GB` light CPU model) — *or skip AI entirely* | `ollama run qwen3:4b` |
   | **16 GB Apple Mac** *(M4 Mac Mini $599 base, MacBook Air / Pro, iMac)* **or Windows PC with 8 GB NVIDIA RTX** *(RTX 3060 Ti / 4060 / 5060)* | **LocalCPA 8B Companion** (`4.9 GB`) | `ollama run hf.co/mzeidan/LocalCPA-Qwen3-8B-v0.1-GGUF:UD-Q4_K_XL` |
   | **24–32 GB+ Apple Mac** *(Mac Mini, MacBook Pro, Mac Studio)* **or Windows PC with 12–24 GB+ NVIDIA RTX** *(RTX 3060 12GB / 4070 / 4080 / 4090 / 5070)* | **LocalCPA 14B Companion** (`8.6 GB`) | `ollama run hf.co/mzeidan/LocalCPA-Qwen3-14B-v0.1-GGUF:UD-Q4_K_XL` |

   - **Shared Office Mac Mini Tip (Great for Windows Firms):** Have standard ThinkPads or Dells at staff desks? One quiet 16–32 GB Mac Mini (or RTX desktop) on your office network can power local AI for the whole team — just check **Allow Office LAN Server (e.g. Mac Mini)** on LocalCPA's Review or Ask tab. *(Older 8 GB M1/M2 Macs should stick to `qwen3:4b` or no-AI mode so Excel and Chrome keep plenty of RAM.)*
   - **Optional — Speaking Short Notes (No Extra Download):** On **Apple Silicon Macs (M1–M4+)** and **Windows 11 PCs (Voice Access, 22H2+)**, built-in OS dictation can run on-device into any LocalCPA text box once enabled in System Settings. **Caution:** Dictation on **Intel Macs** and Windows **`Win+H` Voice Typing** send audio to Apple or Microsoft cloud servers — avoid speaking identifiable client names, EINs, or tax figures unless your firm policy and `IRC § 7216` consent allow it.

---

### Track 2 (Explore & Work With Claude Desktop — 1-Click Connect)
*Great if you want to explore LocalCPA conversationally with Claude right away — try it risk-free on the fake **Apex Plumbing Demo** or dummy data, or use it on your own / firm-policy-approved books (with `Rev. Proc. 2013-14` consent for live client tax files).*

1. Install **LocalCPA** (Track 1) and install the official [**Claude Desktop app**](https://claude.ai/download) — **not** `claude.ai` in Chrome.
2. Open the LocalCPA app → click **Setup & Connections** in the top bar → check the `IRC § 7216` acknowledgement box → click **Connect Claude Desktop**.
   - LocalCPA automatically detects both standard Windows installs (`%APPDATA%\Claude`) and Microsoft Store / MSIX installs (`LocalCache\Roaming\Claude`) and wires all 73 tools cleanly (zero manual JSON editing!).
   - *Upstream reference if you want to inspect Anthropic's connector docs: [Model Context Protocol User Quickstart](https://modelcontextprotocol.io/quickstart/user) guide.*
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

1. **Test on fake data first:** Always run the 3-minute **Apex Plumbing Demo** before touching a real client's statements.
2. **Keep LocalCPA out of OneDrive / Dropbox / Google Drive:** Windows 11 auto-syncs `Desktop` and `Documents` to OneDrive. Storing SQLite client vaults inside a cloud-synced folder both leaks client data to the cloud and corrupts SQLite files. Keep data in the default non-synced local folder (`C:\Users\<YourName>\.local-cpa`) and check **Setup & Connections** (or `localcpa doctor`) for a green check.
3. **Verify `$0.00` tie-outs every time:** Never trust mental math from any AI chat. LocalCPA's deterministic engine proves `$0.00` tie-outs on bank statements and consolidated 1099-Bs and refuses to hide variances.

---

## Troubleshooting First Launch

### Why do I see a security warning?
LocalCPA is free, open-source software that is not yet code-signed by Apple or Microsoft (signing requires an annual certificate). The warning is about an **unverified publisher**, not malware detected in the file. For extra assurance, you can compare the file's SHA-256 fingerprint against `SHA256SUMS.txt` on the same Releases page (see [Verify your download](#verify-your-download-optional) below).

### Windows
1. **Browser says "isn't commonly downloaded" (Edge):** hover the download → **…** → **Keep** → **Show more** → **Keep anyway**. (Chrome: click **Keep**.)
2. **"Windows protected your PC" (blue box):** click **More info** → **Run anyway**.
3. **"Smart App Control blocked…" or no "Run anyway" button:** your PC (or your firm's IT policy) blocks unsigned apps. Do **not** disable security settings on a firm PC — ask IT to allow `%LOCALAPPDATA%\Programs\LocalCPA\LocalCPA.exe`, or try on another computer.
4. **Antivirus quarantined a file / "LocalCPA-mcp.exe is missing":** restore it from **Windows Security → Protection history**, or reinstall LocalCPA.
5. **Windows 10 opens LocalCPA in Chrome or Edge instead of its own window:** normal on PCs without Microsoft Edge WebView2 installed — everything works the same.

### Mac
1. **Which Mac do I have?** Open the Apple menu → **About This Mac**. If it says **Chip: Apple M1 / M2 / M3 / M4**, download `LocalCPA-*-macos-arm64.dmg`. If it says **Processor: Intel**, download `LocalCPA-*-macos-x86_64.dmg`.
2. **Install:** open the `.dmg` and drag **LocalCPA** into **Applications**. If the disk window has no Applications shortcut, open a new Finder window (`Cmd+N`) → **Applications** and drag it there. Eject the disk image, then open LocalCPA **from Applications** (not from the disk image or Downloads — otherwise the Claude Desktop connection breaks after a restart).
3. **"Apple could not verify 'LocalCPA' is free of malware":** click **Done** → open **System Settings → Privacy & Security** → scroll down to *"LocalCPA was blocked…"* → click **Open Anyway** → enter your Mac password → **Open Anyway**. You only do this once. *(macOS 14 and earlier: Control-click LocalCPA in Applications → **Open** → **Open**.)*
4. **"LocalCPA is damaged and can't be opened":** this is the same unsigned-app check worded confusingly by macOS. Delete the copy, re-download from Releases using Safari or Chrome, and repeat step 3. If it persists and you're comfortable with Terminal: `xattr -dr com.apple.quarantine /Applications/LocalCPA.app`.

### Verify your download (optional)
- **Windows PowerShell:** `Get-FileHash $HOME\Downloads\LocalCPA-Setup-<version>-win64.exe`
- **Mac Terminal (Apple Silicon):** `shasum -a 256 ~/Downloads/LocalCPA-<version>-macos-arm64.dmg`
- **Mac Terminal (Intel):** `shasum -a 256 ~/Downloads/LocalCPA-<version>-macos-x86_64.dmg`
- Confirm the output matches the corresponding line in `SHA256SUMS.txt` on the Releases page.

### Where is my data?
All client books live in a private folder on your computer:
- **Windows:** `C:\Users\<you>\.local-cpa`
- **Mac:** `/Users/<you>/.local-cpa` *(hidden folder; in Finder press `Cmd+Shift+.` to reveal it)*

Click **Setup & Connections** inside LocalCPA to see the exact path and confirm a green check. **Keep this folder out of OneDrive, Dropbox, iCloud, and Google Drive** — cloud syncing both uploads client data off your machine and can corrupt SQLite ledger files.

### Quit, update, uninstall
- **Quit:** close the LocalCPA window (on Mac, `Cmd+Q`). If LocalCPA opened in a browser tab, click **Stop LocalCPA** in the top bar.
- **Update:** download and run the newer Windows installer, or drag the newer Mac app into **Applications** to replace the old one. Your client data in `.local-cpa` is kept.
- **Uninstall:** Windows → **Settings → Apps → Installed apps → LocalCPA → Uninstall**. Mac → drag **LocalCPA** from **Applications** to the Trash. Uninstalling does **not** delete `.local-cpa` (delete that folder manually if you want to erase client data). If you connected Claude Desktop, also remove the `local-cpa` entry from Claude Desktop's settings.

### Claude Desktop doesn't show LocalCPA
- Fully quit Claude Desktop (**Windows:** right-click the Claude icon in the bottom-right system tray `^` → **Quit**; **Mac:** `Cmd+Q`) and reopen it.
- Click **Setup & Connections → Re-Check** in LocalCPA to confirm it says the connector is configured.
- `claude.ai` in a web browser can never connect to LocalCPA — only the installed **Claude Desktop** app can.
