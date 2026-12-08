#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cross-Platform Clipboard Helper
Supports:
- Windows: Win32 CF_UNICODETEXT, CF_DIB, CF_HDROP
- Linux X11: xclip (preferred), xsel, Qt QClipboard fallback
- Linux Wayland: wl-copy (preferred), xclip (XWayland), Qt QClipboard fallback
"""

import io
import os
import sys
import ctypes
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from PIL import Image
from core.platform_detect import detect_platform


def _resolve_display_server(display_server: Optional[str] = None) -> str:
    if display_server:
        return display_server
    return detect_platform().display_server


def _copy_text_win32(text: str) -> bool:
    try:
        import win32clipboard
        import win32con

        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            return True
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        return False


def _copy_image_win32_dib(image_path: str) -> bool:
    if not os.path.exists(image_path):
        return False
    try:
        im = Image.open(image_path)
        if getattr(im, "is_animated", False):
            im.seek(0)
        im = im.convert("RGB")
        im.thumbnail((1280, 1280))

        buf = io.BytesIO()
        im.save(buf, format="BMP")
        dib_data = buf.getvalue()[14:]

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]

        if not user32.OpenClipboard(None):
            return False

        try:
            user32.EmptyClipboard()
            h_mem = kernel32.GlobalAlloc(0x0002 | 0x0040, len(dib_data))
            ptr = kernel32.GlobalLock(h_mem)
            ctypes.memmove(ptr, dib_data, len(dib_data))
            kernel32.GlobalUnlock(h_mem)
            return bool(user32.SetClipboardData(8, h_mem))
        finally:
            user32.CloseClipboard()
    except Exception:
        return False


def _copy_file_win32_hdrop(file_path: str) -> bool:
    abs_path = os.path.abspath(file_path)
    if not os.path.exists(abs_path):
        return False

    class DROPFILES(ctypes.Structure):
        _fields_ = [
            ("pFiles", ctypes.c_uint),
            ("pt_x", ctypes.c_long),
            ("pt_y", ctypes.c_long),
            ("fNC", ctypes.c_int),
            ("fWide", ctypes.c_int),
        ]

    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.OpenClipboard.argtypes = [ctypes.c_void_p]
        u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]

        if not u32.OpenClipboard(None):
            return False
        try:
            u32.EmptyClipboard()
            df = DROPFILES()
            df.pFiles = ctypes.sizeof(DROPFILES)
            df.fWide = 1
            raw = (
                ctypes.string_at(ctypes.byref(df), ctypes.sizeof(DROPFILES))
                + (abs_path + "\0\0").encode("utf-16-le")
            )
            h = k32.GlobalAlloc(0x0042, len(raw))
            p = k32.GlobalLock(h)
            ctypes.memmove(p, raw, len(raw))
            k32.GlobalUnlock(h)
            return bool(u32.SetClipboardData(15, h))
        finally:
            u32.CloseClipboard()
    except Exception:
        return False


def _run_pipe(cmd, data: bytes, timeout: float = 4.0) -> bool:
    try:
        proc = subprocess.run(
            cmd,
            input=data,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _qt_clipboard_text(text: str) -> bool:
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is None:
            return False
        cb = app.clipboard()
        if cb is None:
            return False
        cb.setText(text)
        return True
    except Exception:
        return False


def _qt_clipboard_image(image_path: str) -> bool:
    try:
        from PySide6.QtWidgets import QApplication
        from PySide6.QtGui import QImage
        app = QApplication.instance()
        if app is None:
            return False
        img = QImage(image_path)
        if img.isNull():
            return False
        cb = app.clipboard()
        if cb is None:
            return False
        cb.setImage(img)
        return True
    except Exception:
        return False


def _qt_clipboard_file_uri(file_path: str) -> bool:
    try:
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QMimeData, QUrl
        app = QApplication.instance()
        if app is None:
            return False
        cb = app.clipboard()
        if cb is None:
            return False
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(os.path.abspath(file_path))])
        cb.setMimeData(mime)
        return True
    except Exception:
        return False


def _image_to_png_bytes(image_path: str) -> Optional[bytes]:
    try:
        im = Image.open(image_path)
        if getattr(im, "is_animated", False):
            im.seek(0)
        im = im.convert("RGBA")
        im.thumbnail((1280, 1280))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None


def copy_text(text: str, display_server: Optional[str] = None) -> bool:
    """Copy plain UTF-8 text to system clipboard."""
    ds = _resolve_display_server(display_server)
    if ds == "win32" or sys.platform == "win32":
        return _copy_text_win32(text)

    payload = (text or "").encode("utf-8")
    if ds == "wayland" and shutil.which("wl-copy"):
        if _run_pipe(["wl-copy", "--type", "text/plain;charset=utf-8"], payload):
            return True
    if shutil.which("xclip"):
        if _run_pipe(["xclip", "-selection", "clipboard"], payload):
            return True
    if shutil.which("xsel"):
        if _run_pipe(["xsel", "--clipboard", "--input"], payload):
            return True
    if ds != "wayland" and shutil.which("wl-copy"):
        if _run_pipe(["wl-copy", "--type", "text/plain;charset=utf-8"], payload):
            return True
    return _qt_clipboard_text(text)


def copy_image(image_path: str, display_server: Optional[str] = None) -> bool:
    """Copy image bitmap (CF_DIB on Windows, image/png on Linux) to clipboard."""
    if not image_path or not os.path.exists(image_path):
        return False
    ds = _resolve_display_server(display_server)
    if ds == "win32" or sys.platform == "win32":
        return _copy_image_win32_dib(image_path)

    png_bytes = _image_to_png_bytes(image_path)
    if not png_bytes:
        return False

    if ds == "wayland" and shutil.which("wl-copy"):
        if _run_pipe(["wl-copy", "--type", "image/png"], png_bytes):
            return True
    if shutil.which("xclip"):
        if _run_pipe(["xclip", "-selection", "clipboard", "-t", "image/png"], png_bytes):
            return True
    if ds != "wayland" and shutil.which("wl-copy"):
        if _run_pipe(["wl-copy", "--type", "image/png"], png_bytes):
            return True
    return _qt_clipboard_image(image_path)


def copy_file_uri(file_path: str, display_server: Optional[str] = None) -> bool:
    """Copy local file reference (CF_HDROP on Windows, text/uri-list on Linux)."""
    abs_path = os.path.abspath(file_path)
    if not os.path.exists(abs_path):
        return False
    ds = _resolve_display_server(display_server)
    if ds == "win32" or sys.platform == "win32":
        return _copy_file_win32_hdrop(abs_path)

    uri = Path(abs_path).as_uri() + "\r\n"
    payload = uri.encode("utf-8")
    if ds == "wayland" and shutil.which("wl-copy"):
        if _run_pipe(["wl-copy", "--type", "text/uri-list"], payload):
            return True
    if shutil.which("xclip"):
        if _run_pipe(["xclip", "-selection", "clipboard", "-t", "text/uri-list"], payload):
            return True
    if ds != "wayland" and shutil.which("wl-copy"):
        if _run_pipe(["wl-copy", "--type", "text/uri-list"], payload):
            return True
    return _qt_clipboard_file_uri(abs_path)
