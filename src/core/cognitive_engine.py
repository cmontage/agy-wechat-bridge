#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cognitive Engine
Handles SQLite-backed persistent memory, user profiles, and TODO tracking for WeChat conversations.
Implements tag extraction, data hydration, and zero-leakage stripping.
"""

import os
import re
import json
import time
import sqlite3
import threading
from typing import Dict, Any, List, Optional, Tuple
from core import runtime_paths
from core.agy_driver import strip_leaked_thinking

BASE_DIR = runtime_paths.get_data_dir()
DATA_DIR = runtime_paths.get_storage_dir()
_DEFAULT_DB_PATH = runtime_paths.get_cognitive_db_path()
DEFAULT_DB_PATH = _DEFAULT_DB_PATH


def _resolve_db_path() -> str:
    if DEFAULT_DB_PATH != _DEFAULT_DB_PATH:
        return DEFAULT_DB_PATH
    return runtime_paths.get_cognitive_db_path()


class CognitiveEngine:
    _instance = None
    _singleton_lock = threading.Lock()

    def __new__(cls, db_path: Optional[str] = None):
        if db_path is not None:
            inst = super(CognitiveEngine, cls).__new__(cls)
            inst._initialized = False
            return inst

        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = super(CognitiveEngine, cls).__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self, db_path: Optional[str] = None):
        if getattr(self, "_initialized", False):
            return

        self.db_path = db_path or _resolve_db_path()
        self.lock = threading.RLock()
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()
        self._initialized = True

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self):
        """Create tables and indexes if they do not exist."""
        with self.lock:
            conn = self._get_connection()
            try:
                with conn:
                    # 1. User Profiles
                    conn.execute("""
                        CREATE TABLE IF NOT EXISTS user_profiles (
                            user_id TEXT PRIMARY KEY,
                            nickname TEXT,
                            tags_json TEXT,
                            updated_at REAL
                        );
                    """)

                    # 2. Long-term Memories
                    conn.execute("""
                        CREATE TABLE IF NOT EXISTS memories (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            chat_id TEXT NOT NULL,
                            content TEXT NOT NULL,
                            category TEXT DEFAULT 'general',
                            importance INTEGER DEFAULT 3,
                            is_active INTEGER DEFAULT 1,
                            created_at REAL NOT NULL
                        );
                    """)
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_chat ON memories(chat_id, is_active);")

                    # 3. TODO Tasks
                    conn.execute("""
                        CREATE TABLE IF NOT EXISTS todos (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            chat_id TEXT NOT NULL,
                            task_text TEXT NOT NULL,
                            status TEXT DEFAULT 'pending',
                            created_at REAL NOT NULL,
                            completed_at REAL
                        );
                    """)
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_todos_chat_status ON todos(chat_id, status);")
            finally:
                conn.close()

    # ==========================================
    # User Profile Operations
    # ==========================================

    def get_profile(self, user_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve user profile by wxid."""
        if not user_id:
            return None
        with self.lock:
            conn = self._get_connection()
            try:
                row = conn.execute(
                    "SELECT user_id, nickname, tags_json, updated_at FROM user_profiles WHERE user_id = ?",
                    (user_id,)
                ).fetchone()
                if not row:
                    return None

                raw_tags = []
                try:
                    raw_tags = json.loads(row["tags_json"] or "[]")
                except Exception:
                    raw_tags = []

                tag_texts = [t["tag"] if isinstance(t, dict) else str(t) for t in raw_tags]
                return {
                    "user_id": row["user_id"],
                    "nickname": row["nickname"] or "",
                    "tags": tag_texts,
                    "raw_tags": raw_tags,
                    "updated_at": row["updated_at"]
                }
            finally:
                conn.close()

    def update_profile_tag(self, user_id: str, nickname: str, tag: str, confidence: float = 1.0) -> bool:
        """Add or update a profile tag for a user."""
        if not user_id or not tag:
            return False
        tag_clean = tag.strip()
        if not tag_clean:
            return False

        with self.lock:
            conn = self._get_connection()
            try:
                now = time.time()
                row = conn.execute("SELECT tags_json, nickname FROM user_profiles WHERE user_id = ?", (user_id,)).fetchone()
                if row:
                    try:
                        tags = json.loads(row["tags_json"] or "[]")
                    except Exception:
                        tags = []

                    # Check if tag already exists (case-insensitive substring or exact match)
                    found = False
                    for item in tags:
                        if isinstance(item, dict) and item.get("tag", "").lower() == tag_clean.lower():
                            item["updated_at"] = now
                            item["confidence"] = max(item.get("confidence", 1.0), confidence)
                            found = True
                            break

                    if not found:
                        tags.append({
                            "tag": tag_clean,
                            "created_at": now,
                            "updated_at": now,
                            "confidence": confidence
                        })

                    chosen_nick = nickname.strip() if nickname.strip() else (row["nickname"] or "")
                    with conn:
                        conn.execute(
                            "UPDATE user_profiles SET nickname = ?, tags_json = ?, updated_at = ? WHERE user_id = ?",
                            (chosen_nick, json.dumps(tags, ensure_ascii=False), now, user_id)
                        )
                else:
                    new_tags = [{
                        "tag": tag_clean,
                        "created_at": now,
                        "updated_at": now,
                        "confidence": confidence
                    }]
                    with conn:
                        conn.execute(
                            "INSERT INTO user_profiles (user_id, nickname, tags_json, updated_at) VALUES (?, ?, ?, ?)",
                            (user_id, nickname.strip(), json.dumps(new_tags, ensure_ascii=False), now)
                        )
                return True
            finally:
                conn.close()

    def edit_profile_tag(self, user_id: str, old_tag: str, new_tag: str) -> bool:
        """Edit an existing profile tag in-place while preserving creation time and deduplicating."""
        if not user_id or not old_tag or not new_tag:
            return False
        old_clean = old_tag.strip()
        new_clean = new_tag.strip()
        if not old_clean or not new_clean:
            return False

        with self.lock:
            conn = self._get_connection()
            try:
                row = conn.execute("SELECT tags_json FROM user_profiles WHERE user_id = ?", (user_id,)).fetchone()
                if not row:
                    return False
                try:
                    tags = json.loads(row["tags_json"] or "[]")
                except Exception:
                    tags = []

                target_idx = -1
                for idx, item in enumerate(tags):
                    t_val = item.get("tag", "") if isinstance(item, dict) else str(item)
                    if t_val == old_clean:
                        target_idx = idx
                        break
                if target_idx < 0:
                    for idx, item in enumerate(tags):
                        t_val = item.get("tag", "") if isinstance(item, dict) else str(item)
                        if t_val.strip().lower() == old_clean.lower():
                            target_idx = idx
                            break
                if target_idx < 0:
                    return False

                now = time.time()
                orig = tags[target_idx]
                if isinstance(orig, dict):
                    edited_item = {
                        "tag": new_clean,
                        "created_at": orig.get("created_at", now),
                        "updated_at": now,
                        "confidence": orig.get("confidence", 1.0),
                    }
                else:
                    edited_item = {
                        "tag": new_clean,
                        "created_at": now,
                        "updated_at": now,
                        "confidence": 1.0,
                    }

                new_tags = []
                new_lower = new_clean.lower()
                for idx, item in enumerate(tags):
                    if idx == target_idx:
                        new_tags.append(edited_item)
                        continue
                    t_val = (item.get("tag", "") if isinstance(item, dict) else str(item)).strip()
                    if t_val.lower() == new_lower:
                        continue
                    new_tags.append(item)

                with conn:
                    conn.execute(
                        "UPDATE user_profiles SET tags_json = ?, updated_at = ? WHERE user_id = ?",
                        (json.dumps(new_tags, ensure_ascii=False), now, user_id),
                    )
                return True
            finally:
                conn.close()

    def update_profile_nickname(self, user_id: str, nickname: str) -> bool:
        """Update the stored nickname of an existing user profile."""
        if not user_id or not nickname or not nickname.strip():
            return False
        with self.lock:
            conn = self._get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        "UPDATE user_profiles SET nickname = ?, updated_at = ? WHERE user_id = ?",
                        (nickname.strip(), time.time(), user_id),
                    )
                return cur.rowcount > 0
            finally:
                conn.close()

    def delete_profile_tag(self, user_id: str, tag: str) -> bool:
        """Remove a specific tag from a user profile."""
        if not user_id or not tag:
            return False
        with self.lock:
            conn = self._get_connection()
            try:
                row = conn.execute("SELECT tags_json FROM user_profiles WHERE user_id = ?", (user_id,)).fetchone()
                if not row:
                    return False
                try:
                    tags = json.loads(row["tags_json"] or "[]")
                except Exception:
                    tags = []

                new_tags = [t for t in tags if (t.get("tag") if isinstance(t, dict) else str(t)).lower() != tag.strip().lower()]
                with conn:
                    conn.execute(
                        "UPDATE user_profiles SET tags_json = ?, updated_at = ? WHERE user_id = ?",
                        (json.dumps(new_tags, ensure_ascii=False), time.time(), user_id)
                    )
                return True
            finally:
                conn.close()

    def clear_profile(self, user_id: str) -> bool:
        """Delete an entire user profile."""
        if not user_id:
            return False
        with self.lock:
            conn = self._get_connection()
            try:
                with conn:
                    conn.execute("DELETE FROM user_profiles WHERE user_id = ?", (user_id,))
                return True
            finally:
                conn.close()

    def list_profiles(self, search: Optional[str] = None) -> List[Dict[str, Any]]:
        """List all profiles sorted by updated_at descending."""
        with self.lock:
            conn = self._get_connection()
            try:
                if search:
                    s = f"%{search.strip()}%"
                    rows = conn.execute(
                        "SELECT user_id, nickname, tags_json, updated_at FROM user_profiles "
                        "WHERE user_id LIKE ? OR nickname LIKE ? OR tags_json LIKE ? ORDER BY updated_at DESC",
                        (s, s, s)
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT user_id, nickname, tags_json, updated_at FROM user_profiles ORDER BY updated_at DESC"
                    ).fetchall()

                res = []
                for r in rows:
                    try:
                        raw_tags = json.loads(r["tags_json"] or "[]")
                    except Exception:
                        raw_tags = []
                    tag_texts = [t["tag"] if isinstance(t, dict) else str(t) for t in raw_tags]
                    res.append({
                        "user_id": r["user_id"],
                        "nickname": r["nickname"] or "",
                        "tags": tag_texts,
                        "raw_tags": raw_tags,
                        "updated_at": r["updated_at"]
                    })
                return res
            finally:
                conn.close()

    # ==========================================
    # Long-term Memory Operations
    # ==========================================

    def add_memory(self, chat_id: str, content: str, category: str = "general", importance: int = 3) -> int:
        """Insert a long-term memory entry. Returns memory id."""
        if not chat_id or not content:
            return 0
        c_clean = content.strip()
        if not c_clean:
            return 0

        with self.lock:
            conn = self._get_connection()
            try:
                # Deduplication: check if identical content was added recently (within 7 days)
                recent = conn.execute(
                    "SELECT id FROM memories WHERE chat_id = ? AND content = ? AND is_active = 1",
                    (chat_id, c_clean)
                ).fetchone()
                if recent:
                    return recent["id"]

                now = time.time()
                with conn:
                    cur = conn.execute(
                        "INSERT INTO memories (chat_id, content, category, importance, is_active, created_at) "
                        "VALUES (?, ?, ?, ?, 1, ?)",
                        (chat_id, c_clean, category.strip(), importance, now)
                    )
                    return cur.lastrowid
            finally:
                conn.close()

    def get_memories(self, chat_id: str, limit: int = 5, is_active: int = 1) -> List[Dict[str, Any]]:
        """Retrieve recent active memories for a given chat target (or global)."""
        if not chat_id:
            return []
        with self.lock:
            conn = self._get_connection()
            try:
                rows = conn.execute(
                    "SELECT id, chat_id, content, category, importance, is_active, created_at FROM memories "
                    "WHERE chat_id = ? AND is_active = ? ORDER BY importance DESC, created_at DESC LIMIT ?",
                    (chat_id, is_active, limit)
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def update_memory(
        self,
        memory_id: int,
        content: Optional[str] = None,
        is_active: Optional[int] = None,
        category: Optional[str] = None,
        importance: Optional[int] = None,
        chat_id: Optional[str] = None,
    ) -> bool:
        """Update memory content, active status, category, importance, or bound chat_id."""
        with self.lock:
            conn = self._get_connection()
            try:
                updates = []
                params = []
                if content is not None:
                    c_clean = content.strip()
                    if not c_clean:
                        return False
                    updates.append("content = ?")
                    params.append(c_clean)
                if is_active is not None:
                    updates.append("is_active = ?")
                    params.append(int(is_active))
                if category is not None:
                    updates.append("category = ?")
                    params.append(category.strip() or "general")
                if importance is not None:
                    imp_val = max(1, min(5, int(importance)))
                    updates.append("importance = ?")
                    params.append(imp_val)
                if chat_id is not None:
                    cid_clean = chat_id.strip()
                    if not cid_clean:
                        return False
                    updates.append("chat_id = ?")
                    params.append(cid_clean)
                if not updates:
                    return False
                params.append(memory_id)
                with conn:
                    cur = conn.execute(f"UPDATE memories SET {', '.join(updates)} WHERE id = ?", params)
                return cur.rowcount > 0
            finally:
                conn.close()

    def delete_memory(self, memory_id: int) -> bool:
        """Permanently delete a memory record."""
        with self.lock:
            conn = self._get_connection()
            try:
                with conn:
                    conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
                return True
            finally:
                conn.close()

    def list_memories(self, chat_id: Optional[str] = None, search: Optional[str] = None) -> List[Dict[str, Any]]:
        """List all memories with optional chat_id or search filtering."""
        with self.lock:
            conn = self._get_connection()
            try:
                sql = "SELECT id, chat_id, content, category, importance, is_active, created_at FROM memories"
                conditions = []
                params = []
                if chat_id:
                    conditions.append("chat_id = ?")
                    params.append(chat_id)
                if search:
                    s = f"%{search.strip()}%"
                    conditions.append("(content LIKE ? OR chat_id LIKE ? OR category LIKE ?)")
                    params.extend([s, s, s])

                if conditions:
                    sql += " WHERE " + " AND ".join(conditions)
                sql += " ORDER BY created_at DESC"

                rows = conn.execute(sql, params).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    # ==========================================
    # TODO Task Operations
    # ==========================================

    def add_todo(self, chat_id: str, task_text: str) -> int:
        """Create a pending TODO item if it doesn't already exist as pending."""
        if not chat_id or not task_text:
            return 0
        t_clean = task_text.strip()
        if not t_clean:
            return 0

        with self.lock:
            conn = self._get_connection()
            try:
                row = conn.execute(
                    "SELECT id FROM todos WHERE chat_id = ? AND task_text = ? AND status = 'pending'",
                    (chat_id, t_clean)
                ).fetchone()
                if row:
                    return row["id"]

                now = time.time()
                with conn:
                    cur = conn.execute(
                        "INSERT INTO todos (chat_id, task_text, status, created_at) VALUES (?, ?, 'pending', ?)",
                        (chat_id, t_clean, now)
                    )
                    return cur.lastrowid
            finally:
                conn.close()

    def complete_todo(self, chat_id: str, task_text: str) -> bool:
        """Mark a pending TODO as completed. Supports substring matching."""
        if not chat_id or not task_text:
            return False
        t_clean = task_text.strip().lower()
        now = time.time()

        with self.lock:
            conn = self._get_connection()
            try:
                # Find matching pending todos
                rows = conn.execute(
                    "SELECT id, task_text FROM todos WHERE chat_id = ? AND status = 'pending'",
                    (chat_id,)
                ).fetchall()

                matched_id = None
                for r in rows:
                    r_text = r["task_text"].strip().lower()
                    if r_text == t_clean or t_clean in r_text or r_text in t_clean:
                        matched_id = r["id"]
                        break

                if matched_id:
                    with conn:
                        conn.execute(
                            "UPDATE todos SET status = 'completed', completed_at = ? WHERE id = ?",
                            (now, matched_id)
                        )
                    return True
                return False
            finally:
                conn.close()

    def update_todo(
        self,
        todo_id: int,
        task_text: Optional[str] = None,
        status: Optional[str] = None,
        chat_id: Optional[str] = None,
    ) -> bool:
        """Update a TODO item's task text, status ('pending'/'completed'), or chat_id."""
        with self.lock:
            conn = self._get_connection()
            try:
                updates = []
                params = []
                if task_text is not None:
                    t_clean = task_text.strip()
                    if not t_clean:
                        return False
                    updates.append("task_text = ?")
                    params.append(t_clean)
                if chat_id is not None:
                    cid_clean = chat_id.strip()
                    if not cid_clean:
                        return False
                    updates.append("chat_id = ?")
                    params.append(cid_clean)
                if status is not None:
                    st = status.strip().lower()
                    if st not in ("pending", "completed"):
                        return False
                    updates.append("status = ?")
                    params.append(st)
                    if st == "pending":
                        updates.append("completed_at = NULL")
                    else:
                        updates.append("completed_at = COALESCE(completed_at, ?)")
                        params.append(time.time())
                if not updates:
                    return False
                params.append(todo_id)
                with conn:
                    cur = conn.execute(f"UPDATE todos SET {', '.join(updates)} WHERE id = ?", params)
                return cur.rowcount > 0
            finally:
                conn.close()

    def delete_todo(self, todo_id: int) -> bool:
        """Delete a todo item."""
        with self.lock:
            conn = self._get_connection()
            try:
                with conn:
                    conn.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
                return True
            finally:
                conn.close()

    def clear_todos(self, chat_id: str) -> int:
        """Clear (mark completed or delete) all pending todos for a chat. Returns count affected."""
        if not chat_id:
            return 0
        now = time.time()
        with self.lock:
            conn = self._get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        "UPDATE todos SET status = 'completed', completed_at = ? WHERE chat_id = ? AND status = 'pending'",
                        (now, chat_id)
                    )
                    return cur.rowcount
            finally:
                conn.close()

    def get_pending_todos(self, chat_id: str) -> List[Dict[str, Any]]:
        """Retrieve all active pending todos for a chat target."""
        if not chat_id:
            return []
        with self.lock:
            conn = self._get_connection()
            try:
                rows = conn.execute(
                    "SELECT id, chat_id, task_text, status, created_at FROM todos "
                    "WHERE chat_id = ? AND status = 'pending' ORDER BY created_at ASC",
                    (chat_id,)
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def list_todos(self, chat_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """List all todos with optional chat_id filtering."""
        with self.lock:
            conn = self._get_connection()
            try:
                if chat_id:
                    rows = conn.execute(
                        "SELECT id, chat_id, task_text, status, created_at, completed_at FROM todos "
                        "WHERE chat_id = ? ORDER BY status DESC, created_at DESC",
                        (chat_id,)
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT id, chat_id, task_text, status, created_at, completed_at FROM todos "
                        "ORDER BY status DESC, created_at DESC"
                    ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    # ==========================================
    # Tag Parsing, Execution & Zero-Leakage Sanitization
    # ==========================================

    def process_reply(
        self,
        raw_reply: str,
        chat_id: str,
        user_id: str = "",
        nickname: str = ""
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """
        Parses cognitive tags in raw_reply:
          [profile: 职业: 前端工程师] or [profile: 喜欢科幻电影]
          [memory: 约定周六下午打球]
          [todo: +任务] / [todo: done:任务] / [todo: clear]
        Executes database actions and returns: (clean_reply, actions_taken).
        Guarantees zero cognitive tag leaks into clean_reply.
        """
        if not raw_reply:
            return "", []

        sanitized_reply = strip_leaked_thinking(raw_reply)
        if not sanitized_reply:
            return "", []

        actions: List[Dict[str, Any]] = []

        # 1. Profile Tag Extractor: [profile: ...]
        def _extract_profile(match):
            content = match.group(1).strip()
            if content and user_id:
                self.update_profile_tag(user_id=user_id, nickname=nickname, tag=content)
                actions.append({
                    "type": "profile",
                    "user_id": user_id,
                    "nickname": nickname,
                    "detail": content
                })
            return ""

        clean_text = re.sub(r"\[profile[:：]\s*([^\]]+)\]", _extract_profile, sanitized_reply, flags=re.IGNORECASE)

        # 2. Memory Tag Extractor: [memory: ...]
        def _extract_memory(match):
            content = match.group(1).strip()
            if content and chat_id:
                # Check optional category prefix, e.g. "约定: 周六见"
                category = "general"
                c_body = content
                if ":" in content or "：" in content:
                    parts = re.split(r"[:：]", content, maxsplit=1)
                    if len(parts) == 2 and len(parts[0].strip()) <= 6:
                        category = parts[0].strip()
                        c_body = parts[1].strip()

                mem_id = self.add_memory(chat_id=chat_id, content=c_body, category=category)
                actions.append({
                    "type": "memory",
                    "chat_id": chat_id,
                    "memory_id": mem_id,
                    "category": category,
                    "detail": c_body
                })
            return ""

        clean_text = re.sub(r"\[memory[:：]\s*([^\]]+)\]", _extract_memory, clean_text, flags=re.IGNORECASE)

        # 3. TODO Tag Extractor: [todo: ...]
        def _extract_todo(match):
            content = match.group(1).strip()
            if not content or not chat_id:
                return ""

            c_lower = content.lower()
            if c_lower == "clear" or c_lower == "清空":
                count = self.clear_todos(chat_id=chat_id)
                actions.append({
                    "type": "todo",
                    "action": "clear",
                    "chat_id": chat_id,
                    "detail": f"清空了 {count} 项待办"
                })
            elif c_lower.startswith("done:") or c_lower.startswith("done："):
                task = content[5:].strip()
                ok = self.complete_todo(chat_id=chat_id, task_text=task)
                actions.append({
                    "type": "todo",
                    "action": "complete",
                    "chat_id": chat_id,
                    "detail": f"已完成: {task} ({'成功' if ok else '未找到原待办'})"
                })
            elif c_lower.startswith("del:") or c_lower.startswith("del："):
                task = content[4:].strip()
                # Find and delete matching
                todos = self.get_pending_todos(chat_id=chat_id)
                for t in todos:
                    if task.lower() in t["task_text"].lower():
                        self.delete_todo(t["id"])
                        break
                actions.append({
                    "type": "todo",
                    "action": "delete",
                    "chat_id": chat_id,
                    "detail": f"删除待办: {task}"
                })
            else:
                # Add task: +task or plain task
                task = content[1:].strip() if content.startswith("+") else content
                tid = self.add_todo(chat_id=chat_id, task_text=task)
                actions.append({
                    "type": "todo",
                    "action": "add",
                    "chat_id": chat_id,
                    "todo_id": tid,
                    "detail": f"新增待办: {task}"
                })
            return ""

        clean_text = re.sub(r"\[todo[:：]\s*([^\]]+)\]", _extract_todo, clean_text, flags=re.IGNORECASE)

        # 4. Zero-leakage cleanup & normalization
        # Remove any residual orphaned brackets or tags like [profile] or [memory]
        clean_text = re.sub(r"\[(profile|memory|todo)[^\]]*\]", "", clean_text, flags=re.IGNORECASE)

        # Normalize linebreaks and whitespace
        lines = [line.strip() for line in clean_text.splitlines() if line.strip()]
        clean_text = "\n".join(lines).strip()

        return clean_text, actions
