"""
LocalCPA Optional One-Click Offline Voice Notes Runtime (Pure Python Stdlib + MIT `transcribe.cpp`).

Gives CPAs and small-business users a 1-click, 100% offline "Speak a Note / Transcribe Voice Memo"
add-on inspired by Tacita (`tacita-desktop`), while honoring every LocalCPA architectural invariant:
  1. Zero third-party Python dependencies (pure stdlib `wave`, `array`, `struct`, `urllib.request`,
     `tarfile`, `zipfile`, `subprocess`).
  2. Strictly optional / opt-in (`consent_download=True` required; zero network calls on startup).
  3. Default voice model (`Cohere Transcribe 2 Nano`, ~319 MiB, 1.59% WER) is 100% `Apache-2.0`;
     optional secondary choice (`Parakeet Unified English 0.6B`, ~455 MiB) carries an explicit
     `NVIDIA Open Model License` badge and verbatim `NOTICE.txt`.
  4. Crash-isolated & zero-idle-RAM: audio is decoded in a short-lived `voice-worker` child process
     (`CREATE_NO_WINDOW` on Windows, UTF-8 stdout), `0600` temp audio is wiped in `finally:` even
     on failure, and transcripts return strictly as editable drafts (never auto-posted).
"""
from __future__ import annotations

import array
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import wave
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .local_llm_runtime import (
    EngineArtifactSpec,
    HardwareProfile,
    _download_verified_file_resumable,
    _friendly_download_error,
    _sha256_file,
    detect_hardware,
    get_default_models_dir,
    get_default_runtime_dir,
)


TARGET_SAMPLE_RATE = 16000
MAX_AUDIO_SECONDS = 90.0
MAX_WAV_BYTES = 10 * 1024 * 1024  # 10 MiB hard cap (~5 min at 16 kHz PCM16)

NVIDIA_OPEN_MODEL_NOTICE = (
    "Parakeet Unified English 0.6B (GGUF quantized derivative)\n"
    "Licensed by NVIDIA Corporation under the NVIDIA Open Model License.\n"
    "License URL: https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/\n"
)


@dataclass(frozen=True)
class VoiceModelSpec:
    voice_id: str
    display_name: str
    plain_english_label: str
    repo_id: str
    filename: str
    size_bytes: int
    expected_sha256: str
    license_spdx: str
    requires_nvidia_notice: bool = False

    @property
    def approx_size_mb(self) -> float:
        return round(self.size_bytes / (1024 ** 2), 1) if self.size_bytes > 0 else 0.0

    @property
    def download_url(self) -> str:
        return f"https://huggingface.co/{self.repo_id}/resolve/main/{self.filename}"


VOICE_TIERS: Tuple[VoiceModelSpec, ...] = (
    VoiceModelSpec(
        voice_id="voice_cohere_nano_apache",
        display_name="Offline Voice Notes (Standard · Apache-2.0)",
        plain_english_label="Fast, accurate English dictation (~322 MB one-time download · Works on 8 GB+ Macs & Windows PCs · Zero uploads)",
        repo_id="handy-computer/cohere-transcribe-2.0-nano-gguf",
        filename="cohere-transcribe-2.0-nano-Q4_K_M.gguf",
        size_bytes=334728224,
        expected_sha256="96685bb54510d43e6cd7c729d02931a232466721cc4de3cec5d5d4f3438bcf81",
        license_spdx="Apache-2.0",
        requires_nvidia_notice=False,
    ),
    VoiceModelSpec(
        voice_id="voice_parakeet_unified_nvidia",
        display_name="Parakeet Unified English 0.6B (Optional · NVIDIA License)",
        plain_english_label="NVIDIA Parakeet 0.6B English speech model (~458 MB one-time download · NVIDIA Open Model License)",
        repo_id="handy-computer/parakeet-unified-en-0.6b-gguf",
        filename="parakeet-unified-en-0.6b-Q4_K_M.gguf",
        size_bytes=477274496,
        expected_sha256="a8bf3de2b393bd14ead5a858c3748d5e3b07a20fdeabdd3b498fba4f463fa929",
        license_spdx="NVIDIA Open Model License",
        requires_nvidia_notice=True,
    ),
)

# Pure-Python stdlib ctypes ABI binding for MIT `handy-computer/transcribe.cpp v0.6.0` (52 KiB, zero dependencies).
PINNED_TRANSCRIBE_PY_WHEEL = EngineArtifactSpec(
    engine_id="transcribe_py_060",
    display_name="transcribe.cpp Python ctypes ABI (v0.6.0)",
    url="https://github.com/handy-computer/transcribe.cpp/releases/download/v0.6.0/transcribe_cpp-0.6.0-py3-none-any.whl",
    filename="transcribe_cpp-0.6.0-py3-none-any.whl",
    size_bytes=53215,
    expected_sha256="ff3d52a1ae704163a5340ff19c92842b8a9906ca44e1d87e4c5c2178b596d85f",
    archive_kind="zip",
    license_spdx="MIT",
)

# Official MIT native `handy-computer/transcribe.cpp v0.6.0` shared libraries.
PINNED_TRANSCRIBE_ENGINES: Dict[str, EngineArtifactSpec] = {
    "macos_arm64_metal": EngineArtifactSpec(
        engine_id="tcpp_macos_arm64_metal",
        display_name="Offline Speech Engine (macOS Apple Silicon · Metal)",
        url="https://github.com/handy-computer/transcribe.cpp/releases/download/v0.6.0/transcribe-native-0.6.0-macos-arm64-metal.tar.gz",
        filename="transcribe-native-0.6.0-macos-arm64-metal.tar.gz",
        size_bytes=2823711,
        expected_sha256="fd0449374270bf29e38669dbb503d9ab646b0ee6f04a6fff208f2e76c41bde2a",
        archive_kind="tar.gz",
    ),
    "macos_x64_cpu": EngineArtifactSpec(
        engine_id="tcpp_macos_x64_cpu",
        display_name="Offline Speech Engine (macOS Intel · CPU)",
        url="https://github.com/handy-computer/transcribe.cpp/releases/download/v0.6.0/transcribe-native-0.6.0-macos-x86_64-cpu.tar.gz",
        filename="transcribe-native-0.6.0-macos-x86_64-cpu.tar.gz",
        size_bytes=1913238,
        expected_sha256="0b5382a82b973c6d2bed58a6fb309af0eb863fc3296a220d5f548dc2c7c3967f",
        archive_kind="tar.gz",
    ),
    "windows_x64_cpu_vulkan": EngineArtifactSpec(
        engine_id="tcpp_windows_x64_cpu_vulkan",
        display_name="Offline Speech Engine (Windows x64 · CPU & Vulkan)",
        url="https://github.com/handy-computer/transcribe.cpp/releases/download/v0.6.0/transcribe-native-0.6.0-windows-x86_64-cpu-vulkan.tar.gz",
        filename="transcribe-native-0.6.0-windows-x86_64-cpu-vulkan.tar.gz",
        size_bytes=18044508,
        expected_sha256="d30604227513b5b6545544940806379b5d4e2349efd47265d4db6611cdab453f",
        archive_kind="tar.gz",
    ),
    "linux_x64_cpu_vulkan": EngineArtifactSpec(
        engine_id="tcpp_linux_x64_cpu_vulkan",
        display_name="Offline Speech Engine (Linux x64 · CPU & Vulkan)",
        url="https://github.com/handy-computer/transcribe.cpp/releases/download/v0.6.0/transcribe-native-0.6.0-linux-x86_64-cpu-vulkan.tar.gz",
        filename="transcribe-native-0.6.0-linux-x86_64-cpu-vulkan.tar.gz",
        size_bytes=22614272,
        expected_sha256="6c5825c73f98f7413c66450fabb31e9c3213434f9491356aa78e09ea8964da6d",
        archive_kind="tar.gz",
    ),
    "linux_arm64_cpu_vulkan": EngineArtifactSpec(
        engine_id="tcpp_linux_arm64_cpu_vulkan",
        display_name="Offline Speech Engine (Linux ARM64 · CPU & Vulkan)",
        url="https://github.com/handy-computer/transcribe.cpp/releases/download/v0.6.0/transcribe-native-0.6.0-linux-aarch64-cpu-vulkan.tar.gz",
        filename="transcribe-native-0.6.0-linux-aarch64-cpu-vulkan.tar.gz",
        size_bytes=18271700,
        expected_sha256="22f68478b923c78cb3a9bd2e7a014dc3f978397db81cffc379d47c53299184f4",
        archive_kind="tar.gz",
    ),
}


def select_voice_engine_artifact(hw: HardwareProfile) -> Optional[EngineArtifactSpec]:
    os_n = hw.os_name.lower()
    arch = hw.arch.lower()
    if os_n == "darwin":
        if arch in ("arm64", "aarch64"):
            return PINNED_TRANSCRIBE_ENGINES["macos_arm64_metal"]
        if arch in ("x86_64", "amd64"):
            return PINNED_TRANSCRIBE_ENGINES["macos_x64_cpu"]
    if os_n == "windows":
        # `transcribe.dll` is loaded in-process via `ctypes.CDLL` inside `voice-worker`, so match
        # the running Python interpreter ABI (`AMD64` in win64 builds, even on Windows 11 ARM64).
        py_ver_low = sys.version.lower()
        if "amd64" in py_ver_low or ("arm64" not in py_ver_low and arch in ("amd64", "x86_64")):
            return PINNED_TRANSCRIBE_ENGINES["windows_x64_cpu_vulkan"]
    if os_n == "linux":
        if arch in ("arm64", "aarch64"):
            return PINNED_TRANSCRIBE_ENGINES["linux_arm64_cpu_vulkan"]
        if arch in ("amd64", "x86_64"):
            return PINNED_TRANSCRIBE_ENGINES["linux_x64_cpu_vulkan"]
    return None


def _voice_lib_filename() -> str:
    if sys.platform == "darwin":
        return "libtranscribe.dylib"
    if os.name == "nt":
        return "transcribe.dll"
    return "libtranscribe.so"


def find_voice_engine_paths(data_dir: Optional[Path] = None) -> Optional[Tuple[Path, Path]]:
    """Return `(py_binding_dir, native_lib_path)` if `transcribe.cpp` runtime is installed."""
    rt = get_default_runtime_dir(data_dir) / "voice"
    py_dir = rt / "py"
    nat_dir = rt / "native"
    if not (py_dir / "transcribe_cpp" / "__init__.py").is_file() or not nat_dir.is_dir():
        return None
    lib_name = _voice_lib_filename()
    direct = nat_dir / lib_name
    if direct.is_file():
        return py_dir, direct
    for p in sorted(nat_dir.rglob(lib_name)):
        if p.is_file():
            return py_dir, p
    return None


def _safe_extract_zip_tree(zip_path: Path, dest_dir: Path) -> None:
    staging = dest_dir.parent / f".vzip-{os.getpid()}-{int(time.time() * 1000)}"
    backup = dest_dir.parent / f".vzip-prev-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(backup, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                norm = info.filename.replace("\\", "/").lstrip("/")
                parts = [p for p in norm.split("/") if p]
                if not parts or any(p in ("..", ".") for p in parts):
                    raise ValueError(f"Unsafe zip path: {info.filename}")
                target = staging.joinpath(*parts)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as sf, target.open("wb") as df:
                        shutil.copyfileobj(sf, df)
                    try:
                        os.chmod(target, 0o600)
                    except OSError:
                        pass
        if dest_dir.exists():
            os.replace(dest_dir, backup)
        try:
            os.replace(staging, dest_dir)
        except Exception:
            if backup.exists() and not dest_dir.exists():
                os.replace(backup, dest_dir)
            raise
        finally:
            shutil.rmtree(backup, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _safe_extract_targz_flat_or_tree(tar_path: Path, dest_dir: Path) -> None:
    staging = dest_dir.parent / f".vtar-{os.getpid()}-{int(time.time() * 1000)}"
    backup = dest_dir.parent / f".vtar-prev-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(backup, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(tar_path, "r:gz") as tf:
            for m in tf.getmembers():
                norm = m.name.replace("\\", "/").lstrip("./")
                parts = [p for p in norm.split("/") if p]
                if not parts or any(p in ("..", ".") for p in parts):
                    if m.isdir() and not parts:
                        continue
                    raise ValueError(f"Unsafe tar path: {m.name}")
                target = staging.joinpath(*parts)
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif m.issym():
                    lnk = m.linkname
                    if not lnk or "/" in lnk or "\\" in lnk or lnk in (".", ".."):
                        raise ValueError(f"Unsafe symlink in voice engine archive: {lnk}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(lnk, target)
                elif m.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    fobj = tf.extractfile(m)
                    if fobj is None:
                        continue
                    target.write_bytes(fobj.read())
                    try:
                        os.chmod(target, 0o700 if target.suffix in (".dylib", ".dll", ".so") else 0o600)
                    except OSError:
                        pass
                else:
                    raise ValueError(f"Unsupported tar entry in voice engine archive: {m.name}")
        if dest_dir.exists():
            os.replace(dest_dir, backup)
        try:
            os.replace(staging, dest_dir)
        except Exception:
            if backup.exists() and not dest_dir.exists():
                os.replace(backup, dest_dir)
            raise
        finally:
            shutil.rmtree(backup, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def decode_and_normalize_wav_to_16k_f32(wav_bytes: bytes) -> Tuple[bytes, float]:
    """
    Pure-stdlib PCM16 WAV parser, mono downmixer, linear 16 kHz resampler, and Tacita-style
    quiet-speech peak normalizer (boosts quiet voices up to +20 dB without clipping > 0.95).
    Returns `(raw_float32_le_bytes, duration_seconds)`.
    """
    if not wav_bytes or len(wav_bytes) < 44:
        raise ValueError("Recording was empty or too short — please speak for at least half a second.")
    if len(wav_bytes) > MAX_WAV_BYTES:
        raise ValueError(f"Audio clip exceeds {MAX_WAV_BYTES // (1024 * 1024)} MB limit — keep voice notes under 90 seconds.")

    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            n_ch = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sr = wf.getframerate()
            n_frames = wf.getnframes()
            comp = wf.getcomptype()
            if comp != "NONE":
                raise ValueError(f"Compressed WAV ({comp}) is not supported; record or upload uncompressed PCM WAV.")
            if sampwidth != 2:
                raise ValueError(f"Expected 16-bit PCM WAV, got {sampwidth * 8}-bit.")
            if n_ch < 1 or n_ch > 2:
                raise ValueError(f"Expected mono or stereo WAV, got {n_ch} channels.")
            if sr < 8000 or sr > 96000:
                raise ValueError(f"Unsupported audio sample rate: {sr} Hz.")
            duration_s = n_frames / float(sr) if sr > 0 else 0.0
            if duration_s < 0.25:
                raise ValueError("Voice note was shorter than 0.25 seconds — hold the button and speak clearly.")
            if duration_s > MAX_AUDIO_SECONDS + 1.0:
                raise ValueError(f"Voice note is {duration_s:.0f}s (max {int(MAX_AUDIO_SECONDS)}s per note).")
            raw_pcm = wf.readframes(n_frames)
    except wave.Error as exc:
        raise ValueError(f"Invalid WAV audio data: {exc}") from exc

    pcm16 = array.array("h")
    pcm16.frombytes(raw_pcm)
    if sys.byteorder != "little":
        pcm16.byteswap()

    scale = 1.0 / 32768.0
    if n_ch == 2:
        mono = array.array(
            "f",
            ((pcm16[i] + pcm16[i + 1]) * 0.5 * scale for i in range(0, len(pcm16) - 1, 2)),
        )
    else:
        mono = array.array("f", (s * scale for s in pcm16))

    if not mono:
        raise ValueError("Audio clip contained zero samples.")

    # Resample linearly to 16,000 Hz if needed
    if sr != TARGET_SAMPLE_RATE:
        out_len = max(1, int(round(len(mono) * (TARGET_SAMPLE_RATE / float(sr)))))
        ratio = (len(mono) - 1) / float(max(1, out_len - 1))
        resampled = array.array("f", [0.0] * out_len)
        last_idx = len(mono) - 1
        for i in range(out_len):
            pos = i * ratio
            idx = int(pos)
            if idx >= last_idx:
                resampled[i] = mono[last_idx]
            else:
                frac = pos - idx
                resampled[i] = mono[idx] * (1.0 - frac) + mono[idx + 1] * frac
        mono = resampled

    # Tacita-style quiet-speech gain normalization (cap boost at 10x = +20 dB; ignore pure silence < 0.002)
    peak = max(abs(x) for x in mono)
    if peak >= 0.002 and peak < 0.85:
        gain = min(10.0, 0.88 / peak)
        for i in range(len(mono)):
            v = mono[i] * gain
            mono[i] = 0.95 if v > 0.95 else (-0.95 if v < -0.95 else v)

    if sys.byteorder != "little":
        mono.byteswap()
    return mono.tobytes(), round(len(mono) / float(TARGET_SAMPLE_RATE), 2)


def run_voice_worker_cli(
    *,
    py_dir: Path,
    lib_path: Path,
    model_path: Path,
    pcm_f32_path: Path,
    backend: str = "auto",
) -> int:
    """
    Entrypoint executed strictly inside the short-lived `localcpa voice-worker` subprocess.
    Loads `transcribe_cpp` via `TRANSCRIBE_LIBRARY`, runs offline speech-to-text, prints
    a single UTF-8 JSON line to stdout, and exits so the OS reclaims 100% of ASR memory.
    """
    _dll_dir_handles: List[object] = []
    try:
        resolved_lib = lib_path.resolve()
        if os.name == "nt":
            # Python 3.8+ on Windows uses restricted DLL search flags for ctypes.CDLL; register
            # `transcribe.dll`'s directory (and any sibling DLL subdirectories) explicitly.
            dll_dirs = {resolved_lib.parent}
            for sub_dll in resolved_lib.parent.rglob("*.dll"):
                dll_dirs.add(sub_dll.parent)
            path_entries = [str(d) for d in sorted(dll_dirs)]
            os.environ["PATH"] = os.pathsep.join(path_entries + [os.environ.get("PATH", "")])
            if hasattr(os, "add_dll_directory"):
                for d in sorted(dll_dirs):
                    try:
                        _dll_dir_handles.append(os.add_dll_directory(str(d)))
                    except OSError:
                        pass
        os.environ["TRANSCRIBE_LIBRARY"] = str(resolved_lib)
        sys.path.insert(0, str(py_dir.resolve()))
        import transcribe_cpp  # type: ignore[import-not-found]

        raw = pcm_f32_path.read_bytes()
        samples = array.array("f")
        samples.frombytes(raw)
        if sys.byteorder != "little":
            samples.byteswap()

        t0 = time.monotonic()
        with transcribe_cpp.Model(str(model_path), backend=backend) as model:
            with model.session() as sess:
                res = sess.run(samples)
                text = str(getattr(res, "text", "") or "").strip()
        elapsed_ms = int(round((time.monotonic() - t0) * 1000))
        print(json.dumps({"ok": True, "text": text, "elapsed_ms": elapsed_ms}, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), flush=True)
        return 1


def _build_voice_worker_command(
    *,
    py_dir: Path,
    lib_path: Path,
    model_path: Path,
    pcm_f32_path: Path,
    backend: str,
) -> List[str]:
    args_tail = [
        "voice-worker",
        "--py-dir", str(py_dir),
        "--lib-path", str(lib_path),
        "--model", str(model_path),
        "--pcm-f32", str(pcm_f32_path),
        "--backend", backend,
    ]
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        mcp_name = "LocalCPA-mcp.exe" if os.name == "nt" else "LocalCPA-mcp"
        sibling = exe.parent / mcp_name
        runner = sibling if sibling.is_file() else exe
        return [str(runner), *args_tail]
    return [sys.executable, "-m", "local_cpa.cli", *args_tail]


class LocalVoiceRuntimeManager:
    """Thread-safe controller for optional 1-click Offline Voice Notes installation & transcription."""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.models_dir = get_default_models_dir(self.data_dir) / "voice"
        self.runtime_dir = get_default_runtime_dir(self.data_dir) / "voice"
        self._lock = threading.Lock()
        self._state: str = "idle"  # idle | downloading | ready | error | stopped
        self._message: str = ""
        self._bytes_done: int = 0
        self._bytes_total: int = 0
        self._active_voice_id: str = VOICE_TIERS[0].voice_id
        self._worker: Optional[threading.Thread] = None
        self._cancel = threading.Event()

    def _installed_voice_models(self) -> List[Dict[str, object]]:
        if not self.models_dir.exists():
            return []
        out: List[Dict[str, object]] = []
        for p in sorted(self.models_dir.glob("*.gguf")):
            if p.is_file():
                out.append({
                    "filename": p.name,
                    "size_mb": round(p.stat().st_size / (1024 ** 2), 1),
                    "path": str(p),
                })
        return out

    def _resolve_ready_spec_and_path(self, voice_id: Optional[str] = None) -> Optional[Tuple[VoiceModelSpec, Path]]:
        preferred_id = voice_id or self._active_voice_id
        ordered = sorted(VOICE_TIERS, key=lambda s: 0 if s.voice_id == preferred_id else 1)
        for spec in ordered:
            p = self.models_dir / spec.filename
            if p.is_file() and p.stat().st_size == spec.size_bytes:
                return spec, p
        return None

    def get_status(self) -> Dict[str, object]:
        hw = detect_hardware(self.models_dir)
        eng_paths = find_voice_engine_paths(self.data_dir)
        eng_spec = select_voice_engine_artifact(hw)
        installed = self._installed_voice_models()
        ready_pair = self._resolve_ready_spec_and_path()
        is_ready = eng_paths is not None and ready_pair is not None

        with self._lock:
            state = self._state
            if state in ("idle", "stopped") and is_ready:
                state = "ready"
            elif state == "ready" and not is_ready:
                state = "idle"
            total = self._bytes_total
            done = self._bytes_done
            pct = round(100.0 * done / total, 1) if total > 0 else 0.0
            msg = self._message

        default_spec = VOICE_TIERS[0]
        total_dl_mb = round(
            (0.0 if eng_paths is not None else ((eng_spec.approx_size_mb if eng_spec else 0.0) + 0.1))
            + (0.0 if any(m["filename"] == default_spec.filename for m in installed) else default_spec.approx_size_mb),
            1,
        )
        return {
            "state": state,
            "ready": is_ready,
            "message": msg,
            "bytes_done": done,
            "bytes_total": total,
            "percent": pct,
            "engine_installed": eng_paths is not None,
            "engine_supported": bool(eng_paths is not None or eng_spec is not None),
            "active_voice_id": ready_pair[0].voice_id if ready_pair else self._active_voice_id,
            "active_model": ready_pair[0].display_name if ready_pair else "",
            "total_download_mb": total_dl_mb,
            "installed_models": installed,
            "tiers": [
                {
                    **asdict(t),
                    "approx_size_mb": t.approx_size_mb,
                    "already_downloaded": any(m["filename"] == t.filename for m in installed),
                }
                for t in VOICE_TIERS
            ],
        }

    def install_async(
        self,
        *,
        voice_id: Optional[str] = None,
        consent_download: bool = False,
    ) -> Dict[str, object]:
        chosen = VOICE_TIERS[0]
        if voice_id:
            match = next((t for t in VOICE_TIERS if t.voice_id == voice_id), None)
            if match is None:
                raise ValueError(f"Unknown offline voice model: {voice_id}")
            chosen = match

        hw = detect_hardware(self.models_dir)
        eng_paths = find_voice_engine_paths(self.data_dir)
        eng_spec = select_voice_engine_artifact(hw)
        if eng_paths is None and eng_spec is None:
            raise RuntimeError(f"No prebuilt offline speech engine is available for {hw.os_name}/{hw.arch}.")

        model_file = self.models_dir / chosen.filename
        needs_model = not (model_file.is_file() and model_file.stat().st_size == chosen.size_bytes)
        needs_eng = eng_paths is None

        if not needs_model and not needs_eng:
            with self._lock:
                self._active_voice_id = chosen.voice_id
                self._state = "ready"
                self._message = f"{chosen.display_name} is ready — click Speak a Note anytime."
            return {"ok": True, "state": "ready", "message": self._message}

        if not consent_download:
            raise PermissionError(
                f"Installing {chosen.display_name} (~{chosen.approx_size_mb:.0f} MB) requires checking the one-time download box first."
            )

        total_bytes = (
            ((eng_spec.size_bytes if eng_spec else 0) + PINNED_TRANSCRIBE_PY_WHEEL.size_bytes if needs_eng else 0)
            + (chosen.size_bytes if needs_model else 0)
        )
        with self._lock:
            if self._state == "downloading":
                return {"ok": True, "state": self._state, "message": self._message}
            self._cancel.clear()
            self._active_voice_id = chosen.voice_id
            self._state = "downloading"
            self._bytes_done = 0
            self._bytes_total = max(1, total_bytes)
            self._message = f"Preparing {chosen.display_name} (~{total_bytes / (1024 ** 2):.0f} MB)..."
            t = threading.Thread(
                target=self._run_install_worker,
                args=(chosen, eng_spec, consent_download),
                daemon=True,
            )
            self._worker = t
            t.start()
        return {"ok": True, "state": self._state, "message": self._message}

    def _run_install_worker(
        self,
        spec: VoiceModelSpec,
        eng_spec: Optional[EngineArtifactSpec],
        consent_download: bool,
    ) -> None:
        try:
            dl_dir = self.runtime_dir / "_downloads"
            eng_offset = 0
            eng_paths = find_voice_engine_paths(self.data_dir)
            model_file = self.models_dir / spec.filename
            model_already = model_file.is_file() and _sha256_file(model_file).lower() == spec.expected_sha256.lower()
            planned_model = 0 if model_already else spec.size_bytes

            if eng_paths is None and eng_spec is not None:
                whl_path = _download_verified_file_resumable(
                    PINNED_TRANSCRIBE_PY_WHEEL.url,
                    dl_dir,
                    PINNED_TRANSCRIBE_PY_WHEEL.filename,
                    PINNED_TRANSCRIBE_PY_WHEEL.expected_sha256,
                    PINNED_TRANSCRIBE_PY_WHEEL.size_bytes,
                    consent_download=consent_download,
                    cancel_event=self._cancel,
                )
                try:
                    _safe_extract_zip_tree(whl_path, self.runtime_dir / "py")
                finally:
                    whl_path.unlink(missing_ok=True)

                eng_offset = PINNED_TRANSCRIBE_PY_WHEEL.size_bytes + eng_spec.size_bytes

                def _on_eng(done: int, total: int) -> None:
                    comb_done = PINNED_TRANSCRIBE_PY_WHEEL.size_bytes + done
                    comb_tot = max(1, PINNED_TRANSCRIBE_PY_WHEEL.size_bytes + total + planned_model)
                    with self._lock:
                        self._bytes_done = comb_done
                        self._bytes_total = comb_tot
                        self._message = (
                            f"Step 1/2 — Installing offline speech engine: "
                            f"{done / (1024 ** 2):.1f} / {total / (1024 ** 2):.1f} MB ({100.0 * comb_done / comb_tot:.0f}%)"
                        )

                nat_tar = _download_verified_file_resumable(
                    eng_spec.url,
                    dl_dir,
                    eng_spec.filename,
                    eng_spec.expected_sha256,
                    eng_spec.size_bytes,
                    consent_download=consent_download,
                    progress_cb=_on_eng,
                    cancel_event=self._cancel,
                )
                try:
                    _safe_extract_targz_flat_or_tree(nat_tar, self.runtime_dir / "native")
                finally:
                    nat_tar.unlink(missing_ok=True)

            if not model_already:
                def _on_mod(done: int, total: int) -> None:
                    comb_done = eng_offset + done
                    comb_tot = max(1, eng_offset + total)
                    with self._lock:
                        self._bytes_done = comb_done
                        self._bytes_total = comb_tot
                        step_lbl = "Step 2/2 — " if eng_offset > 0 else ""
                        self._message = (
                            f"{step_lbl}Downloading {spec.display_name}: "
                            f"{done / (1024 ** 2):.0f} / {total / (1024 ** 2):.0f} MB ({100.0 * comb_done / comb_tot:.0f}%)"
                        )

                _download_verified_file_resumable(
                    spec.download_url,
                    self.models_dir,
                    spec.filename,
                    spec.expected_sha256,
                    spec.size_bytes,
                    consent_download=consent_download,
                    progress_cb=_on_mod,
                    cancel_event=self._cancel,
                )

            if spec.requires_nvidia_notice:
                notice_p = self.models_dir / "NOTICE.txt"
                notice_p.write_text(NVIDIA_OPEN_MODEL_NOTICE, encoding="utf-8")
                try:
                    os.chmod(notice_p, 0o600)
                except OSError:
                    pass

            if find_voice_engine_paths(self.data_dir) is None:
                raise RuntimeError("Offline speech engine unpacked but native library could not be located.")

            with self._lock:
                self._state = "ready"
                self._bytes_done = self._bytes_total
                self._message = f"Offline Voice Notes are ON ({spec.display_name} · Zero uploads)."
        except Exception as exc:
            friendly = _friendly_download_error(exc)
            with self._lock:
                self._state = "stopped" if "paused" in friendly.lower() else "error"
                self._message = friendly

    def cancel_download(self) -> Dict[str, object]:
        self._cancel.set()
        with self._lock:
            if self._state == "downloading":
                self._state = "stopped"
                self._message = "Voice download paused — click Install again anytime to resume."
            return {"ok": True, "state": self._state, "message": self._message}

    def remove_downloads(self) -> Dict[str, object]:
        """Remove downloaded voice models & runtime to reclaim ~325–475 MB in one click."""
        self._cancel.set()
        shutil.rmtree(self.models_dir, ignore_errors=True)
        shutil.rmtree(self.runtime_dir, ignore_errors=True)
        with self._lock:
            self._state = "idle"
            self._bytes_done = 0
            self._bytes_total = 0
            self._message = "Offline Voice Notes removed and disk space freed."
        return {"ok": True, "state": "idle", "message": self._message}

    def transcribe_wav_bytes(self, wav_bytes: bytes, *, voice_id: Optional[str] = None) -> Dict[str, object]:
        """
        Decode `wav_bytes` to 16 kHz mono float32, run `transcribe.cpp` in a short-lived
        crash-isolated subprocess (`0600` temp file wiped unconditionally in `finally:`),
        and return an editable draft transcript (never auto-posted).
        """
        eng_paths = find_voice_engine_paths(self.data_dir)
        ready_pair = self._resolve_ready_spec_and_path(voice_id)
        if eng_paths is None or ready_pair is None:
            raise RuntimeError("Offline Voice Notes are not installed yet — turn them on in Setup & Connections first.")

        py_dir, lib_path = eng_paths
        spec, model_path = ready_pair
        pcm_f32_bytes, duration_s = decode_and_normalize_wav_to_16k_f32(wav_bytes)

        hw = detect_hardware(self.models_dir)
        # On 8 GB VRAM Windows laptops, run voice on CPU so the 9B Accounting LLM keeps GPU VRAM cleanly!
        backend = "metal" if hw.is_apple_silicon else "cpu"

        tmp_dir = self.runtime_dir / "_tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(tmp_dir, 0o700)
        except OSError:
            pass

        fd, tmp_name = tempfile.mkstemp(prefix="voice-", suffix=".f32", dir=str(tmp_dir))
        tmp_path = Path(tmp_name)
        try:
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, "wb") as f:
                f.write(pcm_f32_bytes)

            cmd = _build_voice_worker_command(
                py_dir=py_dir,
                lib_path=lib_path,
                model_path=model_path,
                pcm_f32_path=tmp_path,
                backend=backend,
            )
            env = os.environ.copy()
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
                env.pop(k, None)
            proc = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                timeout=45.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            stdout_txt = proc.stdout.decode("utf-8", errors="replace").strip()
            lines = [ln.strip() for ln in stdout_txt.splitlines() if ln.strip().startswith("{")]
            if not lines:
                stderr_txt = proc.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Offline speech worker failed (code {proc.returncode}): {stderr_txt[:240]}")
            payload = json.loads(lines[-1])
            if not payload.get("ok"):
                raise RuntimeError(str(payload.get("error") or "Offline speech transcription failed."))
            text = str(payload.get("text") or "").strip()
            return {
                "ok": True,
                "text": text,
                "duration_s": duration_s,
                "elapsed_ms": int(payload.get("elapsed_ms") or 0),
                "model": spec.display_name,
                "license_spdx": spec.license_spdx,
                "review_warning": (
                    "Check what we heard — computers can occasionally confuse similar numbers "
                    "(like '15' vs '50'). Edit freely before using; nothing is posted automatically."
                ),
            }
        finally:
            try:
                if tmp_path.exists():
                    # Overwrite before unlink so client voice PCM bytes do not linger in temp blocks
                    sz = tmp_path.stat().st_size
                    if 0 < sz <= 32 * 1024 * 1024:
                        tmp_path.write_bytes(b"\x00" * sz)
                    tmp_path.unlink(missing_ok=True)
            except OSError:
                tmp_path.unlink(missing_ok=True)
