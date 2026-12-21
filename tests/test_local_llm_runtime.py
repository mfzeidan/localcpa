"""Tests for LocalCPA zero-Ollama one-click managed offline AI runtime and HTTP routes."""
from __future__ import annotations

import hashlib
import http.server
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from local_cpa.local_llm_runtime import (
    HardwareProfile,
    ModelTierSpec,
    build_llama_server_command,
    download_model_resumable,
    recommend_tier,
)
from local_cpa.web import create_server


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
            # Non-allowlisted URL blocked when url_override is None
            bad_host_spec = ModelTierSpec(**{**spec.__dict__, "repo_id": "x"})
            with self.assertRaises(ValueError):
                # Mutate via download_url check directly
                from local_cpa.local_llm_runtime import _validate_https_download_url
                _validate_https_download_url("https://evil.example.com/model.gguf")
                _ = bad_host_spec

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
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
