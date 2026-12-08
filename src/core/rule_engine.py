#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Rule Engine
Evaluates message admissibility, permission guards, anti-looping gates,
group mention/rate-limiting rules, and command shortcuts.
"""

import time
import re
from typing import Dict, Any, List, Tuple, Optional


class RuleEngine:
    def __init__(self, config_manager, session_manager):
        self.config_mgr = config_manager
        self.session_mgr = session_manager

        # Group reply timestamps: {chat_id: [ts1, ts2, ...]}
        self.group_reply_history: Dict[str, List[float]] = {}

        # Outgoing message cache: [(text, timestamp)]
        self.recently_sent: List[Tuple[str, float]] = []

        # Last outgoing send timestamp
        self.last_outgoing_time: float = 0.0

        # Last matched group trigger reason for diagnostic logging
        self.last_trigger_reason: str = ""

    def record_outgoing(self, text: str):
        """Record an outgoing message to prevent echo/loopback."""
        now = time.time()
        self.last_outgoing_time = now
        norm_text = self._normalize_text(text)
        if norm_text:
            self.recently_sent.append((norm_text, now))
            # Keep cache within 120s
            ttl = self.config_mgr.get("anti_loop", "text_cache_ttl_seconds", 120.0)
            self.recently_sent = [(t, ts) for (t, ts) in self.recently_sent if now - ts <= ttl]

    def _normalize_text(self, text: str) -> str:
        if not text:
            return ""
        # Remove whitespace & punctuation for fingerprinting
        return re.sub(r"[\s\r\n\t]+", "", text.strip())

    def is_blocked(self, chat_name: str, nickname: str, chat_id: str, sender_id: str) -> bool:
        """Check if any identifier hits the blocklist."""
        blocklist = self.config_mgr.get("permissions", "blocklist", [])
        candidates = {str(s).strip() for s in [chat_name, nickname, chat_id, sender_id] if s and str(s).strip()}
        for b in blocklist:
            b_str = str(b).strip()
            if not b_str:
                continue
            if b_str in candidates:
                return True
            if chat_name and (b_str in chat_name.strip()):
                return True
            if chat_id and (b_str == chat_id.strip()):
                return True
        return False

    def is_master(self, sender_id: str, nickname: str = "", global_nickname: str = "") -> bool:
        """Check if sender matches any configured master wxid or nickname."""
        masters = self.config_mgr.get("permissions", "masters", [])
        candidates = {s.strip() for s in [sender_id, nickname, global_nickname] if s and s.strip()}
        for m in masters:
            m_str = str(m).strip()
            if m_str and m_str in candidates:
                return True
        return False

    def is_whitelisted(self, sender_id: str, nickname: str, chat_id: str, chat_name: str) -> bool:
        """Check if sender passes inbound whitelist (empty whitelist = allow all)."""
        whitelist = self.config_mgr.get("permissions", "inbound_whitelist", [])
        if not whitelist:
            return True
        candidates = {sender_id, nickname, chat_id, chat_name}
        for w in whitelist:
            w_str = str(w).strip()
            if w_str and w_str in candidates:
                return True
        return False

    def is_loopback_echo(self, sender_id: str, chat_id: str, text: str, my_wxid: str, status: Optional[int] = None) -> bool:
        """Detect self-messages and filehelper echoes."""
        now = time.time()
        norm_text = self._normalize_text(text)
        ttl = self.config_mgr.get("anti_loop", "text_cache_ttl_seconds", 120.0)

        # 1. Explicit outgoing status from client (status=2)
        if status == 2:
            return True

        # 2. Sender is verified as our own wxid (outgoing message)
        if my_wxid and sender_id == my_wxid:
            return True

        # 3. For filehelper: both incoming and outgoing share 'filehelper', so check echo cache & silence window
        if chat_id == "filehelper":
            silence_window = self.config_mgr.get("anti_loop", "filehelper_silence_seconds", 12.0)
            if now - self.last_outgoing_time < silence_window:
                return True
            if norm_text:
                for cached_text, cached_ts in self.recently_sent:
                    if norm_text == cached_text and now - cached_ts < ttl:
                        return True
            return False

        # 4. If sender is definitely another user (sender_id != my_wxid and status != 2),
        # an identical text is another user repeating/quoting, NEVER a self-loopback echo!
        if sender_id and my_wxid and sender_id != my_wxid:
            return False

        # 5. Fallback for indeterminate sender: check recently sent cache
        if norm_text:
            for cached_text, cached_ts in self.recently_sent:
                if norm_text == cached_text and now - cached_ts < ttl:
                    return True

        return False

    def check_group_rate_limit(self, chat_id: str) -> Tuple[bool, str]:
        """Check interval and hourly limits for group replies."""
        interval = self.config_mgr.get("group_chat", "reply_interval_seconds", 30.0)
        max_hourly = self.config_mgr.get("group_chat", "max_replies_per_hour", 6)

        if interval <= 0 and max_hourly <= 0:
            return True, ""

        now = time.time()
        hits = [t for t in self.group_reply_history.get(chat_id, []) if now - t < 3600]

        if interval > 0 and hits and (now - hits[-1] < interval):
            rem = int(interval - (now - hits[-1]))
            return False, f"群回复过于频繁，处于冷却中（需等待 {rem} 秒）"

        if max_hourly > 0 and len(hits) >= max_hourly:
            return False, f"群回复已达到每小时上限（{max_hourly}次/小时）"

        return True, ""

    def record_group_reply(self, chat_id: str):
        now = time.time()
        hits = [t for t in self.group_reply_history.get(chat_id, []) if now - t < 3600]
        hits.append(now)
        self.group_reply_history[chat_id] = hits

    def should_trigger_group(
        self,
        raw_content: str,
        chat_id: str,
        chat_name: str,
        sender_id: str,
        nickname: str = "",
        global_nickname: str = "",
        bot_names: Optional[List[str]] = None,
        is_directly_at_me: bool = False
    ) -> Tuple[bool, bool]:
        """
        Evaluate if a group message should trigger a response.
        Strict trigger rules:
        Only responds when:
        1. Directly @-mentioned or quoted (is_directly_at_me=True)
        2. Wake word / alias mentioned in raw_content
        Master in group chat MUST ALSO adhere to these rules.
        Returns: (should_respond, is_directly_mentioned)
        """
        self.last_trigger_reason = ""
        active_groups = self.config_mgr.get("group_chat", "active_groups", [])
        if active_groups:
            is_active_group = (chat_id in active_groups or chat_name in active_groups)
            if not is_active_group:
                return False, False

        if is_directly_at_me:
            self.last_trigger_reason = "被@/引用"
            return True, True

        aliases = list(self.config_mgr.get("group_chat", "aliases", []))
        configured_bot_name = (
            self.config_mgr.get_bot_name()
            if hasattr(self.config_mgr, "get_bot_name")
            else str(self.config_mgr.get("persona", "bot_name", "") or "").strip()
        )
        if configured_bot_name and configured_bot_name not in aliases:
            aliases.insert(0, configured_bot_name)
        if bot_names:
            for b in bot_names:
                if b and b not in aliases:
                    aliases.append(b)

        raw_lower = (raw_content or "").lower()
        alias_hit = False
        matched_alias = ""
        for a in aliases:
            a_clean = a.strip()
            if not a_clean:
                continue
            # Pure ASCII alphanumeric aliases (e.g. AGY, Antigravity, wlioer) require ASCII word boundaries
            # so random IDs/signatures/URLs like wxid_diiipagy8x0j22 or JagytIAN never false-trigger
            if re.fullmatch(r"[A-Za-z0-9_-]+", a_clean):
                if re.search(rf"(?<![A-Za-z0-9_]){re.escape(a_clean)}(?![A-Za-z0-9_])", raw_content or "", re.IGNORECASE):
                    alias_hit = True
                    matched_alias = a_clean
                    break
            else:
                if a_clean.lower() in raw_lower:
                    alias_hit = True
                    matched_alias = a_clean
                    break

        if alias_hit:
            self.last_trigger_reason = f"命中唤醒词:{matched_alias}"
            return True, True

        return False, False

    def check_command(self, content: str, chat_id: str) -> Optional[str]:
        """Check for command shortcuts like /new or 清空记忆."""
        clean = content.strip().lower()
        if clean in ("/new", "清空记忆", "重置对话", "/reset"):
            self.session_mgr.reset_conversation(chat_id)
            return "已为您重置当前对话记忆，开启全新交流！"
        return None
