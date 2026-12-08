#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Platform & Display Server Detector
Identifies host OS (Windows / Linux), Linux distro (Debian / Arch / etc.),
display protocol (win32 / x11 / wayland / headless), and available CLI helpers.
"""

import os
import sys
import shutil
import importlib.util
from dataclasses import dataclass, field
from typing import Dict, Mapping, Optional, Tuple


@dataclass
class PlatformInfo:
    os_name: str
    distro_id: str = ""
    distro_pretty: str = ""
    display_server: str = "unknown"
    tools: Dict[str, bool] = field(default_factory=dict)
    has_pyatspi: bool = False
    has_tray_caveat: bool = False


def parse_os_release(content: str) -> Tuple[str, str]:
    """Parse /etc/os-release content and return (distro_id, pretty_name)."""
    distro_id = ""
    pretty_name = ""
    for raw_line in (content or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k == "ID":
            distro_id = v.lower()
        elif k == "PRETTY_NAME":
            pretty_name = v
    return distro_id, pretty_name


def detect_display_server(env: Mapping[str, str], os_name: str) -> str:
    """Detect active display server protocol."""
    if os_name == "windows":
        return "win32"
    if os_name != "linux":
        return "headless"

    session_type = str(env.get("XDG_SESSION_TYPE", "") or "").strip().lower()
    if session_type in ("wayland", "x11"):
        return session_type

    if env.get("WAYLAND_DISPLAY"):
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    return "headless"


def _read_etc_os_release() -> str:
    try:
        with open("/etc/os-release", "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


def detect_platform(
    env: Optional[Mapping[str, str]] = None,
    platform_str: Optional[str] = None,
    os_release_text: Optional[str] = None,
) -> PlatformInfo:
    """Probe current OS, Linux distro, display protocol, and automation tools."""
    cur_env = env if env is not None else os.environ
    plat = (platform_str or sys.platform).lower()

    if plat.startswith("win"):
        os_name = "windows"
    elif plat.startswith("linux"):
        os_name = "linux"
    elif plat.startswith("darwin"):
        os_name = "macos"
    else:
        os_name = "other"

    distro_id = ""
    distro_pretty = ""
    if os_name == "linux":
        raw_rel = os_release_text if os_release_text is not None else _read_etc_os_release()
        distro_id, distro_pretty = parse_os_release(raw_rel)

    display_server = detect_display_server(cur_env, os_name)

    tool_names = (
        "xdotool",
        "xclip",
        "xsel",
        "wl-copy",
        "wl-paste",
        "ydotool",
        "wtype",
        "wmctrl",
        "pkexec",
        "systemd-inhibit",
        "agy",
    )
    tools = {name: bool(shutil.which(name)) for name in tool_names}

    has_pyatspi = False
    if os_name == "linux":
        try:
            has_pyatspi = importlib.util.find_spec("pyatspi") is not None
        except Exception:
            has_pyatspi = False

    desktop = str(cur_env.get("XDG_CURRENT_DESKTOP", "") or "").lower()
    has_tray_caveat = os_name == "linux" and (
        "gnome" in desktop or display_server == "wayland"
    )

    return PlatformInfo(
        os_name=os_name,
        distro_id=distro_id,
        distro_pretty=distro_pretty or (os_name.capitalize() if os_name != "linux" else "Linux"),
        display_server=display_server,
        tools=tools,
        has_pyatspi=has_pyatspi,
        has_tray_caveat=has_tray_caveat,
    )
