#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tag Manager (标签问答与快捷沉淀管理器)
Manages custom tags, macro text/image responses, and master '标记【xx】' quoting registrations.
"""

import os
import re
import json
import time
import shutil
import threading
from typing import Dict, Any, List, Optional

from core import runtime_paths

BASE_DIR = runtime_paths.get_data_dir()
DATA_DIR = runtime_paths.get_storage_dir()
_DEFAULT_TAGS_FILE = runtime_paths.get_tags_path()
_DEFAULT_TAGS_IMG_DIR = runtime_paths.get_tags_img_dir()
TAGS_FILE = _DEFAULT_TAGS_FILE
TAGS_IMG_DIR = _DEFAULT_TAGS_IMG_DIR


def _resolve_tags_file() -> str:
    return TAGS_FILE if TAGS_FILE != _DEFAULT_TAGS_FILE else runtime_paths.get_tags_path()


def _resolve_tags_img_dir() -> str:
    if TAGS_IMG_DIR != _DEFAULT_TAGS_IMG_DIR:
        os.makedirs(TAGS_IMG_DIR, exist_ok=True)
        return TAGS_IMG_DIR
    return runtime_paths.get_tags_img_dir()


class TagManager:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(TagManager, cls).__new__(cls)
                cls._instance._init()
            return cls._instance

    def _init(self):
        self.lock = threading.RLock()
        self.tags: Dict[str, Dict[str, Any]] = {}
        _resolve_tags_img_dir()
        self.load()

    def load(self):
        with self.lock:
            tags_file = _resolve_tags_file()
            if os.path.exists(tags_file):
                try:
                    with open(tags_file, "r", encoding="utf-8") as f:
                        self.tags = json.load(f)
                except Exception as e:
                    print(f"[TagManager] Error loading tags.json: {e}")
                    self.tags = {}
            else:
                self.tags = {}

    def save(self):
        with self.lock:
            try:
                tags_file = _resolve_tags_file()
                os.makedirs(os.path.dirname(tags_file), exist_ok=True)
                with open(tags_file, "w", encoding="utf-8") as f:
                    json.dump(self.tags, f, ensure_ascii=False, indent=2)
            except Exception as e:
                print(f"[TagManager] Error saving tags.json: {e}")

    def add_tag(
        self,
        tag: str,
        tag_type: str,
        content: str,
        created_by: str = "",
        chat_name: str = "",
        quoted_user_id: str = "",
        quoted_nickname: str = "",
        avatar_path: str = "",
        card_path: str = "",
    ) -> bool:
        """
        Add or update a tag.
        tag_type: 'text' or 'image'
        content: text content or image file path.
        When tag_type == 'text' and quoted_nickname/quoted_user_id is supplied,
        renders and persists a quote card PNG with the quoted user's avatar & nickname.
        """
        clean_tag = str(tag).strip()
        if not clean_tag:
            return False

        with self.lock:
            final_content = content.strip() if tag_type == "text" else content
            safe_tag = re.sub(r'[\\/*?:"<>|]', "_", clean_tag)
            ts = int(time.time())

            img_dir = _resolve_tags_img_dir()

            # If image, copy to data/tags_images/
            if tag_type == "image":
                if os.path.exists(content):
                    ext = os.path.splitext(content)[1] or ".jpg"
                    dest_name = f"{safe_tag}_{ts}{ext}"
                    dest_path = os.path.join(img_dir, dest_name)
                    try:
                        shutil.copyfile(content, dest_path)
                        final_content = dest_path
                    except Exception as e:
                        print(f"[TagManager] Error copying tag image: {e}")
                        final_content = content

            stored_avatar = ""
            stored_card = card_path or ""
            if tag_type == "text" and (quoted_nickname or quoted_user_id or avatar_path):
                if avatar_path and os.path.exists(avatar_path):
                    av_dir = os.path.join(img_dir, "avatars")
                    os.makedirs(av_dir, exist_ok=True)
                    av_ext = os.path.splitext(avatar_path)[1] or ".jpg"
                    safe_uid = re.sub(r'[\\/*?:"<>|]', "_", quoted_user_id or safe_tag)
                    av_dest = os.path.join(av_dir, f"{safe_uid}_{ts}{av_ext}")
                    try:
                        shutil.copyfile(avatar_path, av_dest)
                        stored_avatar = av_dest
                    except Exception as e:
                        print(f"[TagManager] Error copying quote avatar: {e}")
                        stored_avatar = avatar_path

                if not stored_card or not os.path.exists(stored_card):
                    try:
                        from core.quote_card import render_quote_card
                        card_dest = os.path.join(img_dir, f"quote_{safe_tag}_{ts}.png")
                        stored_card = render_quote_card(
                            quote_text=final_content,
                            nickname=quoted_nickname or "群友",
                            avatar_path=stored_avatar or None,
                            output_path=card_dest,
                        )
                    except Exception as e:
                        print(f"[TagManager] Error rendering quote card: {e}")
                        stored_card = ""

            now_str = time.strftime("%Y-%m-%d %H:%M:%S")
            entry: Dict[str, Any] = {
                "tag": clean_tag,
                "type": tag_type,
                "content": final_content,
                "created_by": created_by or "主人",
                "created_at": now_str,
                "chat_name": chat_name or ""
            }
            if quoted_user_id:
                entry["quoted_user_id"] = quoted_user_id
            if quoted_nickname:
                entry["quoted_nickname"] = quoted_nickname
            if stored_avatar:
                entry["avatar_path"] = stored_avatar
            if stored_card:
                entry["card_path"] = stored_card

            self.tags[clean_tag] = entry
            self.save()
            return True

    def ensure_quote_card(self, tag: str) -> Optional[str]:
        """Return existing quote card PNG path for a quoted text tag, lazily re-rendering if needed."""
        with self.lock:
            item = self.tags.get(str(tag).strip())
            if not item or item.get("type") != "text":
                return None

            card_p = item.get("card_path", "")
            if card_p and os.path.exists(card_p):
                return card_p

            if not (item.get("quoted_nickname") or item.get("quoted_user_id") or item.get("avatar_path")):
                return None

            try:
                from core.quote_card import render_quote_card
                safe_tag = re.sub(r'[\\/*?:"<>|]', "_", item["tag"])
                card_dest = os.path.join(_resolve_tags_img_dir(), f"quote_{safe_tag}_{int(time.time())}.png")
                av_p = item.get("avatar_path", "")
                new_card = render_quote_card(
                    quote_text=item.get("content", ""),
                    nickname=item.get("quoted_nickname") or "群友",
                    avatar_path=av_p if (av_p and os.path.exists(av_p)) else None,
                    output_path=card_dest,
                )
                item["card_path"] = new_card
                self.save()
                return new_card
            except Exception as e:
                print(f"[TagManager] Error lazily rendering quote card: {e}")
                return None

    def regenerate_all_quote_cards(self) -> int:
        """Re-render all existing quoted text tags with the latest quote card layout."""
        count = 0
        with self.lock:
            from core.quote_card import render_quote_card
            for name, item in self.tags.items():
                if item.get("type") != "text":
                    continue
                if not (item.get("quoted_nickname") or item.get("quoted_user_id") or item.get("card_path")):
                    continue
                av_p = item.get("avatar_path", "")
                card_p = item.get("card_path", "")
                if not card_p:
                    safe_tag = re.sub(r'[\\/*?:"<>|]', "_", name)
                    card_p = os.path.join(TAGS_IMG_DIR, f"quote_{safe_tag}_{int(time.time())}.png")
                try:
                    new_card = render_quote_card(
                        quote_text=item.get("content", ""),
                        nickname=item.get("quoted_nickname") or "群友",
                        avatar_path=av_p if (av_p and os.path.exists(av_p)) else None,
                        output_path=card_p,
                    )
                    item["card_path"] = new_card
                    count += 1
                except Exception as e:
                    print(f"[TagManager] Error regenerating quote card for {name}: {e}")
            if count:
                self.save()
        return count

    def get_tag(self, tag: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            clean = str(tag).strip()
            return self.tags.get(clean)

    def delete_tag(self, tag: str) -> bool:
        with self.lock:
            clean = str(tag).strip()
            if clean in self.tags:
                item = self.tags.pop(clean)
                # Clean up stored image / quote card / avatar files inside TAGS_IMG_DIR
                for key in ("content", "card_path", "avatar_path"):
                    if key == "content" and item.get("type") != "image":
                        continue
                    p = item.get(key, "")
                    if p and os.path.exists(p) and os.path.abspath(p).startswith(os.path.abspath(TAGS_IMG_DIR)):
                        try:
                            os.remove(p)
                        except Exception:
                            pass
                self.save()
                return True
            return False

    def list_tags(self) -> List[Dict[str, Any]]:
        with self.lock:
            return list(self.tags.values())

    def match_tag(self, text: str) -> Optional[Dict[str, Any]]:
        """
        Check if incoming message matches or contains a registered tag.
        Priority:
        1. Exact match (with or without outer 【】/[])
        2. Embedded bracketed match (【tag】 / [tag]) anywhere in message (longest first)
        3. Substring contains match anywhere in message (longest first, ASCII word boundary for pure ASCII tags)
        """
        if not text:
            return None
        raw = text.strip()
        if not raw:
            return None

        # Strip outer brackets if present
        candidate = raw
        m = re.match(r"^[【\[](.+?)[】\]]$", raw)
        if m:
            candidate = m.group(1).strip()

        raw_lower = raw.lower()
        cand_lower = candidate.lower()

        with self.lock:
            # 1. Exact match with candidate
            if candidate in self.tags:
                return self.tags[candidate]

            # 2. Case-insensitive exact match
            for k, v in self.tags.items():
                if k.lower() == cand_lower or raw_lower == k.lower():
                    return v

            # Sort tags by length descending so more specific tags match before shorter substrings
            sorted_items = sorted(self.tags.items(), key=lambda kv: len(kv[0]), reverse=True)

            # 3. Embedded bracketed match (e.g. "来个【尿尿爱心】")
            for k, v in sorted_items:
                k_clean = k.strip()
                if not k_clean:
                    continue
                k_lower = k_clean.lower()
                if f"【{k_lower}】" in raw_lower or f"[{k_lower}]" in raw_lower:
                    return v

            # 4. Substring contains match (e.g. "发个尿尿爱心看看")
            for k, v in sorted_items:
                k_clean = k.strip()
                if not k_clean:
                    continue
                if re.fullmatch(r"[A-Za-z0-9_-]+", k_clean):
                    if re.search(rf"(?<![A-Za-z0-9_]){re.escape(k_clean)}(?![A-Za-z0-9_])", raw, re.IGNORECASE):
                        return v
                else:
                    if k_clean.lower() in raw_lower:
                        return v

        return None
