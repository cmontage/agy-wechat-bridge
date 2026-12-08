#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Runtime Paths Resolver
Supports clean separation between source (`src/`), local dev runtime (`runtime/`),
and delivered binary packages (`release/` / system installs):
1. Explicit override via CLI `--data-dir` or `AGY_BRIDGE_DATA_DIR` environment variable.
2. Source mode (not frozen): writes runtime data into `<repo_root>/runtime/`.
3. Frozen binary mode (PyInstaller):
   - Portable directory (writable, non-system path) -> writes next to executable.
   - System-install directory (/opt, /usr, read-only) -> falls back to user data dir
     (~/.local/share/agy-wechat-bridge on Linux, %APPDATA%\\agy-wechat-bridge on Windows).
"""

import os
import sys
import shutil
from typing import Optional

APP_DIR_NAME = "agy-wechat-bridge"
_LINUX_READONLY_PREFIXES = ("/usr/", "/opt/", "/lib/", "/lib64/", "/bin/", "/snap/", "/app/")
_DATA_DIR_OVERRIDE: Optional[str] = None


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller frozen bundle."""
    return bool(getattr(sys, "frozen", False))


def get_src_dir() -> str:
    """Return `src/` root in source mode, or bundle directory (`_MEIPASS`) in frozen mode."""
    if is_frozen():
        return get_bundle_dir()
    # src/core/runtime_paths.py -> src/
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_repo_root() -> str:
    """Return repository root when running from source, or executable directory when frozen."""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    # src/core/runtime_paths.py -> src/core -> src -> repo_root
    return os.path.dirname(get_src_dir())


def get_app_dir() -> str:
    """Return application installation directory (frozen exe dir) or repository root (source)."""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return get_repo_root()


def get_bundle_dir() -> str:
    """Return read-only PyInstaller bundle directory (_MEIPASS) or source dir."""
    if is_frozen():
        return os.path.abspath(getattr(sys, "_MEIPASS", get_app_dir()))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def set_data_dir_override(path: Optional[str]) -> None:
    """Override the writable runtime data directory (from --data-dir or tests)."""
    global _DATA_DIR_OVERRIDE
    if path and str(path).strip():
        _DATA_DIR_OVERRIDE = os.path.abspath(os.path.expanduser(str(path).strip()))
    else:
        _DATA_DIR_OVERRIDE = None


def _is_dir_writable(path: str) -> bool:
    """Probe whether a directory exists and accepts file writes."""
    try:
        if not os.path.exists(path):
            return False
        if not os.access(path, os.W_OK):
            return False
        probe_path = os.path.join(path, f".agy_write_probe_{os.getpid()}")
        with open(probe_path, "w", encoding="utf-8") as f:
            f.write("")
        os.remove(probe_path)
        return True
    except Exception:
        return False


def is_portable_dir(path: str, platform_str: Optional[str] = None) -> bool:
    """Return True if `path` is suitable as a writable portable data directory."""
    if not path:
        return False
    plat = (platform_str or sys.platform).lower()
    norm = os.path.abspath(path).replace("\\", "/")

    if plat.startswith("linux"):
        norm_slash = norm if norm.endswith("/") else norm + "/"
        if any(norm_slash.startswith(prefix) for prefix in _LINUX_READONLY_PREFIXES):
            return False

    return _is_dir_writable(path)


def get_user_data_dir(platform_str: Optional[str] = None) -> str:
    """Return platform-standard per-user data directory."""
    plat = (platform_str or sys.platform).lower()
    if plat == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.abspath(os.path.join(base, APP_DIR_NAME))
    xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.abspath(os.path.join(xdg_data, APP_DIR_NAME))


def get_data_dir(platform_str: Optional[str] = None) -> str:
    """Resolve the active writable runtime data directory and ensure it exists."""
    override = _DATA_DIR_OVERRIDE
    if not override:
        env_dir = os.environ.get("AGY_BRIDGE_DATA_DIR", "").strip()
        if env_dir:
            override = os.path.abspath(os.path.expanduser(env_dir))

    if override:
        target = override
    elif not is_frozen():
        # Source checkout: keep repo root clean by storing all runtime state under <repo>/runtime/
        target = os.path.join(get_repo_root(), "runtime")
    else:
        app_dir = get_app_dir()
        if is_portable_dir(app_dir, platform_str=platform_str):
            target = app_dir
        else:
            target = get_user_data_dir(platform_str=platform_str)

    os.makedirs(target, exist_ok=True)
    return target


def get_builtin_personas_path() -> Optional[str]:
    """Locate the read-only built-in personas.json template bundled with source/executable."""
    candidates = [
        os.path.join(get_bundle_dir(), "templates", "personas.json"),
        os.path.join(get_src_dir(), "templates", "personas.json"),
        os.path.join(get_app_dir(), "templates", "personas.json"),
        os.path.join(get_app_dir(), "config", "personas.json"),
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def get_config_dir() -> str:
    path = os.path.join(get_data_dir(), "config")
    os.makedirs(path, exist_ok=True)
    return path


def get_config_path() -> str:
    return os.path.join(get_config_dir(), "config.json")


def get_personas_path() -> str:
    return os.path.join(get_config_dir(), "personas.json")


def get_sessions_path() -> str:
    return os.path.join(get_config_dir(), "sessions.json")


def get_gemini_path() -> str:
    return os.path.join(get_data_dir(), "GEMINI.md")


def get_storage_dir() -> str:
    path = os.path.join(get_data_dir(), "data")
    os.makedirs(path, exist_ok=True)
    return path


def get_cognitive_db_path() -> str:
    return os.path.join(get_storage_dir(), "cognitive.db")


def get_tags_path() -> str:
    return os.path.join(get_storage_dir(), "tags.json")


def get_tags_img_dir() -> str:
    path = os.path.join(get_storage_dir(), "tags_images")
    os.makedirs(path, exist_ok=True)
    return path


def get_diary_dir() -> str:
    path = os.path.join(get_storage_dir(), "diary")
    os.makedirs(path, exist_ok=True)
    return path


def get_memes_dir() -> str:
    path = os.path.join(get_data_dir(), "memes")
    os.makedirs(path, exist_ok=True)
    return path


def get_log_path() -> str:
    return os.path.join(get_data_dir(), "bridge.log")


def get_linux_keys_path() -> str:
    return os.path.join(get_storage_dir(), "linux_wechat_keys.json")


def get_lockfile_path() -> str:
    return os.path.join(get_data_dir(), ".bridge_instance.lock")


def ensure_default_assets() -> None:
    """Copy bundled default templates (e.g. personas.json) into writable data dir if missing."""
    data_dir = get_data_dir()
    app_dir = get_app_dir()
    target_personas = get_personas_path()
    if not os.path.exists(target_personas):
        src = get_builtin_personas_path()
        if src and os.path.abspath(src) != os.path.abspath(target_personas):
            try:
                os.makedirs(os.path.dirname(target_personas), exist_ok=True)
                shutil.copy2(src, target_personas)
            except Exception as e:
                print(f"[runtime_paths] Failed to copy default personas.json: {e}")

    if os.path.abspath(data_dir) != os.path.abspath(app_dir):
        get_storage_dir()
        get_memes_dir()
