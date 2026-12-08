#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Meme & Image Manager
Scans local meme folders and resolves `[表情: 描述]` tags to image files.
Also handles Windows clipboard CF_DIB conversions for sending stickers in WeChat.
"""

import os
import re
import io
import sys
import random
import ctypes
from typing import Dict, Any, List, Optional, Tuple
from PIL import Image
from core import runtime_paths

BASE_DIR = runtime_paths.get_data_dir()
_DEFAULT_MEME_DIR = runtime_paths.get_memes_dir()
DEFAULT_MEME_DIR = _DEFAULT_MEME_DIR


def _resolve_default_meme_dir() -> str:
    if DEFAULT_MEME_DIR != _DEFAULT_MEME_DIR:
        return DEFAULT_MEME_DIR
    return runtime_paths.get_memes_dir()


class MemeManager:
    def __init__(self, config_manager):
        self.config_mgr = config_manager
        self.memes: List[Dict[str, Any]] = []
        self._last_dir_mtime: float = 0.0
        self._available_emotions: List[str] = []
        self.reload()

    def get_meme_dir(self) -> str:
        custom = self.config_mgr.get("memes", "meme_dir", "")
        if custom and os.path.exists(custom):
            return custom
        default_dir = _resolve_default_meme_dir()
        os.makedirs(default_dir, exist_ok=True)
        return default_dir

    def _check_auto_reload(self):
        """Check if meme folder mtime has changed and reload if needed."""
        folder = self.get_meme_dir()
        if os.path.isdir(folder):
            try:
                cur_mtime = os.path.getmtime(folder)
                if cur_mtime > self._last_dir_mtime:
                    self.reload()
            except Exception:
                pass

    def reload(self):
        """Scan meme directory for images and extract distinct available emotion keywords."""
        self.memes.clear()
        folder = self.get_meme_dir()
        if not os.path.isdir(folder):
            self._available_emotions = []
            return

        try:
            self._last_dir_mtime = os.path.getmtime(folder)
        except Exception:
            self._last_dir_mtime = 0.0

        valid_exts = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
        emotions_set = set()

        for root, _, files in os.walk(folder):
            for fn in files:
                ext = os.path.splitext(fn)[1].lower()
                if ext in valid_exts:
                    name_no_ext = os.path.splitext(fn)[0].strip()
                    name_lower = name_no_ext.lower()
                    self.memes.append({
                        "filename": fn,
                        "name": name_lower,
                        "path": os.path.join(root, fn)
                    })
                    # Extract base emotion by stripping trailing digits/indices (e.g. "开心1", "开心_2", "开心(3)")
                    base_emotion = re.sub(r'([\s_\-]*\d+|[\s_\-]*[\(（]\d+[\)）])$', '', name_no_ext).strip()
                    if base_emotion:
                        emotions_set.add(base_emotion)

        self._available_emotions = sorted(list(emotions_set))

    def get_send_probability(self) -> int:
        """Return configured meme output probability clamped to [0, 100]."""
        try:
            raw = self.config_mgr.get("memes", "send_probability", 35)
            val = int(round(float(raw)))
        except Exception:
            val = 35
        return max(0, min(100, val))

    def get_available_emotions(self) -> List[str]:
        """Return list of distinct emotion keywords currently available in the meme library."""
        self._check_auto_reload()
        return list(self._available_emotions)

    def get_emotion_prompt_text(self) -> str:
        """Generate hydration text for AI prompt listing currently available emotions."""
        if not self.config_mgr.get("memes", "enabled", True) or self.get_send_probability() <= 0:
            return ""
        emotions = self.get_available_emotions()
        if not emotions:
            return ""
        emotions_str = "、".join(emotions)
        return (
            f"【当前可用表情包情绪库】: {emotions_str}\n"
            "（表情使用规范：仅在情绪到位时偶尔使用，不要每条回复都带；句末输出上述已收录情绪的 [表情: 描述]，单次最多1个；若表达其他情绪严禁凭空捏造库外不存在的标签。）"
        )

    def match_meme(self, description: str) -> Optional[str]:
        """
        Find best matching meme image path for a description.
        Supports multi-variant random sampling (e.g. 开心, 开心1, 开心2, 开心_3, 开心(4))
        to ensure natural human-like variation.
        """
        self._check_auto_reload()
        if not description or not self.memes:
            return None

        desc = description.strip().lower()
        base_desc = re.sub(r'([\s_\-]*\d+|[\s_\-]*[\(（]\d+[\)）])$', '', desc).strip()
        if not base_desc:
            base_desc = desc

        # 1. Exact & numbered/indexed variants (e.g. "开心", "开心1", "开心2", "开心_1", "开心(2)")
        variant_pattern = re.compile(rf"^{re.escape(base_desc)}(?:[\s_\-]*\d+|[\s_\-]*[\(（]\d+[\)）])?$", re.IGNORECASE)
        tier1 = [m["path"] for m in self.memes if variant_pattern.match(m["name"])]
        if tier1:
            return random.choice(tier1)

        # 2. Prefix match (e.g. "开心狗头", "开心_cat")
        tier2 = [m["path"] for m in self.memes if m["name"].startswith(desc) or m["name"].startswith(base_desc)]
        if tier2:
            return random.choice(tier2)

        # 3. Substring match
        tier3 = [m["path"] for m in self.memes if desc in m["name"] or m["name"] in desc]
        if tier3:
            return random.choice(tier3)

        # 4. Keyword token match
        tokens = [t for t in re.split(r"[\s,，。.!！?？]+", desc) if len(t) >= 2]
        if tokens:
            tier4 = [m["path"] for m in self.memes if any(t in m["name"] for t in tokens)]
            if tier4:
                return random.choice(tier4)

        return None

    def process_reply_text(self, text: str) -> Tuple[str, List[str]]:
        """
        Extract `[表情: 描述]` or `[表情：描述]` from text.
        Always strips `[表情: ...]` tags so raw syntax never leaks to chat, then applies
        `memes.enabled` and `memes.send_probability` (0-100%) to decide whether images attach.
        """
        images = []

        def _repl(match):
            desc = match.group(1).strip()
            path = self.match_meme(desc)
            if path:
                images.append(path)
            return ""

        cleaned_text = re.sub(r"\[表情[:：]\s*([^\]]+)\]", _repl, text).strip()
        cleaned_text = re.sub(r"[ \t]+", " ", cleaned_text).strip()

        if not self.config_mgr.get("memes", "enabled", True):
            return cleaned_text, []

        prob = self.get_send_probability()
        if prob <= 0 or not images:
            return cleaned_text, []

        if prob < 100 and cleaned_text:
            if random.uniform(0.0, 100.0) >= prob:
                return cleaned_text, []

        return cleaned_text, images

    @staticmethod
    def image_to_clipboard_dib(image_path: str) -> bool:
        """Convert image and copy to clipboard (CF_DIB on Windows, PNG on Linux)."""
        if not os.path.exists(image_path):
            return False

        if sys.platform != "win32":
            from bridge.clipboard import copy_image
            return copy_image(image_path)

        try:
            im = Image.open(image_path)
            if getattr(im, "is_animated", False):
                im.seek(0)
            im = im.convert("RGB")
            im.thumbnail((1280, 1280))

            buf = io.BytesIO()
            im.save(buf, format="BMP")
            # Skip 14-byte BMP header to obtain DIB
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
                h_mem = kernel32.GlobalAlloc(0x0002 | 0x0040, len(dib_data))  # GMEM_MOVEABLE | GMEM_ZEROINIT
                ptr = kernel32.GlobalLock(h_mem)
                ctypes.memmove(ptr, dib_data, len(dib_data))
                kernel32.GlobalUnlock(h_mem)
                # CF_DIB = 8
                return bool(user32.SetClipboardData(8, h_mem))
            finally:
                user32.CloseClipboard()

        except Exception as e:
            print(f"[MemeManager] Clipboard DIB error: {e}")
            return False
