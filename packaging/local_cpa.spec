# -*- mode: python ; coding: utf-8 -*-
"""
Reproducible, zero-bloat PyInstaller spec for LocalCPA Desktop (macOS .app & Windows .exe).

Build:
  pyinstaller --clean --noconfirm packaging/local_cpa.spec

Design invariants:
  - Core LocalCPA has ZERO third-party dependencies (pure Python stdlib).
  - Bundles static UI assets, system prompts, and the Open US Merchant Pack (plus optional MIT pdfplumber if installed).
  - Excludes unused GUI/test/doc stdlib modules and AGPL pymupdf to minimize binary size and attack surface.
  - Emits two tiny executables sharing one `_internal/` folder:
      1. `LocalCPA` (`console=False`): windowed double-click launcher for the 127.0.0.1 Web UI (no scary black cmd window!)
      2. `LocalCPA-mcp` (`console=True`): headless stdio JSON-RPC MCP server & CLI entrypoint for Claude Desktop / agents.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821
SRC = ROOT / "src"
PKG = SRC / "local_cpa"

# Dynamically read __version__ so bundle metadata never drifts from pyproject.toml
_init_text = (PKG / "__init__.py").read_text(encoding="utf-8")
_m_ver = re.search(r'__version__\s*=\s*"([^"]+)"', _init_text)
APP_VERSION = _m_ver.group(1) if _m_ver else "0.5.4"

ICON_DIR = ROOT / "packaging" / "icons"
if sys.platform == "darwin":
    APP_ICON = str(ICON_DIR / "localcpa.icns") if (ICON_DIR / "localcpa.icns").is_file() else None
elif sys.platform == "win32":
    APP_ICON = str(ICON_DIR / "localcpa.ico") if (ICON_DIR / "localcpa.ico").is_file() else None
else:
    APP_ICON = str(ICON_DIR / "localcpa.png") if (ICON_DIR / "localcpa.png").is_file() else None

datas = [
    (str(PKG / "static"), "local_cpa/static"),
    (str(PKG / "prompts"), "local_cpa/prompts"),
    (str(PKG / "merchant_pack.json"), "local_cpa"),
]
binaries = []

excludes = [
    "tkinter",
    "unittest",
    "test",
    "pydoc",
    "doctest",
    "lib2to3",
    "pip",
    "pytest",
    "numpy",
    "pandas",
    "scipy",
    "matplotlib",
    "fitz",
    "pymupdf",
]
# Only exclude Pillow when optional MIT pdfplumber is not installed in the build env
if importlib.util.find_spec("pdfplumber") is None:
    excludes.append("PIL")
# Only exclude distutils/setuptools when pywebview/pythonnet is absent (Windows PyInstaller
# hook-distutils aliases setuptools._distutils -> distutils when pythonnet/cffi is analyzed).
if importlib.util.find_spec("webview") is None:
    excludes.extend(["distutils", "setuptools"])

hiddenimports = [
    "local_cpa",
    "local_cpa.web",
    "local_cpa.cli",
    "local_cpa.mcp_server",
    "local_cpa.agent_mcp",
    "local_cpa.xlsx_export",
    "local_cpa.pdf_intake",
    "local_cpa.receipt_ocr",
    "local_cpa.receipts",
    "local_cpa.csv_formats",
    "local_cpa.setup_wizard",
    "local_cpa.local_llm_runtime",
    "local_cpa.local_voice_runtime",
    "local_cpa.tax_1099",
    "local_cpa.tax_1099b",
    "local_cpa.workbook_audit",
]

# Bundle Mozilla CA roots (`certifi`, MPL-2.0) when available in the build environment
# so frozen Windows & macOS desktop builds verify HTTPS downloads even on fresh OS installs.
if importlib.util.find_spec("certifi") is not None:
    from PyInstaller.utils.hooks import collect_data_files as _collect_certifi_data

    datas += _collect_certifi_data("certifi")
    hiddenimports.append("certifi")

# Optional native desktop window backend (pywebview) — strictly build-time optional.
# When absent, LocalCPA builds cleanly and falls back to the system web browser.
if importlib.util.find_spec("webview") is not None:
    from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

    datas += collect_data_files("webview", subdir="js")
    if sys.platform == "win32":
        datas += collect_data_files("webview", subdir="lib")
        binaries += collect_dynamic_libs("webview")

    _webview_candidates = [
        "webview",
        "webview.dom",
        "webview.platforms",
        "bottle",
        "proxy_tools",
    ]
    if sys.platform == "darwin":
        _webview_candidates += [
            "webview.platforms.cocoa",
            "objc",
            "Foundation",
            "AppKit",
            "WebKit",
            "Quartz",
            "Security",
            "UniformTypeIdentifiers",
            "PyObjCTools",
            "PyObjCTools.AppHelper",
        ]
    elif sys.platform == "win32":
        _webview_candidates += [
            "webview.platforms.edgechromium",
            "webview.platforms.winforms",
            "webview.platforms.win32",
            "clr",
            "clr_loader",
            "pythonnet",
        ]
    for _mod in _webview_candidates:
        if importlib.util.find_spec(_mod) is not None:
            hiddenimports.append(_mod)

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "desktop_launcher.py")],
    pathex=[str(SRC)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)  # noqa: F821

# 1. Windowed desktop launcher (console=False so Windows CPAs never see/close a black cmd box)
exe_gui = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LocalCPA",
    icon=APP_ICON,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

# 2. Console stdio MCP / CLI binary sharing the exact same `_internal/` runtime
exe_mcp = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LocalCPA-mcp",
    icon=APP_ICON,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

coll = COLLECT(  # noqa: F821
    exe_gui,
    exe_mcp,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="LocalCPA",
)

if sys.platform == "darwin":
    app = BUNDLE(  # noqa: F821
        coll,
        name="LocalCPA.app",
        icon=APP_ICON,
        bundle_identifier="org.localcpa.workbench",
        info_plist={
            "CFBundleDisplayName": "LocalCPA",
            "CFBundleShortVersionString": APP_VERSION,
            "CFBundleVersion": APP_VERSION,
            "LSBackgroundOnly": False,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
            "NSMicrophoneUsageDescription": "LocalCPA uses your microphone locally on this computer only when you click 'Speak a Note' to draft an offline note. No audio is ever uploaded.",
        },
    )
