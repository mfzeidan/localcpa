"""
LocalCPA Zero-Ollama One-Click Managed Local AI Runtime (Pure Python Stdlib).

Makes running LocalCPA's offline accounting model effortless for any CPA —
zero terminal commands, zero Ollama install, zero model-tag jargon, zero cloud
egress on startup (IRC § 7216 safe).

Architectural invariants (per AGENTS.md):
  1. Zero third-party dependencies (pure Python stdlib).
  2. Zero automatic network calls on import, app launch, or GET /api/setup/local-ai.
     Engine & model downloads start ONLY after explicit user opt-in (`consent_download=True`).
  3. Strict loopback binding (`127.0.0.1` only), proxy bypass (`ProxyHandler({})`),
     HTTPS host allowlist, pinned SHA-256 verification before atomic `os.replace` /
     extraction, zip-slip / symlink-confined archive unpacking, `0600` model file
     permissions, `CREATE_NO_WINDOW` on Windows, and clean subprocess shutdown on exit.
  4. Always degrades gracefully to Tier 0 (built-in exact-cent tools, zero AI).
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import platform
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple


DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_MANAGED_PORT = 18090
DEFAULT_REASONING_FORMAT = "deepseek-legacy"
DEFAULT_REASONING_BUDGET = 512
_ALLOWED_DOWNLOAD_HOSTS = frozenset({
    "huggingface.co",
    "github.com",
})
_ALLOWED_DOWNLOAD_HOST_SUFFIXES = (
    ".hf.co",
    ".huggingface.co",
    ".githubusercontent.com",
)


@dataclass(frozen=True)
class EngineArtifactSpec:
    engine_id: str
    display_name: str
    url: str
    filename: str
    size_bytes: int
    expected_sha256: str
    archive_kind: str  # "tar.gz" | "zip"
    license_spdx: str = "MIT"

    @property
    def approx_size_mb(self) -> float:
        return round(self.size_bytes / (1024 ** 2), 1) if self.size_bytes > 0 else 0.0


# Official MIT prebuilt `ggml-org/llama.cpp` release `b13604` binaries (supports Qwen3 & Qwen3.5 Gated DeltaNet).
PINNED_LLAMA_ENGINES: Dict[str, EngineArtifactSpec] = {
    "macos_arm64_metal": EngineArtifactSpec(
        engine_id="macos_arm64_metal",
        display_name="LocalCPA Offline Engine (macOS Apple Silicon · Metal)",
        url="https://github.com/ggml-org/llama.cpp/releases/download/b13604/llama-b13604-bin-macos-arm64.tar.gz",
        filename="llama-b13604-bin-macos-arm64.tar.gz",
        size_bytes=17895688,
        expected_sha256="6f1b5a131eb41899f116b56f26fb7d41853b9eafc8d960d6f9e5231b8c109b9a",
        archive_kind="tar.gz",
    ),
    "windows_x64_vulkan": EngineArtifactSpec(
        engine_id="windows_x64_vulkan",
        display_name="LocalCPA Offline Engine (Windows x64 · GPU Vulkan)",
        url="https://github.com/ggml-org/llama.cpp/releases/download/b13604/llama-b13604-bin-win-vulkan-x64.zip",
        filename="llama-b13604-bin-win-vulkan-x64.zip",
        size_bytes=31132407,
        expected_sha256="9abf9b95fa803fb9f8a716b9460283511e4ac590310b72685f8b80932af94e27",
        archive_kind="zip",
    ),
    "windows_x64_cpu": EngineArtifactSpec(
        engine_id="windows_x64_cpu",
        display_name="LocalCPA Offline Engine (Windows x64 · Universal CPU)",
        url="https://github.com/ggml-org/llama.cpp/releases/download/b13604/llama-b13604-bin-win-cpu-x64.zip",
        filename="llama-b13604-bin-win-cpu-x64.zip",
        size_bytes=27749871,
        expected_sha256="93bcd6979ef190fe4b42358e9bb2fdd2f46a9472ca67c5bf060ec00e883bd51c",
        archive_kind="zip",
    ),
    "windows_arm64_cpu": EngineArtifactSpec(
        engine_id="windows_arm64_cpu",
        display_name="LocalCPA Offline Engine (Windows ARM64)",
        url="https://github.com/ggml-org/llama.cpp/releases/download/b13604/llama-b13604-bin-win-cpu-arm64.zip",
        filename="llama-b13604-bin-win-cpu-arm64.zip",
        size_bytes=15572953,
        expected_sha256="50a58efd9794bac842a9c8317d9e7de5c73d7175692f88ce8a902b4b6d6acb79",
        archive_kind="zip",
    ),
    "linux_x64_cpu": EngineArtifactSpec(
        engine_id="linux_x64_cpu",
        display_name="LocalCPA Offline Engine (Linux x64)",
        url="https://github.com/ggml-org/llama.cpp/releases/download/b13604/llama-b13604-bin-ubuntu-x64.tar.gz",
        filename="llama-b13604-bin-ubuntu-x64.tar.gz",
        size_bytes=24796188,
        expected_sha256="67a0d80fd05b0deaaf26825eeae23508dc96aef8083047dd6e8029b0a859fd49",
        archive_kind="tar.gz",
    ),
    "linux_arm64_cpu": EngineArtifactSpec(
        engine_id="linux_arm64_cpu",
        display_name="LocalCPA Offline Engine (Linux ARM64)",
        url="https://github.com/ggml-org/llama.cpp/releases/download/b13604/llama-b13604-bin-ubuntu-arm64.tar.gz",
        filename="llama-b13604-bin-ubuntu-arm64.tar.gz",
        size_bytes=20220051,
        expected_sha256="caa9179d780f9f4fd2929691932b6db68e987056422945ebb2b7d4d2bf343b5a",
        archive_kind="tar.gz",
    ),
}


@dataclass(frozen=True)
class ModelTierSpec:
    tier_id: str
    display_name: str
    plain_english_label: str
    repo_id: str
    filename: str
    size_bytes: int
    min_ram_gb: int
    min_vram_gb: int
    ctx_size: int
    parallel_slots: int
    expected_sha256: str
    license_spdx: str = "Apache-2.0"
    short_alias: str = "localcpa"
    reasoning_format: Optional[str] = DEFAULT_REASONING_FORMAT
    reasoning_budget: Optional[int] = DEFAULT_REASONING_BUDGET

    @property
    def approx_size_gb(self) -> float:
        return round(self.size_bytes / (1024 ** 3), 1) if self.size_bytes > 0 else 0.0

    @property
    def download_url(self) -> str:
        if not self.repo_id or not self.filename:
            return ""
        return f"https://huggingface.co/{self.repo_id}/resolve/main/{self.filename}"


@dataclass(frozen=True)
class HardwareProfile:
    os_name: str
    arch: str
    total_ram_gb: float
    free_disk_gb: float
    is_apple_silicon: bool
    nvidia_gpu_name: Optional[str]
    nvidia_vram_gb: float


@dataclass(frozen=True)
class RuntimeRecommendation:
    hardware: HardwareProfile
    tier: ModelTierSpec
    gpu_backend: str  # "none" | "metal" | "cuda" | "vulkan_or_cpu"
    n_gpu_layers: int
    reason_plain_english: str


# Curated Apache-2.0 tiers with LIVE verified Hugging Face LFS SHA-256 digests.
# `tier1_laptop_8b` (`LocalCPA-Qwen3.5-9B-v0.3.5-UD-Tacita-SeqGPTQ-d10.gguf`, 30/30 Red-Team-30 core,
# 100/100 calc_ab_100, 203/214 core+acceptable) and `tier2_office_box_14b`
# (`LocalCPA-Qwen3.5-15B-A3B-v0.2-UD-Tacita-Q4_K_XL.gguf`, 96-expert carved hybrid MoE, ~3.0B active/tok)
# run natively on pinned `ggml-org/llama.cpp` `b13604`.
MODEL_TIERS: Tuple[ModelTierSpec, ...] = (
    ModelTierSpec(
        tier_id="tier0_deterministic",
        display_name="Built-In Exact Math Only (No AI Needed)",
        plain_english_label="Instant on any office computer · Zero downloads · $0.00 tie-outs & workpapers",
        repo_id="",
        filename="",
        size_bytes=0,
        min_ram_gb=4,
        min_vram_gb=0,
        ctx_size=0,
        parallel_slots=0,
        expected_sha256="",
        reasoning_format=None,
        reasoning_budget=None,
    ),
    ModelTierSpec(
        tier_id="tier1_laptop_8b",
        display_name="LocalCPA Assistant (Standard)",
        plain_english_label="Best for 16 GB Mac or 8 GB+ GPU / 16 GB+ Windows PC · Fast & 100% offline",
        repo_id="mzeidan/LocalCPA-Qwen3.5-9B-v0.3.5-GGUF",
        filename="LocalCPA-Qwen3.5-9B-v0.3.5-UD-Tacita-SeqGPTQ-d10.gguf",
        size_bytes=5669083072,
        min_ram_gb=14,
        min_vram_gb=7,
        ctx_size=16384,
        parallel_slots=2,
        expected_sha256="508d43d96bc36d17bf79a81bfdbff4dad3d8ed732b7e830b4c74e42c80e74e81",
        short_alias="localcpa",
        reasoning_format=DEFAULT_REASONING_FORMAT,
        reasoning_budget=DEFAULT_REASONING_BUDGET,
    ),
    ModelTierSpec(
        tier_id="tier2_office_box_14b",
        display_name="LocalCPA Assistant (Pro)",
        plain_english_label="Best for 24–64 GB Mac Mini/Pro or 12 GB+ RTX PC · Fast 15B-A3B MoE close & tax review",
        repo_id="mzeidan/LocalCPA-Qwen3.5-15B-A3B-v0.2-GGUF",
        filename="LocalCPA-Qwen3.5-15B-A3B-v0.2-UD-Tacita-Q4_K_XL.gguf",
        size_bytes=9062373344,
        min_ram_gb=24,
        min_vram_gb=11,
        ctx_size=16384,
        parallel_slots=2,
        expected_sha256="123b6d930644330d1c74b707eeb7ad81fe68336880da689e7a557d8cc64daddd",
        short_alias="localcpa-pro",
        reasoning_format=DEFAULT_REASONING_FORMAT,
        reasoning_budget=DEFAULT_REASONING_BUDGET,
    ),
)


def get_default_models_dir(data_dir: Optional[Path] = None) -> Path:
    base = Path(data_dir) if data_dir is not None else Path.home() / ".local-cpa"
    return base / "models"


def get_default_runtime_dir(data_dir: Optional[Path] = None) -> Path:
    base = Path(data_dir) if data_dir is not None else Path.home() / ".local-cpa"
    return base / "runtime"


def find_llama_server_binary(data_dir: Optional[Path] = None) -> Optional[Path]:
    """
    Locate a local `llama-server` executable without installing anything:
      1. Bundled sibling next to the frozen desktop executable (`LocalCPA.app/.../llama-server`)
      2. App-managed runtime folder (`<data_dir>/runtime/llama/llama-server[.exe]` or `<data_dir>/runtime/`)
      3. System PATH (`shutil.which("llama-server")`)
    """
    names = ("llama-server.exe", "llama-server") if os.name == "nt" else ("llama-server",)
    candidates: List[Path] = []
    exe_dir = Path(sys.executable).resolve().parent
    rt_dir = get_default_runtime_dir(data_dir)
    for nm in names:
        candidates.append(exe_dir / nm)
        candidates.append(rt_dir / "llama" / nm)
        candidates.append(rt_dir / nm)
    for cand in candidates:
        if cand.is_file() and (os.name == "nt" or os.access(cand, os.X_OK)):
            return cand
    for nm in names:
        found = shutil.which(nm)
        if found:
            return Path(found)
    return None


def _windows_has_vulkan_runtime() -> bool:
    if os.name != "nt":
        return False
    sys_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    return (sys_root / "System32" / "vulkan-1.dll").is_file()


def select_engine_artifact(hw: HardwareProfile) -> Optional[EngineArtifactSpec]:
    """Select the official SHA-256-pinned MIT `llama-server` package matching `hw`."""
    os_n = hw.os_name.lower()
    arch = hw.arch.lower()
    if os_n == "darwin" and arch in ("arm64", "aarch64"):
        return PINNED_LLAMA_ENGINES["macos_arm64_metal"]
    if os_n == "windows":
        if arch in ("arm64", "aarch64"):
            return PINNED_LLAMA_ENGINES["windows_arm64_cpu"]
        if arch in ("amd64", "x86_64"):
            if hw.nvidia_gpu_name and hw.nvidia_vram_gb >= 6.0 and _windows_has_vulkan_runtime():
                return PINNED_LLAMA_ENGINES["windows_x64_vulkan"]
            return PINNED_LLAMA_ENGINES["windows_x64_cpu"]
    if os_n == "linux":
        if arch in ("arm64", "aarch64"):
            return PINNED_LLAMA_ENGINES["linux_arm64_cpu"]
        if arch in ("amd64", "x86_64"):
            return PINNED_LLAMA_ENGINES["linux_x64_cpu"]
    return None


def _detect_total_ram_gb() -> float:
    sys_name = platform.system().lower()
    try:
        if sys_name == "darwin":
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=3).strip()
            return round(int(out) / (1024 ** 3), 1)
        if sys_name == "linux":
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        return round(int(line.split()[1]) / (1024 ** 2), 1)
        if sys_name == "windows":
            import ctypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return round(int(stat.ullTotalPhys) / (1024 ** 3), 1)
    except Exception:
        pass
    return 8.0


def _detect_nvidia_gpu() -> Tuple[Optional[str], float]:
    nvsmi = shutil.which("nvidia-smi")
    if not nvsmi:
        return None, 0.0
    try:
        out = subprocess.check_output(
            [nvsmi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
        if not out:
            return None, 0.0
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        name = parts[0] if parts else "NVIDIA GPU"
        vram_mb = float(parts[1]) if len(parts) > 1 else 0.0
        return name, round(vram_mb / 1024.0, 1)
    except Exception:
        return None, 0.0


def detect_hardware(models_dir: Optional[Path] = None) -> HardwareProfile:
    target = models_dir or get_default_models_dir()
    probe = target
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    if not probe.exists():
        probe = Path.home()
    try:
        free_gb = round(shutil.disk_usage(probe).free / (1024 ** 3), 1)
    except Exception:
        free_gb = 0.0
    sys_name = platform.system().lower()
    arch = platform.machine().lower()
    if sys_name == "windows" and arch in ("amd64", "x86_64"):
        # An x64 PyInstaller build running on Windows 11 ARM64 reports AMD64 in platform.machine()
        # while exposing the true host CPU in PROCESSOR_ARCHITEW6432. Because llama-server.exe runs
        # out-of-process, selecting the native ARM64 engine gives 2-3x faster inference on ARM PCs/VMs.
        wow64_arch = os.environ.get("PROCESSOR_ARCHITEW6432", "").strip().lower()
        proc_ident = os.environ.get("PROCESSOR_IDENTIFIER", "").strip().lower()
        if wow64_arch in ("arm64", "aarch64") or "armv8" in proc_ident or "arm64" in proc_ident:
            arch = "arm64"
    is_apple_silicon = sys_name == "darwin" and arch in ("arm64", "aarch64")
    gpu_name, vram_gb = _detect_nvidia_gpu()
    return HardwareProfile(
        os_name=sys_name,
        arch=arch,
        total_ram_gb=_detect_total_ram_gb(),
        free_disk_gb=free_gb,
        is_apple_silicon=is_apple_silicon,
        nvidia_gpu_name=gpu_name,
        nvidia_vram_gb=vram_gb,
    )


def recommend_tier(hw: HardwareProfile, *, disk_headroom_gb: float = 4.0) -> RuntimeRecommendation:
    """Map hardware specs to one simple recommendation with zero technical jargon."""
    tier0, tier1, tier2 = MODEL_TIERS
    if hw.is_apple_silicon:
        backend = "metal"
    elif hw.nvidia_gpu_name and hw.nvidia_vram_gb >= 6.0:
        backend = "cuda"
    else:
        backend = "vulkan_or_cpu"

    can_tier2 = (
        (hw.is_apple_silicon and hw.total_ram_gb >= 24.0)
        or (backend == "cuda" and hw.nvidia_vram_gb >= 11.0 and hw.total_ram_gb >= 16.0)
    )
    if can_tier2 and hw.free_disk_gb >= tier2.approx_size_gb + disk_headroom_gb:
        return RuntimeRecommendation(
            hardware=hw,
            tier=tier2,
            gpu_backend=backend,
            n_gpu_layers=999,
            reason_plain_english=(
                f"Your computer ({hw.total_ram_gb:.0f} GB memory) is ready for the "
                f"Pro offline accounting assistant (~{tier2.approx_size_gb:.1f} GB one-time download)."
            ),
        )

    can_tier1 = (
        (hw.is_apple_silicon and hw.total_ram_gb >= 14.0)
        or (backend == "cuda" and hw.nvidia_vram_gb >= 7.0)
        or hw.total_ram_gb >= 24.0
    )
    if can_tier1 and hw.free_disk_gb >= tier1.approx_size_gb + disk_headroom_gb:
        return RuntimeRecommendation(
            hardware=hw,
            tier=tier1,
            gpu_backend=backend,
            n_gpu_layers=999 if backend in ("metal", "cuda") else 0,
            reason_plain_english=(
                f"Your computer ({hw.total_ram_gb:.0f} GB memory) is a great fit for the "
                f"standard offline accounting assistant (~{tier1.approx_size_gb:.1f} GB one-time download)."
            ),
        )

    why = (
        f"Free disk space is low ({hw.free_disk_gb:.1f} GB free). Using instant built-in exact math mode."
        if hw.free_disk_gb < tier1.approx_size_gb + disk_headroom_gb
        else f"Your computer ({hw.total_ram_gb:.0f} GB memory) will feel fastest using instant built-in exact math mode (no download needed)."
    )
    return RuntimeRecommendation(
        hardware=hw,
        tier=tier0,
        gpu_backend="none",
        n_gpu_layers=0,
        reason_plain_english=why,
    )


def list_installed_models(models_dir: Path) -> List[Dict[str, object]]:
    if not models_dir.exists():
        return []
    out: List[Dict[str, object]] = []
    for p in sorted(models_dir.glob("*.gguf")):
        if not p.is_file():
            continue
        out.append({
            "filename": p.name,
            "size_gb": round(p.stat().st_size / (1024 ** 3), 2),
            "path": str(p),
        })
    return out


def _sha256_file(path: Path, chunk_bytes: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(chunk_bytes)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _validate_https_download_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    allowed = host in _ALLOWED_DOWNLOAD_HOSTS or any(host.endswith(sfx) for sfx in _ALLOWED_DOWNLOAD_HOST_SUFFIXES)
    if parsed.scheme != "https" or not allowed:
        clean_display = f"{parsed.scheme}://{host}{parsed.path}" if host else url.split("?", 1)[0]
        raise ValueError(f"Blocked non-allowlisted model download URL: {clean_display}")


class _SafeDownloadRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        _validate_https_download_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_verified_ssl_context() -> ssl.SSLContext:
    """
    Build a verified TLS context that combines the OS trust store, system `/etc/ssl/cert.pem`
    (macOS/BSD/Linux), and optional bundled `certifi` Mozilla CA roots (frozen PyInstaller apps).
    """
    ctx = ssl.create_default_context()
    sys_pem = Path("/etc/ssl/cert.pem")
    if sys_pem.is_file():
        try:
            ctx.load_verify_locations(cafile=str(sys_pem))
        except ssl.SSLError:
            pass
    try:
        import certifi  # type: ignore[import-not-found]

        ca_path = certifi.where()
        if ca_path and Path(ca_path).is_file():
            ctx.load_verify_locations(cafile=ca_path)
    except Exception:
        pass
    return ctx


def _is_ssl_cert_verify_error(exc: BaseException) -> bool:
    if isinstance(exc, ssl.SSLCertVerificationError):
        return True
    if isinstance(exc, urllib.error.URLError):
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            return True
        if "CERTIFICATE_VERIFY_FAILED" in str(exc):
            return True
    return "CERTIFICATE_VERIFY_FAILED" in str(exc)


def _friendly_download_error(exc: BaseException) -> str:
    msg = str(exc).strip()
    low = msg.lower()
    if any(k in low for k in ("paused", "disk space", "sha-256", "allowlisted", "https", "opt-in", "requires")):
        return msg
    if _is_ssl_cert_verify_error(exc):
        return (
            "Secure HTTPS certificate check failed on this computer — please check your system clock "
            "or corporate firewall/proxy settings and try again."
        )
    if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError)) or "urlopen error" in low:
        return (
            "Could not reach the download server — please check your internet connection and click "
            "Download Suggested Bundle to resume where it left off."
        )
    return msg


def _find_os_curl_binary() -> Optional[str]:
    if os.name == "nt":
        sys_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
        win_curl = sys_root / "System32" / "curl.exe"
        if win_curl.is_file():
            return str(win_curl)
    for cand in ("/usr/bin/curl", shutil.which("curl") or ""):
        if cand and Path(cand).is_file():
            return cand
    return None


def _resolve_allowlisted_redirects_via_curl(curl_bin: str, start_url: str, clean_env: Dict[str, str]) -> str:
    """
    Resolve up to 8 HTTPS redirect hops using OS-native TLS (Windows Schannel / macOS SecureTransport),
    validating EVERY single hop against `_validate_https_download_url` before streaming any file payload.
    """
    cur_url = start_url
    _validate_https_download_url(cur_url)
    null_sink = "NUL" if os.name == "nt" else "/dev/null"
    for _ in range(8):
        hdr_proc = subprocess.run(
            [
                curl_bin,
                "-sS",
                "--proto", "=https",
                "--tlsv1.2",
                "--max-redirs", "0",
                "-D", "-",
                "-o", null_sink,
                "-r", "0-0",
                "-A", "LocalCPA-Desktop/0.6",
                cur_url,
            ],
            env=clean_env,
            capture_output=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if hdr_proc.returncode != 0:
            err_txt = hdr_proc.stderr.decode("utf-8", errors="replace").strip()
            raise urllib.error.URLError(err_txt or f"curl TLS handshake failed (code {hdr_proc.returncode})")
        raw_hdrs = hdr_proc.stdout.decode("iso-8859-1", errors="replace").splitlines()
        status_code = 200
        location: Optional[str] = None
        for ln in raw_hdrs:
            s = ln.strip()
            if s.upper().startswith("HTTP/"):
                parts = s.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    status_code = int(parts[1])
            elif s.lower().startswith("location:"):
                location = s.split(":", 1)[1].strip()
        if status_code in (301, 302, 303, 307, 308) and location:
            next_url = urllib.parse.urljoin(cur_url, location)
            _validate_https_download_url(next_url)
            cur_url = next_url
            continue
        return cur_url
    raise ValueError("Too many download redirects (> 8 hops).")


def _download_via_os_curl_resumable(
    url: str,
    part_path: Path,
    size_bytes: int,
    *,
    progress_cb: Optional[Callable[[int, int], None]],
    cancel_event: Optional[threading.Event],
) -> None:
    """
    Fallback resumable HTTPS downloader using the OS-native `curl` binary (Windows Schannel /
    macOS Keychain) when Python's bundled OpenSSL lacks lazy OS intermediate/root CAs.
    Never disables TLS verification and validates every redirect hop against the allowlist.
    """
    curl_bin = _find_os_curl_binary()
    if not curl_bin:
        raise RuntimeError("System curl executable unavailable for OS-native TLS download fallback.")

    clean_env = os.environ.copy()
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        clean_env.pop(k, None)

    final_url = _resolve_allowlisted_redirects_via_curl(curl_bin, url, clean_env)

    for attempt in range(2):
        existing = part_path.stat().st_size if part_path.exists() else 0
        cmd = [
            curl_bin,
            "-f",
            "-sS",
            "--proto", "=https",
            "--tlsv1.2",
            "--max-redirs", "0",
            "-A", "LocalCPA-Desktop/0.6",
        ]
        if existing > 0:
            cmd.extend(["-C", str(existing)])
        cmd.extend(["-o", str(part_path), final_url])

        proc = subprocess.Popen(
            cmd,
            env=clean_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    raise RuntimeError("Download paused — click Download Suggested Bundle anytime to resume.")
                if progress_cb and part_path.exists():
                    cur_sz = part_path.stat().st_size
                    progress_cb(cur_sz, max(size_bytes, cur_sz))
                time.sleep(0.25)
            _, stderr_bytes = proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()

        if proc.returncode == 0:
            if progress_cb and part_path.exists():
                cur_sz = part_path.stat().st_size
                progress_cb(cur_sz, max(size_bytes, cur_sz))
            return
        # curl exit 33 = HTTP Range error (e.g. stale .part); wipe and retry from 0 once
        if proc.returncode == 33 and attempt == 0 and part_path.exists():
            part_path.unlink(missing_ok=True)
            continue
        err_msg = (stderr_bytes or b"").decode("utf-8", errors="replace").strip()
        raise urllib.error.URLError(err_msg or f"Download failed (curl exit {proc.returncode})")


def _download_verified_file_resumable(
    url: str,
    dest_dir: Path,
    filename: str,
    expected_sha256: str,
    size_bytes: int,
    *,
    consent_download: bool,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: int = 60,
    allow_insecure_override: bool = False,
) -> Path:
    if not consent_download:
        raise PermissionError("Offline AI download requires explicit user opt-in (consent_download=True).")
    if not expected_sha256:
        raise ValueError(f"Refusing to download '{filename}' without a pinned SHA-256 digest.")

    if not allow_insecure_override:
        _validate_https_download_url(url)

    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    final_path = dest_dir / safe_name
    part_path = dest_dir / f"{safe_name}.part"

    if final_path.exists():
        if _sha256_file(final_path).lower() == expected_sha256.lower():
            if progress_cb:
                sz = final_path.stat().st_size
                progress_cb(sz, sz)
            return final_path
        final_path.unlink()

    existing = part_path.stat().st_size if part_path.exists() else 0
    if size_bytes > 0 and existing == size_bytes and _sha256_file(part_path).lower() == expected_sha256.lower():
        os.replace(part_path, final_path)
        try:
            os.chmod(final_path, 0o600)
        except OSError:
            pass
        if progress_cb:
            progress_cb(size_bytes, size_bytes)
        return final_path

    # Check free disk space for remaining bytes (+256 MB safety cushion when downloading large models)
    needed_bytes = max(0, size_bytes - existing)
    cushion = 256 * 1024 * 1024 if size_bytes > 100 * 1024 * 1024 else 32 * 1024 * 1024
    try:
        free_bytes = shutil.disk_usage(dest_dir).free
        if needed_bytes > 0 and free_bytes < needed_bytes + cushion:
            raise RuntimeError(
                f"Not enough free disk space ({free_bytes / (1024 ** 3):.1f} GB free; "
                f"need {(needed_bytes + cushion) / (1024 ** 3):.1f} GB)."
            )
    except OSError:
        pass

    headers = {"User-Agent": "LocalCPA-Desktop/0.6"}
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"

    req = urllib.request.Request(url, headers=headers)
    handlers: List[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({})]
    if not allow_insecure_override:
        handlers.append(urllib.request.HTTPSHandler(context=_build_verified_ssl_context()))
        handlers.append(_SafeDownloadRedirectHandler())
    opener = urllib.request.build_opener(*handlers)

    used_os_curl = False
    resp_ctx = None
    try:
        resp_ctx = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as http_err:
        if http_err.code == 416 and part_path.exists():
            # Range Not Satisfiable: wipe stale .part and retry cleanly from byte 0
            part_path.unlink(missing_ok=True)
            req_fresh = urllib.request.Request(url, headers={"User-Agent": "LocalCPA-Desktop/0.6"})
            resp_ctx = opener.open(req_fresh, timeout=timeout)
            existing = 0
        else:
            raise
    except Exception as open_exc:
        if not allow_insecure_override and _is_ssl_cert_verify_error(open_exc) and _find_os_curl_binary():
            _download_via_os_curl_resumable(
                url,
                part_path,
                size_bytes,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
            )
            used_os_curl = True
        else:
            raise

    if not used_os_curl and resp_ctx is not None:
        with resp_ctx as resp:
            status = getattr(resp, "status", 200)
            if existing > 0 and status == 206:
                mode = "ab"
                done = existing
            else:
                mode = "wb"
                done = 0
            cl = int(resp.headers.get("Content-Length") or "0")
            total = max(size_bytes, done + cl) if (cl > 0 or size_bytes > 0) else 0
            with part_path.open(mode) as out:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("Download paused — click Turn On again anytime to resume where it left off.")
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if progress_cb:
                        progress_cb(done, total)

    actual = _sha256_file(part_path).lower()
    if actual != expected_sha256.lower():
        part_path.unlink(missing_ok=True)
        raise ValueError(f"Download verification failed (SHA-256 mismatch for {safe_name}).")

    os.replace(part_path, final_path)
    try:
        os.chmod(final_path, 0o600)
    except OSError:
        pass
    return final_path


def download_model_resumable(
    spec: ModelTierSpec,
    dest_dir: Path,
    *,
    consent_download: bool = False,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: int = 60,
    url_override: Optional[str] = None,
) -> Path:
    """Download a pinned GGUF with Range resume + SHA-256 verification + atomic rename."""
    if not consent_download:
        raise PermissionError("Offline AI download requires explicit user opt-in (consent_download=True).")
    if not spec.filename:
        raise ValueError("Built-in exact math mode requires no model download.")
    url = url_override or spec.download_url
    return _download_verified_file_resumable(
        url,
        dest_dir,
        spec.filename,
        spec.expected_sha256,
        spec.size_bytes,
        consent_download=consent_download,
        progress_cb=progress_cb,
        cancel_event=cancel_event,
        timeout=timeout,
        allow_insecure_override=(url_override is not None),
    )


def _is_needed_llama_runtime_file(base_name: str) -> bool:
    low = base_name.lower()
    if low in ("llama-server", "llama-server.exe") or low.startswith("license"):
        return True
    if low.endswith((".dylib", ".dll", ".so", ".metal")) or ".dylib." in low or ".so." in low:
        return True
    return False


def _extract_llama_engine_archive(archive_path: Path, archive_kind: str, target_dir: Path) -> Path:
    """
    Safely unpack only `llama-server` and its required shared libraries / Metal shaders / LICENSE
    into an atomic staging directory, rejecting path traversal, device entries, and external symlinks.
    """
    parent = target_dir.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = parent / f".llama-staging-{os.getpid()}-{int(time.time() * 1000)}"
    backup = parent / f".llama-prev-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(backup, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)

    try:
        if archive_kind == "tar.gz":
            with tarfile.open(archive_path, "r:gz") as tf:
                for m in tf.getmembers():
                    if m.isdir():
                        continue
                    raw_parts = Path(m.name).parts
                    if any(p in ("..", "") or p.startswith("/") or "\\" in p for p in raw_parts):
                        raise ValueError(f"Unsafe archive entry path in engine bundle: {m.name}")
                    base = Path(m.name).name
                    if not _is_needed_llama_runtime_file(base):
                        continue
                    dst = staging / base
                    if dst.exists() or dst.is_symlink():
                        dst.unlink()
                    if m.issym():
                        lnk = m.linkname
                        if not lnk or "/" in lnk or "\\" in lnk or lnk in (".", ".."):
                            raise ValueError(f"Unsafe symlink target in engine bundle: {lnk}")
                        os.symlink(lnk, dst)
                    elif m.isfile():
                        fobj = tf.extractfile(m)
                        if fobj is None:
                            continue
                        dst.write_bytes(fobj.read())
                        mode = 0o700 if base in ("llama-server", "llama-server.exe") else 0o700
                        try:
                            os.chmod(dst, mode)
                        except OSError:
                            pass
                    else:
                        raise ValueError(f"Unsupported archive entry type in engine bundle: {m.name}")
        elif archive_kind == "zip":
            with zipfile.ZipFile(archive_path, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    norm_name = info.filename.replace("\\", "/")
                    raw_parts = [p for p in norm_name.split("/") if p]
                    if any(p == ".." for p in raw_parts):
                        raise ValueError(f"Unsafe zip entry path in engine bundle: {info.filename}")
                    base = raw_parts[-1] if raw_parts else ""
                    if not base or not _is_needed_llama_runtime_file(base):
                        continue
                    dst = staging / base
                    with zf.open(info, "r") as src_f, dst.open("wb") as out_f:
                        shutil.copyfileobj(src_f, out_f)
                    try:
                        os.chmod(dst, 0o700)
                    except OSError:
                        pass
        else:
            raise ValueError(f"Unsupported archive_kind: {archive_kind}")

        bin_name = "llama-server.exe" if os.name == "nt" else "llama-server"
        staged_bin = staging / bin_name
        if not staged_bin.is_file():
            raise RuntimeError(f"Engine bundle did not contain {bin_name}.")

        if target_dir.exists():
            os.replace(target_dir, backup)
        try:
            os.replace(staging, target_dir)
        except Exception:
            if backup.exists() and not target_dir.exists():
                os.replace(backup, target_dir)
            raise
        finally:
            shutil.rmtree(backup, ignore_errors=True)
        return target_dir / bin_name
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def install_llama_engine_resumable(
    spec: EngineArtifactSpec,
    runtime_dir: Path,
    *,
    consent_download: bool = False,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: int = 60,
    url_override: Optional[str] = None,
) -> Path:
    """Download, verify SHA-256, and atomically unpack `llama-server` into `<runtime_dir>/llama/`."""
    dl_dir = runtime_dir / "_downloads"
    archive_path = _download_verified_file_resumable(
        url_override or spec.url,
        dl_dir,
        spec.filename,
        spec.expected_sha256,
        spec.size_bytes,
        consent_download=consent_download,
        progress_cb=progress_cb,
        cancel_event=cancel_event,
        timeout=timeout,
        allow_insecure_override=(url_override is not None),
    )
    try:
        out_bin = _extract_llama_engine_archive(archive_path, spec.archive_kind, runtime_dir / "llama")
        (runtime_dir / "llama" / "engine_receipt.json").write_text(
            json.dumps(
                {
                    "engine_id": spec.engine_id,
                    "sha256": spec.expected_sha256,
                    "license_spdx": spec.license_spdx,
                    "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return out_bin
    finally:
        archive_path.unlink(missing_ok=True)


def find_free_loopback_port(preferred: int = DEFAULT_MANAGED_PORT) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                s.bind((DEFAULT_BIND_HOST, port))
                return int(s.getsockname()[1])
            except OSError:
                continue
    raise RuntimeError("No free loopback port available on 127.0.0.1.")


def build_llama_server_command(
    binary_path: Path,
    model_path: Path,
    *,
    alias: str,
    port: int,
    ctx_size: int,
    parallel_slots: int,
    n_gpu_layers: int,
    flash_attn: bool = True,
    reasoning_format: Optional[str] = DEFAULT_REASONING_FORMAT,
    reasoning_budget: Optional[int] = DEFAULT_REASONING_BUDGET,
) -> List[str]:
    """Strictly loopback-only llama-server argv (zero network exposure)."""
    cmd = [
        str(binary_path),
        "--model", str(model_path),
        "--alias", alias,
        "--host", DEFAULT_BIND_HOST,
        "--port", str(int(port)),
        "--ctx-size", str(int(ctx_size)),
        "--parallel", str(max(1, int(parallel_slots))),
        "--n-gpu-layers", str(int(n_gpu_layers)),
        "--jinja",
        "--no-webui",
    ]
    if flash_attn:
        cmd.extend(["--flash-attn", "on"])
    if reasoning_format:
        cmd.extend(["--reasoning-format", str(reasoning_format)])
    if reasoning_budget is not None:
        cmd.extend(["--reasoning-budget", str(int(reasoning_budget))])
    return cmd


class LocalAIRuntimeManager:
    """Thread-safe controller owning one-click engine + model download and loopback `llama-server`."""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.models_dir = get_default_models_dir(self.data_dir)
        self.runtime_dir = get_default_runtime_dir(self.data_dir)
        self._lock = threading.Lock()
        self._state: str = "idle"  # idle | downloading | starting | running | error | stopped
        self._message: str = ""
        self._bytes_done: int = 0
        self._bytes_total: int = 0
        self._active_tier_id: str = ""
        self._active_model_name: str = ""
        self._port: int = 0
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._worker: Optional[threading.Thread] = None
        self._cancel = threading.Event()
        atexit.register(self.stop)

    def _health_check(self, port: int, timeout: float = 1.0) -> bool:
        if port <= 0:
            return False
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"http://{DEFAULT_BIND_HOST}:{port}/health", timeout=timeout) as resp:
                return getattr(resp, "status", 0) == 200
        except Exception:
            return False

    def get_status(self) -> Dict[str, object]:
        hw = detect_hardware(self.models_dir)
        rec = recommend_tier(hw)
        bin_path = find_llama_server_binary(self.data_dir)
        eng_spec = select_engine_artifact(hw)
        installed = list_installed_models(self.models_dir)
        with self._lock:
            running_alive = self._proc is not None and self._proc.poll() is None
            if self._state == "running" and not running_alive:
                self._state = "stopped"
                self._message = "Offline AI stopped."
            total = self._bytes_total
            done = self._bytes_done
            pct = round(100.0 * done / total, 1) if total > 0 else 0.0
            state = self._state
            msg = self._message
            base_url = f"http://{DEFAULT_BIND_HOST}:{self._port}/v1" if (state == "running" and self._port > 0) else ""
            active_model = self._active_model_name
        return {
            "state": state,
            "message": msg,
            "bytes_done": done,
            "bytes_total": total,
            "percent": pct,
            "base_url": base_url,
            "active_model": active_model,
            "engine_installed": bin_path is not None,
            "engine_path": str(bin_path) if bin_path else None,
            "engine_auto_install_available": bool(bin_path is not None or eng_spec is not None),
            "engine_download_mb": eng_spec.approx_size_mb if (bin_path is None and eng_spec is not None) else 0.0,
            "models_dir": str(self.models_dir),
            "installed_models": installed,
            "hardware": asdict(hw),
            "recommended_tier": {
                **asdict(rec.tier),
                "approx_size_gb": rec.tier.approx_size_gb,
                "already_downloaded": any(m["filename"] == rec.tier.filename for m in installed),
                "download_ready": bool(rec.tier.expected_sha256 and rec.tier.filename),
            },
            "gpu_backend": rec.gpu_backend,
            "reason_plain_english": rec.reason_plain_english,
            "tiers": [
                {
                    **asdict(t),
                    "approx_size_gb": t.approx_size_gb,
                    "already_downloaded": bool(t.filename and any(m["filename"] == t.filename for m in installed)),
                }
                for t in MODEL_TIERS
            ],
        }

    def enable_async(
        self,
        *,
        tier_id: Optional[str] = None,
        custom_filename: Optional[str] = None,
        install_engine_only: bool = False,
        consent_download: bool = False,
    ) -> Dict[str, object]:
        hw = detect_hardware(self.models_dir)
        rec = recommend_tier(hw)
        bin_path = find_llama_server_binary(self.data_dir)
        eng_spec = select_engine_artifact(hw)
        needs_engine = bin_path is None

        if install_engine_only:
            if not needs_engine:
                return {"ok": True, "state": self._state, "message": "Built-in offline AI engine is already installed."}
            if eng_spec is None:
                raise RuntimeError(f"No prebuilt engine package is available for {hw.os_name}/{hw.arch}.")
            if not consent_download:
                raise PermissionError("Installing the offline AI engine requires checking the one-time download box first.")
            with self._lock:
                if self._state in ("downloading", "starting"):
                    return {"ok": True, "state": self._state, "message": self._message}
                self._cancel.clear()
                self._state = "downloading"
                self._message = f"Installing offline AI engine (~{eng_spec.approx_size_mb:.0f} MB)..."
                self._bytes_done = 0
                self._bytes_total = eng_spec.size_bytes
                t = threading.Thread(
                    target=self._run_engine_only_worker,
                    args=(eng_spec, consent_download),
                    daemon=True,
                )
                self._worker = t
                t.start()
            return {"ok": True, "state": self._state, "message": self._message}

        custom_path: Optional[Path] = None
        chosen: ModelTierSpec = rec.tier
        if custom_filename:
            safe_custom = Path(custom_filename).name
            if not safe_custom.lower().endswith(".gguf"):
                raise ValueError("Custom offline model file must end with .gguf")
            candidate = self.models_dir / safe_custom
            if not candidate.is_file():
                raise FileNotFoundError(f"Model file '{safe_custom}' was not found in {self.models_dir}")
            custom_path = candidate
            chosen = ModelTierSpec(
                tier_id=f"custom:{safe_custom}",
                display_name=safe_custom,
                plain_english_label="Local GGUF model in your LocalCPA models folder",
                repo_id="",
                filename=safe_custom,
                size_bytes=candidate.stat().st_size,
                min_ram_gb=8,
                min_vram_gb=0,
                ctx_size=16384,
                parallel_slots=2,
                expected_sha256="",
            )
        else:
            if tier_id:
                match = next((t for t in MODEL_TIERS if t.tier_id == tier_id), None)
                if match is None:
                    raise ValueError(f"Unknown offline AI tier: {tier_id}")
                chosen = match
            if chosen.tier_id == "tier0_deterministic":
                return {
                    "ok": True,
                    "state": "idle",
                    "message": "Built-in exact math mode is already active — no download needed.",
                }

        target_file = custom_path if custom_path is not None else (self.models_dir / Path(chosen.filename).name)
        needs_model_download = not target_file.is_file()
        if (needs_model_download or needs_engine) and not consent_download:
            dl_gb = chosen.approx_size_gb if needs_model_download else round((eng_spec.size_bytes if eng_spec else 0) / (1024 ** 3), 2)
            raise PermissionError(
                f"Downloading {chosen.display_name} (~{max(0.02, dl_gb):.1f} GB) requires checking the one-time download box first."
            )

        n_gpu_layers = 999 if (hw.is_apple_silicon or (hw.nvidia_gpu_name and hw.nvidia_vram_gb >= 6.0)) else 0
        total_dl_bytes = (eng_spec.size_bytes if (needs_engine and eng_spec) else 0) + (chosen.size_bytes if needs_model_download else 0)

        with self._lock:
            if self._state in ("downloading", "starting"):
                return {"ok": True, "state": self._state, "message": self._message}
            if (
                self._state == "running"
                and self._proc is not None
                and self._proc.poll() is None
                and self._active_tier_id == chosen.tier_id
            ):
                return {
                    "ok": True,
                    "state": "running",
                    "base_url": f"http://{DEFAULT_BIND_HOST}:{self._port}/v1",
                    "message": "Private Offline AI is already running.",
                }
            self._cancel.clear()
            self._state = "downloading" if (needs_engine or needs_model_download) else "starting"
            self._message = (
                f"Preparing one-time offline AI setup (~{total_dl_bytes / (1024 ** 3):.2f} GB)..."
                if (needs_engine or needs_model_download)
                else f"Starting {chosen.display_name} locally on 127.0.0.1..."
            )
            self._bytes_done = 0
            self._bytes_total = max(1, total_dl_bytes)
            self._active_tier_id = chosen.tier_id
            self._active_model_name = chosen.display_name
            t = threading.Thread(
                target=self._run_enable_worker,
                args=(chosen, custom_path, eng_spec, n_gpu_layers, consent_download),
                daemon=True,
            )
            self._worker = t
            t.start()
        return {"ok": True, "state": self._state, "message": self._message}

    def _run_engine_only_worker(self, eng_spec: EngineArtifactSpec, consent_download: bool) -> None:
        try:
            def _on_eng_prog(done: int, total: int) -> None:
                with self._lock:
                    self._bytes_done = done
                    self._bytes_total = total
                    pct = (100.0 * done / total) if total > 0 else 0.0
                    self._message = f"Installing offline AI engine: {done / (1024 ** 2):.1f} / {total / (1024 ** 2):.1f} MB ({pct:.0f}%)"

            out_bin = install_llama_engine_resumable(
                eng_spec,
                self.runtime_dir,
                consent_download=consent_download,
                progress_cb=_on_eng_prog,
                cancel_event=self._cancel,
            )
            with self._lock:
                self._state = "idle"
                self._bytes_done = eng_spec.size_bytes
                self._bytes_total = eng_spec.size_bytes
                self._message = f"Offline AI engine installed and verified ({out_bin.name})."
        except Exception as exc:
            friendly = _friendly_download_error(exc)
            with self._lock:
                self._state = "stopped" if "paused" in friendly.lower() else "error"
                self._message = friendly

    def _run_enable_worker(
        self,
        spec: ModelTierSpec,
        custom_path: Optional[Path],
        eng_spec: Optional[EngineArtifactSpec],
        n_gpu_layers: int,
        consent_download: bool,
    ) -> None:
        try:
            bin_path = find_llama_server_binary(self.data_dir)
            eng_offset = 0
            model_exists = (
                custom_path is not None
                or (
                    (self.models_dir / Path(spec.filename).name).is_file()
                    and _sha256_file(self.models_dir / Path(spec.filename).name).lower() == spec.expected_sha256.lower()
                )
            )
            planned_model_bytes = 0 if model_exists else spec.size_bytes

            if bin_path is None and eng_spec is not None:
                eng_offset = eng_spec.size_bytes

                def _on_eng(done: int, total: int) -> None:
                    comb_tot = max(1, total + planned_model_bytes)
                    with self._lock:
                        self._bytes_done = done
                        self._bytes_total = comb_tot
                        pct = 100.0 * done / comb_tot
                        self._message = (
                            f"Step 1/2 — Installing private AI engine: "
                            f"{done / (1024 ** 2):.1f} / {total / (1024 ** 2):.1f} MB ({pct:.0f}%)"
                        )

                bin_path = install_llama_engine_resumable(
                    eng_spec,
                    self.runtime_dir,
                    consent_download=consent_download,
                    progress_cb=_on_eng,
                    cancel_event=self._cancel,
                )

            if custom_path is not None:
                model_path = custom_path
            else:
                existing_model = self.models_dir / Path(spec.filename).name
                if existing_model.is_file() and _sha256_file(existing_model).lower() == spec.expected_sha256.lower():
                    model_path = existing_model
                else:
                    def _on_mod(done: int, total: int) -> None:
                        comb_done = eng_offset + done
                        comb_tot = max(1, eng_offset + total)
                        with self._lock:
                            self._bytes_done = comb_done
                            self._bytes_total = comb_tot
                            pct = 100.0 * comb_done / comb_tot
                            step_lbl = "Step 2/2 — " if eng_offset > 0 else ""
                            self._message = (
                                f"{step_lbl}Downloading {spec.display_name}: "
                                f"{done / (1024 ** 3):.2f} / {total / (1024 ** 3):.2f} GB ({pct:.0f}%)"
                            )

                    model_path = download_model_resumable(
                        spec,
                        self.models_dir,
                        consent_download=consent_download,
                        progress_cb=_on_mod,
                        cancel_event=self._cancel,
                    )

            if bin_path is None:
                bin_path = find_llama_server_binary(self.data_dir)
            if bin_path is None:
                with self._lock:
                    self._state = "stopped"
                    self._message = (
                        f"Model verified and saved to {model_path}. Install `llama-server` on this platform "
                        "to launch it directly — built-in exact math remains ready right now."
                    )
                return

            self.stop(keep_state=True)
            with self._lock:
                self._state = "starting"
                self._message = f"Starting {spec.display_name} privately on your computer..."
            port = find_free_loopback_port(DEFAULT_MANAGED_PORT)
            cmd = build_llama_server_command(
                bin_path,
                model_path,
                alias=spec.short_alias or "localcpa",
                port=port,
                ctx_size=spec.ctx_size,
                parallel_slots=spec.parallel_slots,
                n_gpu_layers=n_gpu_layers,
                reasoning_format=spec.reasoning_format,
                reasoning_budget=spec.reasoning_budget,
            )
            env = os.environ.copy()
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
                env.pop(k, None)
            env["NO_PROXY"] = "127.0.0.1,localhost"
            proc = subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            with self._lock:
                self._proc = proc
                self._port = port

            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"Offline AI engine exited early (code {proc.returncode}).")
                if self._health_check(port):
                    with self._lock:
                        self._state = "running"
                        self._message = f"Private Offline AI is ON ({spec.display_name} · Zero uploads)."
                    return
                time.sleep(0.35)
            raise TimeoutError("Offline AI engine took too long to finish loading.")
        except Exception as exc:
            friendly = _friendly_download_error(exc)
            with self._lock:
                self._state = "stopped" if "paused" in friendly.lower() else "error"
                self._message = friendly

    def cancel_download(self) -> Dict[str, object]:
        """Pause/cancel an active download while preserving `.part` bytes for instant resume."""
        self._cancel.set()
        with self._lock:
            if self._state == "downloading":
                self._state = "stopped"
                self._message = "Download paused — click Turn On again anytime to resume where it left off."
            return {"ok": True, "state": self._state, "message": self._message}

    def stop(self, *, keep_state: bool = False) -> Dict[str, object]:
        self._cancel.set()
        with self._lock:
            proc = self._proc
            self._proc = None
            self._port = 0
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        if not keep_state:
            with self._lock:
                self._state = "stopped"
                self._message = "Private Offline AI is stopped. Built-in exact math remains active."
        return {"ok": True, "state": self._state}
