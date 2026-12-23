"""
LocalCPA Setup Wizard & Environment Doctor (`localcpa doctor`, `localcpa setup`).
Makes connecting LocalCPA to local-only agents (omp, Ollama, llama.cpp) a 1-command
experience while enforcing an explicit IRC § 7216 cloud-egress acknowledgement gate
before wiring cloud-backed MCP clients (Claude Desktop, Claude Code, Cursor, Grok, Codex).
"""
from __future__ import annotations

import json
import os
import platform
import re
import secrets
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import __version__, get_data_dir, get_default_ledger_path, get_default_rag_db_path
from .ledger import init_ledger, verify_chain
from .net_guard import pinned_urlopen
from .rag import rag_stats

CLOUD_MCP_CLIENTS = frozenset({"claude", "claude-code", "cursor", "grok", "codex"})

_CLOUD_SYNC_MARKERS: Tuple[Tuple[str, str], ...] = (
    ("onedrive", "OneDrive"),
    ("dropbox", "Dropbox"),
    ("google drive", "Google Drive"),
    ("googledrive", "Google Drive"),
    ("mobile documents", "iCloud Drive"),
    ("icloud", "iCloud Drive"),
    ("box sync", "Box Sync"),
)


class CloudEgressPermissionError(PermissionError, ValueError):
    """Raised when a cloud-backed MCP client is configured without IRC § 7216 acknowledgement."""


def _cloud_egress_warning(client: str) -> str:
    c_norm = client.lower().strip()
    label_map = {
        "claude": "Claude Desktop",
        "claude-code": "Claude Code CLI",
        "cursor": "Cursor",
        "grok": "Grok Bot / Grok CLI",
        "codex": "OpenAI Codex / Claude Code",
    }
    label = label_map.get(c_norm, client)
    if c_norm == "claude-code":
        base = (
            "IRC § 7216 / Treas. Reg. § 301.7216-1(b)(5) Cloud Egress Warning: "
            "Even though Claude Code CLI runs locally on your PC (local hands), its AI brain runs in "
            "Anthropic's cloud and transmits every file and MCP tool payload it reads (including client "
            "Tax Return Information [TRI]) to Anthropic servers. For paid tax preparers, this requires "
            "standalone signed written taxpayer consent (Rev. Proc. 2013-14). For zero cloud egress, use "
            "`localcpa web` with local Ollama/llama.cpp on 127.0.0.1 or a local-only client (`omp`)."
        )
        return (
            f"{base} Never run `claude --dangerously-skip-permissions` on a machine with client tax files. "
            f"To scaffold a locked LocalCPA sandbox folder anyway, pass `--acknowledge-cloud-egress` (`acknowledge_cloud_egress=True`)."
        )
    base = (
        f"IRC § 7216 / Treas. Reg. § 301.7216-1(b)(5) Cloud Egress Warning: "
        f"{label} transmits MCP tool inputs and outputs (including client ledger data / Tax Return Information [TRI]) "
        f"to third-party cloud servers, which constitutes a third-party disclosure under IRC § 7216 and may require "
        f"standalone written taxpayer consent (Rev. Proc. 2013-14). For zero cloud egress, use `localcpa web` "
        f"with local Ollama/llama.cpp on 127.0.0.1 or a local-only client (`omp`)."
    )
    if c_norm == "grok":
        return (
            f"{base} Business owners closing their own books may proceed directly; paid tax preparers handling "
            f"client TRI should obtain written taxpayer consent before connecting {label}."
        )
    return f"{base} To proceed anyway with {label}, pass `--acknowledge-cloud-egress` (`acknowledge_cloud_egress=True`)."


def detect_cloud_sync_folder(path: Path) -> Optional[str]:
    """
    Detect whether `path` resides inside a cloud-synced folder (OneDrive, Dropbox, Google Drive,
    iCloud, Box). Storing SQLite client vaults inside cloud-sync folders risks BOTH accidental
    cloud upload of client Tax Return Information AND SQLite WAL/hash-chain corruption.
    """
    low_parts = [p.lower() for p in path.parts]
    full_low = str(path).lower()
    for marker, label in _CLOUD_SYNC_MARKERS:
        if any(marker in part for part in low_parts) or marker in full_low:
            return (
                f"CLOUD_SYNC_WARNING: LocalCPA data folder ({path}) appears to be inside {label}. "
                f"Cloud-synced folders can silently upload client books to third-party servers AND "
                f"corrupt SQLite WAL/hash chains. Move LOCAL_CPA_HOME to a non-synced local path "
                f"(e.g., C:\\LocalCPA-Data or ~/.local-cpa outside Desktop/Documents)."
            )
    return None


def _probe_json(url: str, timeout: float = 1.5) -> Tuple[bool, Optional[Dict[str, Any]]]:
    try:
        with pinned_urlopen(url, allow_private_lan=False, timeout=timeout) as r:
            if not (200 <= r.status < 300):
                return False, None
            raw = r.read(262_144)
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return True, parsed if isinstance(parsed, dict) else None
            except Exception:
                return True, None
    except Exception:
        return False, None


def _probe_http(url: str, timeout: float = 1.5) -> bool:
    ok, _ = _probe_json(url, timeout=timeout)
    return ok


def _extract_models_from_payload(payload: Optional[Dict[str, Any]]) -> List[str]:
    if not isinstance(payload, dict):
        return []
    models: List[str] = []
    seen: set[str] = set()

    # Ollama `/api/tags` format: {"models": [{"name": "qwen3:8b", ...}]}
    ollama_models = payload.get("models")
    if isinstance(ollama_models, list):
        for item in ollama_models:
            if not isinstance(item, dict):
                continue
            mname = str(item.get("name") or item.get("model") or "").strip()
            if mname and mname not in seen:
                seen.add(mname)
                models.append(mname)

    # OpenAI `/v1/models` format: {"data": [{"id": "qwen3:8b", ...}]}
    openai_models = payload.get("data")
    if isinstance(openai_models, list):
        for item in openai_models:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            if mid and mid not in seen:
                seen.add(mid)
                models.append(mid)

    return models


def detect_local_llm_endpoints(
    candidates: Optional[Sequence[Dict[str, Optional[str]]]] = None,
    timeout: float = 1.5,
) -> List[Dict[str, Any]]:
    """
    Probe standard localhost OpenAI-compatible & Ollama ports (strictly loopback 127.0.0.1).
    Returns online endpoints including `name`, `base_url`, `status`, and parsed `models: List[str]`.
    """
    probe_list: Sequence[Dict[str, Optional[str]]] = (
        candidates
        if candidates is not None
        else (
            {
                "name": "LocalCPA Managed AI (18090)",
                "base_url": "http://127.0.0.1:18090/v1",
                "health_url": "http://127.0.0.1:18090/health",
                "models_url": "http://127.0.0.1:18090/v1/models",
            },
            {
                "name": "llama.cpp (18080)",
                "base_url": "http://127.0.0.1:18080/v1",
                "health_url": "http://127.0.0.1:18080/health",
                "models_url": "http://127.0.0.1:18080/v1/models",
            },
            {
                "name": "llama.cpp (8080)",
                "base_url": "http://127.0.0.1:8080/v1",
                "health_url": "http://127.0.0.1:8080/health",
                "models_url": "http://127.0.0.1:8080/v1/models",
            },
            {
                "name": "Ollama (11434)",
                "base_url": "http://127.0.0.1:11434/v1",
                "health_url": "http://127.0.0.1:11434/api/tags",
                "models_url": None,
            },
            {
                "name": "LM Studio (1234)",
                "base_url": "http://127.0.0.1:1234/v1",
                "health_url": "http://127.0.0.1:1234/v1/models",
                "models_url": None,
            },
        )
    )
    found: List[Dict[str, Any]] = []
    for c in probe_list:
        health_url = c.get("health_url") or ""
        if not health_url:
            continue
        ok, payload = _probe_json(health_url, timeout=timeout)
        if not ok:
            continue
        models = _extract_models_from_payload(payload)
        models_url = c.get("models_url")
        if not models and models_url:
            m_ok, m_payload = _probe_json(models_url, timeout=timeout)
            if m_ok:
                models = _extract_models_from_payload(m_payload)
        found.append(
            {
                "name": str(c.get("name") or ""),
                "base_url": str(c.get("base_url") or ""),
                "status": "online",
                "models": models,
            }
        )
    return found


def macos_app_location_warning() -> Optional[str]:
    """
    Detect when a frozen macOS LocalCPA.app is running from App Translocation or a mounted DMG
    volume (`/Volumes/`), where wiring an absolute MCP path into Claude Desktop would break
    after eject or reboot.
    """
    if not getattr(sys, "frozen", False) or platform.system() != "Darwin":
        return None
    s = str(sys.executable).replace("\\", "/")
    if "/AppTranslocation/" in s or s.startswith("/Volumes/"):
        return (
            "LocalCPA is running from a temporary location (the disk image or Downloads). "
            "Quit LocalCPA, drag it into your Applications folder, open it from Applications, "
            "then click Connect again — otherwise the Claude connection breaks after a restart."
        )
    return None


def resolve_mcp_command(*, profile: str = "full", data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """
    Return the most reliable command/args to launch localcpa-mcp (defaulting to `--profile full`
    so Claude Desktop and other MCP clients receive all 73 tools, including SMB & 1099-B).

    Handles frozen PyInstaller desktop builds (`sys.frozen`) by preferring the sibling
    console-enabled `LocalCPA-mcp.exe` (Windows) or `LocalCPA-mcp` (POSIX) binary rather than
    passing `-m local_cpa.mcp_server` to a frozen launcher.
    """
    eff_data_dir = str((Path(data_dir).expanduser().resolve() if data_dir is not None else get_data_dir()))
    env = {"LOCAL_CPA_HOME": eff_data_dir}

    if getattr(sys, "frozen", False):
        exe_path = Path(sys.executable).resolve()
        sibling_name = "LocalCPA-mcp.exe" if platform.system() == "Windows" else "LocalCPA-mcp"
        sibling = exe_path.parent / sibling_name
        if sibling.is_file():
            chosen = sibling
        elif platform.system() == "Windows" and exe_path.name.lower() == "localcpa.exe":
            # Never silently wire the windowless console=False LocalCPA.exe into stdio MCP!
            raise FileNotFoundError(
                f"Expected console MCP helper '{sibling}' alongside '{exe_path}', but it is missing "
                "(check Windows Defender quarantine or reinstall LocalCPA)."
            )
        else:
            chosen = exe_path
        return {
            "command": str(chosen),
            "args": ["mcp", "--profile", profile],
            "env": env,
        }

    exe = shutil.which("localcpa-mcp") or shutil.which("local-cpa-mcp")
    if exe:
        return {"command": exe, "args": ["--profile", profile], "env": env}
    return {
        "command": sys.executable,
        "args": ["-m", "local_cpa.mcp_server", "--profile", profile],
        "env": env,
    }


def _windows_claude_candidate_paths() -> List[Tuple[str, Path]]:
    """
    Return candidate `(kind, config_path)` pairs for Claude Desktop on Windows:
      1. Standard Roaming install (`%APPDATA%\\Claude\\claude_desktop_config.json`)
      2. Microsoft Store / MSIX virtualized install
         (`%LOCALAPPDATA%\\Packages\\Claude_*\\LocalCache\\Roaming\\Claude\\claude_desktop_config.json`)
    """
    candidates: List[Tuple[str, Path]] = []
    appdata = os.environ.get("APPDATA", "").strip()
    roaming_base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
    candidates.append(("roaming", roaming_base / "Claude" / "claude_desktop_config.json"))

    localappdata = os.environ.get("LOCALAPPDATA", "").strip()
    local_base = Path(localappdata) if localappdata else (Path.home() / "AppData" / "Local")
    packages_dir = local_base / "Packages"
    if packages_dir.is_dir():
        try:
            for pkg in sorted(packages_dir.glob("Claude_*")):
                if pkg.is_dir():
                    candidates.append(
                        ("msix", pkg / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json")
                    )
        except OSError:
            pass
    return candidates


def detect_claude_desktop_configs() -> Dict[str, Any]:
    """
    Inspect Claude Desktop installation & config status across macOS, Linux, and Windows
    (including both standard Roaming and Microsoft Store / MSIX virtualized paths).
    """
    sys_name = platform.system()
    candidates: List[Tuple[str, Path]] = []
    if sys_name == "Darwin":
        candidates.append(
            ("macos", Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json")
        )
    elif sys_name == "Windows":
        candidates.extend(_windows_claude_candidate_paths())
    else:
        candidates.append(("linux", Path.home() / ".config" / "Claude" / "claude_desktop_config.json"))

    existing_dirs = [(kind, p) for kind, p in candidates if p.parent.is_dir() or p.is_file()]
    # On Windows, any detected MSIX Claude package (Packages\Claude_*) is an installed MSIX build
    # even before LocalCache\Roaming\Claude has been created on first launch!
    msix_entries = [(kind, p) for kind, p in candidates if kind == "msix"]
    roaming_entries = [(kind, p) for kind, p in existing_dirs if kind == "roaming"]

    # Prefer MSIX whenever a Windows Store/MSIX Claude package exists (current official installer);
    # otherwise fall back to first existing config dir or platform default.
    if msix_entries:
        active_path = msix_entries[0][1]
    elif existing_dirs:
        active_path = existing_dirs[0][1]
    else:
        active_path = candidates[0][1]

    installed = bool(existing_dirs or msix_entries)
    if sys_name == "Darwin" and Path("/Applications/Claude.app").is_dir():
        installed = True

    has_entry = False
    stale_warning: Optional[str] = None
    if active_path.is_file():
        try:
            raw_txt = active_path.read_text(encoding="utf-8-sig").strip()
            cfg = json.loads(raw_txt) if raw_txt else {}
            servers = cfg.get("mcpServers") if isinstance(cfg, dict) else None
            if isinstance(servers, dict):
                lc_entry = servers.get("local-cpa") or servers.get("localcpa")
                if isinstance(lc_entry, dict):
                    has_entry = True
                    cmd = str(lc_entry.get("command") or "").strip()
                    if cmd and (os.sep in cmd or "/" in cmd or "\\" in cmd):
                        if not Path(cmd).exists():
                            stale_warning = f"Configured LocalCPA MCP command does not exist on disk: {cmd}"
        except Exception as exc:
            stale_warning = f"Could not parse existing Claude config JSON ({active_path.name}): {exc}"

    conflict_detected = bool(msix_entries and roaming_entries)
    return {
        "platform": sys_name,
        "installed": installed,
        "active_config_path": str(active_path),
        "candidate_paths": [str(p) for _, p in candidates],
        "msix_detected": bool(msix_entries),
        "conflict_detected": conflict_detected,
        "has_local_cpa_entry": has_entry,
        "stale_command_warning": stale_warning,
        "restart_instruction": (
            "On Windows, clicking X only minimizes Claude Desktop to the system tray. "
            "Right-click the Claude icon in the bottom-right system tray (^) -> Quit, then reopen Claude Desktop."
            if sys_name == "Windows"
            else "Fully quit Claude Desktop (Cmd+Q on macOS) and reopen it so it loads the LocalCPA connector."
        ),
    }


def client_config_path(client: str) -> Path:
    c = client.lower().strip()
    sys_name = platform.system()
    if c == "claude":
        if sys_name == "Windows":
            return Path(detect_claude_desktop_configs()["active_config_path"])
        if sys_name == "Darwin":
            return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        return Path.home() / ".config" / "Claude" / "claude_desktop_config.json"
    if c == "cursor":
        return Path.home() / ".cursor" / "mcp.json"
    if c == "omp":
        return Path.home() / ".omp" / "agent" / "mcp.json"
    raise ValueError(f"Unsupported client '{client}'. Choose from: claude, claude-code, cursor, grok, codex, omp, print")


def _build_locked_claude_code_settings() -> Dict[str, Any]:
    """
    Safe zero-nagging Claude Code permission allowlist for CPA workstations.
    Auto-allows LocalCPA MCP tools while hard-denying Bash, arbitrary Write/Edit,
    and outbound WebFetch/WebSearch — eliminating any temptation to use
    `--dangerously-skip-permissions`.
    """
    return {
        "permissions": {
            "allow": [
                "mcp__local-cpa__*",
                "mcp__local_cpa__*",
                "mcp__localcpa__*",
            ],
            "deny": [
                "Bash",
                "Bash(*)",
                "Write",
                "Write(*)",
                "Edit",
                "Edit(*)",
                "MultiEdit",
                "MultiEdit(*)",
                "NotebookEdit",
                "NotebookEdit(*)",
                "WebFetch",
                "WebFetch(*)",
                "WebSearch",
                "WebSearch(*)",
            ],
        }
    }


def configure_mcp_client(
    client: str,
    dry_run: bool = False,
    *,
    acknowledge_cloud_egress: bool = False,
    bearer_token: Optional[str] = None,
    port: int = 8743,
    sandbox_dir: Optional[Path] = None,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Safely merge local-cpa into an MCP client's config JSON (creating a .bak backup first),
    or scaffold a locked sandbox folder for `claude-code`.

    Cloud-backed MCP clients (`claude`, `claude-code`, `cursor`, `grok`, `codex`) transmit MCP
    tool inputs/outputs to third-party cloud servers, triggering IRC § 7216 / Treas. Reg.
    § 301.7216-1(b)(5) TRI disclosure rules. `dry_run=True` previews the config with an
    `irc_7216_warning`, while real writes (`dry_run=False`) require `acknowledge_cloud_egress=True`.
    """
    entry = resolve_mcp_command(profile="full", data_dir=data_dir)
    c_norm = client.lower().strip()
    if not dry_run and c_norm in {"claude", "claude-code", "cursor", "omp"}:
        loc_warning = macos_app_location_warning()
        if loc_warning:
            raise RuntimeError(loc_warning)
    if c_norm == "print":
        return {
            "snippet": {"mcpServers": {"local-cpa": entry}},
            "privacy_notice": (
                "IRC § 7216 Notice: Pasting this MCP snippet into a cloud-backed client "
                "(e.g. Claude Desktop or Cursor) sends MCP tool outputs to third-party cloud "
                "servers (Treas. Reg. § 301.7216-1(b)(5)). For zero cloud egress on live client "
                "Tax Return Information (TRI), use `localcpa web` with local Ollama/llama.cpp "
                "or a local-only client such as `omp`."
            ),
        }
    is_cloud = c_norm in CLOUD_MCP_CLIENTS
    warning = _cloud_egress_warning(c_norm) if is_cloud else None
    if is_cloud and not dry_run and not acknowledge_cloud_egress:
        raise CloudEgressPermissionError(warning)

    if c_norm == "claude-code":
        eff_root = (Path(data_dir).expanduser().resolve() if data_dir is not None else get_data_dir())
        sb_dir = (Path(sandbox_dir).expanduser().resolve() if sandbox_dir is not None else (eff_root / "claude-sandbox"))
        inbox_dir = sb_dir / "inbox"
        mcp_entry = {
            **entry,
            "args": [*entry.get("args", []), "--inbox-dir", str(inbox_dir)],
        }
        mcp_json_obj = {"mcpServers": {"local-cpa": mcp_entry}}
        settings_obj = _build_locked_claude_code_settings()
        mcp_json_path = sb_dir / ".mcp.json"
        settings_path = sb_dir / ".claude" / "settings.json"

        res: Dict[str, Any] = {
            "client": "claude-code",
            "sandbox_dir": str(sb_dir),
            "inbox_dir": str(inbox_dir),
            "mcp_json_path": str(mcp_json_path),
            "settings_path": str(settings_path),
            "mcp_json": mcp_json_obj,
            "claude_settings": settings_obj,
            "dry_run": dry_run,
            "irc_7216_warning": warning,
            "cloud_egress_acknowledged": bool(acknowledge_cloud_egress),
            "safety_instructions": [
                f"Drop statement CSV/XLSX/PDF files into {inbox_dir}",
                f"Open your terminal in {sb_dir} and run plain `claude` (NEVER use `--dangerously-skip-permissions`).",
                "LocalCPA tools are pre-allowed; Bash, arbitrary file writes, and WebFetch are hard-denied by .claude/settings.json.",
                "Reminder: Claude Code's AI brain runs in Anthropic's cloud — use synthetic data first or ensure Rev. Proc. 2013-14 consent for live client TRI.",
            ],
        }
        if not dry_run:
            inbox_dir.mkdir(parents=True, exist_ok=True)
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            mcp_json_path.write_text(json.dumps(mcp_json_obj, indent=2) + "\n", encoding="utf-8")
            settings_path.write_text(json.dumps(settings_obj, indent=2) + "\n", encoding="utf-8")
            res["written"] = True
        return res

    if c_norm == "grok":
        if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
            raise ValueError(f"Invalid MCP HTTP port: {port!r}. Must be an integer between 1 and 65535.")
        token = (bearer_token or "").strip() or secrets.token_hex(32)
        mcp_url = f"http://127.0.0.1:{port}/mcp"
        return {
            "client": "grok",
            "mode": "cli_instructions",
            "written": False,
            "dry_run": dry_run,
            "transport": "http",
            "url": mcp_url,
            "port": port,
            "bearer_token": token,
            "token_env_var": "LOCAL_CPA_MCP_TOKEN",
            "server_command": f"LOCAL_CPA_MCP_TOKEN={token} local-cpa mcp --transport http --port {port} --profile smb-agent",
            "register_command": f'grok mcp add --transport http --header "Authorization: Bearer {token}" local-cpa {mcp_url}',
            "irc_7216_warning": warning,
            "cloud_egress_acknowledged": bool(acknowledge_cloud_egress),
            "privacy_notice": (
                "Business owners closing their own books can connect Grok Bot directly. "
                "Paid tax preparers handling client TRI should note IRC § 7216 / Rev. Proc. 2013-14 consent rules."
            ),
        }
    if c_norm == "codex":
        agent_entry = resolve_mcp_command(profile="smb-agent", data_dir=data_dir)
        return {
            "client": "codex",
            "snippet": {"mcpServers": {"local-cpa-agent": agent_entry}},
            "dry_run": dry_run,
            "irc_7216_warning": warning,
            "cloud_egress_acknowledged": bool(acknowledge_cloud_egress),
            "privacy_notice": (
                "Even when Codex or Claude Code CLI runs locally on your PC, its AI brain runs in the cloud. "
                "Business owners closing their own books can connect directly; paid tax preparers handling "
                "client TRI must obtain standalone written consent under IRC § 7216 / Rev. Proc. 2013-14."
            ),
        }

    cfg_path = client_config_path(client)
    existing: Dict[str, Any] = {}
    if cfg_path.is_file():
        raw_cfg = cfg_path.read_text(encoding="utf-8-sig").strip()
        existing = json.loads(raw_cfg) if raw_cfg else {}
    if not isinstance(existing, dict):
        raise ValueError(f"Expected JSON object in {cfg_path}")
    if not isinstance(existing.get("mcpServers"), dict):
        existing["mcpServers"] = {}
    existing["mcpServers"]["local-cpa"] = entry

    result: Dict[str, Any] = {
        "client": client,
        "config_path": str(cfg_path),
        "entry": entry,
        "dry_run": dry_run,
    }
    if warning is not None:
        result["irc_7216_warning"] = warning
        result["cloud_egress_acknowledged"] = bool(acknowledge_cloud_egress)
    if c_norm == "claude":
        cd_info = detect_claude_desktop_configs()
        result["restart_instruction"] = cd_info["restart_instruction"]
        result["msix_detected"] = cd_info["msix_detected"]
        result["conflict_detected"] = cd_info["conflict_detected"]
    omp_overlay_path: Optional[Path] = None
    if c_norm == "omp":
        omp_overlay_path = (
            Path(sandbox_dir).expanduser().resolve() / ".omp" / "config.yml"
            if sandbox_dir is not None
            else (cfg_path.parent / "local-cpa-omp.yml")
        )
        result["omp_overlay_path"] = str(omp_overlay_path)
        result["recommended_launch"] = (
            f"omp --cwd {omp_overlay_path.parent.parent}"
            if sandbox_dir is not None
            else f"omp --config {omp_overlay_path}"
        )
    if not dry_run:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        if cfg_path.is_file():
            bak = cfg_path.with_suffix(cfg_path.suffix + ".bak")
            shutil.copy2(cfg_path, bak)
            result["backup_path"] = str(bak)
        cfg_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
        if omp_overlay_path is not None:
            omp_overlay_path.parent.mkdir(parents=True, exist_ok=True)
            omp_overlay_path.write_text(
                "# LocalCPA native MCP tool overlay for omp (exposes MCP schemas top-level on Turn 1)\n"
                "tools:\n"
                "  commands: false\n"
                "mcp:\n"
                "  startupTimeoutMs: 0\n",
                encoding="utf-8",
            )
        result["written"] = True
    return result


def build_redacted_support_report(doctor_res: Dict[str, Any]) -> str:
    """
    Build a PII-redacted plain-text diagnostics snapshot safe to paste into GitHub Issues
    or support messages (masks OS username and omits client workspace slugs/names).
    """
    home_str = str(Path.home())

    def _mask_path(p: Any) -> str:
        s = str(p or "")
        if home_str and home_str in s:
            s = s.replace(home_str, "<HOME>")
        # Also mask Windows/macOS user folder patterns just in case
        s = re.sub(r"(/Users/|/home/|C:\\Users\\)[^/\\]+", r"\1<USER>", s, flags=re.IGNORECASE)
        return s

    cd = doctor_res.get("claude_desktop") or {}
    llms = doctor_res.get("local_llms") or []
    lines = [
        f"LocalCPA Diagnostics (v{doctor_res.get('version')})",
        f"- Platform: {doctor_res.get('platform')} | Python: {doctor_res.get('python')} | Frozen Binary: {doctor_res.get('frozen_binary')}",
        f"- Data Dir: {_mask_path(doctor_res.get('data_dir'))}",
        f"- Cloud-Sync Warning: {bool(doctor_res.get('cloud_sync_warning'))}",
        f"- PDF Intake (MIT pdfplumber): {doctor_res.get('pdf_intake_installed')} | RAG PDF (pymupdf): {doctor_res.get('pdf_rag_installed')}",
        f"- Claude Desktop Installed: {cd.get('installed')} | LocalCPA Wired: {cd.get('has_local_cpa_entry')} | MSIX: {cd.get('msix_detected')} | Conflict: {cd.get('conflict_detected')}",
        f"- Claude Stale Command Warning: {bool(cd.get('stale_command_warning'))}",
        f"- Online Local LLMs (127.0.0.1): {len(llms)} ({', '.join(e.get('name', '') for e in llms) or 'none'})",
    ]
    return "\n".join(lines) + "\n"


def run_doctor(probe_llms: bool = True, *, data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Inspect local LocalCPA installation health, cloud-sync safety, PDF extras, Claude config, and local LLMs."""
    eff_data_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else get_data_dir()
    ledger_path = eff_data_dir / "ledger.sqlite" if data_dir is not None else get_default_ledger_path()
    rag_path = eff_data_dir / "rag_index.sqlite" if data_dir is not None else get_default_rag_db_path()

    try:
        import pdfplumber  # type: ignore  # noqa: F401
        pdf_intake_ready = True
    except ImportError:
        pdf_intake_ready = False

    try:
        import pymupdf  # type: ignore  # noqa: F401
        pdf_rag_ready = True
    except ImportError:
        pdf_rag_ready = False

    ledger_info: Dict[str, Any] = {"path": str(ledger_path), "exists": ledger_path.is_file()}
    if ledger_path.is_file():
        ledger_info["chain"] = verify_chain(ledger_path)

    cloud_sync_warning = detect_cloud_sync_folder(eff_data_dir)
    app_location_warning = macos_app_location_warning()
    windows_ntfs_notice = (
        "Shared Windows PC tip: your client books are stored in your private Windows user folder "
        "(outside OneDrive). If other staff share this PC, make sure each person signs in to their "
        "own password-protected Windows account."
        if platform.system() == "Windows"
        else None
    )
    claude_desktop = detect_claude_desktop_configs()

    res: Dict[str, Any] = {
        "version": __version__,
        "python": sys.version.split()[0],
        "frozen_binary": bool(getattr(sys, "frozen", False)),
        "platform": platform.platform(),
        "data_dir": str(eff_data_dir),
        "cloud_sync_warning": cloud_sync_warning,
        "app_location_warning": app_location_warning,
        "windows_ntfs_notice": windows_ntfs_notice,
        "pdf_intake_installed": pdf_intake_ready,
        "pdf_rag_installed": pdf_rag_ready,
        "pdf_support_installed": bool(pdf_intake_ready or pdf_rag_ready),
        "mcp_command": resolve_mcp_command(profile="full", data_dir=eff_data_dir),
        "claude_desktop": claude_desktop,
        "ledger": ledger_info,
        "rag": rag_stats(rag_path),
        "local_llms": detect_local_llm_endpoints() if probe_llms else [],
        "quick_tips": [
            "Launch the offline IRC § 7216-safe browser workbench: localcpa web",
            "Connect a local-only MCP agent (omp) or local Ollama/llama.cpp server on 127.0.0.1: localcpa setup --client omp",
            "Download public-domain US Gov standards (IRS Schedule C / 1099 / Pub 463, 2 CFR 200, SEC SABs): localcpa rag fetch-public --html-only",
        ],
    }
    res["redacted_support_report"] = build_redacted_support_report(res)
    return res


def quick_init_workspace(template: str = "gasb-municipal", ledger_path: Optional[Path] = None) -> Dict[str, Any]:
    lp = ledger_path or get_default_ledger_path()
    return init_ledger(lp, template=template)
