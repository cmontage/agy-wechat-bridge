#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Linux Desktop Automation for WeChat 4.x
Supports automatic display protocol branching:
- X11 (and Xvfb): xdotool window lookup/focus + xclip clipboard + Ctrl+F / Ctrl+V / Return
- Wayland: AT-SPI2 (pyatspi) window inspection + wl-copy clipboard + ydotool / wtype key injection
"""

import os
import re
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

from bridge import clipboard
from core.platform_detect import PlatformInfo, detect_platform


class LinuxUIAutomator:
    def __init__(self, platform_info: Optional[PlatformInfo] = None):
        self.platform_info = platform_info or detect_platform()

    def refresh_platform(self) -> PlatformInfo:
        self.platform_info = detect_platform()
        return self.platform_info

    @staticmethod
    def _run_cmd(cmd: List[str], timeout: float = 5.0) -> Tuple[int, str, str]:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
            return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
        except FileNotFoundError:
            return 127, "", f"missing executable: {cmd[0]}"
        except Exception as e:
            return 1, "", str(e)

    def find_wechat_window(self) -> Optional[Dict[str, Any]]:
        """Locate the visible Linux WeChat window on X11 or Wayland."""
        ds = self.platform_info.display_server
        if ds == "x11":
            return self._find_wechat_window_x11()
        if ds == "wayland":
            win = self._find_wechat_window_atspi()
            if win:
                return win
            # XWayland fallback if xdotool is available
            if self.platform_info.tools.get("xdotool"):
                return self._find_wechat_window_x11()
            return None
        return None

    def _find_wechat_window_x11(self) -> Optional[Dict[str, Any]]:
        if not self.platform_info.tools.get("xdotool"):
            return None

        wids: List[str] = []
        for query in (
            ["xdotool", "search", "--onlyvisible", "--class", "wechat"],
            ["xdotool", "search", "--onlyvisible", "--name", "微信"],
            ["xdotool", "search", "--onlyvisible", "--name", "Weixin"],
        ):
            rc, out, _ = self._run_cmd(query)
            if rc == 0 and out:
                wids = [ln.strip() for ln in out.splitlines() if ln.strip().isdigit()]
                if wids:
                    break

        if not wids:
            return None

        wid = wids[0]
        width, height = 0, 0
        rc, geo, _ = self._run_cmd(["xdotool", "getwindowgeometry", "--shell", wid])
        if rc == 0 and geo:
            m_w = re.search(r"WIDTH=(\d+)", geo)
            m_h = re.search(r"HEIGHT=(\d+)", geo)
            if m_w:
                width = int(m_w.group(1))
            if m_h:
                height = int(m_h.group(1))

        _, title, _ = self._run_cmd(["xdotool", "getwindowname", wid])
        return {
            "id": wid,
            "title": title,
            "width": width,
            "height": height,
            "backend": "x11",
        }

    def _find_wechat_window_atspi(self) -> Optional[Dict[str, Any]]:
        if not self.platform_info.has_pyatspi:
            return None
        try:
            import pyatspi  # type: ignore

            desktop = pyatspi.Registry.getDesktop(0)
            for i in range(desktop.childCount):
                app = desktop.getChildAtIndex(i)
                if not app:
                    continue
                name = (getattr(app, "name", "") or "").lower()
                if "wechat" in name or "weixin" in name or "微信" in name:
                    frame_name = app.name
                    w, h = 0, 0
                    try:
                        if app.childCount > 0:
                            frame = app.getChildAtIndex(0)
                            frame_name = getattr(frame, "name", frame_name) or frame_name
                            comp = frame.queryComponent()
                            ext = comp.getExtents(pyatspi.DESKTOP_COORDS)
                            w, h = ext.width, ext.height
                    except Exception:
                        pass
                    return {
                        "id": getattr(app, "name", "wechat"),
                        "title": frame_name,
                        "width": w,
                        "height": h,
                        "backend": "atspi",
                    }
        except Exception:
            return None
        return None

    def send_message(
        self,
        chat_name: str,
        text: str,
        images: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Send text and/or image messages to `chat_name` via Linux desktop automation."""
        self.refresh_platform()
        ds = self.platform_info.display_server
        if ds == "headless":
            return {"ok": False, "error": "当前为无头终端环境（未检测到 X11 DISPLAY 或 Wayland），无法模拟桌面发送"}

        if ds == "x11":
            return self._send_x11(chat_name, text, images)
        if ds == "wayland":
            return self._send_wayland(chat_name, text, images)
        return {"ok": False, "error": f"不支持的显示协议: {ds}"}

    def _send_x11(
        self,
        chat_name: str,
        text: str,
        images: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        tools = self.platform_info.tools
        if not tools.get("xdotool"):
            return {"ok": False, "error": "缺少 xdotool 工具，无法在 X11 下控制微信窗口"}
        if not (tools.get("xclip") or tools.get("xsel")):
            return {"ok": False, "error": "缺少 xclip / xsel 剪贴板工具，无法在 X11 下粘贴中文或图片"}

        win = self._find_wechat_window_x11()
        if not win:
            return {"ok": False, "error": "未找到可见的 Linux 微信窗口，请确认微信已打开并登录"}

        wid = str(win["id"])
        _, prev_win, _ = self._run_cmd(["xdotool", "getactivewindow"])

        try:
            rc, _, err = self._run_cmd(["xdotool", "windowactivate", "--sync", wid])
            if rc != 0:
                return {"ok": False, "error": f"激活微信窗口失败: {err}"}
            time.sleep(0.18)

            # Switch to target chat via Ctrl+F -> clipboard paste -> Return
            if chat_name:
                self._run_cmd(["xdotool", "key", "--window", wid, "ctrl+f"])
                time.sleep(0.15)
                if not clipboard.copy_text(chat_name, display_server="x11"):
                    return {"ok": False, "error": "复制目标联系人名称到剪贴板失败"}
                self._run_cmd(["xdotool", "key", "--window", wid, "ctrl+v"])
                time.sleep(0.35)
                self._run_cmd(["xdotool", "key", "--window", wid, "Return"])
                time.sleep(0.28)

            # Send text
            if text and text.strip():
                if not clipboard.copy_text(text, display_server="x11"):
                    return {"ok": False, "error": "复制回复文本到剪贴板失败"}
                self._run_cmd(["xdotool", "key", "--window", wid, "ctrl+v"])
                time.sleep(0.15)
                self._run_cmd(["xdotool", "key", "--window", wid, "Return"])
                time.sleep(0.15)

            # Send images / memes
            for img in images or []:
                if not img or not os.path.exists(img):
                    continue
                ext = os.path.splitext(img)[1].lower()
                ok = False
                if ext == ".gif":
                    ok = clipboard.copy_file_uri(img, display_server="x11") or clipboard.copy_image(img, display_server="x11")
                else:
                    ok = clipboard.copy_image(img, display_server="x11") or clipboard.copy_file_uri(img, display_server="x11")
                if not ok:
                    return {"ok": False, "error": f"复制图片到剪贴板失败: {os.path.basename(img)}"}
                self._run_cmd(["xdotool", "key", "--window", wid, "ctrl+v"])
                time.sleep(0.35)
                self._run_cmd(["xdotool", "key", "--window", wid, "Return"])
                time.sleep(0.20)

            return {"ok": True, "error": ""}
        finally:
            if prev_win and prev_win.isdigit() and prev_win != wid:
                self._run_cmd(["xdotool", "windowactivate", prev_win])

    def _wayland_paste_and_enter(self, injector: str) -> bool:
        if injector == "ydotool":
            # Ctrl+V: 29:1 47:1 47:0 29:0; Return: 28:1 28:0
            rc1, _, _ = self._run_cmd(["ydotool", "key", "29:1", "47:1", "47:0", "29:0"])
            time.sleep(0.18)
            rc2, _, _ = self._run_cmd(["ydotool", "key", "28:1", "28:0"])
            return rc1 == 0 and rc2 == 0
        if injector == "wtype":
            rc1, _, _ = self._run_cmd(["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"])
            time.sleep(0.18)
            rc2, _, _ = self._run_cmd(["wtype", "-k", "Return"])
            return rc1 == 0 and rc2 == 0
        return False

    def _wayland_search_chat(self, injector: str, chat_name: str) -> bool:
        if injector == "ydotool":
            # Ctrl+F: 29:1 33:1 33:0 29:0
            rc, _, _ = self._run_cmd(["ydotool", "key", "29:1", "33:1", "33:0", "29:0"])
            if rc != 0:
                return False
        elif injector == "wtype":
            rc, _, _ = self._run_cmd(["wtype", "-M", "ctrl", "-k", "f", "-m", "ctrl"])
            if rc != 0:
                return False
        else:
            return False

        time.sleep(0.15)
        if not clipboard.copy_text(chat_name, display_server="wayland"):
            return False
        return self._wayland_paste_and_enter(injector)

    def _send_wayland(
        self,
        chat_name: str,
        text: str,
        images: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        tools = self.platform_info.tools
        if not (tools.get("wl-copy") or tools.get("xclip")):
            return {
                "ok": False,
                "error": "Wayland 环境下缺少 wl-clipboard (wl-copy)，请先安装并在诊断页复检",
            }

        injector = "ydotool" if tools.get("ydotool") else ("wtype" if tools.get("wtype") else "")
        if not injector:
            # If running under XWayland and xdotool can see WeChat window, delegate to X11 path
            if tools.get("xdotool") and self._find_wechat_window_x11():
                return self._send_x11(chat_name, text, images)
            return {
                "ok": False,
                "error": (
                    "Wayland 环境下缺少输入注入工具 (ydotool 或 wtype)。"
                    "请安装 ydotool 并配置 uinput 权限 (sudo usermod -aG input $USER && systemctl --user enable --now ydotool)，"
                    "或切换至 X11 会话。"
                ),
            }

        # Best-effort AT-SPI2 focus check
        self._find_wechat_window_atspi()

        if chat_name:
            if not self._wayland_search_chat(injector, chat_name):
                return {"ok": False, "error": f"Wayland ({injector}) 切换聊天窗口 [{chat_name}] 失败"}
            time.sleep(0.28)

        if text and text.strip():
            if not clipboard.copy_text(text, display_server="wayland"):
                return {"ok": False, "error": "Wayland 复制文本到剪贴板失败"}
            if not self._wayland_paste_and_enter(injector):
                return {"ok": False, "error": f"Wayland ({injector}) 粘贴并发送文本失败"}
            time.sleep(0.15)

        for img in images or []:
            if not img or not os.path.exists(img):
                continue
            ext = os.path.splitext(img)[1].lower()
            ok = (
                clipboard.copy_file_uri(img, display_server="wayland")
                if ext == ".gif"
                else clipboard.copy_image(img, display_server="wayland")
            )
            if not ok:
                return {"ok": False, "error": f"Wayland 复制图片失败: {os.path.basename(img)}"}
            if not self._wayland_paste_and_enter(injector):
                return {"ok": False, "error": f"Wayland ({injector}) 发送图片失败"}
            time.sleep(0.20)

        return {"ok": True, "error": ""}

    def diagnose_dependencies(self) -> List[str]:
        """Return human-readable Linux desktop automation checklines and install hints."""
        self.refresh_platform()
        info = self.platform_info
        lines: List[str] = []
        ds = info.display_server
        tools = info.tools

        if ds == "x11":
            has_xdo = tools.get("xdotool", False)
            has_clip = tools.get("xclip", False) or tools.get("xsel", False)
            lines.append(
                f"{'✔' if has_xdo else '✘'} X11 窗口与键鼠控制 (xdotool): {'可用' if has_xdo else '缺失'}"
            )
            lines.append(
                f"{'✔' if has_clip else '✘'} X11 剪贴板工具 (xclip/xsel): {'可用' if has_clip else '缺失'}"
            )
            if not (has_xdo and has_clip):
                if info.distro_id in ("arch", "manjaro", "endeavouros"):
                    lines.append("  💡 Arch 安装命令: sudo pacman -S xdotool xclip")
                else:
                    lines.append("  💡 Debian/Ubuntu 安装命令: sudo apt install -y xdotool xclip")
        elif ds == "wayland":
            has_wl = tools.get("wl-copy", False)
            has_inj = tools.get("ydotool", False) or tools.get("wtype", False)
            lines.append(
                f"{'✔' if has_wl else '✘'} Wayland 剪贴板 (wl-clipboard): {'可用' if has_wl else '缺失'}"
            )
            lines.append(
                f"{'✔' if has_inj else '✘'} Wayland 输入注入 (ydotool/wtype): {'可用' if has_inj else '缺失'}"
            )
            lines.append(
                f"{'✔' if info.has_pyatspi else '⚠'} AT-SPI2 无障碍树 (pyatspi): {'可用' if info.has_pyatspi else '未安装（可选增强）'}"
            )
            if not (has_wl and has_inj):
                if info.distro_id in ("arch", "manjaro", "endeavouros"):
                    lines.append("  💡 Arch 安装命令: sudo pacman -S wl-clipboard ydotool && sudo usermod -aG input $USER")
                else:
                    lines.append("  💡 Debian/Ubuntu 安装命令: sudo apt install -y wl-clipboard ydotool && sudo usermod -aG input $USER")
        else:
            lines.append("⚠ 当前显示环境为 headless（无图形会话），仅支持只读监听与 --headless 服务，发送消息需在 X11/Xvfb 或 Wayland 下运行")

        return lines
