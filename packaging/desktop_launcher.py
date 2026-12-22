"""
Desktop launcher entrypoint for packaged LocalCPA macOS (.app) and Windows (.exe) builds.

Zero third-party core dependencies (pure Python stdlib). Always binds strictly to 127.0.0.1
for IRC § 7216 zero-cloud-egress compliance.

When optional `pywebview` is installed (desktop installers or `pip install 'localcpa[desktop]'`),
launches a real native OS desktop window (WKWebView on macOS, WebView2 on Windows) with a
persistent Dock / Taskbar icon, authenticated native Save File dialog bridge, and automatic
server shutdown on window close. Falls back seamlessly to the system browser when `pywebview`
is absent, unavailable at runtime, or when `--browser` is passed.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hmac
import importlib
import inspect
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from local_cpa import __version__
from local_cpa.web import create_server

WINDOW_TITLE = "LocalCPA — Offline CPA Workbench"
WINDOW_WIDTH = 1360
WINDOW_HEIGHT = 880
WINDOW_MIN_SIZE = (960, 640)
MAX_SAVE_FILE_BYTES = 64 * 1024 * 1024  # 64 MiB hard cap for JS-to-Python save bridge

_WINDOWS_RESERVED_STEMS = frozenset({
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
})

_EXTENSION_FILE_TYPES: Dict[str, Tuple[str, ...]] = {
    ".zip": ("ZIP Archive (*.zip)", "All files (*.*)"),
    ".xlsx": ("Excel Workbook (*.xlsx)", "All files (*.*)"),
    ".csv": ("CSV File (*.csv)", "All files (*.*)"),
    ".md": ("Markdown File (*.md)", "All files (*.*)"),
    ".pdf": ("PDF Document (*.pdf)", "All files (*.*)"),
    ".png": ("PNG Image (*.png)", "All files (*.*)"),
    ".jpg": ("JPEG Image (*.jpg;*.jpeg)", "All files (*.*)"),
    ".jpeg": ("JPEG Image (*.jpg;*.jpeg)", "All files (*.*)"),
    ".json": ("JSON File (*.json)", "All files (*.*)"),
    ".beancount": ("Beancount Ledger (*.beancount)", "All files (*.*)"),
}


def _is_localcpa_running(host: str, port: int, timeout: float = 0.6) -> bool:
    """Return True if a LocalCPA instance is already serving `/api/health` on `host:port`."""
    if port <= 0:
        return False
    url = f"http://{host}:{port}/api/health"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read(8192).decode("utf-8"))
            return isinstance(data, dict) and data.get("ok") is True and data.get("name") == "local-cpa"
    except Exception:
        return False


def _configure_utf8_stdio() -> None:
    """Force UTF-8 on non-None stdio streams so Windows cp1252 never crashes JSON-RPC or CLI output."""
    for stream, err_mode in ((sys.stdin, "strict"), (sys.stdout, "strict"), (sys.stderr, "replace")):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors=err_mode)
            except Exception:
                pass


def find_available_port(preferred: int = 8742, host: str = "127.0.0.1") -> int:
    """Return `preferred` if available on `host`, otherwise an ephemeral OS-assigned port."""
    for candidate in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if os.name == "nt":
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, candidate))
                return int(sock.getsockname()[1])
            except OSError:
                if candidate == 0:
                    raise
    return preferred


_WIN32_WEBVIEW_PROBE_CACHE: Optional[bool] = None


def _probe_windows_clr_webview_safe() -> bool:
    """
    Verify out-of-process that `pythonnet` / `.NET Framework v4.0.30319` (`webview.platforms.winforms`)
    initializes without triggering a kernel-level `0xC0000409` (`__fastfail`) on Windows 11 ARM64
    under x64 Prism emulation.
    """
    global _WIN32_WEBVIEW_PROBE_CACHE
    if _WIN32_WEBVIEW_PROBE_CACHE is not None:
        return _WIN32_WEBVIEW_PROBE_CACHE
    try:
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            mcp_bin = exe_dir / "LocalCPA-mcp.exe"
            cmd = [str(mcp_bin if mcp_bin.is_file() else Path(sys.executable).resolve()), "--probe-webview"]
        else:
            cmd = [sys.executable, str(Path(__file__).resolve()), "--probe-webview"]
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        _WIN32_WEBVIEW_PROBE_CACHE = proc.returncode == 0
    except Exception:
        _WIN32_WEBVIEW_PROBE_CACHE = False
    return _WIN32_WEBVIEW_PROBE_CACHE


def _open_windows_edge_app_or_browser(url: str, *, prefer_app_window: bool) -> None:
    """Open `url` in a chromeless Microsoft Edge `--app=` window on Windows when available, else default browser."""
    if sys.platform == "win32" and prefer_app_window:
        candidates = [
            Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)") / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(os.environ.get("ProgramFiles") or r"C:\Program Files") / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ]
        for edge_exe in candidates:
            if edge_exe.is_file():
                try:
                    subprocess.Popen(
                        [str(edge_exe), f"--app={url}"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    return
                except Exception:
                    break
    webbrowser.open(url)


def _try_import_webview(*, verify_platform: bool = False) -> Optional[Any]:
    """Lazily import optional `pywebview` without ever requiring it for CLI/MCP/core use."""
    if sys.platform == "win32" and not _probe_windows_clr_webview_safe():
        return None
    try:
        mod = importlib.import_module("webview")
    except ImportError:
        return None

    if verify_platform:
        # Verify the platform backend module resolves cleanly inside frozen builds
        # without initializing a GUI event loop (safe for headless CI `--check-only`).
        platform_mod = None
        if sys.platform == "darwin":
            platform_mod = "webview.platforms.cocoa"
        elif sys.platform == "win32":
            platform_mod = "webview.platforms.winforms"
        if platform_mod is not None:
            try:
                importlib.import_module(platform_mod)
            except Exception:
                return None

    return mod


def sanitize_download_filename(filename: Any, fallback: str = "localcpa_export.bin") -> str:
    """Reduce any untrusted filename string to a safe single basename (no traversal, NULs, or Windows device names)."""
    if not isinstance(filename, str):
        return fallback
    cleaned = filename.replace("\x00", "").strip()
    if not cleaned:
        return fallback
    # Drop any POSIX or Windows directory components
    parts = [p for p in re.split(r"[\\/]+", cleaned) if p]
    base = parts[-1] if parts else ""
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip(" .")
    while ".." in base:
        base = base.replace("..", ".")
    base = base.strip(" .")
    if not base:
        return fallback
    # Guard against Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9)
    stem_check = base.split(".", 1)[0].strip().upper()
    if stem_check in _WINDOWS_RESERVED_STEMS:
        base = f"_{base}"
    if len(base) > 180:
        stem, dot, ext = base.rpartition(".")
        if dot and len(ext) <= 16 and stem:
            base = f"{stem[: 180 - len(ext) - 1]}.{ext}"
        else:
            base = base[:180]
    return base


def _file_types_for_filename(filename: str) -> Tuple[str, ...]:
    ext = Path(filename).suffix.lower()
    return _EXTENSION_FILE_TYPES.get(ext, ("All files (*.*)",))


def _default_save_directory() -> str:
    home = Path.home()
    downloads = home / "Downloads"
    if downloads.is_dir():
        return str(downloads)
    return str(home)


def _resolve_window_icon() -> Optional[str]:
    """Locate the bundled Mozap icon for unfrozen or platform-icon-aware native windows."""
    candidates: List[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if sys.platform == "darwin":
            # In LocalCPA.app/Contents/MacOS/LocalCPA -> Contents/Resources/localcpa.icns
            candidates.append(exe_dir.parent / "Resources" / "localcpa.icns")
        elif sys.platform == "win32":
            # Frozen Windows EXE already embeds localcpa.ico via ExtractIconW
            return None
    else:
        icon_dir = Path(__file__).resolve().parent / "icons"
        if sys.platform == "darwin":
            candidates.extend([icon_dir / "localcpa.icns", icon_dir / "localcpa.png"])
        elif sys.platform == "win32":
            candidates.append(icon_dir / "localcpa.ico")
        else:
            candidates.append(icon_dir / "localcpa.png")

    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def _write_private_file(dest_path: Path, data: bytes) -> None:
    """Write exported CPA files with owner-only permissions (`0600`) on POSIX."""
    if dest_path.is_dir():
        raise IsADirectoryError(f"Destination path is a directory: {dest_path}")
    if os.name == "posix":
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(str(dest_path), flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        try:
            os.chmod(dest_path, 0o600)
        except OSError:
            pass
    else:
        dest_path.write_bytes(data)


def _normalize_origin(url: str) -> Optional[str]:
    """Return canonical `scheme://hostname:port` for an HTTP loopback URL, or None if invalid."""
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return None
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.port is None:
        return None
    return f"http://127.0.0.1:{parsed.port}"


class DesktopBridgeApi:
    """
    Minimal, authenticated JS-to-Python bridge exposed on `window.pywebview.api`.

    Defense-in-depth invariants:
    - All internal state is `_`-prefixed AND native windows register only explicit
      closure wrappers via `window.expose(...)` with `js_api=None`, eliminating
      `pywebview`'s `get_nested_attribute` traversal on `_js_api`.
    - Mutating/privileged bridge calls (`save_base64_file`, `save_file`, `quit_app`)
      verify BOTH the per-session cryptographic token (`X-LocalCPA-Token`) AND the
      active WebView origin (`http://127.0.0.1:<port>`).
    """

    def __init__(
        self,
        webview_mod: Any,
        *,
        on_quit: Optional[Callable[[], None]] = None,
        max_bytes: int = MAX_SAVE_FILE_BYTES,
        session_token: Optional[str] = None,
        allowed_origin: Optional[str] = None,
    ) -> None:
        self._webview = webview_mod
        self._window: Optional[Any] = None
        self._on_quit = on_quit
        self._max_bytes = int(max_bytes)
        self._session_token = session_token
        self._allowed_origin = _normalize_origin(allowed_origin) if allowed_origin else None

    def _attach_window(self, window: Any) -> None:
        self._window = window

    def _resolve_save_dialog_type(self) -> Any:
        file_dialog_enum = getattr(self._webview, "FileDialog", None)
        if file_dialog_enum is not None and hasattr(file_dialog_enum, "SAVE"):
            return getattr(file_dialog_enum, "SAVE")
        return getattr(self._webview, "SAVE_DIALOG", 30)

    def _verify_caller(self, token: Any) -> Optional[str]:
        """Return an error message if caller token or current WebView origin is unauthorized."""
        if self._session_token is not None:
            if not isinstance(token, str) or not hmac.compare_digest(
                token.encode("utf-8", errors="surrogateescape"),
                self._session_token.encode("utf-8"),
            ):
                return "Unauthorized desktop bridge call (invalid session token)."

        if self._allowed_origin is not None and self._window is not None and hasattr(self._window, "get_current_url"):
            try:
                current_url = self._window.get_current_url()
            except Exception:
                current_url = None
            if not isinstance(current_url, str) or _normalize_origin(current_url) != self._allowed_origin:
                return "Unauthorized desktop bridge call (origin mismatch)."

        return None

    def ping(self) -> Dict[str, Any]:
        return {"ok": True, "native": True, "version": __version__}

    def save_base64_file(self, filename: str, base64_data: str, token: str = "") -> Dict[str, Any]:
        """Open a native OS Save dialog and write decoded base64 bytes to the chosen path."""
        auth_err = self._verify_caller(token)
        if auth_err is not None:
            return {"ok": False, "saved": False, "error": auth_err}

        safe_name = sanitize_download_filename(filename)
        if self._window is None or not hasattr(self._window, "create_file_dialog"):
            return {"ok": False, "saved": False, "error": "Desktop window is not ready."}
        if not isinstance(base64_data, str) or not base64_data.strip():
            return {"ok": False, "saved": False, "error": "Missing base64 file payload."}

        payload = base64_data.strip()
        # Reject obviously oversized base64 strings before decoding (~4/3 expansion + padding)
        max_b64_len = ((self._max_bytes + 2) // 3) * 4 + 64
        if len(payload) > max_b64_len:
            return {
                "ok": False,
                "saved": False,
                "error": f"File exceeds maximum native save size ({self._max_bytes // (1024 * 1024)} MiB).",
            }

        try:
            raw_bytes = base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            return {"ok": False, "saved": False, "error": "Invalid base64 file payload."}

        if len(raw_bytes) > self._max_bytes:
            return {
                "ok": False,
                "saved": False,
                "error": f"File exceeds maximum native save size ({self._max_bytes // (1024 * 1024)} MiB).",
            }

        try:
            chosen = self._window.create_file_dialog(
                self._resolve_save_dialog_type(),
                directory=_default_save_directory(),
                save_filename=safe_name,
                file_types=_file_types_for_filename(safe_name),
            )
        except Exception as exc:
            return {"ok": False, "saved": False, "error": f"Save dialog failed: {exc}"}

        if isinstance(chosen, (list, tuple)):
            dest_str = str(chosen[0]) if chosen else ""
        elif isinstance(chosen, str):
            dest_str = chosen
        else:
            dest_str = ""

        dest_str = dest_str.strip()
        if not dest_str:
            return {"ok": True, "saved": False, "cancelled": True, "filename": safe_name}

        dest_path = Path(dest_str)
        if dest_path.is_dir():
            return {"ok": False, "saved": False, "error": "Selected destination is a directory."}
        try:
            _write_private_file(dest_path, raw_bytes)
        except OSError as exc:
            return {"ok": False, "saved": False, "error": f"Could not write file: {exc}"}

        return {
            "ok": True,
            "saved": True,
            "cancelled": False,
            "path": str(dest_path),
            "filename": dest_path.name,
            "bytes": len(raw_bytes),
        }

    def save_file(self, filename: str, base64_data: str, token: str = "") -> Dict[str, Any]:
        """Alias for `save_base64_file`."""
        return self.save_base64_file(filename, base64_data, token)

    def quit_app(self, token: str = "") -> Dict[str, Any]:
        """Close the native desktop window (which cleanly shuts down the loopback server)."""
        auth_err = self._verify_caller(token)
        if auth_err is not None:
            return {"ok": False, "quitting": False, "error": auth_err}

        def _close() -> None:
            if self._window is not None and hasattr(self._window, "destroy"):
                try:
                    self._window.destroy()
                except Exception:
                    pass
            if self._on_quit is not None:
                try:
                    self._on_quit()
                except Exception:
                    pass

        threading.Timer(0.05, _close).start()
        return {"ok": True, "quitting": True}

    def _build_exposed_functions(self) -> Tuple[Callable[..., Any], ...]:
        """Return plain functions (no `self` arg) for `window.expose(...)` with zero `_js_api` surface."""
        def ping() -> Dict[str, Any]:
            return self.ping()

        def save_base64_file(filename: str, base64_data: str, token: str = "") -> Dict[str, Any]:
            return self.save_base64_file(filename, base64_data, token)

        def save_file(filename: str, base64_data: str, token: str = "") -> Dict[str, Any]:
            return self.save_file(filename, base64_data, token)

        def quit_app(token: str = "") -> Dict[str, Any]:
            return self.quit_app(token)

        return (ping, save_base64_file, save_file, quit_app)


def _run_native_window(webview_mod: Any, srv: Any, url: str, host: str) -> int:
    """Serve LocalCPA on a background thread while hosting the native OS desktop window."""
    actual_port = int(srv.server_address[1])
    server_thread = threading.Thread(target=srv.serve_forever, name="localcpa-http", daemon=True)
    server_thread.start()

    # Wait briefly for the loopback listener to answer /api/health before opening the window
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if _is_localcpa_running(host, actual_port, timeout=0.3):
            break
        time.sleep(0.02)

    settings = getattr(webview_mod, "settings", None)
    if isinstance(settings, dict):
        settings["ALLOW_DOWNLOADS"] = True
        settings["ALLOW_FILE_URLS"] = False
        settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True

    allowed_origin = f"http://{host}:{actual_port}"
    session_token = getattr(srv, "session_token", None)
    api = DesktopBridgeApi(
        webview_mod=webview_mod,
        session_token=session_token,
        allowed_origin=allowed_origin,
    )

    # Create window with js_api=None so pywebview's `get_nested_attribute(window._js_api, ...)`
    # can never traverse internal Python objects; expose only the 4 explicit bridge closures.
    window = webview_mod.create_window(
        WINDOW_TITLE,
        url,
        js_api=None,
        width=WINDOW_WIDTH,
        height=WINDOW_HEIGHT,
        min_size=WINDOW_MIN_SIZE,
        text_select=True,
    )
    api._attach_window(window)
    if window is not None and hasattr(window, "expose"):
        window.expose(*api._build_exposed_functions())

    closing = threading.Event()
    orig_srv_shutdown = srv.shutdown

    def _coordinated_shutdown() -> None:
        if not closing.is_set():
            closing.set()
            if window is not None and hasattr(window, "destroy"):
                try:
                    window.destroy()
                except Exception:
                    pass
        orig_srv_shutdown()

    # If `/api/shutdown` is triggered via HTTP while in native window mode, close the window too.
    srv.shutdown = _coordinated_shutdown

    def _signal_close(_signum: int, _frame: Any) -> None:
        closing.set()
        if window is not None and hasattr(window, "destroy"):
            threading.Thread(target=window.destroy, daemon=True).start()
        else:
            threading.Thread(target=orig_srv_shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _signal_close)
        except (OSError, ValueError):
            pass

    start_kwargs: Dict[str, Any] = {}
    icon_path = _resolve_window_icon()
    if icon_path is not None:
        try:
            if "icon" in inspect.signature(webview_mod.start).parameters:
                start_kwargs["icon"] = icon_path
        except (TypeError, ValueError):
            pass

    print(f"LocalCPA v{__version__} desktop window running locally at {url} (127.0.0.1 only)", flush=True)
    try:
        webview_mod.start(**start_kwargs)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        # Graceful fallback (e.g., older Windows 10 machine missing Edge WebView2 Runtime)
        print(
            f"LocalCPA native window unavailable ({exc}); falling back to system browser at {url}",
            file=sys.stderr,
            flush=True,
        )
        closing.set()
        srv.shutdown = orig_srv_shutdown
        webbrowser.open(url)
        try:
            while server_thread.is_alive():
                server_thread.join(timeout=0.5)
        except KeyboardInterrupt:
            pass
    finally:
        closing.set()
        try:
            orig_srv_shutdown()
        except Exception:
            pass
        try:
            srv.server_close()
        except Exception:
            pass
        server_thread.join(timeout=3.0)
    return 0


_CLI_SUBCOMMANDS = frozenset({
    "mcp",
    "smb",
    "1099b",
    "ledger",
    "setup",
    "doctor",
    "prompt",
    "web",
    "calc",
    "audit",
    "rag",
    "voice-worker",
})

_GLOBAL_VALUE_FLAGS = frozenset({"--data-dir"})


def _first_positional_arg(raw_argv: Sequence[str]) -> Optional[str]:
    """Return the first positional token in `raw_argv`, skipping leading global flags."""
    i = 0
    n = len(raw_argv)
    while i < n:
        tok = raw_argv[i]
        if tok == "--":
            return raw_argv[i + 1] if i + 1 < n else None
        if tok in _GLOBAL_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok
    return None


def main(argv: Optional[Sequence[str]] = None) -> int:
    _configure_utf8_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if "--probe-webview" in raw_argv:
        try:
            importlib.import_module("webview")
            if sys.platform == "darwin":
                importlib.import_module("webview.platforms.cocoa")
            elif sys.platform == "win32":
                importlib.import_module("webview.platforms.winforms")
            return 0
        except Exception:
            return 1
    if _first_positional_arg(raw_argv) in _CLI_SUBCOMMANDS:
        from local_cpa.cli import main as cli_main
        return int(cli_main(raw_argv) or 0)

    parser = argparse.ArgumentParser(
        prog="LocalCPA",
        description=f"LocalCPA Desktop Workbench v{__version__} (100% Local · 127.0.0.1 Only)",
    )
    parser.add_argument("--port", type=int, default=8742, help="Preferred loopback port (default: 8742)")
    parser.add_argument("--data-dir", type=Path, default=None, help="Override ~/.local-cpa data directory")
    parser.add_argument("--browser", action="store_true", help="Open in the system web browser instead of the native desktop window")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a native desktop window or system browser")
    parser.add_argument("--check-only", action="store_true", help="Verify server startup on 127.0.0.1 and exit immediately")
    parser.add_argument("--daemon", action="store_true", help="Run the HTTP server in-process (used by macOS browser-mode launcher)")
    args = parser.parse_args(raw_argv)

    host = "127.0.0.1"

    # Single-instance guard: if LocalCPA is already running on the preferred port,
    # simply reopen the existing browser tab instead of spawning a second server.
    if not args.check_only and not args.daemon and args.port > 0 and _is_localcpa_running(host, args.port):
        existing_url = f"http://{host}:{args.port}/"
        if not args.no_browser and not os.environ.get("LOCAL_CPA_NO_BROWSER"):
            webbrowser.open(existing_url)
        print(f"LocalCPA v{__version__} is already running at {existing_url} (reopened browser)", flush=True)
        return 0

    if args.check_only:
        port = find_available_port(args.port, host=host)
        srv = create_server(
            host=host,
            port=port,
            data_dir=args.data_dir,
            allow_shutdown=True,
            allow_remote_unsafe=False,
        )
        actual_port = int(srv.server_address[1])
        url = f"http://{host}:{actual_port}/"
        srv.server_close()
        wv = _try_import_webview(verify_platform=True)
        mode_tag = "native" if wv is not None else "browser-fallback"
        print(f"LocalCPA v{__version__} desktop check OK ({url}) [window={mode_tag}]")
        return 0

    want_native_window = (
        not args.daemon
        and not args.no_browser
        and not args.browser
        and not os.environ.get("LOCAL_CPA_NO_BROWSER")
        and not os.environ.get("LOCAL_CPA_BROWSER")
    )
    webview_mod = _try_import_webview() if want_native_window else None

    if webview_mod is not None:
        port = find_available_port(args.port, host=host)
        srv = create_server(
            host=host,
            port=port,
            data_dir=args.data_dir,
            allow_shutdown=True,
            allow_remote_unsafe=False,
        )
        actual_port = int(srv.server_address[1])
        url = f"http://{host}:{actual_port}/"
        return _run_native_window(webview_mod, srv, url, host)

    # Browser-tab fallback mode:
    # On frozen macOS launches WITHOUT a native window (e.g. `--browser` or no pywebview),
    # LaunchServices enforces single-instance per CFBundleIdentifier when double-clicking
    # an .app bundle in Finder. Spawn the sibling `LocalCPA-mcp --daemon` detached,
    # wait for /api/health, open the browser, and exit 0 so future clicks reopen cleanly.
    if (
        sys.platform == "darwin"
        and getattr(sys, "frozen", False)
        and not args.daemon
        and not args.no_browser
        and not os.environ.get("LOCAL_CPA_NO_BROWSER")
    ):
        port = find_available_port(args.port, host=host)
        exe_path = Path(sys.executable).resolve()
        sibling = exe_path.parent / "LocalCPA-mcp"
        daemon_bin = sibling if sibling.is_file() else exe_path
        cmd: List[str] = [str(daemon_bin), "--daemon", "--port", str(port), "--no-browser"]
        if args.data_dir is not None:
            cmd.extend(["--data-dir", str(args.data_dir)])
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if _is_localcpa_running(host, port, timeout=0.3):
                break
            time.sleep(0.05)
        url = f"http://{host}:{port}/"
        if not args.no_browser and not os.environ.get("LOCAL_CPA_NO_BROWSER"):
            webbrowser.open(url)
        print(f"LocalCPA v{__version__} started in background at {url}", flush=True)
        return 0

    port = find_available_port(args.port, host=host)
    srv = create_server(
        host=host,
        port=port,
        data_dir=args.data_dir,
        allow_shutdown=True,
        allow_remote_unsafe=False,
    )
    actual_port = int(srv.server_address[1])
    url = f"http://{host}:{actual_port}/"

    def _shutdown_handler(signum, _frame):
        threading.Thread(target=srv.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _shutdown_handler)
        except (OSError, ValueError):
            pass

    if not args.no_browser and not os.environ.get("LOCAL_CPA_NO_BROWSER"):
        threading.Timer(
            0.4,
            lambda: _open_windows_edge_app_or_browser(url, prefer_app_window=want_native_window),
        ).start()

    print(f"LocalCPA v{__version__} running locally at {url} (127.0.0.1 only · Press Ctrl+C to stop)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
