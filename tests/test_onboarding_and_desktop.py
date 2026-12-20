"""
Comprehensive tests for non-tech CPA onboarding, Windows/macOS packaging guardrails,
locked Claude Code sandbox, Web UI Setup & Connections APIs, and desktop lifecycle.
"""
from __future__ import annotations

import base64
import importlib.util
import inspect
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from local_cpa import __version__
from local_cpa.setup_wizard import (
    CLOUD_MCP_CLIENTS,
    CloudEgressPermissionError,
    build_redacted_support_report,
    configure_mcp_client,
    detect_claude_desktop_configs,
    detect_cloud_sync_folder,
    resolve_mcp_command,
    run_doctor,
)
from local_cpa.web import create_server

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_desktop_launcher():
    spec = importlib.util.spec_from_file_location(
        "desktop_launcher_test_mod",
        REPO_ROOT / "packaging" / "desktop_launcher.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestOnboardingGuardrailsAndPackaging(unittest.TestCase):
    def test_friendly_onboarding_skill_and_quickstart_doc_exist(self) -> None:
        skill = REPO_ROOT / "skills" / "cpa-first-run-guide" / "SKILL.md"
        quickstart = REPO_ROOT / "docs" / "cpa-quickstart.md"
        self.assertTrue(skill.is_file(), "Missing friendly onboarding skill")
        self.assertTrue(quickstart.is_file(), "Missing docs/cpa-quickstart.md")

        skill_txt = skill.read_text(encoding="utf-8")
        self.assertIn("name: cpa-first-run-guide", skill_txt)
        self.assertIn("IRC § 7216", skill_txt)
        self.assertIn("--dangerously-skip-permissions", skill_txt)
        self.assertIn("OneDrive", skill_txt)
        self.assertIn("Apex Plumbing", skill_txt)

        qs_txt = quickstart.read_text(encoding="utf-8")
        self.assertIn("Local Hands", qs_txt.replace("local hands", "Local Hands"))
        self.assertIn("IRC § 7216", qs_txt)
        self.assertIn("NOT CONNECTED", qs_txt)
        self.assertIn("--dangerously-skip-permissions", qs_txt)

        readme_txt = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("docs/cpa-quickstart.md", readme_txt)

    def test_resolve_mcp_command_frozen_prefers_sibling_console_mcp_and_full_profile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            fake_gui = tdir / "LocalCPA.exe"
            fake_mcp = tdir / "LocalCPA-mcp.exe"
            fake_gui.write_bytes(b"gui")
            fake_mcp.write_bytes(b"mcp")

            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "executable", str(fake_gui)), \
                 mock.patch("local_cpa.setup_wizard.platform.system", return_value="Windows"):
                cmd = resolve_mcp_command(data_dir=tdir / "data")
                self.assertEqual(Path(cmd["command"]).name, "LocalCPA-mcp.exe")
                self.assertEqual(cmd["args"], ["mcp", "--profile", "full"])
                self.assertNotIn("-m", cmd["args"])

            # On frozen Windows GUI LocalCPA.exe, missing sibling LocalCPA-mcp.exe MUST raise FileNotFoundError
            # (never silently wire the windowless console=False GUI binary into stdio MCP!)
            fake_mcp.unlink()
            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "executable", str(fake_gui)), \
                 mock.patch("local_cpa.setup_wizard.platform.system", return_value="Windows"):
                with self.assertRaises(FileNotFoundError):
                    resolve_mcp_command(data_dir=tdir / "data")

    def test_windows_claude_desktop_msix_detection_and_conflict_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            roaming = tdir / "Roaming"
            local = tdir / "Local"
            msix_cfg = local / "Packages" / "Claude_pzs8sxrjxfjjc" / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json"
            msix_cfg.parent.mkdir(parents=True, exist_ok=True)
            msix_cfg.write_text(json.dumps({"mcpServers": {"local-cpa": {"command": "/nonexistent/LocalCPA-mcp.exe"}}}), encoding="utf-8")

            with mock.patch("local_cpa.setup_wizard.platform.system", return_value="Windows"), \
                 mock.patch.dict(os.environ, {"APPDATA": str(roaming), "LOCALAPPDATA": str(local)}):
                info = detect_claude_desktop_configs()
                self.assertTrue(info["installed"])
                self.assertTrue(info["msix_detected"])
                self.assertFalse(info["conflict_detected"])
                self.assertEqual(Path(info["active_config_path"]), msix_cfg)
                self.assertTrue(info["has_local_cpa_entry"])
                self.assertIsNotNone(info["stale_command_warning"])
                self.assertIn("system tray", info["restart_instruction"].lower())

            # Now also create a stale Roaming config FILE with UTF-8 BOM -> MSIX MUST STILL win and conflict_detected=True!
            roaming_cfg = roaming / "Claude" / "claude_desktop_config.json"
            roaming_cfg.parent.mkdir(parents=True, exist_ok=True)
            roaming_cfg.write_text("\ufeff{\"mcpServers\": null}", encoding="utf-8")
            with mock.patch("local_cpa.setup_wizard.platform.system", return_value="Windows"), \
                 mock.patch.dict(os.environ, {"APPDATA": str(roaming), "LOCALAPPDATA": str(local)}):
                info2 = detect_claude_desktop_configs()
                self.assertTrue(info2["conflict_detected"])
                self.assertEqual(Path(info2["active_config_path"]), msix_cfg)

            # Writing to a Windows Notepad UTF-8 BOM config with `"mcpServers": null` succeeds cleanly!
            with mock.patch("local_cpa.setup_wizard.client_config_path", return_value=roaming_cfg):
                res_bom = configure_mcp_client("claude", dry_run=False, acknowledge_cloud_egress=True, data_dir=tdir)
                self.assertTrue(res_bom["written"])
                parsed_bom = json.loads(roaming_cfg.read_text(encoding="utf-8"))
                self.assertIn("local-cpa", parsed_bom["mcpServers"])

    def test_locked_claude_code_sandbox_enforces_7216_gate_and_denies_bash(self) -> None:
        self.assertIn("claude-code", CLOUD_MCP_CLIENTS)

        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            sb = tdir / "sandbox"

            # Without acknowledge_cloud_egress -> MUST raise CloudEgressPermissionError!
            with self.assertRaises(CloudEgressPermissionError) as ctx:
                configure_mcp_client("claude-code", dry_run=False, sandbox_dir=sb, data_dir=tdir)
            self.assertIn("Anthropic's cloud", str(ctx.exception))
            self.assertIn("--dangerously-skip-permissions", str(ctx.exception))

            # With acknowledge_cloud_egress=True -> writes .mcp.json (draft-only) + locked .claude/settings.json
            res = configure_mcp_client(
                "claude-code",
                dry_run=False,
                acknowledge_cloud_egress=True,
                sandbox_dir=sb,
                data_dir=tdir,
            )
            self.assertTrue(res["written"])
            mcp_path = Path(res["mcp_json_path"])
            set_path = Path(res["settings_path"])
            self.assertTrue(mcp_path.is_file())
            self.assertTrue(set_path.is_file())
            self.assertTrue((sb / "inbox").is_dir())

            mcp_obj = json.loads(mcp_path.read_text(encoding="utf-8"))
            args = mcp_obj["mcpServers"]["local-cpa"]["args"]
            self.assertIn("--profile", args)
            self.assertIn("full", args)
            self.assertIn("--inbox-dir", args)
            self.assertNotIn("--allow-direct-post", args)

            settings_obj = json.loads(set_path.read_text(encoding="utf-8"))
            perms = settings_obj["permissions"]
            self.assertIn("mcp__local-cpa__*", perms["allow"])
            self.assertIn("mcp__local_cpa__*", perms["allow"])
            for denied in ("Bash", "Bash(*)", "Write", "Write(*)", "Edit", "Edit(*)", "MultiEdit", "MultiEdit(*)", "WebFetch(*)", "WebSearch(*)"):
                self.assertIn(denied, perms["deny"])

    def test_doctor_detects_onedrive_cloud_sync_and_redacts_support_report(self) -> None:
        self.assertIsNotNone(detect_cloud_sync_folder(Path("/Users/alice/OneDrive/Documents/.local-cpa")))
        self.assertIsNotNone(detect_cloud_sync_folder(Path("/Users/alice/Dropbox/clients")))
        self.assertIsNone(detect_cloud_sync_folder(Path("/Users/alice/.local-cpa")))

        with tempfile.TemporaryDirectory() as td:
            onedrive_dir = Path(td) / "OneDrive" / "localcpa"
            onedrive_dir.mkdir(parents=True)
            doc = run_doctor(probe_llms=False, data_dir=onedrive_dir)
            self.assertIsNotNone(doc["cloud_sync_warning"])
            self.assertIn("OneDrive", doc["cloud_sync_warning"])
            self.assertIn("pdf_intake_installed", doc)
            self.assertIn("claude_desktop", doc)
            report = doc["redacted_support_report"]
            self.assertIn(f"v{__version__}", report)
            self.assertIn("Cloud-Sync Warning: True", report)
            # Redacted report must mask home path username if present
            self.assertNotIn(str(Path.home()), report)

    def test_web_setup_modal_endpoints_and_shutdown_gating(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ddir = Path(td) / "data"
            ddir.mkdir()
            fake_claude_cfg = Path(td) / "Claude" / "claude_desktop_config.json"

            # 1. Server with allow_shutdown=False (CLI default) MUST reject /api/shutdown with 403
            srv = create_server(host="127.0.0.1", port=0, data_dir=ddir, allow_shutdown=False)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

                # /api/health reports allow_shutdown=False
                with opener.open(f"{base}/api/health") as r:
                    h = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(h["ok"])
                    self.assertFalse(h["allow_shutdown"])

                headers = {
                    "X-LocalCPA-Token": srv.session_token,
                    "Origin": base,
                    "Content-Type": "application/json",
                }

                # /api/doctor works with session token
                req_doc = urllib.request.Request(f"{base}/api/doctor", headers={"X-LocalCPA-Token": srv.session_token})
                with opener.open(req_doc) as r:
                    doc = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(doc["version"], __version__)
                    self.assertFalse(doc["allow_shutdown"])

                # /api/setup/claude WITHOUT acknowledge_cloud_egress -> HTTP 403!
                req_no_ack = urllib.request.Request(
                    f"{base}/api/setup/claude",
                    data=json.dumps({"acknowledge_cloud_egress": False}).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as err_ctx:
                    opener.open(req_no_ack)
                self.assertEqual(err_ctx.exception.code, 403)

                # /api/setup/claude WITH acknowledge_cloud_egress=True -> writes config cleanly!
                with mock.patch("local_cpa.setup_wizard.client_config_path", return_value=fake_claude_cfg):
                    req_ok = urllib.request.Request(
                        f"{base}/api/setup/claude",
                        data=json.dumps({"acknowledge_cloud_egress": True}).encode("utf-8"),
                        headers=headers,
                        method="POST",
                    )
                    with opener.open(req_ok) as r:
                        res = json.loads(r.read().decode("utf-8"))
                        self.assertTrue(res["written"])
                        self.assertTrue(fake_claude_cfg.is_file())

                # /api/shutdown blocked when allow_shutdown=False -> HTTP 403!
                req_stop = urllib.request.Request(
                    f"{base}/api/shutdown",
                    data=b"{}",
                    headers=headers,
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as stop_err:
                    opener.open(req_stop)
                self.assertEqual(stop_err.exception.code, 403)
            finally:
                srv.shutdown()
                srv.server_close()

            # 2. Server with allow_shutdown=True (desktop launcher mode) allows clean /api/shutdown + single-instance reuse!
            srv2 = create_server(host="127.0.0.1", port=0, data_dir=ddir, allow_shutdown=True)
            port2 = srv2.server_address[1]
            t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
            t2.start()
            try:
                launcher = _load_desktop_launcher()
                self.assertTrue(launcher._is_localcpa_running("127.0.0.1", port2))
                # Calling desktop launcher on already-running port returns 0 without starting a second server!
                with mock.patch.object(launcher.webbrowser, "open") as mock_open:
                    rc = launcher.main(["--port", str(port2), "--no-browser"])
                    self.assertEqual(rc, 0)
                    mock_open.assert_not_called()

                # Clean shutdown via /api/shutdown
                base2 = f"http://127.0.0.1:{port2}"
                opener2 = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                req_stop2 = urllib.request.Request(
                    f"{base2}/api/shutdown",
                    data=b"{}",
                    headers={
                        "X-LocalCPA-Token": srv2.session_token,
                        "Origin": base2,
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with opener2.open(req_stop2) as r:
                    body = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(body["stopping"])
                t2.join(timeout=3.0)
                self.assertFalse(t2.is_alive())
            finally:
                srv2.server_close()

    def test_mcp_stdio_emits_stderr_diagnostic_without_corrupting_stdout_jsonrpc(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        frames = (
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}\n'
            '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}\n'
        )
        p = subprocess.run(
            [sys.executable, "-m", "local_cpa.mcp_server"],
            input=frames,
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        self.assertIn(f"LocalCPA MCP v{__version__} ready", p.stderr)
        # stdout must remain 100% pure JSON-RPC frames
        out_frames = [json.loads(ln) for ln in p.stdout.strip().splitlines()]
        self.assertEqual(len(out_frames), 2)
        self.assertEqual(out_frames[1]["id"], 2)

    def test_packaging_dual_exe_inno_setup_and_ci_workflow_invariants(self) -> None:
        spec_txt = (REPO_ROOT / "packaging" / "local_cpa.spec").read_text(encoding="utf-8")
        iss_txt = (REPO_ROOT / "packaging" / "localcpa_windows.iss").read_text(encoding="utf-8")
        wf_txt = (REPO_ROOT / ".github" / "workflows" / "release-desktop.yml").read_text(encoding="utf-8")

        self.assertIn('name="LocalCPA"', spec_txt)
        self.assertIn('name="LocalCPA-mcp"', spec_txt)
        self.assertIn("console=False", spec_txt)
        self.assertIn("console=True", spec_txt)
        self.assertIn("local_cpa.tax_1099b", spec_txt)
        self.assertNotIn('"0.5.0"', spec_txt)

        self.assertIn("PrivilegesRequired=lowest", iss_txt)
        self.assertNotIn("PrivilegesRequiredOverridesAllowed=dialog", iss_txt)
        self.assertIn("taskkill.exe", iss_txt)
        self.assertIn("restartreplace", iss_txt)
        self.assertIn("{app}\\_internal", iss_txt)
        self.assertIn("LocalCPA.exe", iss_txt)
        self.assertIn("SetupIconFile=icons\\localcpa.ico", iss_txt)
        self.assertTrue((REPO_ROOT / "packaging" / "icons" / "localcpa.icns").is_file())
        self.assertTrue((REPO_ROOT / "packaging" / "icons" / "localcpa.ico").is_file())
        self.assertTrue((REPO_ROOT / "src" / "local_cpa" / "static" / "favicon.ico").is_file())

        self.assertIn("windows-latest", wf_txt)
        self.assertIn("macos-latest", wf_txt)
        self.assertIn("split_1099b_statement", wf_txt)
        self.assertIn("GH_REPO:", wf_txt)
        self.assertIn("REQUIRE_INNO_SETUP", wf_txt)
        self.assertIn("LocalCPA.exe", wf_txt)
        self.assertIn("pywebview", wf_txt)
        self.assertIn(r"\[window=native\]", wf_txt)
        self.assertIn('find_spec("webview")', spec_txt)

        app_js = (REPO_ROOT / "src" / "local_cpa" / "static" / "app.js").read_text(encoding="utf-8")
        index_html = (REPO_ROOT / "src" / "local_cpa" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("window.pywebview", app_js)
        self.assertIn("save_base64_file", app_js)
        self.assertIn("saveBlobFile", app_js)
        self.assertIn("downloadWorkpapersXlsx", app_js)
        self.assertIn("/api/smb/reports/workpapers.xlsx", app_js)
        self.assertIn("quit_app", app_js)
        self.assertIn("ag-btn-download-xlsx", index_html)
        self.assertIn("btn-download-xlsx", index_html)
        self.assertIn("btn-report-download-xlsx", index_html)
        self.assertIn("btn-download-ask-csv", index_html)
        # Preserve v0.5.5 MSIX & conflict UI strings
        self.assertIn("msix_detected", app_js)
        self.assertIn("conflict_detected", app_js)
        self.assertIn("banner-info", app_js)

    def test_desktop_launcher_native_pywebview_mode_and_clean_shutdown(self) -> None:
        launcher = _load_desktop_launcher()
        captured = {}

        class _FakeWindow:
            def __init__(self) -> None:
                self.destroyed = False
                self.exposed = {}

            def expose(self, *funcs) -> None:
                for fn in funcs:
                    self.exposed[fn.__name__] = fn

            def get_current_url(self) -> str:
                return captured["url"]

            def create_file_dialog(self, *args, **kwargs):
                return None

            def destroy(self) -> None:
                self.destroyed = True

        fake_window = _FakeWindow()
        fake_webview = types.SimpleNamespace(
            settings={},
            FileDialog=types.SimpleNamespace(SAVE=30),
            SAVE_DIALOG=30,
        )

        def _fake_create_window(title, url, **kwargs):
            captured["title"] = title
            captured["url"] = url
            captured["kwargs"] = kwargs
            return fake_window

        def _fake_start(**kwargs):
            captured["start_kwargs"] = kwargs
            # While native window event loop is running, 127.0.0.1 server MUST be live
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(captured["url"] + "api/health", timeout=2.0) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                captured["health"] = body

        fake_webview.create_window = _fake_create_window
        fake_webview.start = _fake_start

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(launcher, "_try_import_webview", return_value=fake_webview), \
                 mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LOCAL_CPA_NO_BROWSER", None)
                os.environ.pop("LOCAL_CPA_BROWSER", None)
                rc = launcher.main(["--port", "0", "--data-dir", td])

        self.assertEqual(rc, 0)
        self.assertEqual(captured["title"], "LocalCPA — Offline CPA Workbench")
        self.assertTrue(captured["url"].startswith("http://127.0.0.1:"))
        self.assertEqual(captured["kwargs"]["width"], 1360)
        self.assertEqual(captured["kwargs"]["height"], 880)
        self.assertEqual(captured["kwargs"]["min_size"], (960, 640))
        # Zero _js_api attribute-traversal surface: js_api must be None and only explicit closures exposed
        self.assertIsNone(captured["kwargs"]["js_api"])
        self.assertEqual(set(fake_window.exposed.keys()), {"ping", "save_base64_file", "save_file", "quit_app"})
        # Exposed functions MUST NOT include a `self` parameter (pywebview.Window.expose uses getfullargspec)
        for fn_name, fn in fake_window.exposed.items():
            self.assertNotIn("self", inspect.getfullargspec(fn).args, f"Exposed {fn_name} leaked self arg")
        self.assertTrue(fake_window.exposed["ping"]()["ok"])
        self.assertTrue(fake_webview.settings.get("ALLOW_DOWNLOADS"))
        self.assertFalse(fake_webview.settings.get("ALLOW_FILE_URLS"))
        self.assertTrue(fake_webview.settings.get("OPEN_EXTERNAL_LINKS_IN_BROWSER"))
        self.assertTrue(captured["health"]["ok"])
        self.assertTrue(captured["health"]["allow_shutdown"])

        # After webview.start() returns, the 127.0.0.1 server MUST have shut down cleanly
        port = int(captured["url"].rstrip("/").rsplit(":", 1)[1])
        self.assertFalse(launcher._is_localcpa_running("127.0.0.1", port, timeout=0.3))

    def test_desktop_launcher_browser_fallback_and_cli_passthrough_without_pywebview(self) -> None:
        launcher = _load_desktop_launcher()

        # 1. CLI subcommand pass-through MUST NEVER import pywebview
        with mock.patch.object(launcher, "_try_import_webview", side_effect=AssertionError("must not import webview on CLI")), \
             mock.patch("local_cpa.cli.main", return_value=0) as mock_cli:
            rc = launcher.main(["mcp", "--profile", "full"])
            self.assertEqual(rc, 0)
            mock_cli.assert_called_once_with(["mcp", "--profile", "full"])

        # 2. Browser fallback when pywebview is absent (None)
        with tempfile.TemporaryDirectory() as td:
            created_servers = []
            orig_create = launcher.create_server

            def _capturing_create(*args, **kwargs):
                srv = orig_create(*args, **kwargs)
                created_servers.append(srv)
                srv.serve_forever = lambda: None
                return srv

            with mock.patch.object(launcher, "_try_import_webview", return_value=None), \
                 mock.patch.object(launcher, "create_server", side_effect=_capturing_create), \
                 mock.patch.object(launcher.webbrowser, "open"):
                rc_fallback = launcher.main(["--port", "0", "--data-dir", td, "--no-browser"])
            self.assertEqual(rc_fallback, 0)
            self.assertEqual(len(created_servers), 1)

        # 3. `--browser` flag bypasses pywebview even when pywebview is installed
        with tempfile.TemporaryDirectory() as td:
            orig_create = launcher.create_server

            def _fast_create(*args, **kwargs):
                srv = orig_create(*args, **kwargs)
                srv.serve_forever = lambda: None
                return srv

            with mock.patch.object(launcher, "_try_import_webview", side_effect=AssertionError("--browser must bypass webview")), \
                 mock.patch.object(launcher, "create_server", side_effect=_fast_create), \
                 mock.patch.object(launcher.webbrowser, "open"), \
                 mock.patch.object(launcher.threading, "Timer") as mock_timer:
                mock_timer.return_value.start = lambda: None
                rc_browser = launcher.main(["--port", "0", "--data-dir", td, "--browser"])
            self.assertEqual(rc_browser, 0)

    def test_desktop_bridge_save_file_validation_security_and_native_dialog(self) -> None:
        launcher = _load_desktop_launcher()

        # Filename sanitization blocks traversal, NULs, Windows reserved names, and empty values
        self.assertEqual(launcher.sanitize_download_filename("../../etc/passwd"), "passwd")
        self.assertEqual(launcher.sanitize_download_filename("..\\..\\evil.zip"), "evil.zip")
        self.assertEqual(launcher.sanitize_download_filename("CON.zip"), "_CON.zip")
        self.assertEqual(launcher.sanitize_download_filename("nul"), "_nul")
        self.assertEqual(launcher.sanitize_download_filename("LPT1.csv"), "_LPT1.csv")
        self.assertEqual(launcher.sanitize_download_filename("apex_ty2026_cpa_packet.zip"), "apex_ty2026_cpa_packet.zip")
        self.assertEqual(launcher.sanitize_download_filename("   \x00   "), "localcpa_export.bin")
        self.assertEqual(launcher.sanitize_download_filename(None), "localcpa_export.bin")

        fake_wv = types.SimpleNamespace(FileDialog=types.SimpleNamespace(SAVE=30))
        secret_tok = "tok_test_1234567890"
        allowed_origin = "http://127.0.0.1:18742"
        api = launcher.DesktopBridgeApi(
            webview_mod=fake_wv,
            max_bytes=1024,
            session_token=secret_tok,
            allowed_origin=allowed_origin,
        )

        # Public attributes on DesktopBridgeApi MUST only be safe callable methods
        public_attrs = [k for k in api.__dict__.keys() if not k.startswith("_")]
        self.assertEqual(public_attrs, [])

        raw_zip = b"PK\x03\x04localcpa-test-zip"
        b64_zip = base64.b64encode(raw_zip).decode("ascii")

        # Without attached window (with valid token) -> clean error
        no_win = api.save_base64_file("packet.zip", b64_zip, secret_tok)
        self.assertFalse(no_win["ok"])
        self.assertFalse(no_win["saved"])

        with tempfile.TemporaryDirectory() as td:
            dest_mac = Path(td) / "saved_packet.zip"
            dest_win = Path(td) / "saved_workpapers.xlsx"
            dialog_calls = []

            class _DialogWindow:
                def __init__(self, return_val, current_url="http://127.0.0.1:18742/"):
                    self.return_val = return_val
                    self.current_url = current_url
                    self.destroyed = False

                def get_current_url(self):
                    return self.current_url

                def create_file_dialog(self, dialog_type, **kwargs):
                    dialog_calls.append((dialog_type, kwargs))
                    return self.return_val

                def destroy(self):
                    self.destroyed = True

            # 0a. Missing or wrong session token rejected BEFORE opening dialog
            api._attach_window(_DialogWindow(str(dest_mac)))
            no_tok = api.save_base64_file("packet.zip", b64_zip, "")
            self.assertFalse(no_tok["ok"])
            self.assertIn("token", no_tok["error"].lower())
            bad_tok = api.save_base64_file("packet.zip", b64_zip, "wrong-token")
            self.assertFalse(bad_tok["ok"])
            bad_quit = api.quit_app("wrong-token")
            self.assertFalse(bad_quit["ok"])
            self.assertEqual(dialog_calls, [])

            # 0b. Non-loopback or wrong-port WebView origin rejected BEFORE opening dialog
            for evil_url in ("https://evil.example/", "http://127.0.0.1:9999/", "file:///etc/passwd", None):
                api._attach_window(_DialogWindow(str(dest_mac), current_url=evil_url))
                bad_orig = api.save_base64_file("packet.zip", b64_zip, secret_tok)
                self.assertFalse(bad_orig["ok"], f"Origin {evil_url!r} should be rejected")
                self.assertIn("origin", bad_orig["error"].lower())
                bad_orig_quit = api.quit_app(secret_tok)
                self.assertFalse(bad_orig_quit["ok"])
            self.assertEqual(dialog_calls, [])

            # 1. Invalid base64 rejected BEFORE opening dialog
            api._attach_window(_DialogWindow(str(dest_mac)))
            bad_b64 = api.save_base64_file("packet.zip", "!!!not-valid-base64!!!", secret_tok)
            self.assertFalse(bad_b64["ok"])
            self.assertEqual(dialog_calls, [])

            # 2. Oversized payload rejected BEFORE opening dialog
            too_big = api.save_base64_file("big.zip", base64.b64encode(b"x" * 2048).decode("ascii"), secret_tok)
            self.assertFalse(too_big["ok"])
            self.assertEqual(dialog_calls, [])

            # 3. Valid macOS string dialog return writes exact bytes with 0600 on POSIX
            res_mac = api.save_base64_file("../sneaky/packet.zip", b64_zip, secret_tok)
            self.assertTrue(res_mac["ok"])
            self.assertTrue(res_mac["saved"])
            self.assertFalse(res_mac["cancelled"])
            self.assertEqual(res_mac["bytes"], len(raw_zip))
            self.assertEqual(dest_mac.read_bytes(), raw_zip)
            self.assertEqual(dialog_calls[-1][0], 30)
            self.assertEqual(dialog_calls[-1][1]["save_filename"], "packet.zip")
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(dest_mac.stat().st_mode), 0o600)

            # 4. Valid Windows tuple dialog return via `save_file` alias
            raw_xlsx = b"PK\x03\x04localcpa-test-xlsx"
            api._attach_window(_DialogWindow((str(dest_win),)))
            res_win = api.save_file("workpapers.xlsx", base64.b64encode(raw_xlsx).decode("ascii"), secret_tok)
            self.assertTrue(res_win["ok"])
            self.assertTrue(res_win["saved"])
            self.assertEqual(dest_win.read_bytes(), raw_xlsx)

            # 5. Directory destination rejected cleanly
            api._attach_window(_DialogWindow(td))
            res_dir = api.save_base64_file("packet.zip", b64_zip, secret_tok)
            self.assertFalse(res_dir["ok"])
            self.assertIn("directory", res_dir["error"].lower())

            # 6. User cancels Save dialog (None or empty tuple)
            api._attach_window(_DialogWindow(None))
            res_cancel = api.save_base64_file("packet.zip", b64_zip, secret_tok)
            self.assertTrue(res_cancel["ok"])
            self.assertFalse(res_cancel["saved"])
            self.assertTrue(res_cancel["cancelled"])

            # 7. Valid quit_app with token + origin succeeds
            quit_win = _DialogWindow(None)
            api._attach_window(quit_win)
            res_quit = api.quit_app(secret_tok)
            self.assertTrue(res_quit["ok"])
            self.assertTrue(res_quit["quitting"])


if __name__ == "__main__":
    unittest.main()
