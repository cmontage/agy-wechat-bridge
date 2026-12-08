#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bridge Coordinator
The master orchestrator connecting WeChat events, rule evaluations,
AGY execution, meme replacements, outbox sending, and GUI event dispatches.
"""

import os
import sys
import re
import time
import queue
import random
import threading
import traceback
from typing import Dict, Any, Optional, Callable, List, Tuple

from core.config_manager import ConfigManager, DEFAULT_REPEAT_ROASTS
from core import runtime_paths
from core.session_manager import SessionManager
from core.rule_engine import RuleEngine
from core.prompt_assembler import PromptAssembler
from core.cognitive_engine import CognitiveEngine
from core.diary import Diary
from core.agy_driver import AgyDriver
from core.tag_manager import TagManager
from bridge.worker_factory import create_wechat_worker
from bridge.meme_manager import MemeManager


class BridgeCoordinator:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(BridgeCoordinator, cls).__new__(cls)
                cls._instance._init()
            return cls._instance

    def _init(self):
        self.config_mgr = ConfigManager()
        self.session_mgr = SessionManager()
        self.cognitive_engine = CognitiveEngine()
        self.rule_engine = RuleEngine(self.config_mgr, self.session_mgr)
        self.meme_mgr = MemeManager(self.config_mgr)
        self.prompt_assembler = PromptAssembler(self.config_mgr, self.cognitive_engine, self.meme_mgr)
        self.diary = Diary(self.config_mgr)

        self.agy_driver = AgyDriver(
            cli_path=self.config_mgr.get("agy", "cli_path", "agy"),
            timeout=self.config_mgr.get("agy", "timeout_seconds", 90)
        )

        self.wechat_worker = create_wechat_worker(logger=self._log)
        self.tag_mgr = TagManager()

        self.is_running = False
        self.message_queue = queue.Queue()
        self.worker_thread = None
        self.proactive_thread = None

        self.recent_triggered_msgs: Dict[str, Tuple[str, float]] = {}
        self.group_repeat_tracker: Dict[str, Dict[str, Any]] = {}
        self.group_chat_activity: Dict[str, Dict[str, Any]] = {}
        self.recent_user_images: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._wechat_logged_out_alerted = False
        self._logged_out_streak: int = 0
        self._logout_forensics_captured: bool = False
        self._last_wan_probe_time: float = 0.0
        self._proactive_next_jitter: Dict[str, float] = {}
        self._last_keepawake_time: float = 0.0

        # Stats
        self.stats = {
            "received_count": 0,
            "processed_count": 0,
            "replied_count": 0,
            "ignored_count": 0,
            "start_time": 0.0
        }

        # Event listeners for GUI
        self.log_callbacks: List[Callable[[str], None]] = []
        self.status_callbacks: List[Callable[[Dict[str, Any]], None]] = []
        self.message_callbacks: List[Callable[[Dict[str, Any]], None]] = []

    def _log(self, text: str):
        t_str = time.strftime("%H:%M:%S")
        full_line = f"[{t_str}] {text}"
        try:
            print(full_line, flush=True)
        except Exception:
            try:
                enc = getattr(sys.stdout, "encoding", "utf-8") or "utf-8"
                safe_line = full_line.encode(enc, errors="replace").decode(enc, errors="replace")
                print(safe_line, flush=True)
            except Exception:
                pass
        try:
            log_path = runtime_paths.get_log_path()
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(full_line + "\n")
        except Exception:
            pass
        for cb in self.log_callbacks:
            try:
                cb(full_line)
            except Exception:
                pass

    def add_log_callback(self, cb: Callable[[str], None]):
        if cb not in self.log_callbacks:
            self.log_callbacks.append(cb)

    def add_status_callback(self, cb: Callable[[Dict[str, Any]], None]):
        if cb not in self.status_callbacks:
            self.status_callbacks.append(cb)

    def add_message_callback(self, cb: Callable[[Dict[str, Any]], None]):
        if cb not in self.message_callbacks:
            self.message_callbacks.append(cb)

    def emit_status(self):
        status = {
            "is_running": self.is_running,
            "wechat_connected": self.wechat_worker.is_connected,
            "wechat_listening": self.wechat_worker.is_listening,
            "my_wxid": self.wechat_worker.my_wxid,
            "my_nickname": self.wechat_worker.my_nickname,
            "dry_run": self.config_mgr.get("general", "dry_run", True),
            "stats": self.stats
        }
        for cb in self.status_callbacks:
            try:
                cb(status)
            except Exception:
                pass

    # ------------------ Lifecycle ------------------

    def start_bridge(self) -> Tuple[bool, str]:
        """Start WeChat connection and processing worker."""
        if self.is_running:
            return True, "桥接已在运行中"

        self._log("正在启动桥接服务...")
        self.start_time = time.time()
        self.stats["start_time"] = self.start_time

        # 1. Update AGY Driver settings
        self.agy_driver.cli_path = self.config_mgr.get("agy", "cli_path", "agy")
        self.agy_driver.timeout = self.config_mgr.get("agy", "timeout_seconds", 90)

        # 2. Connect WeChat
        ok, msg = self.wechat_worker.connect()
        if not ok:
            self._log(f"微信连接失败: {msg}")
            return False, msg

        # 3. Start WeChat Listener
        ok = self.wechat_worker.start_listener(self._on_raw_message)
        if not ok:
            self._log("启动微信消息监听失败")
            return False, "启动微信消息监听失败"

        # 4. Start processing queue worker & proactive chat loop
        self.is_running = True
        self._sync_group_activity_from_db()

        if not hasattr(self, "worker_thread") or not self.worker_thread or not self.worker_thread.is_alive():
            self.worker_thread = threading.Thread(target=self._queue_worker_loop, daemon=True)
            self.worker_thread.start()

        if not hasattr(self, "proactive_thread") or not self.proactive_thread or not self.proactive_thread.is_alive():
            self.proactive_thread = threading.Thread(target=self._proactive_chat_loop, daemon=True)
            self.proactive_thread.start()

        # 5. Pre-warm AGY persistent worker in background for instant response
        self.agy_driver.prewarm(
            model=self.config_mgr.get("agy", "model") or None,
            effort=self.config_mgr.get("agy", "effort") or None,
            skip_permissions=self.config_mgr.get("agy", "skip_permissions", True),
            extra_args=self.config_mgr.get("agy", "extra_args") or None,
            logger=self._log
        )

        self._log("桥接服务已成功就绪！")
        self.emit_status()
        return True, "桥接已启动"

    def stop_bridge(self):
        """Stop WeChat bridge and queue worker."""
        if not self.is_running:
            return
        self._log("正在停止桥接服务...")
        self.is_running = False
        self.wechat_worker.stop_listener()
        self.agy_driver.close()
        if hasattr(self, "worker_thread") and self.worker_thread and self.worker_thread.is_alive():
            try:
                self.worker_thread.join(timeout=2.0)
            except Exception:
                pass
        self.emit_status()
        self._log("桥接服务已停止")

    # ------------------ Message Pipeline ------------------

    def _on_raw_message(self, raw_msg: Dict[str, Any]):
        """Raw message callback from WeChat Listener."""
        if not self.is_running:
            return
        self.message_queue.put(raw_msg)

    def _queue_worker_loop(self):
        """Worker loop processing messages from queue."""
        while self.is_running:
            try:
                raw_msg = self.message_queue.get(timeout=1.0)
            except queue.Empty:
                continue

            try:
                self._process_single_message(raw_msg)
            except Exception as e:
                self._log(f"处理消息异常: {e}\n{traceback.format_exc()}")
            finally:
                self.message_queue.task_done()

    def _process_single_message(self, msg: Dict[str, Any]):
        username = msg.get("username") or ""
        raw_content = msg.get("content") or ""
        msg_type = msg.get("type") or ""
        create_time = float(msg.get("create_time") or 0)
        sender_id = msg.get("sender_id")
        sender = msg.get("sender_username") or ""

        if not username:
            return

        is_group = username.endswith("@chatroom")
        chat_name = self.wechat_worker.get_display_name(username) or username
        msg_status = msg.get("status")
        origin_source = msg.get("origin_source")
        is_self_sent = (msg_status == 2) or (origin_source == 1) or (sender == self.wechat_worker.my_wxid)

        global_sender_name = ""
        if is_group:
            # 1. Extract true sender from group raw content: "wxid_xxx:\nbody"
            extracted_sender, body_content = self.wechat_worker.extract_group_sender_and_content(raw_content)
            if is_self_sent:
                sender = self.wechat_worker.my_wxid
                sender_name = self.wechat_worker.my_nickname or "wlioer"
                global_sender_name = sender_name
                chat_tag = f"[{chat_name} | {sender_name}]"
            else:
                if extracted_sender:
                    sender = extracted_sender
                    raw_content = body_content
                # In-group display name (e.g. 骏皇 / 小废)
                sender_name = self.wechat_worker.get_display_name(sender, chat_id=username) or "群成员"
                # Global WeChat nickname for master check
                global_sender_name = self.wechat_worker.get_display_name(sender) or ""
                chat_tag = f"[{chat_name} | {sender_name}]"
        else:
            # Private 1-on-1 chat
            if is_self_sent:
                sender = self.wechat_worker.my_wxid
                sender_name = self.wechat_worker.my_nickname or "我"
                chat_tag = f"[{chat_name} | 我]"
            else:
                sender = username
                sender_name = chat_name
                chat_tag = f"[{chat_name}]"
            global_sender_name = sender_name

        # Check if this is a quote / refer message (appmsg type 57)
        quote_info = self.wechat_worker.parse_quote_message(raw_content)
        is_quote = quote_info is not None
        quoted_me = False

        # Check if this is a forwarded chat history record (appmsg type 19 / 24 / recorditem)
        chat_record = self.wechat_worker.parse_chat_record(raw_content)
        is_chat_record = chat_record is not None

        # Candidate bot identifiers
        configured_bot_name = self.config_mgr.get_bot_name()
        display_bot_name = configured_bot_name or "小皇"
        bot_group_name = self.wechat_worker.get_display_name(self.wechat_worker.my_wxid, chat_id=username) if is_group else ""
        if configured_bot_name:
            raw_candidates = [configured_bot_name, self.wechat_worker.my_nickname, bot_group_name] + list(self.config_mgr.get("group_chat", "aliases", []))
        else:
            raw_candidates = [self.wechat_worker.my_nickname, bot_group_name, "小皇", "小黄", "wlioer"] + list(self.config_mgr.get("group_chat", "aliases", []))
        candidate_bot_names = list(dict.fromkeys(x for x in raw_candidates if x))

        # Check if this is a pat / 拍一拍 (type 62) targeting the bot
        is_pat = False
        pat_title = ""
        if ("<type>62</type>" in raw_content or "<patinfo>" in raw_content) and ("拍了拍" in raw_content or "<pattedusername>" in raw_content):
            m_patted = re.search(r"<pattedusername>(.*?)</pattedusername>", raw_content)
            m_title = re.search(r"<title>(.*?)</title>", raw_content)
            patted_usr = m_patted.group(1).strip() if m_patted else ""
            pat_title = m_title.group(1).strip() if m_title else ""
            if (patted_usr and patted_usr == self.wechat_worker.my_wxid) or (pat_title and any(bn and bn in pat_title for bn in candidate_bot_names)):
                is_pat = True

        if is_quote:
            msg_type = "引用"
            user_title = quote_info.get("title", "")
            ref_usr = quote_info.get("ref_chatusr", "")
            ref_disp = quote_info.get("ref_display", "")
            ref_cnt = quote_info.get("ref_content", "")
            ref_type_q = quote_info.get("ref_type", "")

            # Check if quoting the bot: prefer exact wxid comparison when both IDs are known
            my_wxid = self.wechat_worker.my_wxid or ""
            if ref_usr and my_wxid:
                quoted_me = (ref_usr == my_wxid)
            else:
                quoted_me = any(
                    bn and (bn.lower() == ref_disp.lower() or (not re.fullmatch(r"[A-Za-z0-9_-]+", bn) and bn in ref_disp))
                    for bn in candidate_bot_names
                )

            clean_user_text = self.wechat_worker.clean_message_text(user_title)
            if ref_type_q == "47" or "<emoji" in ref_cnt:
                ref_summary = "[动画表情]"
            elif ref_type_q == "3" or "<img " in ref_cnt:
                ref_summary = "[图片]"
            elif ref_type_q == "34" or "<voicemsg" in ref_cnt:
                ref_summary = "[语音]"
            elif ref_cnt.lstrip().startswith(("<?xml", "<msg")):
                m_inner_t = re.search(r"<title>(.*?)</title>", ref_cnt, re.DOTALL)
                inner_t = m_inner_t.group(1).strip() if m_inner_t else ""
                ref_summary = (inner_t[:60] + ("..." if len(inner_t) > 60 else "")) if inner_t else "[媒体/卡片消息]"
            else:
                ref_summary = ref_cnt[:60] + ("..." if len(ref_cnt) > 60 else "")
            if not ref_summary:
                ref_summary = "图片/媒体"

            if quoted_me:
                quote_prefix = f"「引用{display_bot_name}的发言：“{ref_summary}”」 "
            else:
                quoted_who = ref_disp or self.wechat_worker.get_display_name(ref_usr, chat_id=username) or "某人"
                quote_prefix = f"「引用 {quoted_who}：“{ref_summary}”」 "

            clean_content = (quote_prefix + (clean_user_text or "在吗？")).strip()
        elif is_chat_record:
            msg_type = "文本"
            rec_title = chat_record.get("title", "合并转发的聊天记录")
            rec_cnt = chat_record.get("content", "")
            clean_content = f"【{rec_title}】:\n{rec_cnt}".strip()
        elif is_pat:
            msg_type = "文本"
            clean_content = f"【拍一拍】: {pat_title or f'有人拍了拍{display_bot_name}'}"
        else:
            # Clean regular message text
            clean_content = self.wechat_worker.clean_message_text(raw_content)

        # Check @-mention and wake-words ONLY against the user's actual typed text
        # (never against quote XML metadata like <chatusr>, <fromusername>, <signature>, or quoted old text)
        if is_quote:
            trigger_text = user_title
        elif is_chat_record:
            trigger_text = ""
        elif is_pat:
            trigger_text = pat_title
        else:
            trigger_text = raw_content

        is_at_me = quoted_me or is_pat
        trigger_lower = trigger_text.lower()
        if not is_at_me and is_group and trigger_text:
            for bn in candidate_bot_names:
                bn_lower = bn.lower().strip()
                if f"@{bn_lower}" in trigger_lower or f"@{bn_lower}\u2005" in trigger_text or f"@{bn_lower} " in trigger_lower:
                    is_at_me = True
                    break

        # Check if sender is master
        is_master = self.rule_engine.is_master(sender, sender_name, global_sender_name)

        # 0. Skip historical backlog created before bridge startup
        start_time = getattr(self, "start_time", 0) or self.stats.get("start_time", 0)
        min_allowed_time = start_time - 3.0  # 3s tolerance for startup latency
        now = time.time()

        if create_time:
            if start_time > 0 and create_time < min_allowed_time:
                # Silently discard historical backlog created prior to starting the bridge
                self.stats["ignored_count"] += 1
                return

        # If user ONLY sent "@神秘人小皇" without any extra text:
        if not clean_content and is_at_me:
            clean_content = "在吗？"

        # Update received stats & emit immediately
        self.stats["received_count"] += 1
        self.emit_status()

        # Record group activity immediately for ALL incoming messages (except blocked chats)
        if is_group and not self.rule_engine.is_blocked(chat_name, sender_name, username, sender):
            is_self = (sender == self.wechat_worker.my_wxid or sender_name == (self.wechat_worker.my_nickname or "wlioer"))
            if username not in self.group_chat_activity:
                self.group_chat_activity[username] = {
                    "chat_name": chat_name,
                    "last_msg_time": time.time(),
                    "last_reply_time": time.time(),
                    "unread_count": 0,
                    "last_is_self": is_self
                }
            self.group_chat_activity[username]["last_msg_time"] = time.time()
            self.group_chat_activity[username]["chat_name"] = chat_name
            self.group_chat_activity[username]["last_is_self"] = is_self
            if not is_self:
                self.group_chat_activity[username]["unread_count"] += 1
            else:
                self.group_chat_activity[username]["last_reply_time"] = time.time()
                self.group_chat_activity[username]["unread_count"] = 0

        # Record lightweight metadata for inbound images (zero disk I/O) for on-demand follow-up vision
        if (
            msg_type == "图片"
            and not is_self_sent
            and sender
            and not self.rule_engine.is_blocked(chat_name, sender_name, username, sender)
        ):
            self.recent_user_images[(username, sender)] = {
                "local_id": msg.get("local_id"),
                "svrid": str(msg.get("server_id") or ""),
                "create_time": create_time or now,
                "raw_content": raw_content,
                "ts": now,
            }
            if len(self.recent_user_images) > 100:
                cutoff = now - 300.0
                self.recent_user_images = {
                    k: v for k, v in self.recent_user_images.items()
                    if float(v.get("ts") or 0) >= cutoff
                }

        # Check if non-text or XML system message (allow parsed chat records and pats)
        is_non_text = (msg_type not in ["文本", "引用"]) or (clean_content and clean_content.startswith("<") and not is_chat_record and not is_pat)
        if is_non_text or not clean_content:
            preview = f"[{msg_type}]" if is_non_text else "[空文本]"
            self._log(f"📥 收到消息 {chat_tag}: {preview}")
            self._log(f"ℹ️ 非纯文本或空内容，跳过自动处理: {chat_tag} ({msg_type})")
            self.stats["ignored_count"] += 1
            self.emit_status()
            return

        # Immediate inbound log for text
        self._log(f"📥 收到消息 {chat_tag}: {clean_content[:50]}")

        # 2. Anti-looping and self-message checks
        if self.rule_engine.is_loopback_echo(sender, username, clean_content, self.wechat_worker.my_wxid, status=msg_status):
            self._log(f"ℹ️ 跳过自发消息或回环消息: {chat_tag}")
            self.stats["ignored_count"] += 1
            self.emit_status()
            return

        # 2.1 Master switch check
        if not self.config_mgr.get("general", "enabled", True):
            self._log(f"ℹ️ 总开关未开启（仅记录不触发AI回复）: {chat_tag}")
            self.stats["ignored_count"] += 1
            self.emit_status()
            return

        # 3. Blocklist check
        if self.rule_engine.is_blocked(chat_name, sender_name, username, sender):
            self._log(f"🚫 命中黑名单，已拦截: {chat_tag}")
            self.stats["ignored_count"] += 1
            self.emit_status()
            return

        # 3.1 Master '标记【xx】' Hook: register custom text or image/emoji tag from quoted message
        if is_master and is_quote:
            m_tag = re.search(r"标记\s*[【\[](.+?)[】\]]", clean_user_text or user_title)
            if m_tag:
                tag_name = m_tag.group(1).strip()
                ref_type = quote_info.get("ref_type", "")
                ref_svrid = quote_info.get("ref_svrid", "")
                ref_createtime = quote_info.get("ref_createtime", "")
                ref_content = quote_info.get("ref_content", "")

                is_emoji_ref = (ref_type == "47") or ("<emoji" in ref_content)
                is_image_ref = (ref_type == "3") or ("<img " in ref_content) or (not ref_content)
                is_raw_xml = ref_content.lstrip().startswith(("<msg", "<?xml")) or ("<emoji" in ref_content)

                img_path = None
                if is_emoji_ref:
                    img_path = self.wechat_worker.extract_quoted_emoji(ref_content)
                if not img_path and (is_image_ref or is_emoji_ref):
                    img_path = self.wechat_worker.find_quoted_image(username, svrid=ref_svrid, createtime=ref_createtime)

                if img_path and os.path.exists(img_path):
                    self.tag_mgr.add_tag(tag=tag_name, tag_type="image", content=img_path, created_by=sender_name, chat_name=chat_name)
                    label_kind = "表情包" if is_emoji_ref else "图片"
                    self._log(f"🏷️ [TagManager] 主人标记{label_kind}标签【{tag_name}】: {img_path}")
                    self._dispatch_reply(username, chat_name, f"妥了，{label_kind}标签【{tag_name}】给你存下了。")
                    return
                elif ref_content and not is_raw_xml and not is_emoji_ref and not is_image_ref:
                    ref_fromusr = quote_info.get("ref_fromusr", "")
                    ref_wxid = quote_info.get("ref_chatusr", "") or (
                        ref_fromusr if (ref_fromusr and not ref_fromusr.endswith("@chatroom")) else ""
                    )
                    ref_nick = self.wechat_worker.get_quoted_display_name(
                        username, ref_wxid, quote_info.get("ref_display", "")
                    )
                    avatar_path = self.wechat_worker.get_user_avatar(ref_wxid) if ref_wxid else None
                    self.tag_mgr.add_tag(
                        tag=tag_name,
                        tag_type="text",
                        content=ref_content,
                        created_by=sender_name,
                        chat_name=chat_name,
                        quoted_user_id=ref_wxid,
                        quoted_nickname=ref_nick,
                        avatar_path=avatar_path or "",
                    )
                    self._log(f"🏷️ [TagManager] 主人标记语录标签【{tag_name}】({ref_nick}): {ref_content}")
                    self._dispatch_reply(username, chat_name, f"妥了，语录标签【{tag_name}】给你记下了。")
                    return
                else:
                    self._log(f"⚠️ [TagManager] 标记【{tag_name}】失败: ref_type={ref_type}, 无法提取媒体内容")
                    self._dispatch_reply(username, chat_name, f"没找着被引用的表情包、图片或有效文本，标记【{tag_name}】失败了。")
                    return

        # 3.2 Tag Match Hook: Anyone sending a message containing a registered tag outputs its preset content instantly
        tag_match_text = clean_user_text if is_quote else clean_content
        matched_tag = self.tag_mgr.match_tag(tag_match_text)
        if matched_tag:
            self._log(f"🏷️ 命中标签【{matched_tag['tag']}】({matched_tag['type']})，直接输出预设内容")
            if matched_tag["type"] == "text":
                tag_content = matched_tag.get("content", "")
                # Auto-heal legacy tags that accidentally stored raw WeChat <emoji> XML as text
                if "<emoji" in tag_content:
                    recovered_img = self.wechat_worker.extract_quoted_emoji(tag_content)
                    if recovered_img and os.path.exists(recovered_img):
                        self.tag_mgr.add_tag(
                            tag=matched_tag["tag"],
                            tag_type="image",
                            content=recovered_img,
                            created_by=matched_tag.get("created_by", ""),
                            chat_name=matched_tag.get("chat_name", ""),
                        )
                        upgraded = self.tag_mgr.get_tag(matched_tag["tag"])
                        send_path = upgraded["content"] if upgraded else recovered_img
                        self._log(f"🔧 [TagManager] 自动修复旧表情XML标签【{matched_tag['tag']}】-> {send_path}")
                        self._dispatch_reply(username, chat_name, "", images=[send_path])
                    else:
                        self._log(f"🚫 [TagManager] 标签【{matched_tag['tag']}】内容为无效表情XML且下载失败，已拦截发送")
                elif tag_content.lstrip().startswith(("<msg", "<?xml")):
                    self._log(f"🚫 [TagManager] 标签【{matched_tag['tag']}】内容为原始XML，已拦截发送")
                else:
                    quote_card_path = self.tag_mgr.ensure_quote_card(matched_tag["tag"])
                    if quote_card_path and os.path.exists(quote_card_path):
                        self._dispatch_reply(username, chat_name, "", images=[quote_card_path])
                    else:
                        self._dispatch_reply(username, chat_name, tag_content)
            elif matched_tag["type"] == "image":
                img_p = matched_tag["content"]
                if os.path.exists(img_p):
                    self._dispatch_reply(username, chat_name, "", images=[img_p])
                else:
                    self._dispatch_reply(username, chat_name, f"[图片标签【{matched_tag['tag']}】文件丢失: {img_p}]")
            return

        # 4. Group diary recording
        if is_group:
            self.diary.append_entry(chat_name, sender_name, clean_content, create_time)

        # 5. Whitelist check
        if not is_master and not self.rule_engine.is_whitelisted(sender, sender_name, username, chat_name):
            self._log(f"🔒 未在入站白名单中，已忽略: {chat_tag}")
            self.stats["ignored_count"] += 1
            self.emit_status()
            return

        # 5.5 Group Chat Repeat / Echo Buster (Catches repeats BEFORE strict group trigger check)
        rb_cfg = self.config_mgr.get("group_chat", "repeat_buster", {}) or {}
        rb_enabled = bool(rb_cfg.get("enabled", True))
        now_t = time.time()
        if rb_enabled and is_group and clean_content:
            rb_trigger_count = max(2, int(rb_cfg.get("trigger_count", 2) or 2))
            rb_window = max(10, int(rb_cfg.get("window_seconds", 180) or 180))
            rb_mode = str(rb_cfg.get("mode", "random") or "random")
            raw_roasts = rb_cfg.get("roast_replies")
            roast_options = [
                str(x).strip()
                for x in (raw_roasts if isinstance(raw_roasts, list) else DEFAULT_REPEAT_ROASTS)
                if str(x).strip()
            ]
            norm_content = re.sub(r"[\s\W_]+", "", clean_content).lower()
            if norm_content:
                rep_info = self.group_repeat_tracker.get(username)
                if rep_info and rep_info.get("norm") == norm_content and (now_t - rep_info.get("time", 0) < rb_window):
                    rep_info["time"] = now_t
                    rep_info["count"] = rep_info.get("count", 1) + 1
                    rep_info.setdefault("senders", set()).add(sender)
                    if not rep_info.get("replied") and rep_info["count"] >= rb_trigger_count:
                        rep_info["replied"] = True
                        if rb_mode == "echo_only" or not roast_options:
                            use_echo = True
                        elif rb_mode == "roast_only":
                            use_echo = False
                        else:
                            use_echo = (random.choice([1, 2]) == 1)

                        if use_echo:
                            reply_text = clean_content
                            self._log(f"🔁 检测到群聊复读: [{clean_content}] (第{rep_info['count']}条) -> 秒回跟随复读")
                        else:
                            reply_text = random.choice(roast_options)
                            self._log(f"🔁 检测到群聊复读: [{clean_content}] (第{rep_info['count']}条) -> 秒回复读机吐槽: {reply_text}")

                        self._dispatch_reply(username, chat_name, reply_text)
                        self.rule_engine.record_group_reply(username)
                        return
                else:
                    self.group_repeat_tracker[username] = {
                        "norm": norm_content,
                        "text": clean_content,
                        "time": now_t,
                        "count": 1,
                        "senders": {sender},
                        "replied": False
                    }

        # 6. Group chat trigger rules (Strict: Quote / @ / Wake-words only)
        at_me = True
        if is_group:
            should_respond, directly_mentioned = self.rule_engine.should_trigger_group(
                trigger_text, username, chat_name, sender, sender_name,
                global_nickname=global_sender_name,
                bot_names=candidate_bot_names,
                is_directly_at_me=is_at_me
            )
            if not should_respond:
                self._log(f"ℹ️ 群聊未触发回复条件 (未被@、未被引用且未命中唤醒词): {chat_tag}")
                self.stats["ignored_count"] += 1
                self.emit_status()
                return
            at_me = directly_mentioned
            reason = getattr(self.rule_engine, "last_trigger_reason", "") or "未知"
            self._log(f"🎯 群聊命中触发条件 ({reason}): {chat_tag}")
            if username in self.group_chat_activity:
                self.group_chat_activity[username]["last_reply_time"] = time.time()

        # 6.2 Sequential queue pacing & rate limiting
        if is_group:
            interval = self.config_mgr.get("group_chat", "reply_interval_seconds", 30.0)
            hits = [t for t in self.rule_engine.group_reply_history.get(username, []) if now_t - t < 3600]
            if interval > 0 and hits:
                elapsed = now_t - hits[-1]
                if elapsed < interval:
                    # If multiple triggers queue up, pace them with a short pause (up to 4s) rather than dropping them
                    wait_sec = min(interval - elapsed, 4.0)
                    if wait_sec > 0.5:
                        time.sleep(wait_sec)

        # 7. Check shortcut commands (/new, etc.)
        cmd_reply = self.rule_engine.check_command(clean_content, username)
        if cmd_reply:
            self._log(f"⚡ 触发快捷指令: {clean_content} -> {cmd_reply}")
            self._dispatch_reply(username, chat_name, cmd_reply)
            return

        # 8. Record session activity & fetch AGY conversation ID (with auto-rotation)
        chat_type_str = "group" if is_group else "private"
        sess = self.session_mgr.record_activity(username, chat_name, chat_type_str)
        conv_id = sess.get("conversation_id") or None
        max_turns = int(self.config_mgr.get("agy", "max_conversation_turns", 40) or 40)
        if conv_id and max_turns > 0 and sess.get("conv_turns", 0) >= max_turns:
            self._log(f"🔄 会话 {conv_id} 已达轮次上限({max_turns})，自动轮转新会话防上下文污染...")
            self.session_mgr.reset_conversation(username)
            conv_id = None
        is_first_turn = not bool(conv_id)

        # 9. Assemble Prompt
        group_context = []
        if is_group:
            ctx_limit = self.config_mgr.get("group_chat", "context_history_count", 6)
            group_context = self.wechat_worker.get_group_recent_context(username, chat_name, limit=ctx_limit)

        # 9.1 On-demand vision image resolution (only after all trigger gates pass)
        vision_img_path = None
        if self.config_mgr.get("vision", "enabled", True):
            quoted_is_img = is_quote and (
                quote_info.get("ref_type") in ("3", "47")
                or "<img " in (quote_info.get("ref_content") or "")
                or "<emoji" in (quote_info.get("ref_content") or "")
            )
            if quoted_is_img:
                ref_cnt_v = quote_info.get("ref_content") or ""
                is_emoji_v = (quote_info.get("ref_type") == "47") or ("<emoji" in ref_cnt_v)
                vision_img_path = self.wechat_worker.resolve_message_image(
                    username,
                    svrid=quote_info.get("ref_svrid", ""),
                    createtime=quote_info.get("ref_createtime", ""),
                    ref_content=ref_cnt_v,
                    is_emoji=is_emoji_v,
                )
            elif not is_quote and sender:
                cached_img = self.recent_user_images.get((username, sender))
                if cached_img:
                    win_sec = float(self.config_mgr.get("vision", "followup_window_seconds", 60) or 60)
                    if (time.time() - float(cached_img.get("ts") or 0)) <= win_sec:
                        self.recent_user_images.pop((username, sender), None)
                        ct_val = cached_img.get("create_time")
                        vision_img_path = self.wechat_worker.resolve_message_image(
                            username,
                            local_id=cached_img.get("local_id"),
                            svrid=cached_img.get("svrid", ""),
                            createtime=str(int(ct_val)) if ct_val else "",
                            ref_content=cached_img.get("raw_content", ""),
                            is_emoji=False,
                        )
                    else:
                        self.recent_user_images.pop((username, sender), None)

            if vision_img_path:
                self._log(f"👁️ [按需识图] 已提取关联图片供 AI 查看: {os.path.basename(vision_img_path)}")
            elif quoted_is_img:
                self._log("⚠️ [按需识图] 引用了图片/表情但未能提取本地文件，按纯文本继续回复")

        prompt = self.prompt_assembler.assemble(
            message=clean_content,
            sender_name=sender_name,
            sender_id=sender,
            chat_name=chat_name,
            is_group=is_group,
            is_master=is_master,
            at_me=at_me,
            group_context_lines=group_context,
            is_first_turn=is_first_turn,
            chat_id=username,
            vision_image_path=vision_img_path,
        )

        # 10. Execute via Antigravity
        self.stats["processed_count"] += 1
        self._log(f"🤖 正在调用 Antigravity AI 生成回复 [{chat_name}]...")
        res = self.agy_driver.execute_prompt(
            prompt=prompt,
            conversation_id=conv_id,
            model=self.config_mgr.get("agy", "model") or None,
            effort=self.config_mgr.get("agy", "effort") or None,
            mode=self.config_mgr.get("agy", "mode") or None,
            skip_permissions=self.config_mgr.get("agy", "skip_permissions", True),
            extra_args=self.config_mgr.get("agy", "extra_args") or None,
            logger=self._log
        )

        # Fallback recovery: if an existing conversation failed (e.g. 503 capacity on old model, or canceled step),
        # automatically clear the corrupted conversation and retry once with a fresh conversation!
        if not res.get("success") and conv_id:
            self._log(f"⚠️ 会话 {conv_id} 调度异常 ({res.get('error')})，自动重置并新建独立会话重试...")
            self.session_mgr.reset_conversation(username)
            retry_prompt = self.prompt_assembler.assemble(
                message=clean_content,
                sender_name=sender_name,
                sender_id=sender,
                chat_name=chat_name,
                is_group=is_group,
                is_master=is_master,
                at_me=at_me,
                group_context_lines=group_context,
                is_first_turn=True,
                chat_id=username,
                vision_image_path=vision_img_path,
            )
            res = self.agy_driver.execute_prompt(
                prompt=retry_prompt,
                conversation_id=None,
                model=self.config_mgr.get("agy", "model") or None,
                effort=self.config_mgr.get("agy", "effort") or None,
                mode=self.config_mgr.get("agy", "mode") or None,
                skip_permissions=self.config_mgr.get("agy", "skip_permissions", True),
                extra_args=self.config_mgr.get("agy", "extra_args") or None,
                logger=self._log
            )

        if not res.get("success"):
            self._log(f"❌ AGY 调用失败: {res.get('error')}")
            self.stats["ignored_count"] += 1
            self.emit_status()
            return

        self._log(f"💡 Antigravity 回复生成完成 (耗时 {res.get('duration', 0):.2f}s)")

        # Update conversation ID or rotate if CoT leaked into model output
        new_conv_id = res.get("conversation_id")
        if res.get("cot_leaked"):
            self._log(f"⚠️ 检测到思考过程外泄并已清洗，自动重置会话 [{chat_name}] 防后续上下文模仿污染")
            self.session_mgr.reset_conversation(username)
        else:
            if new_conv_id and new_conv_id != conv_id:
                self.session_mgr.bind_conversation(username, new_conv_id)
            self.session_mgr.increment_conv_turn(username)

        raw_reply = res.get("response", "").strip()
        if not raw_reply:
            self._log(f"ℹ️ AGY 返回空内容，结束处理: [{chat_name}]")
            self.stats["ignored_count"] += 1
            self.emit_status()
            return

        # Check silence flag in group
        if is_group and raw_reply == "[不回]":
            self._log(f"ℹ️ 群聊《{chat_name}》模型判定无需回复，保持静默")
            self.stats["ignored_count"] += 1
            self.emit_status()
            return

        # 11. Cognitive post-processing & tag extraction
        clean_reply, cognitive_actions = self.cognitive_engine.process_reply(
            raw_reply=raw_reply,
            chat_id=username,
            user_id=sender,
            nickname=sender_name
        )
        if cognitive_actions:
            for act in cognitive_actions:
                self._log(f"🧠 [认知引擎] {act['type'].upper()}: {act.get('detail', '')}")

        # 12. Send reply (or Dry Run)
        self._dispatch_reply(username, chat_name, clean_reply)

        if is_group:
            self.rule_engine.record_group_reply(username)

    def _dispatch_reply(self, chat_id: str, chat_name: str, reply_text: str, images: Optional[List[str]] = None):
        """Process memes and dispatch reply to WeChat in a single message or dry run."""
        # Double-check blocklist before dispatching
        if self.rule_engine.is_blocked(chat_name, "", chat_id, ""):
            self._log(f"🚫 [安全拦截] 目标会话 [{chat_name}] 处于黑名单中，取消发送")
            return

        clean_text, meme_images = self.meme_mgr.process_reply_text(reply_text)
        all_images = list(images or []) + list(meme_images or [])

        dry_run = self.config_mgr.get("general", "dry_run", True)

        if not clean_text and not all_images:
            return

        # Notify GUI message callbacks
        msg_payload = {
            "chat_id": chat_id,
            "chat_name": chat_name,
            "text": clean_text,
            "images": all_images,
            "dry_run": dry_run,
            "time": time.time()
        }
        for cb in self.message_callbacks:
            try:
                cb(msg_payload)
            except Exception:
                pass

        if dry_run:
            self._log(f"【试运行 (Dry-Run)】准备发给 [{chat_name}]: {clean_text[:50]} (图: {len(all_images)}张)")
            if chat_id in self.group_chat_activity:
                self.group_chat_activity[chat_id]["last_reply_time"] = time.time()
                self.group_chat_activity[chat_id]["unread_count"] = 0
                self.group_chat_activity[chat_id]["last_is_self"] = True
            self.stats["replied_count"] += 1
            self.emit_status()
            return

        # Send full reply in ONE single message
        if clean_text:
            self.rule_engine.record_outgoing(clean_text)

        self._log(f"正在发送给 [{chat_name}]: {clean_text[:40]}...")
        send_res = self.wechat_worker.send_message(chat_name, clean_text, images=all_images)
        if send_res.get("ok"):
            self._wechat_logged_out_alerted = False
            if chat_id in self.group_chat_activity:
                self.group_chat_activity[chat_id]["last_reply_time"] = time.time()
                self.group_chat_activity[chat_id]["unread_count"] = 0
                self.group_chat_activity[chat_id]["last_is_self"] = True
            self.stats["replied_count"] += 1
            self._log(f"已成功发送给 [{chat_name}]")
        else:
            self._log(f"发送给 [{chat_name}] 失败: {send_res.get('error')}")
            if send_res.get("logged_out") and not self._wechat_logged_out_alerted:
                self._wechat_logged_out_alerted = True
                self._log("⚠️ 检测到微信已退出登录，已暂停自动发送与主动搭话，请在虚拟机重新扫码恢复")

        self.emit_status()

    def _sync_group_activity_from_db(self):
        """Sync group activity state (last_msg_time, last_reply_time, unread_count, last_is_self) from WeChat DB."""
        if not hasattr(self, "wechat_worker") or not self.wechat_worker:
            return
        if not (getattr(self.wechat_worker, "is_connected", False) or getattr(self.wechat_worker, "db", None)):
            return
        try:
            proactive_cfg = self.config_mgr.get("group_chat", "proactive_chat", {})
            target_groups = proactive_cfg.get("active_groups") or self.config_mgr.get("group_chat", "active_groups", [])
            avail_groups = self.wechat_worker.get_available_groups()

            for g in avail_groups:
                gid = g.get("id")
                gname = g.get("name") or gid
                if self.rule_engine.is_blocked(gname, "", gid, ""):
                    continue
                if target_groups and (gname not in target_groups and gid not in target_groups):
                    continue

                rows = self.wechat_worker.get_recent_messages(gid, limit=20)
                if not rows:
                    continue
                try:
                    sorted_rows = sorted(rows, key=lambda m: float(m.get("create_time") or 0))
                except Exception:
                    sorted_rows = rows

                last_msg = sorted_rows[-1]
                last_msg_time = float(last_msg.get("create_time") or 0)

                last_reply_time = 0.0
                unread_count = 0

                my_wxid = getattr(self.wechat_worker, "my_wxid", "") or ""

                for m in reversed(sorted_rows):
                    is_self = (m.get("status") == 2 or m.get("origin_source") == 1 or m.get("sender_username") == my_wxid)
                    if is_self:
                        if last_reply_time == 0.0:
                            last_reply_time = float(m.get("create_time") or 0)
                    else:
                        if last_reply_time == 0.0:
                            unread_count += 1

                last_is_self = (last_msg.get("status") == 2 or last_msg.get("origin_source") == 1 or last_msg.get("sender_username") == my_wxid)

                if gid not in self.group_chat_activity:
                    effective_last_reply = last_reply_time if last_reply_time > 0.0 else time.time()
                    self.group_chat_activity[gid] = {
                        "chat_name": gname,
                        "last_msg_time": last_msg_time,
                        "last_reply_time": effective_last_reply,
                        "unread_count": unread_count,
                        "last_is_self": last_is_self
                    }
                else:
                    act = self.group_chat_activity[gid]
                    act["chat_name"] = gname
                    if last_msg_time > act.get("last_msg_time", 0):
                        act["last_msg_time"] = last_msg_time
                        act["last_is_self"] = last_is_self
                    if last_reply_time > act.get("last_reply_time", 0):
                        act["last_reply_time"] = last_reply_time
                    if unread_count > 0 and act.get("unread_count", 0) == 0 and not last_is_self:
                        act["unread_count"] = unread_count
        except Exception as e:
            self._log(f"同步群聊活动记录异常: {e}")

    def _proactive_chat_loop(self):
        """Periodically check active group chats and proactively chime in if configured."""
        last_sync_time = 0.0
        while self.is_running:
            time.sleep(15.0)
            if not self.is_running:
                break
            try:
                now = time.time()

                cur_hour = time.localtime(now).tm_hour
                is_night = (1 <= cur_hour < 7)

                # Keep Windows session awake cleanly (~every 5 minutes)
                if now - self._last_keepawake_time >= 300.0:
                    self._last_keepawake_time = now
                    if getattr(self, "wechat_worker", None):
                        self.wechat_worker.keep_system_awake()

                # Sync DB activity every 30 min at deep night (01:00-07:00), or every 5 min otherwise
                sync_interval = 1800.0 if is_night else 300.0
                if now - last_sync_time >= sync_interval or not self.group_chat_activity:
                    last_sync_time = now
                    self._sync_group_activity_from_db()

                # Periodic direct WAN IP baseline probe (every 15 minutes, bypasses local Clash proxy)
                if now - self._last_wan_probe_time >= 900.0:
                    self._last_wan_probe_time = now
                    if getattr(self, "wechat_worker", None):
                        net = self.wechat_worker.probe_network_snapshot(timeout=4.0)
                        if net.get("wan_ip_changed"):
                            self._log(
                                f"🌐 [网络监测] 检测到直连公网 IP 变动: {net.get('prev_wan_ip')} -> {net.get('wan_ip')} "
                                f"(微信TCP={'正常' if net.get('wx_tcp_ok') else '异常'})"
                            )

                logged_out = bool(getattr(self, "wechat_worker", None) and self.wechat_worker.is_wechat_logged_out())
                self._logged_out_streak = (self._logged_out_streak + 1) if logged_out else 0
                confirmed_logged_out = (self._logged_out_streak >= 2) or (logged_out and self._wechat_logged_out_alerted)
                if getattr(self, "wechat_worker", None):
                    self.wechat_worker.update_listener_interval(logged_out=confirmed_logged_out)

                # Periodic heartbeat check (every 30 minutes) to confirm bridge vitality
                last_hb = getattr(self, "_last_heartbeat_time", 0.0)
                if now - last_hb >= 1800:
                    self._last_heartbeat_time = now
                    q_len = self.message_queue.qsize()
                    if confirmed_logged_out:
                        self._log(f"⚠️ [桥接巡检] 服务运行中 | 微信状态: 已退出登录(等待重新扫码) | 排队消息: {q_len}")
                    else:
                        listening = getattr(self.wechat_worker, "is_listening", False)
                        self._log(f"💓 [桥接巡检] 服务持续运行中 | 微信监听: {'正常' if listening else '异常'} | 排队消息: {q_len}")

                if confirmed_logged_out:
                    if not self._wechat_logged_out_alerted:
                        self._wechat_logged_out_alerted = True
                        self._log("⚠️ 检测到微信已退出登录，已暂停主动搭话，请在虚拟机重新扫码恢复")
                    if not self._logout_forensics_captured and getattr(self, "wechat_worker", None):
                        self._logout_forensics_captured = True
                        forensics = self.wechat_worker.collect_logout_forensics()
                        if forensics.get("summary"):
                            self._log(f"🔍 [掉线取证] {forensics['summary']}")
                    if getattr(self, "wechat_worker", None) and self.wechat_worker.try_quick_relogin():
                        res_rl = getattr(self.wechat_worker, "last_relogin_result", {}) or {}
                        if res_rl.get("recovered"):
                            self._log("🔄 点击「进入微信」后已自动恢复登录")
                        else:
                            self._log("🔄 已尝试 1 次点击「进入微信」，10秒内未自动进入（需手机确认），本轮不再重复点击")
                    continue
                elif not logged_out and (self._wechat_logged_out_alerted or self._logout_forensics_captured):
                    self._wechat_logged_out_alerted = False
                    self._logout_forensics_captured = False
                    if getattr(self, "wechat_worker", None):
                        self.wechat_worker.reset_relogin_episode()
                    self._log("✅ 微信已恢复登录状态，恢复主动搭话与自动发送")

                proactive_cfg = self.config_mgr.get("group_chat", "proactive_chat", {})
                if not proactive_cfg.get("enabled", False):
                    continue
                interval_min = float(proactive_cfg.get("interval_minutes", 30))
                interval_sec = max(60.0, interval_min * 60.0)

                target_groups = proactive_cfg.get("active_groups") or self.config_mgr.get("group_chat", "active_groups", [])

                for chat_id, act in list(self.group_chat_activity.items()):
                    chat_name = act.get("chat_name", chat_id)
                    if self.rule_engine.is_blocked(chat_name, "", chat_id, ""):
                        self.group_chat_activity.pop(chat_id, None)
                        continue
                    if target_groups and (chat_name not in target_groups and chat_id not in target_groups):
                        continue

                    last_msg_t = act.get("last_msg_time", 0)
                    last_reply_t = act.get("last_reply_time", 0)
                    unread = act.get("unread_count", 0)
                    last_is_self = act.get("last_is_self", False)

                    # Trigger conditions:
                    # 1. Not deep night (01:00 - 07:00)
                    # 2. Not monologue: we shouldn't proactively talk if the last message in group was our own, unless there are unread human messages
                    # 3. Time since last reply >= effective randomized interval (e.g. 51~75 min for 60m base)
                    # 4. Group had message activity within the past 24 hours (not completely abandoned)
                    jitter = self._proactive_next_jitter.setdefault(chat_id, random.uniform(0.85, 1.25))
                    effective_interval = max(60.0, interval_sec * jitter)
                    has_recent_activity = (now - last_msg_t <= 86400.0) if last_msg_t > 0 else True
                    time_ready = (now - last_reply_t >= effective_interval)
                    not_monologue = (not last_is_self) or (unread >= 1)

                    if not is_night and not_monologue and has_recent_activity and time_ready:
                        self._proactive_next_jitter[chat_id] = random.uniform(0.85, 1.25)
                        # Immediately update last_reply_time and unread_count to prevent re-entrant loops
                        act["last_reply_time"] = now
                        act["unread_count"] = 0
                        act["last_is_self"] = True

                        ctx_limit = self.config_mgr.get("group_chat", "context_history_count", 6)
                        group_context = self.wechat_worker.get_group_recent_context(chat_id, chat_name, limit=ctx_limit, skip_last=False)

                        configured_bot_name = self.config_mgr.get_bot_name()
                        display_bot_name = configured_bot_name or "小皇"
                        identity_override_line = (
                            f"【最高优先级身份设定】你当前的名字是「{configured_bot_name}」（优先于人设提示词中的其他名字）。\n"
                            if configured_bot_name else ""
                        )

                        if group_context:
                            context_block = "群内刚才的聊天前情：\n" + "\n".join(group_context) + "\n\n"
                            inst_block = f"【任务指令】群里刚才正在聊天。你现在以「{display_bot_name}」的身份自然顺着话题参与搭个话茬，随口接话、分享看法或表达日常感叹。\n"
                        else:
                            context_block = "群内最近暂无新的纯文本发言。\n\n"
                            inst_block = f"【任务指令】群里这阵子比较安静。你现在以「{display_bot_name}」的身份随口在群里冒个泡打个招呼或水一句，自然随和，幽默但不可带刺。\n"

                        self._log(f"📣 群聊《{chat_name}》达到搭话间隔({int(interval_min)}分钟)，触发主动搭话")
                        meme_hint = self.meme_mgr.get_emotion_prompt_text() if self.config_mgr.get("memes", "enabled", True) else ""
                        meme_block = f"\n{meme_hint}\n" if meme_hint else ""
                        prompt = (
                            f"{identity_override_line}"
                            f"【当前群聊】: 《{chat_name}》\n"
                            f"{context_block}"
                            f"{inst_block}"
                            "【关键原则】人不犯我我不犯人。群友没有攻击挑衅你，严禁无故攻击、贬低或嘲讽群友！保持真实人类水群的友好、随和与松弛，幽默但不可带刺。严禁长篇大论，用1-2句口语化短句自然表达。只输出最终搭话正文，严禁输出思考过程或规则复述。\n"
                            f"{meme_block}"
                        )

                        conv_id = self.session_mgr.get_conversation_id(chat_id)

                        res = self.agy_driver.execute_prompt(
                            prompt=prompt,
                            conversation_id=conv_id,
                            model=self.config_mgr.get("agy", "model") or None,
                            effort=self.config_mgr.get("agy", "effort") or None,
                            skip_permissions=self.config_mgr.get("agy", "skip_permissions", True),
                            extra_args=self.config_mgr.get("agy", "extra_args") or None,
                            logger=self._log
                        )
                        raw_reply = (res.get("response") or res.get("reply") or "").strip()
                        if raw_reply and raw_reply != "[不回]":
                            clean_reply, cognitive_actions = self.cognitive_engine.process_reply(
                                raw_reply=raw_reply,
                                chat_id=chat_id,
                                user_id="",
                                nickname=""
                            )
                            if cognitive_actions:
                                for c_act in cognitive_actions:
                                    self._log(f"🧠 [认知引擎] {c_act['type'].upper()}: {c_act.get('detail', '')}")

                            new_conv_id = res.get("conversation_id")
                            if res.get("cot_leaked"):
                                self._log(f"⚠️ 主动搭话检测到思考过程外泄并已清洗，自动重置会话 [{chat_name}]")
                                self.session_mgr.reset_conversation(chat_id)
                            else:
                                if new_conv_id and new_conv_id != conv_id:
                                    self.session_mgr.bind_conversation(chat_id, new_conv_id)
                                self.session_mgr.increment_conv_turn(chat_id)

                            self._log(f"💡 主动搭话生成完成: [{chat_name}] -> {clean_reply[:30]}")
                            self._dispatch_reply(chat_id, chat_name, clean_reply)
                            self.rule_engine.record_group_reply(chat_id)
                        else:
                            self._log(f"ℹ️ 主动搭话未生成有效内容或模型保持静默: [{chat_name}]")
            except Exception as e:
                self._log(f"主动搭话轮询异常: {e}")
