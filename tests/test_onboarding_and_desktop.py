"""
Comprehensive tests for non-tech CPA onboarding, Windows/macOS packaging guardrails,
locked Claude Code sandbox, Web UI Setup & Connections APIs, and desktop lifecycle.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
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


if __name__ == "__main__":
    unittest.main()
