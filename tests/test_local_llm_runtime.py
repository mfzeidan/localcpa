"""Tests for LocalCPA zero-Ollama one-click managed offline AI runtime and HTTP routes."""
from __future__ import annotations

import array
import hashlib
import http.server
import io
import json
import math
import os
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import wave
import zipfile
from pathlib import Path
from unittest import mock

from local_cpa.local_llm_runtime import (
    DEFAULT_REASONING_BUDGET,
    DEFAULT_REASONING_FORMAT,
    MODEL_TIERS,
    EngineArtifactSpec,
    HardwareProfile,
    LocalAIRuntimeManager,
    ModelTierSpec,
    build_llama_server_command,
    download_model_resumable,
    find_llama_server_binary,
    install_llama_engine_resumable,
    recommend_tier,
    select_engine_artifact,
)
from local_cpa.local_voice_runtime import (
    VOICE_TIERS,
    decode_and_normalize_wav_to_16k_f32,
    select_voice_engine_artifact,
)
from local_cpa.web import create_server, run_local_llm_chat


class TestLocalLLMRuntime(unittest.TestCase):
    def test_recommend_tier_plain_english(self) -> None:
        mac8 = HardwareProfile("darwin", "arm64", 8.0, 120.0, True, None, 0.0)
        self.assertEqual(recommend_tier(mac8).tier.tier_id, "tier0_deterministic")

        mac16 = HardwareProfile("darwin", "arm64", 16.0, 40.0, True, None, 0.0)
        self.assertEqual(recommend_tier(mac16).tier.tier_id, "tier1_laptop_8b")
        self.assertEqual(recommend_tier(mac16).gpu_backend, "metal")

        mac32 = HardwareProfile("darwin", "arm64", 32.0, 100.0, True, None, 0.0)
        self.assertEqual(recommend_tier(mac32).tier.tier_id, "tier2_office_box_14b")

        low_disk = HardwareProfile("darwin", "arm64", 32.0, 3.0, True, None, 0.0)
        self.assertEqual(recommend_tier(low_disk).tier.tier_id, "tier0_deterministic")

        win_rtx = HardwareProfile("windows", "amd64", 16.0, 200.0, False, "RTX 4060", 8.0)
        self.assertEqual(recommend_tier(win_rtx).tier.tier_id, "tier1_laptop_8b")
        self.assertEqual(recommend_tier(win_rtx).gpu_backend, "cuda")

    def test_download_consent_resume_sha256_and_allowlist(self) -> None:
        payload = b"LOCALCPA_OFFLINE_MODEL_TEST_" * 128
        digest = hashlib.sha256(payload).hexdigest()
        spec = ModelTierSpec(
            tier_id="t",
            display_name="Test",
            plain_english_label="Test",
            repo_id="mzeidan/test",
            filename="test.gguf",
            size_bytes=len(payload),
            min_ram_gb=8,
            min_vram_gb=0,
            ctx_size=4096,
            parallel_slots=1,
            expected_sha256=digest,
        )
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td)
            # Consent gate
            with self.assertRaises(PermissionError):
                download_model_resumable(spec, dest, consent_download=False, url_override="http://127.0.0.1:1/a")
            # Non-allowlisted URL blocked when url_override is None, while regional HF/GitHub CDN subdomains pass
            from local_cpa.local_llm_runtime import _validate_https_download_url
            _validate_https_download_url("https://us.aws.cdn.hf.co/xet-bridge-us/blob")
            _validate_https_download_url("https://objects.githubusercontent.com/github-production-release-asset/x")
            for bad_url in (
                "https://evil.example.com/model.gguf",
                "https://evil-hf.co/model.gguf",
                "http://us.aws.cdn.hf.co/model.gguf",
            ):
                with self.assertRaises(ValueError):
                    _validate_https_download_url(bad_url)

            class _RangeHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, *_: object) -> None:
                    pass

                def do_GET(self) -> None:
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes="):
                        start = int(rng.split("=")[1].split("-")[0])
                        body = payload[start:]
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                    else:
                        body = payload
                        self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                (dest / "test.gguf.part").write_bytes(payload[:99])
                out = download_model_resumable(
                    spec,
                    dest,
                    consent_download=True,
                    url_override=f"http://127.0.0.1:{srv.server_address[1]}/test.gguf",
                )
                self.assertEqual(out.read_bytes(), payload)

                bad_sha = ModelTierSpec(**{**spec.__dict__, "filename": "bad.gguf", "expected_sha256": "f" * 64})
                with self.assertRaises(ValueError):
                    download_model_resumable(
                        bad_sha,
                        dest,
                        consent_download=True,
                        url_override=f"http://127.0.0.1:{srv.server_address[1]}/bad.gguf",
                    )
                self.assertFalse((dest / "bad.gguf").exists())
                self.assertFalse((dest / "bad.gguf.part").exists())
            finally:
                srv.shutdown()
                srv.server_close()

    def test_loopback_command_flags(self) -> None:
        tier0, tier1, tier2 = MODEL_TIERS
        self.assertIsNone(tier0.reasoning_format)
        self.assertIsNone(tier0.reasoning_budget)
        self.assertEqual(tier1.filename, "LocalCPA-Qwen3.5-9B-v0.3.5-UD-Tacita-SeqGPTQ-d10.gguf")
        self.assertEqual(tier1.reasoning_format, "deepseek-legacy")
        self.assertEqual(tier1.reasoning_budget, 512)
        self.assertEqual(tier2.filename, "LocalCPA-Qwen3.5-15B-A3B-v0.2-UD-Tacita-Q4_K_XL.gguf")
        self.assertEqual(tier2.reasoning_format, DEFAULT_REASONING_FORMAT)
        self.assertEqual(tier2.reasoning_budget, DEFAULT_REASONING_BUDGET)

        cmd = build_llama_server_command(
            Path("/bin/llama-server"),
            Path("/m.gguf"),
            alias="tier1",
            port=18090,
            ctx_size=16384,
            parallel_slots=2,
            n_gpu_layers=999,
        )
        self.assertIn("127.0.0.1", cmd)
        self.assertIn("--no-webui", cmd)
        self.assertIn("--jinja", cmd)
        self.assertIn("--flash-attn", cmd)
        rf_idx = cmd.index("--reasoning-format")
        self.assertEqual(cmd[rf_idx + 1], "deepseek-legacy")
        rb_idx = cmd.index("--reasoning-budget")
        self.assertEqual(cmd[rb_idx + 1], "512")

        cmd_uncapped = build_llama_server_command(
            Path("/bin/llama-server"),
            Path("/m.gguf"),
            alias="raw",
            port=18090,
            ctx_size=8192,
            parallel_slots=1,
            n_gpu_layers=0,
            reasoning_format=None,
            reasoning_budget=None,
        )
        self.assertNotIn("--reasoning-format", cmd_uncapped)
        self.assertNotIn("--reasoning-budget", cmd_uncapped)

    def test_web_setup_local_ai_routes_and_csrf_consent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv = create_server(
                host="127.0.0.1",
                port=0,
                ledger_path=Path(td) / "legacy.sqlite",
                rag_path=Path(td) / "rag.sqlite",
                data_dir=Path(td),
            )
            port = srv.server_address[1]
            token = srv.session_token
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            base = f"http://127.0.0.1:{port}"
            try:
                req = urllib.request.Request(base + "/api/setup/local-ai", headers={"X-LocalCPA-Token": token})
                with opener.open(req, timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    st = json.loads(r.read().decode("utf-8"))
                self.assertIn("recommended_tier", st)
                self.assertIn("reason_plain_english", st)
                self.assertEqual(st["state"], "idle")

                # Explicit opt-in required when tier needs download
                if st["recommended_tier"]["tier_id"] != "tier0_deterministic":
                    bad_req = urllib.request.Request(
                        base + "/api/setup/local-ai/enable",
                        data=json.dumps({"consent_download": False}).encode("utf-8"),
                        headers={"X-LocalCPA-Token": token, "Content-Type": "application/json"},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        opener.open(bad_req, timeout=5)
                    self.assertEqual(ctx.exception.code, 403)

                stop_req = urllib.request.Request(
                    base + "/api/setup/local-ai/stop",
                    data=json.dumps({}).encode("utf-8"),
                    headers={"X-LocalCPA-Token": token, "Content-Type": "application/json"},
                )
                with opener.open(stop_req, timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue(json.loads(r.read().decode("utf-8"))["ok"])

                # Voice status & consent gate
                self.assertIn("voice", st)
                vreq = urllib.request.Request(base + "/api/setup/local-voice", headers={"X-LocalCPA-Token": token})
                with opener.open(vreq, timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    vst = json.loads(r.read().decode("utf-8"))
                self.assertFalse(vst["ready"])
                self.assertEqual(vst["tiers"][0]["license_spdx"], "Apache-2.0")

                bad_vreq = urllib.request.Request(
                    base + "/api/setup/local-voice/install",
                    data=json.dumps({"consent_download": False}).encode("utf-8"),
                    headers={"X-LocalCPA-Token": token, "Content-Type": "application/json"},
                )
                with self.assertRaises(urllib.error.HTTPError) as vctx:
                    opener.open(bad_vreq, timeout=5)
                self.assertEqual(vctx.exception.code, 403)
                vctx.exception.close()

                bad_wav_req = urllib.request.Request(
                    base + "/api/voice/transcribe",
                    data=b"not-json-or-wav",
                    headers={"X-LocalCPA-Token": token, "Content-Type": "text/plain"},
                )
                with self.assertRaises(urllib.error.HTTPError) as wctx:
                    opener.open(bad_wav_req, timeout=5)
                self.assertEqual(wctx.exception.code, 415)
                wctx.exception.close()

                rem_vreq = urllib.request.Request(
                    base + "/api/setup/local-voice/remove",
                    data=json.dumps({}).encode("utf-8"),
                    headers={"X-LocalCPA-Token": token, "Content-Type": "application/json"},
                )
                with opener.open(rem_vreq, timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue(json.loads(r.read().decode("utf-8"))["ok"])
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=2)

    def test_one_click_engine_selection_and_safe_archive_unpack(self) -> None:
        mac_hw = HardwareProfile("darwin", "arm64", 16.0, 50.0, True, None, 0.0)
        win_hw = HardwareProfile("windows", "amd64", 16.0, 50.0, False, None, 0.0)
        lin_hw = HardwareProfile("linux", "x86_64", 16.0, 50.0, False, None, 0.0)
        self.assertIsNotNone(select_engine_artifact(mac_hw))
        self.assertIsNotNone(select_engine_artifact(win_hw))
        self.assertIsNotNone(select_engine_artifact(lin_hw))
        self.assertIsNotNone(select_voice_engine_artifact(mac_hw))
        self.assertIsNotNone(select_voice_engine_artifact(win_hw))
        self.assertEqual(VOICE_TIERS[0].license_spdx, "Apache-2.0")

        # Build a valid synthetic engine tar.gz and a malicious zip-slip tar.gz
        bin_name = "llama-server.exe" if __import__("os").name == "nt" else "llama-server"
        good_buf = io.BytesIO()
        with tarfile.open(fileobj=good_buf, mode="w:gz") as tf:
            bdata = b"#!/bin/sh\necho 'llama-server mock'\n"
            ti = tarfile.TarInfo(f"llama-b13604/{bin_name}")
            ti.size = len(bdata)
            ti.mode = 0o755
            tf.addfile(ti, io.BytesIO(bdata))
            ldata = b"MIT License"
            li = tarfile.TarInfo("llama-b13604/LICENSE")
            li.size = len(ldata)
            tf.addfile(li, io.BytesIO(ldata))
        good_bytes = good_buf.getvalue()
        good_sha = hashlib.sha256(good_bytes).hexdigest()

        evil_buf = io.BytesIO()
        with tarfile.open(fileobj=evil_buf, mode="w:gz") as tf:
            ti = tarfile.TarInfo(f"../{bin_name}")
            ti.size = 4
            tf.addfile(ti, io.BytesIO(b"evil"))
        evil_bytes = evil_buf.getvalue()
        evil_sha = hashlib.sha256(evil_bytes).hexdigest()

        blobs = {"/good.tar.gz": good_bytes, "/evil.tar.gz": evil_bytes}

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                pass

            def do_GET(self) -> None:
                body = blobs.get(self.path, b"")
                self.send_response(200 if body else 404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                base_dir = Path(td)
                rt_dir = base_dir / "runtime"
                good_spec = EngineArtifactSpec(
                    engine_id="test_good",
                    display_name="Test Engine",
                    url="https://github.com/ggml-org/llama.cpp/releases/download/b1/good.tar.gz",
                    filename="good.tar.gz",
                    size_bytes=len(good_bytes),
                    expected_sha256=good_sha,
                    archive_kind="tar.gz",
                )
                out_bin = install_llama_engine_resumable(
                    good_spec,
                    rt_dir,
                    consent_download=True,
                    url_override=f"http://127.0.0.1:{srv.server_address[1]}/good.tar.gz",
                )
                self.assertTrue(out_bin.is_file())
                self.assertEqual(find_llama_server_binary(base_dir), out_bin)

                # Zip-slip traversal archive rejected before publishing
                evil_spec = EngineArtifactSpec(
                    engine_id="test_evil",
                    display_name="Evil Engine",
                    url="https://github.com/ggml-org/llama.cpp/releases/download/b1/evil.tar.gz",
                    filename="evil.tar.gz",
                    size_bytes=len(evil_bytes),
                    expected_sha256=evil_sha,
                    archive_kind="tar.gz",
                )
                with self.assertRaises(ValueError):
                    install_llama_engine_resumable(
                        evil_spec,
                        base_dir / "runtime_evil",
                        consent_download=True,
                        url_override=f"http://127.0.0.1:{srv.server_address[1]}/evil.tar.gz",
                    )

                # Custom filename traversal confined strictly to models_dir
                mgr = LocalAIRuntimeManager(data_dir=base_dir)
                with self.assertRaises(FileNotFoundError):
                    mgr.enable_async(custom_filename="../outside.gguf", consent_download=True)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_voice_wav_decode_resample_and_normalize(self) -> None:
        # Synthesize 0.6s stereo 48 kHz quiet sine wave (peak ~0.12)
        sr = 48000
        n_frames = int(0.6 * sr)
        samples = array.array("h")
        for i in range(n_frames):
            v = int(32767 * 0.12 * math.sin(2.0 * math.pi * 440.0 * i / sr))
            samples.append(v)
            samples.append(v)
        wav_io = io.BytesIO()
        with wave.open(wav_io, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(samples.tobytes())

        pcm_f32_bytes, dur = decode_and_normalize_wav_to_16k_f32(wav_io.getvalue())
        self.assertAlmostEqual(dur, 0.6, places=1)
        out_arr = array.array("f")
        out_arr.frombytes(pcm_f32_bytes)
        self.assertEqual(len(out_arr), int(0.6 * 16000))
        peak = max(abs(x) for x in out_arr)
        self.assertGreater(peak, 0.80)
        self.assertLessEqual(peak, 0.95)

        with self.assertRaises(ValueError):
            decode_and_normalize_wav_to_16k_f32(b"not-a-wav")

    def test_windows_arm64_wow64_host_selects_native_arm64_engine(self) -> None:
        from local_cpa.local_llm_runtime import detect_hardware, select_engine_artifact

        with mock.patch("local_cpa.local_llm_runtime.platform.system", return_value="Windows"), \
             mock.patch("local_cpa.local_llm_runtime.platform.machine", return_value="AMD64"), \
             mock.patch("local_cpa.local_llm_runtime._detect_total_ram_gb", return_value=16.0), \
             mock.patch("local_cpa.local_llm_runtime._detect_nvidia_gpu", return_value=(None, 0.0)), \
             mock.patch.dict(os.environ, {"PROCESSOR_ARCHITEW6432": "ARM64"}, clear=False):
            hw = detect_hardware()
            self.assertEqual(hw.os_name, "windows")
            self.assertEqual(hw.arch, "arm64")
            eng = select_engine_artifact(hw)
            self.assertIsNotNone(eng)
            assert eng is not None
            self.assertEqual(eng.engine_id, "windows_arm64_cpu")

    def test_first_open_ui_surfaces_prominent_one_click_ai_ctas(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        html = (repo_root / "src" / "local_cpa" / "static" / "index.html").read_text(encoding="utf-8")
        app_js = (repo_root / "src" / "local_cpa" / "static" / "app.js").read_text(encoding="utf-8")

        for required_id in (
            'id="pill-ai-status"',
            'id="empty-ai-callout"',
            'id="agent-ai-callout"',
            'id="setup-offline-ai-card"',
            'data-open-offline-ai="1"',
        ):
            self.assertIn(required_id, html)
        # Offline AI card must appear ahead of the Claude Desktop card inside #modal-setup
        self.assertLess(html.index('id="setup-offline-ai-card"'), html.index('id="btn-setup-connect-claude"'))
        self.assertIn("openSetupModal", app_js)
        self.assertNotIn('"X-LocalCPA-Token": TOKEN', app_js)

    def test_ssl_context_curl_redirect_allowlist_and_friendly_errors(self) -> None:
        import ssl
        import subprocess
        from local_cpa.local_llm_runtime import (
            _build_verified_ssl_context,
            _friendly_download_error,
            _is_ssl_cert_verify_error,
            _resolve_allowlisted_redirects_via_curl,
        )

        ctx = _build_verified_ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)

        ssl_exc = urllib.error.URLError(ssl.SSLCertVerificationError(1, "CERTIFICATE_VERIFY_FAILED"))
        self.assertTrue(_is_ssl_cert_verify_error(ssl_exc))
        friendly = _friendly_download_error(ssl_exc)
        self.assertNotIn("_ssl.c", friendly)
        self.assertNotIn("urlopen error", friendly)

        # Fake curl redirect to an unallowlisted host must be blocked before payload download
        fake_hdrs = b"HTTP/1.1 302 Found\r\nLocation: https://evil.example.com/payload.gguf\r\n\r\n"
        fake_proc = subprocess.CompletedProcess(args=["curl"], returncode=0, stdout=fake_hdrs, stderr=b"")
        with mock.patch("local_cpa.local_llm_runtime.subprocess.run", return_value=fake_proc):
            with self.assertRaises(ValueError):
                _resolve_allowlisted_redirects_via_curl(
                    "/usr/bin/curl",
                    "https://huggingface.co/mzeidan/LocalCPA-Qwen3.5-9B-v0.3.4-GGUF/resolve/main/model.gguf",
                    {},
                )

    def test_llama_server_deepseek_legacy_dedup_and_sse_streaming(self) -> None:
        from local_cpa.smb_chat_tools import seed_demo_workspace

        with tempfile.TemporaryDirectory() as td:
            ddir = Path(td)
            seed_demo_workspace(slug="apex-plumbing-demo", data_dir=ddir)
            turn = {"n": 0}
            seen_payloads: list[dict] = []

            class _MockLlamaServerHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, *_: object) -> None:
                    pass

                def do_POST(self) -> None:  # noqa: N802
                    ln = int(self.headers.get("Content-Length", "0"))
                    req_obj = json.loads(self.rfile.read(ln).decode("utf-8"))
                    seen_payloads.append(req_obj)

                    if not req_obj.get("stream"):
                        # Simulate non-streamed `--reasoning-format deepseek-legacy`:
                        # `<think>` remains inside `content` while `reasoning_content` is ALSO populated.
                        body = json.dumps({
                            "choices": [{
                                "message": {
                                    "role": "assistant",
                                    "reasoning_content": "Checking OBBBA 2026 threshold...",
                                    "content": "<think>\nChecking OBBBA 2026 threshold...\n</think>\n\nThe TY2026 threshold is $2,000.00.",
                                },
                            }],
                        }).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    turn["n"] += 1
                    if turn["n"] == 1:
                        sse_events = [
                            {"choices": [{"delta": {"role": "assistant", "content": None}}]},
                            {"choices": [{"delta": {"reasoning_content": "Pulling 2026 1099-NEC worksheet..."}}]},
                            {
                                "choices": [{
                                    "delta": {
                                        "tool_calls": [{
                                            "index": 0,
                                            "id": "call_llama_1",
                                            "type": "function",
                                            "function": {"name": "smb_1099_nec_worksheet", "arguments": "{"},
                                        }],
                                    },
                                }],
                            },
                            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "\"tax_year\":"}}]}}]},
                            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "2026}"}}]}}]},
                        ]
                    else:
                        sse_events = [
                            {"choices": [{"delta": {"reasoning_content": "Summarizing deterministic result..."}}]},
                            {"choices": [{"delta": {"content": "**TY2026 1099-NEC Threshold:** "}}]},
                            {"choices": [{"delta": {"content": "$2,000.00"}}]},
                        ]
                    sse_lines = [f"data: {json.dumps(ev)}\n\n" for ev in sse_events] + ["data: [DONE]\n\n"]
                    raw = "".join(sse_lines).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            llama_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockLlamaServerHandler)
            th_l = threading.Thread(target=llama_srv.serve_forever, daemon=True)
            th_l.start()

            web_srv = create_server(
                host="127.0.0.1",
                port=0,
                ledger_path=ddir / "legacy.sqlite",
                rag_path=ddir / "rag.sqlite",
                data_dir=ddir,
            )
            th_w = threading.Thread(target=web_srv.serve_forever, daemon=True)
            th_w.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            llama_base = f"http://127.0.0.1:{llama_srv.server_address[1]}/v1"
            web_base = f"http://127.0.0.1:{web_srv.server_address[1]}"
            try:
                # 1. Non-streamed deepseek-legacy response must strip `<think>` and deduplicate reasoning_trace
                non_stream = run_local_llm_chat(
                    base_url=llama_base,
                    model="localcpa",
                    user_message="What is the TY2026 1099-NEC threshold?",
                    workspace_slug="apex-plumbing-demo",
                    data_dir=ddir,
                )
                self.assertEqual(non_stream["reply"], "The TY2026 threshold is $2,000.00.")
                self.assertEqual(non_stream["reasoning_trace"], ["Checking OBBBA 2026 threshold..."])

                # 2. Streamed `/api/chat/stream` against llama-server `/v1` SSE emits thinking, tool, and delta events
                req = urllib.request.Request(
                    web_base + "/api/chat/stream",
                    data=json.dumps({
                        "base_url": llama_base,
                        "model": "localcpa",
                        "message": "Check 2026 1099-NEC vendors",
                        "slug": "apex-plumbing-demo",
                    }).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-LocalCPA-Token": web_srv.session_token,
                    },
                )
                with opener.open(req, timeout=15) as r:
                    events = [json.loads(line.decode("utf-8")) for line in r if line.strip()]

                ev_types = [e["event"] for e in events]
                self.assertIn("thinking", ev_types)
                self.assertIn("tool_start", ev_types)
                self.assertIn("tool_done", ev_types)
                self.assertIn("delta", ev_types)
                self.assertEqual(ev_types[-1], "done")
                done_res = events[-1]["result"]
                self.assertEqual(done_res["reply"], "**TY2026 1099-NEC Threshold:** $2,000.00")
                self.assertEqual(done_res["tool_trace"][0]["tool"], "smb_1099_nec_worksheet")
                self.assertEqual(
                    done_res["reasoning_trace"],
                    ["Pulling 2026 1099-NEC worksheet...", "Summarizing deterministic result..."],
                )
                self.assertTrue(seen_payloads[1].get("stream"))
                # Turn 2 payload sent to llama-server must preserve Turn 1 assistant reasoning_content
                # so multi-step tool loops never inject fake empty `<think></think>` or re-think from scratch.
                turn2_asst_msgs = [m for m in seen_payloads[2]["messages"] if m.get("role") == "assistant"]
                self.assertEqual(len(turn2_asst_msgs), 1)
                self.assertEqual(
                    turn2_asst_msgs[0].get("reasoning_content"),
                    "Pulling 2026 1099-NEC worksheet...",
                )
            finally:
                web_srv.shutdown()
                web_srv.server_close()
                th_w.join(timeout=2)
                llama_srv.shutdown()
                llama_srv.server_close()
                th_l.join(timeout=2)

    def test_omp_setup_writes_native_mcp_overlay_without_touching_global_config(self) -> None:
        from local_cpa.setup_wizard import configure_mcp_client

        with tempfile.TemporaryDirectory() as td:
            fake_agent_dir = Path(td) / "agent"
            fake_agent_dir.mkdir(parents=True)
            global_cfg = fake_agent_dir / "config.yml"
            global_cfg.write_text("setupVersion: 3\n", encoding="utf-8")
            fake_mcp = fake_agent_dir / "mcp.json"

            with mock.patch("local_cpa.setup_wizard.client_config_path", return_value=fake_mcp):
                res = configure_mcp_client("omp", dry_run=False, data_dir=Path(td))

            self.assertTrue(res["written"])
            self.assertTrue(fake_mcp.is_file())
            # Global coding config.yml must remain completely untouched
            self.assertEqual(global_cfg.read_text(encoding="utf-8"), "setupVersion: 3\n")
            overlay = Path(res["omp_overlay_path"])
            self.assertTrue(overlay.is_file())
            overlay_txt = overlay.read_text(encoding="utf-8")
            self.assertIn("commands: false", overlay_txt)
            self.assertIn("startupTimeoutMs: 0", overlay_txt)
            self.assertIn("--config", res["recommended_launch"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
