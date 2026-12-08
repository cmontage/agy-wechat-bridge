# -*- mode: python ; coding: utf-8 -*-
"""
Cross-Platform PyInstaller Spec (onedir)
Builds:
- Windows: dist/AntigravityWeChatBridge/AntigravityWeChatBridge.exe (GUI subsystem)
- Linux:   dist/agy-wechat-bridge/agy-wechat-bridge (supports GUI + --headless + --check)

Strictly excludes live user data (config.json, sessions.json, data/, GEMINI.md, memes/, *.log).
"""

import os
import sys
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None
SPEC_DIR = os.path.dirname(os.path.abspath(SPEC))
ROOT_DIR = os.path.abspath(os.path.join(SPEC_DIR, ".."))
SRC_DIR = os.path.join(ROOT_DIR, "src")

is_win = sys.platform.startswith("win")
is_linux = sys.platform.startswith("linux")

# Bundle read-only default persona templates only
datas = []
personas_src = os.path.join(SRC_DIR, "templates", "personas.json")
if os.path.exists(personas_src):
    datas.append((personas_src, "templates"))

hiddenimports = [
    "core.runtime_paths",
    "core.platform_detect",
    "bridge.base_worker",
    "bridge.worker_factory",
    "bridge.clipboard",
    "cryptography.hazmat.primitives.ciphers",
    "cryptography.hazmat.primitives.ciphers.algorithms",
    "cryptography.hazmat.primitives.ciphers.modes",
    "cryptography.hazmat.primitives.padding",
]

excludes = [
    "tkinter",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtSensors",
    "PySide6.QtBluetooth",
    "PySide6.QtPositioning",
    "PySide6.QtNfc",
    "PySide6.QtSql",
    "PySide6.QtTest",
]

if is_win:
    hiddenimports += [
        "bridge.windows.wechat_worker",
        "win32api",
        "win32con",
        "win32event",
        "win32gui",
        "win32process",
        "win32clipboard",
        "winerror",
        "uiautomation",
        "comtypes",
    ]
    hiddenimports += collect_submodules("wechatauto")
    excludes += ["bridge.linux", "pyatspi", "fcntl"]
elif is_linux:
    hiddenimports += [
        "bridge.linux.wechat_worker",
        "bridge.linux.sqlcipher_db",
        "bridge.linux.ui_automation",
        "zstandard",
    ]
    excludes += [
        "bridge.windows",
        "wechatauto",
        "uiautomation",
        "win32api",
        "win32con",
        "win32event",
        "win32gui",
        "win32process",
        "win32clipboard",
        "winerror",
        "comtypes",
    ]

app_name = "AntigravityWeChatBridge" if is_win else "agy-wechat-bridge"

a = Analysis(
    [os.path.join(SRC_DIR, "app.py")],
    pathex=[SRC_DIR],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=app_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=is_linux,
    upx=False,
    console=is_linux,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=is_linux,
    upx=False,
    upx_exclude=[],
    name=app_name,
)
