"""
Desktop launcher entrypoint for packaged LocalCPA macOS (.app) and Windows (.exe) builds.

Zero third-party dependencies (pure Python stdlib). Always binds strictly to 127.0.0.1
for IRC § 7216 zero-cloud-egress compliance.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import List, Optional, Sequence

from local_cpa import __version__
from local_cpa.web import create_server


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
    if _first_positional_arg(raw_argv) in _CLI_SUBCOMMANDS:
        from local_cpa.cli import main as cli_main
        return int(cli_main(raw_argv) or 0)

    parser = argparse.ArgumentParser(
        prog="LocalCPA",
        description=f"LocalCPA Desktop Workbench v{__version__} (100% Local · 127.0.0.1 Only)",
    )
    parser.add_argument("--port", type=int, default=8742, help="Preferred loopback port (default: 8742)")
    parser.add_argument("--data-dir", type=Path, default=None, help="Override ~/.local-cpa data directory")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the system browser")
    parser.add_argument("--check-only", action="store_true", help="Verify server startup on 127.0.0.1 and exit immediately")
    parser.add_argument("--daemon", action="store_true", help="Run the HTTP server in-process (used by macOS app launcher)")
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

    # macOS LaunchServices enforces single-instance per CFBundleIdentifier when double-clicking
    # an .app bundle in Finder. If the .app's main executable stayed alive as a pure-Python
    # http.server, a 2nd double-click in Finder would silently do nothing!
    # Fix: on frozen macOS launches, spawn the sibling `LocalCPA-mcp --daemon` detached,
    # wait for /api/health, open the browser, and exit 0 so every future click reopens cleanly!
    if (
        sys.platform == "darwin"
        and getattr(sys, "frozen", False)
        and not args.daemon
        and not args.check_only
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
    srv = create_server(host=host, port=port, data_dir=args.data_dir, allow_shutdown=True)
    actual_port = int(srv.server_address[1])
    url = f"http://{host}:{actual_port}/"

    if args.check_only:
        srv.server_close()
        print(f"LocalCPA v{__version__} desktop check OK ({url})")
        return 0

    def _shutdown_handler(signum, _frame):
        threading.Thread(target=srv.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _shutdown_handler)
        except (OSError, ValueError):
            pass

    if not args.no_browser and not os.environ.get("LOCAL_CPA_NO_BROWSER"):
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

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
