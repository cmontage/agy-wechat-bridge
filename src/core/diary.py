#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Diary Module
Records group chat logs into daily Markdown files for persistence and memory.
"""

import os
import re
import time
from typing import Optional
from core import runtime_paths


class Diary:
    def __init__(self, config_manager):
        self.config_mgr = config_manager

    def get_diary_dir(self) -> str:
        custom_dir = str(self.config_mgr.get("group_chat", "diary_dir", "") or "").strip()
        if custom_dir:
            expanded = os.path.abspath(os.path.expanduser(custom_dir))
            try:
                os.makedirs(expanded, exist_ok=True)
                return expanded
            except Exception as e:
                print(f"[Diary] Failed to prepare custom diary_dir '{expanded}', falling back to default: {e}")
        return runtime_paths.get_diary_dir()

    def append_entry(self, chat_name: str, sender_name: str, content: str, timestamp: Optional[float] = None):
        """Append a message line to the group diary."""
        if not self.config_mgr.get("group_chat", "diary_enabled", True):
            return

        ts = timestamp or time.time()
        day_str = time.strftime("%Y-%m-%d", time.localtime(ts))
        time_str = time.strftime("%H:%M", time.localtime(ts))

        base_dir = self.get_diary_dir()
        day_dir = os.path.join(base_dir, day_str)
        os.makedirs(day_dir, exist_ok=True)

        # Sanitize filename
        safe_name = re.sub(r'[\\/:*?"<>|\s]+', "_", chat_name).strip("_")[:60] or "群聊"
        file_path = os.path.join(day_dir, f"{safe_name}.md")

        try:
            is_new = not os.path.exists(file_path)
            with open(file_path, "a", encoding="utf-8") as f:
                if is_new:
                    f.write(f"# {chat_name} · {day_str}\n\n")
                # Format: - 15:07 某人：消息内容
                f.write(f"- {time_str} {sender_name}：{content}\n")
        except Exception as e:
            print(f"[Diary] Error writing diary: {e}")
