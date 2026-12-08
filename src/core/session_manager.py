#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Session Manager
Maintains mapping between WeChat chat targets (contacts/groups) and AGY conversation IDs.
"""

import os
import json
import time
import copy
import threading
from typing import Dict, Any, Optional, List

from core import runtime_paths

BASE_DIR = runtime_paths.get_data_dir()
_DEFAULT_SESSIONS_PATH = runtime_paths.get_sessions_path()
SESSIONS_PATH = _DEFAULT_SESSIONS_PATH


def _resolve_sessions_path() -> str:
    return SESSIONS_PATH if SESSIONS_PATH != _DEFAULT_SESSIONS_PATH else runtime_paths.get_sessions_path()


class SessionManager:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(SessionManager, cls).__new__(cls)
                cls._instance._init()
            return cls._instance

    def _init(self):
        self.lock = threading.RLock()
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.load()

    def load(self):
        with self.lock:
            sess_path = _resolve_sessions_path()
            if os.path.exists(sess_path):
                try:
                    with open(sess_path, "r", encoding="utf-8") as f:
                        self.sessions = json.load(f)
                except Exception as e:
                    print(f"[SessionManager] Error loading sessions: {e}")
                    self.sessions = {}
            else:
                self.sessions = {}

    def save(self):
        with self.lock:
            try:
                sess_path = _resolve_sessions_path()
                os.makedirs(os.path.dirname(sess_path), exist_ok=True)
                with open(sess_path, "w", encoding="utf-8") as f:
                    json.dump(self.sessions, f, ensure_ascii=False, indent=2)
            except Exception as e:
                print(f"[SessionManager] Error saving sessions: {e}")

    def get_session(self, chat_id: str) -> Optional[Dict[str, Any]]:
        """Get the full session dict for a given chat_id, or None if not found."""
        with self.lock:
            sess = self.sessions.get(chat_id)
            return copy.deepcopy(sess) if sess else None

    def get_conversation_id(self, chat_id: str) -> Optional[str]:
        """Get the current AGY conversation ID for a given chat."""
        with self.lock:
            sess = self.sessions.get(chat_id)
            if sess and sess.get("conversation_id"):
                return sess["conversation_id"]
            return None

    def record_activity(
        self,
        chat_id: str,
        chat_name: str,
        chat_type: str = "private",
        conversation_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Record activity for a chat and optionally update its conversation_id."""
        with self.lock:
            now = time.time()
            if chat_id not in self.sessions:
                self.sessions[chat_id] = {
                    "chat_id": chat_id,
                    "chat_name": chat_name,
                    "chat_type": chat_type,
                    "conversation_id": conversation_id or "",
                    "created_at": now,
                    "last_active_at": now,
                    "message_count": 1,
                    "conv_turns": 0
                }
            else:
                sess = self.sessions[chat_id]
                sess["chat_name"] = chat_name
                sess["chat_type"] = chat_type
                sess["last_active_at"] = now
                sess["message_count"] = sess.get("message_count", 0) + 1
                if conversation_id:
                    sess["conversation_id"] = conversation_id
            self.save()
            return copy.deepcopy(self.sessions[chat_id])

    def bind_conversation(self, chat_id: str, conversation_id: str):
        """Explicitly bind an AGY conversation ID."""
        with self.lock:
            if chat_id in self.sessions:
                old_id = self.sessions[chat_id].get("conversation_id", "")
                self.sessions[chat_id]["conversation_id"] = conversation_id
                if conversation_id != old_id:
                    self.sessions[chat_id]["conv_turns"] = 0
                self.sessions[chat_id]["last_active_at"] = time.time()
                self.save()

    def increment_conv_turn(self, chat_id: str) -> int:
        """Increment AGY turn counter for the active conversation of chat_id."""
        with self.lock:
            if chat_id in self.sessions:
                turns = int(self.sessions[chat_id].get("conv_turns", 0)) + 1
                self.sessions[chat_id]["conv_turns"] = turns
                self.save()
                return turns
            return 0

    def reset_conversation(self, chat_id: str) -> str:
        """Reset conversation memory for this chat (so next call creates fresh conversation)."""
        with self.lock:
            if chat_id in self.sessions:
                old_id = self.sessions[chat_id].get("conversation_id", "")
                self.sessions[chat_id]["conversation_id"] = ""
                self.sessions[chat_id]["conv_turns"] = 0
                self.sessions[chat_id]["last_active_at"] = time.time()
                self.save()
                return old_id
            return ""

    def list_sessions(self) -> List[Dict[str, Any]]:
        """Return all sessions sorted by last active descending."""
        with self.lock:
            items = list(self.sessions.values())
            items.sort(key=lambda x: x.get("last_active_at", 0), reverse=True)
            return copy.deepcopy(items)

    def delete_session(self, chat_id: str):
        with self.lock:
            if chat_id in self.sessions:
                del self.sessions[chat_id]
                self.save()
