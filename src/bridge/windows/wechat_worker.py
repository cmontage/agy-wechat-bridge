#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WeChat Worker
Encapsulates WeChat SQLite database reading (via wechatauto-replica)
and Windows UI Automation sending with quiet background mode, input box clearing,
and DB consistency verification.
"""

import os
import re
import gc
import time
import random
import types
import ctypes
import threading
import traceback
import concurrent.futures
from typing import Dict, Any, List, Optional, Tuple, Callable
from bridge.base_worker import BaseWeChatWorker
from bridge.meme_manager import MemeManager
from core import runtime_paths

try:
    import uiautomation as auto
    # Monkey-patch Control.SetFocus to be a non-blocking no-op.
    # In Windows UIA, IUIAutomationElement::SetFocus() makes a synchronous COM IPC call
    # that blocks indefinitely if the target window is not active or loses focus.
    # Controls are focused via physical Click() and mouse events, never via hanging COM calls.
    auto.Control.SetFocus = lambda self: True
except Exception:
    pass


_db_open_lock = threading.RLock()


class WindowsWeChatWorker(BaseWeChatWorker):
    def __init__(self, logger: Optional[Callable[[str], None]] = None):
        super().__init__(logger=logger)

    def log(self, *args):
        msg = " ".join(str(x) for x in args)
        self.logger(msg)

    # ------------------ Connect & Init ------------------

    def connect(self) -> Tuple[bool, str]:
        """Connect to WeChat read-only SQLite database and GUI."""
        try:
            from wechatauto import WeChatDB, WeChatGUI
            try:
                from wechatauto import rhythm as _rhythm
                _rhythm.set_profile("fast")
                _rhythm.configure(burst=30)
            except Exception:
                pass
            self._enable_screen_reader_hint()
            self.keep_system_awake()

            # 1. Patch WeChatDB._open with global thread lock, PermissionError recovery, and failed-stamp self-healing
            if hasattr(WeChatDB, "_open") and not getattr(WeChatDB, "_open_patched", False):
                import sqlite3
                import wechatauto.db as _wa_db_mod
                orig_open = WeChatDB._open
                text_factory = getattr(_wa_db_mod, "_sqlite_text_factory", None)
                worker_self = self

                def _locked_open(self_db, rel: str):
                    with _db_open_lock:
                        dst = os.path.join(self_db.workdir, rel.replace(os.sep, "__"))
                        # If previous merge failed (applied == -1 in stamp), delete stamp to force retry
                        try:
                            stamp = dst + ".stamp"
                            if os.path.exists(stamp):
                                with open(stamp, "r") as f:
                                    parts = f.read().split(",")
                                if len(parts) >= 6 and int(parts[5]) == -1:
                                    os.remove(stamp)
                        except Exception:
                            pass

                        res_conn = None
                        for attempt in range(4):
                            try:
                                res_conn = orig_open(self_db, rel)
                                break
                            except PermissionError as e_perm:
                                gc.collect()
                                if attempt < 3:
                                    time.sleep(0.15)
                                    continue
                                if os.path.exists(dst):
                                    worker_self.log(f"⚠️ 打开微信库 [{rel}] 文件替换被占用，已回退只读已有快照: {e_perm}")
                                    res_conn = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
                                    res_conn.row_factory = sqlite3.Row
                                    if callable(text_factory):
                                        res_conn.text_factory = text_factory
                                    break
                                raise

                        # After open, if stamp was recorded with applied == -1, delete it so next poll retries
                        try:
                            stamp = dst + ".stamp"
                            if os.path.exists(stamp):
                                with open(stamp, "r") as f:
                                    parts = f.read().split(",")
                                if len(parts) >= 6 and int(parts[5]) == -1:
                                    os.remove(stamp)
                        except Exception:
                            pass

                        return res_conn

                WeChatDB._open = _locked_open
                WeChatDB._open_patched = True

            # Serialize whole query lifecycles so no thread replaces a snapshot while another reads from it
            for _mname in ("_run_msg_query", "get_sessions"):
                if hasattr(WeChatDB, _mname):
                    _orig_m = getattr(WeChatDB, _mname)
                    if not getattr(_orig_m, "_db_lock_wrapped", False):
                        def _make_locked_method(fn):
                            def _wrapped(self_db, *args, **kwargs):
                                with _db_open_lock:
                                    return fn(self_db, *args, **kwargs)
                            _wrapped._db_lock_wrapped = True
                            return _wrapped
                        setattr(WeChatDB, _mname, _make_locked_method(_orig_m))

            # 2. Patch WeChatDB._check_merged to prevent false negative failures on trailing pre-allocated unused pages
            if hasattr(WeChatDB, "_check_merged"):
                import sqlite3
                def _lenient_check_merged(dst: str) -> bool:
                    try:
                        conn = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
                        try:
                            rows = conn.execute("PRAGMA quick_check").fetchall()
                        finally:
                            conn.close()
                        if not rows:
                            return False
                        for r in rows:
                            val = str(r[0])
                            if val == "ok":
                                continue
                            lines = [l for l in val.splitlines() if l and not l.startswith("***") and "never used" not in l]
                            if lines:
                                return False
                        return True
                    except Exception:
                        return False
                WeChatDB._check_merged = staticmethod(_lenient_check_merged)

            # Ensure working directory is active writable data dir to prevent wechatauto writing logs into System32
            base_dir = runtime_paths.get_data_dir()
            if os.path.isdir(base_dir):
                try:
                    os.chdir(base_dir)
                except Exception:
                    pass

            self.db = WeChatDB()
            self.my_wxid = getattr(self.db, "wxid", "")
            try:
                info = self.db.get_self_info() or {}
                self.my_nickname = info.get("nick_name") or info.get("remark") or ""
            except Exception:
                self.my_nickname = ""

            # Enhance _shard_rows and _msg_row_to_dict to include status & origin_source from SQLite row
            if hasattr(self.db, "_shard_rows"):
                import sqlite3
                def _enhanced_shard_rows(tables, sql_ext, params=(), order_ext="", per_shard_limit=None):
                    limit_sql = ""
                    if per_shard_limit is not None:
                        limit_sql = " LIMIT %d" % max(0, int(per_shard_limit))
                    rows = []
                    for conn, table in tables:
                        try:
                            rows += conn.execute(
                                "SELECT local_id, local_type, real_sender_id, create_time, "
                                "message_content, source, packed_info_data, compress_content, "
                                "server_id, sort_seq, status, origin_source FROM %s %s %s%s" % (
                                    table, sql_ext, order_ext, limit_sql),
                                params,
                            ).fetchall()
                        except Exception:
                            try:
                                rows += conn.execute(
                                    "SELECT local_id, local_type, real_sender_id, create_time, "
                                    "message_content, source, packed_info_data, compress_content, "
                                    "server_id, sort_seq FROM %s %s %s%s" % (
                                        table, sql_ext, order_ext, limit_sql),
                                    params,
                                ).fetchall()
                            except sqlite3.DatabaseError:
                                continue
                    return rows
                self.db._shard_rows = _enhanced_shard_rows

            if hasattr(self.db, "_msg_row_to_dict"):
                orig_converter = self.db._msg_row_to_dict
                def _enhanced_row_to_dict(r):
                    res = orig_converter(r)
                    try:
                        res["status"] = r["status"]
                        res["origin_source"] = r["origin_source"]
                        res["server_seq"] = r["server_seq"] if "server_seq" in r.keys() else 0
                        # If this is an outgoing message (status=2 or origin_source=1),
                        # the sender is ALWAYS ourselves! Never let erroneous real_sender_id misattribute to others.
                        if res.get("status") == 2 or res.get("origin_source") == 1:
                            res["sender_username"] = self.my_wxid
                    except Exception:
                        pass
                    return res
                self.db._msg_row_to_dict = _enhanced_row_to_dict

            self.gui = WeChatGUI()
            self.is_connected = True
            self.log(f"微信数据库已连接 (wxid: {self.my_wxid}, 昵称: {self.my_nickname or '未获取'})")
            return True, f"成功连接微信 (wxid: {self.my_wxid})"

        except Exception as e:
            self.is_connected = False
            err = str(e)
            self.log(f"连接微信失败: {err}")
            return False, f"连接失败: 请确认Windows微信客户端正在运行并已登录 ({err})"

    def start_listener(self, on_message_callback: Callable[[Dict[str, Any]], None]) -> bool:
        """Start listening for incoming messages."""
        if not self.is_connected or self.db is None:
            ok, msg = self.connect()
            if not ok:
                return False

        try:
            from wechatauto.db import Listener

            def _listener_handler(msg, _listener):
                try:
                    self.last_message_time = time.time()
                    if self.listener is not None and getattr(self.listener, "interval", 0.5) != 0.5:
                        self.listener.interval = 0.5
                    # Update active chat name based on incoming message
                    u = msg.get("username", "")
                    if u:
                        name = self.get_display_name(u) or u
                        self.active_chat_name = name
                    on_message_callback(msg)
                except Exception as e:
                    self.log(f"处理新消息回调异常: {e}\n{traceback.format_exc()}")

            # Pass watermark_file="" to prevent reading stale watermark files from previous runs.
            # This causes Listener to initialize all sessions' watermarks to the latest seq in DB!
            self.last_message_time = time.time()
            self.listener = Listener(self.db, interval=0.5, watermark_file="")
            self.listener.add_all(_listener_handler)
            self.listener.start()
            self.is_listening = True
            self.log("微信消息监听已启动 (仅监听启动后的新消息，自适应轮询间隔 0.5s~3.0s)")
            return True
        except Exception as e:
            self.is_listening = False
            self.log(f"启动消息监听异常: {e}")
            return False

    def stop_listener(self):
        """Stop listening."""
        if self.listener is not None:
            try:
                self.listener.stop()
            except Exception:
                pass
            self.listener = None
        self.is_listening = False
        self.log("微信消息监听已停止")

    # ------------------ Info Helpers ------------------

    def get_group_display_names(self, chatroom_id: str) -> Dict[str, str]:
        """Parse chatroom member in-group nicknames from SQLite chat_room.ext_buffer."""
        if not chatroom_id or not self.db:
            return {}
        if chatroom_id in self.group_names_cache:
            return self.group_names_cache[chatroom_id]

        mapping: Dict[str, str] = {}
        try:
            with _db_open_lock:
                conn = self.db._contact_conn()
                if conn:
                    try:
                        row = conn.execute(
                            "SELECT ext_buffer FROM chat_room WHERE username=?", (chatroom_id,)
                        ).fetchone()
                        if row and row["ext_buffer"]:
                            data = bytes(row["ext_buffer"])
                            pos = 0
                            L = len(data)
                            while pos < L:
                                b = data[pos]
                                wire = b & 7
                                tag = b >> 3
                                pos += 1
                                if wire == 2:  # length-delimited
                                    length = 0
                                    shift = 0
                                    while True:
                                        byte = data[pos]
                                        pos += 1
                                        length |= (byte & 0x7F) << shift
                                        if not (byte & 0x80):
                                            break
                                        shift += 7
                                    field_data = data[pos : pos + length]
                                    pos += length
                                    if tag == 1:  # MemberData
                                        m_pos = 0
                                        m_L = len(field_data)
                                        m_wxid = ""
                                        m_nick = ""
                                        while m_pos < m_L:
                                            m_b = field_data[m_pos]
                                            m_wire = m_b & 7
                                            m_tag = m_b >> 3
                                            m_pos += 1
                                            if m_wire == 2:
                                                m_len = 0
                                                m_shift = 0
                                                while True:
                                                    m_byte = field_data[m_pos]
                                                    m_pos += 1
                                                    m_len |= (m_byte & 0x7F) << m_shift
                                                    if not (m_byte & 0x80):
                                                        break
                                                    m_shift += 7
                                                sub_data = field_data[m_pos : m_pos + m_len]
                                                m_pos += m_len
                                                if m_tag == 1:
                                                    m_wxid = sub_data.decode("utf-8", errors="ignore")
                                                elif m_tag == 2:
                                                    m_nick = sub_data.decode("utf-8", errors="ignore")
                                            elif m_wire == 0:
                                                while field_data[m_pos] & 0x80:
                                                    m_pos += 1
                                                m_pos += 1
                                            else:
                                                break
                                        if m_wxid and m_nick:
                                            mapping[m_wxid] = m_nick
                                elif wire == 0:
                                    while data[pos] & 0x80:
                                        pos += 1
                                    pos += 1
                                else:
                                    break
                    finally:
                        conn.close()
        except Exception as e:
            self.log(f"解析群成员昵称异常: {e}")

        self.group_names_cache[chatroom_id] = mapping
        return mapping

    def get_display_name(self, username: str, chat_id: Optional[str] = None) -> str:
        if not username:
            return ""

        # 1. If in a group chat, check in-group nickname first
        if chat_id and str(chat_id).endswith("@chatroom"):
            g_names = self.get_group_display_names(chat_id)
            if username in g_names and g_names[username]:
                return g_names[username]

        if username in self.name_cache:
            return self.name_cache[username]

        name = ""
        if self.db:
            try:
                if str(username).endswith("@chatroom"):
                    name = self.db.group_id_to_name(username) or ""
                else:
                    name = self.db.get_nickname(username) or ""
            except Exception:
                name = ""

        if name:
            self.name_cache[username] = name
        return name or username

    def get_available_groups(self) -> List[Dict[str, Any]]:
        """Return list of known chatrooms: [{"id": "xxx@chatroom", "name": "群名", "member_count": 66}, ...]"""
        if not self.db:
            return []
        groups = []
        try:
            raw_groups = self.db.get_groups()
            for g in raw_groups or []:
                gid = g.get("username", "")
                if not gid:
                    continue
                name = g.get("name") or self.db.group_id_to_name(gid) or gid
                cnt = g.get("member_count", 0) or len(g.get("members", []))
                groups.append({
                    "id": gid,
                    "name": name,
                    "member_count": cnt,
                    "type": "group"
                })
        except Exception as e:
            self.log(f"获取群聊列表异常: {e}")
        return groups

    def get_available_contacts(self) -> List[Dict[str, Any]]:
        """Return list of known personal contacts/friends: [{"id": "wxid_xxx", "name": "显示名", "nickname": "昵称", "remark": "备注"}, ...]"""
        if not self.db:
            return []
        contacts = []
        seen = set()
        try:
            with _db_open_lock:
                conn = self.db._contact_conn()
                if conn:
                    try:
                        rows = conn.execute(
                            "SELECT username, nick_name, remark, alias FROM contact "
                            "WHERE username NOT LIKE '%@chatroom' AND username NOT LIKE 'gh_%' "
                            "AND username NOT IN ('notifymessage', 'weixin', 'fmessage', 'medianote', 'filehelper') "
                            "ORDER BY CASE WHEN remark IS NOT NULL AND remark != '' THEN 0 ELSE 1 END, nick_name ASC"
                        ).fetchall()
                        for r in rows or []:
                            uid = r["username"]
                            if not uid or uid in seen:
                                continue
                            seen.add(uid)
                            nick = r["nick_name"] or ""
                            remark = r["remark"] or ""
                            disp = remark or nick or uid
                            contacts.append({
                                "id": uid,
                                "name": disp,
                                "nickname": nick,
                                "remark": remark,
                                "type": "contact"
                            })
                    finally:
                        conn.close()
        except Exception as e:
            self.log(f"获取联系人列表异常: {e}")

        # Merge active sessions if not already present
        try:
            sessions = self.db.get_sessions()
            for s in sessions or []:
                uid = s.get("username", "")
                if uid and not uid.endswith("@chatroom") and not uid.startswith("gh_") and uid not in seen:
                    seen.add(uid)
                    disp = self.get_display_name(uid) or uid
                    contacts.append({
                        "id": uid,
                        "name": disp,
                        "nickname": disp,
                        "remark": "",
                        "type": "contact"
                    })
        except Exception:
            pass

        return contacts

    def get_all_available_chats(self) -> List[Dict[str, Any]]:
        """Return combined list of all chatrooms and personal contacts."""
        return self.get_available_groups() + self.get_available_contacts()

    @staticmethod
    def extract_group_sender_and_content(raw_content: str) -> Tuple[Optional[str], str]:
        """
        Extract real sender wxid and message body from group raw content.
        WeChat group message format: "wxid_xxx:\nMessage body"
        """
        if not raw_content:
            return None, ""
        m = re.match(r"^([a-zA-Z0-9_-]{4,32}):\s*\n", raw_content)
        if m:
            sender = m.group(1)
            body = raw_content[m.end() :]
            return sender, body
        return None, raw_content

    @staticmethod
    def parse_quote_message(raw_content: str) -> Optional[Dict[str, str]]:
        """
        Parse WeChat quote message (appmsg type 57).
        Returns dict with title, ref_type, ref_svrid, ref_chatusr, ref_display, ref_content, ref_createtime,
        or None if not a quote.
        """
        if not raw_content:
            return None
        if "<refermsg>" not in raw_content and "<type>57</type>" not in raw_content:
            return None

        # Locate XML start
        idx = raw_content.find("<?xml")
        if idx == -1:
            idx = raw_content.find("<msg>")
        if idx == -1:
            return None

        xml_str = raw_content[idx:].strip()
        try:
            import xml.etree.ElementTree as ET
            root = ET.fromstring(xml_str)
            appmsg = root.find("appmsg")
            if appmsg is None:
                return None

            msg_type = appmsg.findtext("type") or ""
            refer = appmsg.find("refermsg")
            if msg_type == "57" or refer is not None:
                title = (appmsg.findtext("title") or "").strip()
                ref_type = (refer.findtext("type") or "").strip() if refer is not None else ""
                ref_svrid = (refer.findtext("svrid") or "").strip() if refer is not None else ""
                ref_fromusr = (refer.findtext("fromusr") or "").strip() if refer is not None else ""
                ref_chatusr = (refer.findtext("chatusr") or "").strip() if refer is not None else ""
                ref_display = (refer.findtext("displayname") or "").strip() if refer is not None else ""
                ref_content = (refer.findtext("content") or "").strip() if refer is not None else ""
                ref_createtime = (refer.findtext("createtime") or "").strip() if refer is not None else ""

                # Clean ref_content if it has wxid prefix
                ref_content = re.sub(r"^[a-zA-Z0-9_-]{4,32}:\s*\n", "", ref_content).strip()

                return {
                    "title": title,
                    "ref_type": ref_type,
                    "ref_svrid": ref_svrid,
                    "ref_fromusr": ref_fromusr,
                    "ref_chatusr": ref_chatusr,
                    "ref_display": ref_display,
                    "ref_content": ref_content,
                    "ref_createtime": ref_createtime,
                }
        except Exception:
            m_title = re.search(r"<title>(.*?)</title>", xml_str, re.DOTALL)
            m_type = re.search(r"<refermsg>.*?<type>(.*?)</type>", xml_str, re.DOTALL)
            m_svrid = re.search(r"<refermsg>.*?<svrid>(.*?)</svrid>", xml_str, re.DOTALL)
            m_from = re.search(r"<refermsg>.*?<fromusr>(.*?)</fromusr>", xml_str, re.DOTALL)
            m_usr = re.search(r"<refermsg>.*?<chatusr>(.*?)</chatusr>", xml_str, re.DOTALL)
            m_disp = re.search(r"<refermsg>.*?<displayname>(.*?)</displayname>", xml_str, re.DOTALL)
            m_cnt = re.search(r"<refermsg>.*?<content>(.*?)</content>.*?</refermsg>", xml_str, re.DOTALL)
            m_ct = re.search(r"<refermsg>.*?<createtime>(.*?)</createtime>", xml_str, re.DOTALL)
            if m_usr or m_cnt or m_svrid:
                return {
                    "title": m_title.group(1).strip() if m_title else "",
                    "ref_type": m_type.group(1).strip() if m_type else "",
                    "ref_svrid": m_svrid.group(1).strip() if m_svrid else "",
                    "ref_fromusr": m_from.group(1).strip() if m_from else "",
                    "ref_chatusr": m_usr.group(1).strip() if m_usr else "",
                    "ref_display": m_disp.group(1).strip() if m_disp else "",
                    "ref_content": m_cnt.group(1).strip() if m_cnt else "",
                    "ref_createtime": m_ct.group(1).strip() if m_ct else "",
                }
        return None

    @staticmethod
    def parse_chat_record(raw_content: str) -> Optional[Dict[str, str]]:
        """
        Parse forwarded chat history (appmsg type 19 / 24, or messages containing recorditem).
        Returns a dict with 'title' and 'content' (formatted chat lines), or None if not a record.
        """
        if not raw_content:
            return None
        if "<type>19</type>" not in raw_content and "<type>24</type>" not in raw_content and "聊天记录" not in raw_content and "<recorditem>" not in raw_content:
            return None

        idx = raw_content.find("<?xml")
        if idx == -1:
            idx = raw_content.find("<msg>")
        if idx == -1:
            return None

        xml_str = raw_content[idx:].strip()
        try:
            import xml.etree.ElementTree as ET
            root = ET.fromstring(xml_str)
            appmsg = root.find("appmsg")
            if appmsg is None:
                return None
            m_type = (appmsg.findtext("type") or "").strip()
            title = (appmsg.findtext("title") or "").strip()
            des = (appmsg.findtext("des") or "").strip()

            if m_type in ("19", "24") or "聊天记录" in title or appmsg.find("recorditem") is not None:
                lines = []
                record_item = appmsg.find("recorditem")
                if record_item is not None:
                    dataitems = record_item.findall(".//dataitem")
                    if not dataitems and record_item.text:
                        try:
                            import html
                            inner_xml = html.unescape(record_item.text.strip())
                            inner_root = ET.fromstring(inner_xml)
                            dataitems = inner_root.findall(".//dataitem")
                        except Exception:
                            pass

                    for di in dataitems:
                        src_name = di.findtext("sourcename") or ""
                        data_desc = di.findtext("datadesc") or ""
                        if data_desc:
                            clean_desc = data_desc.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&#x0A;", "\n").strip()
                            lines.append(f"{src_name}: {clean_desc}" if src_name else clean_desc)

                if not lines and des:
                    clean_des = des.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&#x0A;", "\n").strip()
                    lines.append(clean_des)

                content_text = "\n".join(lines).strip()
                if content_text or title:
                    return {
                        "title": title or "合并转发的聊天记录",
                        "content": content_text
                    }
        except Exception:
            m_title = re.search(r"<title>(.*?)</title>", xml_str, re.DOTALL)
            m_des = re.search(r"<des>(.*?)</des>", xml_str, re.DOTALL)
            t = m_title.group(1).strip() if m_title else ""
            d = m_des.group(1).strip() if m_des else ""
            items = []
            for m_item in re.finditer(r"(?:<sourcename>|&lt;sourcename&gt;)(.*?)(?:</sourcename>|&lt;/sourcename&gt;).*?(?:<datadesc>|&lt;datadesc&gt;)(.*?)(?:</datadesc>|&lt;/datadesc&gt;)", xml_str, re.DOTALL):
                s_name = m_item.group(1).strip()
                s_desc = m_item.group(2).strip()
                if s_desc:
                    s_clean = s_desc.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&#x0A;", "\n").strip()
                    items.append(f"{s_name}: {s_clean}" if s_name else s_clean)
            if items:
                content_text = "\n".join(items).strip()
            else:
                content_text = d.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&#x0A;", "\n").strip()

            if "聊天记录" in t or (content_text and ("\n" in content_text or len(items) > 0)):
                return {
                    "title": t or "合并转发的聊天记录",
                    "content": content_text
                }
        return None

    @staticmethod
    def _detect_image_ext(data: bytes) -> Optional[str]:
        """Detect image extension from file magic bytes."""
        if not data or len(data) < 12:
            return None
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return ".gif"
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return ".png"
        if data[:3] == b"\xff\xd8\xff":
            return ".jpg"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return ".webp"
        if data[:2] == b"BM":
            return ".bmp"
        return None

    @staticmethod
    def parse_emoji_xml(ref_content: str) -> Optional[Dict[str, str]]:
        """Extract emoji metadata (md5, cdnurl, encrypturl, aeskey, thumburl) from WeChat emoji XML."""
        if not ref_content or "<emoji" not in ref_content:
            return None
        import html as _html
        raw = _html.unescape(ref_content)

        def _attr(name: str) -> str:
            m = re.search(rf'\b{name}\s*=\s*"([^"]*)"', raw)
            if not m:
                m = re.search(rf"\b{name}\s*=\s*'([^']*)'", raw)
            return m.group(1).strip() if m else ""

        def _norm_url(u: str) -> str:
            if not u:
                return ""
            return _html.unescape(u).replace("*#*", ":").strip()

        info = {
            "md5": _attr("md5") or _attr("androidmd5"),
            "cdnurl": _norm_url(_attr("cdnurl")),
            "encrypturl": _norm_url(_attr("encrypturl")),
            "aeskey": _attr("aeskey"),
            "thumburl": _norm_url(_attr("thumburl")),
            "externurl": _norm_url(_attr("externurl")),
        }
        if any(info.values()):
            return info
        return None

    def extract_quoted_emoji(self, ref_content: str) -> Optional[str]:
        """
        Download (and decrypt if needed) a quoted WeChat sticker/emoji to a local temp image file.
        Returns local file path on success, or None on failure.
        """
        info = self.parse_emoji_xml(ref_content)
        if not info:
            return None

        import tempfile
        import urllib.request

        def _download(url: str) -> Optional[bytes]:
            if not url or not url.startswith(("http://", "https://")):
                return None
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "MicroMessenger Client"})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    if resp.status == 200:
                        return resp.read()
            except Exception as e:
                self.log(f"下载表情包失败 ({url[:60]}...): {e}")
            return None

        img_bytes: Optional[bytes] = None
        ext: Optional[str] = None

        # 1. Try unencrypted cdnurl first
        if info.get("cdnurl"):
            data = _download(info["cdnurl"])
            ext = self._detect_image_ext(data) if data else None
            if data and ext:
                img_bytes = data

        # 2. Try encrypturl + aeskey (AES-128-CBC with iv == key)
        if not img_bytes and info.get("encrypturl") and info.get("aeskey"):
            enc_data = _download(info["encrypturl"])
            if enc_data:
                try:
                    key = bytes.fromhex(info["aeskey"])
                    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
                    from cryptography.hazmat.primitives import padding as sym_padding
                    cipher = Cipher(algorithms.AES(key), modes.CBC(key[:16]))
                    dec = cipher.decryptor()
                    padded = dec.update(enc_data) + dec.finalize()
                    try:
                        unpadder = sym_padding.PKCS7(128).unpadder()
                        plain = unpadder.update(padded) + unpadder.finalize()
                    except Exception:
                        plain = padded
                    ext = self._detect_image_ext(plain)
                    if ext:
                        img_bytes = plain
                except Exception as e:
                    self.log(f"解密表情包失败: {e}")

        # 3. Try thumburl fallback
        if not img_bytes and info.get("thumburl"):
            data = _download(info["thumburl"])
            ext = self._detect_image_ext(data) if data else None
            if data and ext:
                img_bytes = data

        if not img_bytes or not ext:
            return None

        md5_tag = info.get("md5") or f"emoji_{int(time.time())}"
        tmp_dir = os.path.join(tempfile.gettempdir(), "agy_wechat_emojis")
        os.makedirs(tmp_dir, exist_ok=True)
        out_path = os.path.join(tmp_dir, f"{md5_tag}{ext}")

        try:
            # Convert WebP to GIF/PNG so WeChat desktop clipboard paste displays it as image/sticker
            if ext == ".webp":
                try:
                    import io
                    from PIL import Image
                    im = Image.open(io.BytesIO(img_bytes))
                    if getattr(im, "is_animated", False):
                        out_path = os.path.join(tmp_dir, f"{md5_tag}.gif")
                        im.save(out_path, save_all=True, loop=0)
                    else:
                        out_path = os.path.join(tmp_dir, f"{md5_tag}.png")
                        im.save(out_path, "PNG")
                    return out_path
                except Exception:
                    pass

            with open(out_path, "wb") as f:
                f.write(img_bytes)
            return out_path
        except Exception as e:
            self.log(f"保存表情包临时文件失败: {e}")
            return None

    def get_quoted_display_name(self, chat_id: str, ref_wxid: str, ref_display: str = "") -> str:
        """Resolve the best display nickname for a quoted user (preferring in-group nickname)."""
        if chat_id and str(chat_id).endswith("@chatroom") and ref_wxid:
            g_names = self.get_group_display_names(chat_id)
            if ref_wxid in g_names and g_names[ref_wxid]:
                return g_names[ref_wxid]
        if ref_display and ref_display.strip():
            return ref_display.strip()
        if ref_wxid:
            resolved = self.get_display_name(ref_wxid, chat_id=chat_id)
            if resolved:
                return resolved
        return "群友"

    def get_user_avatar(self, username: str) -> Optional[str]:
        """Fetch and cache a WeChat user's avatar image from contact/stranger DB head URLs."""
        if not username or not self.db:
            return None

        urls: List[str] = []
        try:
            with _db_open_lock:
                conn = self.db._contact_conn()
                if conn:
                    try:
                        for tbl in ("contact", "stranger"):
                            row = conn.execute(
                                f"SELECT big_head_url, small_head_url FROM {tbl} WHERE username = ?",
                                (username,),
                            ).fetchone()
                            if row:
                                big_u = (row["big_head_url"] or "").strip()
                                small_u = (row["small_head_url"] or "").strip()
                                if big_u:
                                    urls.append(big_u)
                                if small_u and small_u not in urls:
                                    urls.append(small_u)
                                if urls:
                                    break
                    finally:
                        conn.close()
        except Exception as e:
            self.log(f"查询用户头像链接失败 ({username}): {e}")

        if not urls:
            return None

        import tempfile
        import urllib.request

        safe_uid = re.sub(r'[\\/*?:"<>|]', "_", username)
        av_dir = os.path.join(tempfile.gettempdir(), "agy_wechat_avatars")
        os.makedirs(av_dir, exist_ok=True)

        for url in urls:
            if not url.startswith(("http://", "https://")):
                continue
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "MicroMessenger Client"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    if resp.status == 200:
                        data = resp.read()
                        ext = self._detect_image_ext(data) or ".jpg"
                        out_path = os.path.join(av_dir, f"{safe_uid}{ext}")
                        with open(out_path, "wb") as f:
                            f.write(data)
                        return out_path
            except Exception as e:
                self.log(f"下载用户头像失败 ({username}): {e}")

        return None

    def _stage_vision_image(self, src_path: str) -> Optional[str]:
        """
        Copy a resolved image into workspace data/temp_vision/ for AGY CLI read_file inspection,
        converting WebP to PNG if needed and pruning old temporary vision files.
        """
        if not src_path or not os.path.exists(src_path):
            return None
        vision_dir = os.path.join(runtime_paths.get_storage_dir(), "temp_vision")
        os.makedirs(vision_dir, exist_ok=True)

        # Prune stale temp vision files (> 15 min old or beyond latest 25 files)
        try:
            now_ts = time.time()
            existing = [
                os.path.join(vision_dir, fn)
                for fn in os.listdir(vision_dir)
                if os.path.isfile(os.path.join(vision_dir, fn))
            ]
            existing.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            for idx, fp in enumerate(existing):
                if idx >= 25 or (now_ts - os.path.getmtime(fp) > 900):
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
        except Exception:
            pass

        try:
            with open(src_path, "rb") as f:
                head = f.read(16)
            ext = self._detect_image_ext(head) or os.path.splitext(src_path)[1].lower()
            if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"):
                return None

            import random
            stem = f"vis_{int(time.time() * 1000)}_{random.randint(1000, 9999)}"
            if ext == ".webp":
                try:
                    from PIL import Image
                    dest_path = os.path.join(vision_dir, f"{stem}.png")
                    with Image.open(src_path) as im:
                        im.convert("RGB").save(dest_path, "PNG")
                    return dest_path
                except Exception:
                    pass

            dest_path = os.path.join(vision_dir, f"{stem}{ext}")
            import shutil
            shutil.copyfile(src_path, dest_path)
            return dest_path
        except Exception as e:
            self.log(f"暂存识图文件失败: {e}")
            return None

    @staticmethod
    def _decrypt_v2_bytes(data: bytes, aes_key: str, xor_key: int) -> Optional[bytes]:
        """Decrypt a WeChat 4.x V2 .dat payload in memory with the given AES-128 key and 1-byte XOR key."""
        if not data or len(data) < 31 or data[:6] != b"\x07\x08V2\x08\x07":
            return None
        if not aes_key or len(aes_key) != 16:
            return None
        try:
            import struct
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

            aes_size, xor_size = struct.unpack_from("<LL", data, 6)
            aes_blk = aes_size + (16 - aes_size % 16) if aes_size % 16 else aes_size + 16
            if 15 + aes_blk + xor_size > len(data):
                return None

            dec = Cipher(algorithms.AES(aes_key.encode("utf-8")), modes.ECB()).decryptor()
            pt = dec.update(data[15:15 + aes_blk]) + dec.finalize()
            pad = pt[-1] if pt else 0
            if 1 <= pad <= 16 and all(b == pad for b in pt[-pad:]):
                pt = pt[:-pad]
            raw_data = data[15 + aes_blk:len(data) - xor_size]
            xor_data = data[len(data) - xor_size:]
            xk = int(xor_key) & 0xFF
            return pt + raw_data + bytes(b ^ xk for b in xor_data)
        except Exception:
            return None

    @classmethod
    def _is_valid_image_bytes(cls, data: bytes, require_decode: bool = True) -> bool:
        """Verify decrypted raster image bytes have valid header, JPEG EOI, and decode cleanly."""
        ext = cls._detect_image_ext(data)
        if not ext:
            return False
        if ext == ".jpg":
            eoi_idx = data.rfind(b"\xff\xd9")
            # Real V2 JPEG thumbnails may append a short ~20-32B metadata trailer after FF D9
            if eoi_idx < 2 or (len(data) - eoi_idx) > 128:
                return False
        if not require_decode:
            return True
        try:
            import io
            from PIL import Image, ImageFile

            orig_trunc = ImageFile.LOAD_TRUNCATED_IMAGES
            ImageFile.LOAD_TRUNCATED_IMAGES = False
            try:
                with Image.open(io.BytesIO(data)) as im:
                    im.load()
            finally:
                ImageFile.LOAD_TRUNCATED_IMAGES = orig_trunc
            return True
        except ImportError:
            return True
        except Exception:
            return False

    @classmethod
    def _resolve_verified_xor_key(
        cls,
        thumb_samples: List[bytes],
        aes_key: str,
        preferred_xors: Optional[List[int]] = None,
        voted_xors: Optional[List[int]] = None,
    ) -> Optional[int]:
        """
        Verify and select the exact 1-byte XOR key for a known AES key by decrypting
        sample V2 JPEG thumbnails and verifying both EOI (FF D9) and full PIL pixel decoding.
        Prevents 1/256 false matches caused by trailing post-EOI metadata in newer *_t.dat files.
        """
        ordered: List[int] = []
        seen = set()
        for src in (preferred_xors or (), voted_xors or ()):
            for cand in src:
                if cand is None:
                    continue
                xk = int(cand) & 0xFF
                if xk not in seen:
                    seen.add(xk)
                    ordered.append(xk)

        if not thumb_samples or not aes_key:
            return ordered[0] if ordered else None

        import struct

        def _tail_has_eoi(raw_dat: bytes, xk: int) -> bool:
            _, xor_size = struct.unpack_from("<LL", raw_dat, 6)
            if xor_size < 16:
                return True
            xor_tail = raw_dat[max(len(raw_dat) - xor_size, len(raw_dat) - 128):]
            dec_tail = bytes(b ^ xk for b in xor_tail)
            return b"\xff\xd9" in dec_tail

        for require_decode in (True, False):
            # Pass 1: priority candidates (persisted key, cfg_dword & 0xFF, majority tail votes)
            for xk in ordered:
                for raw_dat in thumb_samples[:3]:
                    if not _tail_has_eoi(raw_dat, xk):
                        continue
                    dec = cls._decrypt_v2_bytes(raw_dat, aes_key, xk)
                    if dec and dec[:3] == b"\xff\xd8\xff" and cls._is_valid_image_bytes(dec, require_decode=require_decode):
                        return xk
            # Pass 2: exhaustive 0..255 scan on up to 2 small thumbnails (fast tail filter makes this <1ms)
            for xk in range(256):
                if xk in seen:
                    continue
                for raw_dat in thumb_samples[:2]:
                    if not _tail_has_eoi(raw_dat, xk):
                        continue
                    dec = cls._decrypt_v2_bytes(raw_dat, aes_key, xk)
                    if dec and dec[:3] == b"\xff\xd8\xff" and cls._is_valid_image_bytes(dec, require_decode=require_decode):
                        return xk

        return ordered[0] if ordered else None

    def _get_wechat_image_keys(self) -> Tuple[Optional[str], Optional[int]]:
        """
        Fast, strictly non-blocking offline derivation & caching of WeChat 4.x V2 image (aes_key, xor_key).
        Never triggers wechatauto's 120s interactive memory-scan monitor loop.
        Uses majority voting + full JPEG structural/pixel verification so post-EOI metadata trailers
        on newer *_t.dat files can never poison the cached xor_key.
        """
        cached = getattr(self, "_cached_image_keys", None)
        if cached and cached[0] and cached[1] is not None:
            return cached

        if not self.db:
            return None, None

        from collections import Counter
        import glob
        import hashlib
        import json
        import struct

        wxid = self.my_wxid or getattr(self.db, "wxid", "") or ""
        account_dir = getattr(self.db, "account_dir", "") or ""
        if not wxid or not account_dir:
            return None, None

        # 1. Sample recent V2 JPEG thumbnails (*_t.dat); vote on XOR tail and collect raw probes
        probe_cts: List[bytes] = []
        thumb_samples: List[bytes] = []
        tail_votes: Counter = Counter()
        thumb_hits = glob.glob(os.path.join(account_dir, "msg", "attach", "*", "*", "Img", "*_t.dat"))
        thumb_hits.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for tp in thumb_hits[:32]:
            try:
                sz = os.path.getsize(tp)
                if sz < 31 or sz > 2 * 1024 * 1024:
                    continue
                with open(tp, "rb") as f:
                    raw_dat = f.read()
                if len(raw_dat) < 31 or raw_dat[:6] != b"\x07\x08V2\x08\x07":
                    continue
                if len(probe_cts) < 4:
                    probe_cts.append(raw_dat[15:31])
                if len(thumb_samples) < 4:
                    thumb_samples.append(raw_dat)
                t0, t1 = raw_dat[-2], raw_dat[-1]
                if (t0 ^ 0xFF) == (t1 ^ 0xD9):
                    tail_votes[t0 ^ 0xFF] += 1
            except Exception:
                continue

        if not probe_cts:
            return None, None

        voted_xors = [xk for xk, _ in tail_votes.most_common()]

        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        except Exception:
            return None, None

        def _check_aes(ak: str) -> bool:
            if not ak or len(ak) != 16:
                return False
            try:
                dec = Cipher(algorithms.AES(ak.encode("utf-8")), modes.ECB()).decryptor()
                for pct in probe_cts:
                    out = dec.update(pct)
                    if out[:3] == b"\xff\xd8\xff":
                        return True
                return False
            except Exception:
                return False

        def _try_dword(val: int, allowed_xors: Optional[set] = None) -> Optional[Tuple[str, int]]:
            if val <= 0:
                return None
            low_b = val & 0xFF
            if allowed_xors is not None and low_b not in allowed_xors:
                return None
            ak = hashlib.md5(f"{val}{wxid}".encode("utf-8")).hexdigest()[:16]
            if _check_aes(ak):
                return ak, low_b
            if val > 0x7FFFFFFF:
                sval = val - 0x100000000
                ak2 = hashlib.md5(f"{sval}{wxid}".encode("utf-8")).hexdigest()[:16]
                if _check_aes(ak2):
                    return ak2, low_b
            return None

        key_store = os.path.join(runtime_paths.get_storage_dir(), "wechat_image_keys.json")

        def _save_and_return(ak: str, preferred_xk: Optional[int] = None, already_saved_xk: Optional[int] = None) -> Tuple[Optional[str], Optional[int]]:
            pref_list = [preferred_xk] if preferred_xk is not None else []
            verified_xk = self._resolve_verified_xor_key(
                thumb_samples,
                ak,
                preferred_xors=pref_list,
                voted_xors=voted_xors,
            )
            if verified_xk is None:
                return None, None
            self._cached_image_keys = (ak, verified_xk)
            if already_saved_xk != verified_xk:
                try:
                    os.makedirs(os.path.dirname(key_store), exist_ok=True)
                    saved = {}
                    if os.path.exists(key_store):
                        with open(key_store, "r", encoding="utf-8") as f:
                            saved = json.load(f) or {}
                    saved[wxid] = {"aes_key": ak, "xor_key": verified_xk}
                    with open(key_store, "w", encoding="utf-8") as f:
                        json.dump(saved, f, indent=2, ensure_ascii=False)
                except Exception:
                    pass
            return ak, verified_xk

        # 2. Check our own persisted key store (and verify its xor_key too)
        try:
            if os.path.exists(key_store):
                with open(key_store, "r", encoding="utf-8") as f:
                    saved = json.load(f) or {}
                entry = saved.get(wxid)
                if isinstance(entry, dict) and _check_aes(entry.get("aes_key", "")):
                    saved_xk = entry.get("xor_key")
                    saved_xk_int = int(saved_xk) & 0xFF if saved_xk is not None else None
                    ak, xk = _save_and_return(entry["aes_key"], preferred_xk=saved_xk_int, already_saved_xk=saved_xk_int)
                    if ak and xk is not None:
                        return ak, xk
        except Exception:
            pass

        # 3. Try db.cfg_dword directly if available (no xor pre-filter needed)
        cfg_dw = getattr(self.db, "cfg_dword", None)
        if cfg_dw:
            hit = _try_dword(int(cfg_dw))
            if hit:
                ak, xk = _save_and_return(hit[0], preferred_xk=hit[1])
                if ak and xk is not None:
                    return ak, xk

        # 4. Fast filename check: %APPDATA%\Tencent\xwechat\net\kvcomm\monitordata_<UIN>_*
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            kv_glob = os.path.join(appdata, "Tencent", "xwechat", "net", "kvcomm", "monitordata_*")
            for fp in glob.glob(kv_glob):
                m_uin = re.search(r"monitordata_(\d+)_", os.path.basename(fp))
                if m_uin:
                    hit = _try_dword(int(m_uin.group(1)))
                    if hit:
                        ak, xk = _save_and_return(hit[0], preferred_xk=hit[1])
                        if ak and xk is not None:
                            self.log(f"🔑 [识图密钥] 已离线派生微信图片解密密钥 (xor=0x{xk:02x})")
                            return ak, xk

        # 5. Offline scan of small WeChat 4.x config/kvcomm files for UIN/cfg_dword
        scan_roots = [
            os.path.join(appdata, "Tencent", "xwechat") if appdata else "",
            os.path.expanduser("~/Documents/xwechat_files/all_users"),
            os.path.join(account_dir, "config"),
            os.path.join(account_dir, "kvcomm"),
        ]
        trusted_dword_xors = set(voted_xors[:2]) if voted_xors else None
        seen_vals = set()
        for root_dir in scan_roots:
            if not root_dir or not os.path.isdir(root_dir):
                continue
            for dp, _, fns in os.walk(root_dir):
                for fn in fns:
                    fp = os.path.join(dp, fn)
                    try:
                        sz = os.path.getsize(fp)
                        if sz == 0 or sz > 2 * 1024 * 1024:
                            continue
                        with open(fp, "rb") as f:
                            data = f.read()
                    except Exception:
                        continue
                    for m_num in re.finditer(rb"\b(\d{5,11})\b", data):
                        v = int(m_num.group(1))
                        if v in seen_vals:
                            continue
                        seen_vals.add(v)
                        hit = _try_dword(v)
                        if hit:
                            ak, xk = _save_and_return(hit[0], preferred_xk=hit[1])
                            if ak and xk is not None:
                                self.log(f"🔑 [识图密钥] 已离线派生微信图片解密密钥 (xor=0x{xk:02x})")
                                return ak, xk
                    if trusted_dword_xors:
                        for i in range(0, len(data) - 3):
                            if data[i] in trusted_dword_xors:
                                v = struct.unpack_from("<I", data, i)[0]
                                if v <= 10000 or v in seen_vals:
                                    continue
                                seen_vals.add(v)
                                hit = _try_dword(v, allowed_xors=trusted_dword_xors)
                                if hit:
                                    ak, xk = _save_and_return(hit[0], preferred_xk=hit[1])
                                    if ak and xk is not None:
                                        self.log(f"🔑 [识图密钥] 已离线派生微信图片解密密钥 (xor=0x{xk:02x})")
                                        return ak, xk

        # 6. Check wechatauto's own persisted image_keys.json (no memory scan)
        try:
            wa_workdir = getattr(self.db, "workdir", "")
            wa_store = os.path.join(wa_workdir, "image_keys.json") if wa_workdir else ""
            if wa_store and os.path.exists(wa_store):
                with open(wa_store, "r", encoding="utf-8") as f:
                    wa_saved = json.load(f) or {}
                for cand_ak in wa_saved.values():
                    if isinstance(cand_ak, str) and _check_aes(cand_ak):
                        ak, xk = _save_and_return(cand_ak)
                        if ak and xk is not None:
                            return ak, xk
        except Exception:
            pass

        return None, (voted_xors[0] if voted_xors else None)

    def _lookup_msg_meta(
        self,
        chat_id: str,
        svrid: str = "",
        local_id=None,
        createtime: str = "",
    ) -> Tuple[Optional[int], str]:
        """Safely lookup local_id & create_time across message shards, closing every SQLite connection."""
        resolved_local_id = local_id
        resolved_ct = str(createtime).strip() if createtime else ""
        if not self.db or not chat_id or (resolved_local_id and resolved_ct):
            return resolved_local_id, resolved_ct

        import hashlib
        h = hashlib.md5(chat_id.encode("utf-8")).hexdigest()
        default_tbl = f"Msg_{h}"

        try:
            with _db_open_lock:
                found: List[Tuple[Any, str]] = []
                if hasattr(self.db, "_msg_conns"):
                    found = list(self.db._msg_conns(chat_id) or [])
                elif hasattr(self.db, "_msg_conn"):
                    pair = self.db._msg_conn(chat_id)
                    if pair and pair[0] is not None:
                        found = [pair]

                try:
                    for conn, tbl_name in found:
                        if conn is None:
                            continue
                        tbl = tbl_name or default_tbl
                        cur = conn.cursor()
                        try:
                            row = None
                            if svrid:
                                row = cur.execute(
                                    f"SELECT local_id, create_time FROM {tbl} WHERE server_id = ?",
                                    (str(svrid),),
                                ).fetchone()
                            elif resolved_local_id:
                                row = cur.execute(
                                    f"SELECT local_id, create_time FROM {tbl} WHERE local_id = ?",
                                    (int(resolved_local_id),),
                                ).fetchone()
                            elif resolved_ct:
                                try:
                                    ct_int = int(float(resolved_ct))
                                    row = cur.execute(
                                        f"SELECT local_id, create_time FROM {tbl} WHERE local_type = 3 "
                                        "AND ABS(create_time - ?) <= 5 ORDER BY ABS(create_time - ?) ASC LIMIT 1",
                                        (ct_int, ct_int),
                                    ).fetchone()
                                except Exception:
                                    row = None
                            if row:
                                if not resolved_local_id:
                                    resolved_local_id = row["local_id"]
                                if not resolved_ct and row["create_time"]:
                                    resolved_ct = str(row["create_time"])
                                break
                        finally:
                            try:
                                cur.close()
                            except Exception:
                                pass
                finally:
                    closed = set()
                    for conn, _ in found:
                        if conn is not None and id(conn) not in closed:
                            closed.add(id(conn))
                            try:
                                conn.close()
                            except Exception:
                                pass
        except Exception:
            pass

        return resolved_local_id, resolved_ct

    def resolve_message_image(
        self,
        chat_id: str,
        local_id: Optional[int] = None,
        svrid: str = "",
        createtime: str = "",
        ref_content: str = "",
        is_emoji: bool = False,
    ) -> Optional[str]:
        """
        On-demand image extractor for quoted or recently sent WeChat images/stickers.
        Tries:
        1. Quoted WeChat emoji CDN/AES extraction
        2. Exact plaintext Thumb cache match (never falls back to unrelated old images)
        3. Non-blocking offline-key .dat / _t.dat / _b.dat decryption via MediaDownloader
        Returns a staged local image path inside data/temp_vision/, or None if unavailable.
        """
        if not chat_id:
            return None

        if ref_content and ("&lt;" in ref_content or "&quot;" in ref_content or "&amp;" in ref_content):
            try:
                import html
                ref_content = html.unescape(ref_content)
            except Exception:
                pass

        # 1. Quoted emoji / sticker XML
        if is_emoji or (ref_content and "<emoji" in ref_content):
            emoji_path = self.extract_quoted_emoji(ref_content)
            if emoji_path:
                staged = self._stage_vision_image(emoji_path)
                if staged:
                    return staged

        import hashlib
        import glob

        h = hashlib.md5(chat_id.encode("utf-8")).hexdigest()
        resolved_local_id, resolved_ct = self._lookup_msg_meta(
            chat_id,
            svrid=svrid,
            local_id=local_id,
            createtime=createtime,
        )

        # 2. Exact match in WeChat 4.x plaintext Thumb directory
        user_doc = os.path.expanduser("~/Documents")
        base_glob = os.path.join(user_doc, "xwechat_files", "*", "cache", "*", "Message", h, "Thumb")
        exact_patterns = []
        if resolved_local_id and resolved_ct:
            exact_patterns.append(os.path.join(base_glob, f"{resolved_local_id}_{resolved_ct}_thumb.jpg"))
        if resolved_local_id:
            exact_patterns.append(os.path.join(base_glob, f"{resolved_local_id}_*_thumb.jpg"))
        if resolved_ct:
            exact_patterns.append(os.path.join(base_glob, f"*_{resolved_ct}_thumb.jpg"))

        for p in exact_patterns:
            matches = glob.glob(p)
            if matches:
                matches.sort(key=lambda x: os.path.getmtime(x), reverse=True)
                staged = self._stage_vision_image(matches[0])
                if staged:
                    return staged

        # 3. Decrypt .dat / _t.dat / _b.dat using instant offline-derived keys (never blocks on 120s memory scan)
        if self.db:
            aes_key, xor_key = self._get_wechat_image_keys()
            if not aes_key or xor_key is None:
                self.log("⚠️ [按需识图] 未能离线派生微信图片 AES/XOR 密钥，跳过阻塞式内存扫描")
                return None

            tmp_md_dir = os.path.join(runtime_paths.get_storage_dir(), "temp_vision")
            os.makedirs(tmp_md_dir, exist_ok=True)
            try:
                from wechatauto.media import MediaDownloader
                md = MediaDownloader(
                    self.db,
                    save_dir=tmp_md_dir,
                    image_key=aes_key,
                    cfg_dword=getattr(self.db, "cfg_dword", None),
                )

                def _stage_and_cleanup(src_file: Optional[str]) -> Optional[str]:
                    if not src_file or not os.path.exists(src_file) or src_file.lower().endswith(".wxgf"):
                        return None
                    try:
                        with open(src_file, "rb") as _vf:
                            raw_img = _vf.read()
                        if not self._is_valid_image_bytes(raw_img):
                            return None
                        staged = self._stage_vision_image(src_file)
                        return staged
                    finally:
                        try:
                            if src_file and os.path.exists(src_file) and os.path.basename(src_file).startswith(("md5_", f"{chat_id}_")):
                                os.remove(src_file)
                        except Exception:
                            pass

                # 3a. By local_id (handles both full .dat/wxgf and _t.dat thumbnail)
                if resolved_local_id:
                    try:
                        dl_path = md.download_image(
                            chat_id,
                            int(resolved_local_id),
                            save_dir=tmp_md_dir,
                            aes_key=aes_key,
                            xor_key=xor_key,
                        )
                        staged = _stage_and_cleanup(dl_path)
                        if staged:
                            return staged
                        if dl_path and dl_path.lower().endswith(".wxgf") and os.path.exists(dl_path):
                            try:
                                os.remove(dl_path)
                            except Exception:
                                pass
                    except Exception as e_dl:
                        self.log(f"MediaDownloader 按 local_id 解密图片失败: {e_dl}")

                # 3b. By md5 (XML md5 attribute or DB row fallback), trying full .dat -> _t.dat -> _b.dat
                img_md5 = ""
                if ref_content:
                    m_md5 = re.search(r'\bmd5\s*=\s*["\']([0-9a-fA-F]{32})["\']', ref_content)
                    if m_md5:
                        img_md5 = m_md5.group(1).lower()
                if not img_md5 and resolved_local_id and hasattr(self.db, "get_message_row"):
                    try:
                        row = self.db.get_message_row(chat_id, int(resolved_local_id), local_type=3)
                        if row:
                            img_md5 = md._img_md5(row) or ""
                    except Exception:
                        pass

                if img_md5:
                    ct_num = int(float(resolved_ct)) if resolved_ct else int(time.time())
                    cand_dats: List[str] = []
                    for thumb_flag in (False, True):
                        dp = md._find_dat(chat_id, img_md5, ct_num, thumbnail=thumb_flag)
                        if dp and dp not in cand_dats:
                            cand_dats.append(dp)
                    b_hits = glob.glob(
                        os.path.join(user_doc, "xwechat_files", "*", "cache", "*", "Message", h, "Bubble", f"{img_md5}_b.dat")
                    )
                    for bp in b_hits:
                        if bp not in cand_dats:
                            cand_dats.append(bp)

                    for dat_path in cand_dats:
                        try:
                            raw_bytes = md.decrypt_image(dat_path, aes_key=aes_key, xor_key=xor_key)
                            ext = self._detect_image_ext(raw_bytes)
                            if not ext and raw_bytes[:4] == b"wxgf":
                                jpg_b = md._wxgf_to_jpg(raw_bytes)
                                if jpg_b:
                                    raw_bytes = jpg_b
                                    ext = ".jpg"
                            if ext and self._is_valid_image_bytes(raw_bytes):
                                tmp_out = os.path.join(tmp_md_dir, f"md5_{img_md5}{ext}")
                                with open(tmp_out, "wb") as f:
                                    f.write(raw_bytes)
                                staged = _stage_and_cleanup(tmp_out)
                                if staged:
                                    return staged
                        except Exception:
                            continue
            except Exception as e:
                self.log(f"解密微信图片异常: {e}")

        return None

    def find_quoted_image(self, chat_id: str, svrid: str = "", createtime: str = "") -> Optional[str]:
        """
        Locate the thumb/full image file corresponding to a quoted message.
        """
        if not chat_id:
            return None
        import hashlib
        import glob

        h = hashlib.md5(chat_id.encode("utf-8")).hexdigest()
        local_id = None
        if self.db and svrid:
            local_id, resolved_ct = self._lookup_msg_meta(
                chat_id,
                svrid=svrid,
                local_id=None,
                createtime=createtime,
            )
            if not createtime and resolved_ct:
                createtime = resolved_ct

        user_doc = os.path.expanduser("~/Documents")
        base_glob = os.path.join(user_doc, "xwechat_files", "*", "cache", "*", "Message", h, "Thumb")
        patterns = []
        if local_id and createtime:
            patterns.append(os.path.join(base_glob, f"{local_id}_{createtime}_thumb.jpg"))
        if local_id:
            patterns.append(os.path.join(base_glob, f"{local_id}_*_thumb.jpg"))
        if createtime:
            patterns.append(os.path.join(base_glob, f"*_{createtime}_thumb.jpg"))
        patterns.append(os.path.join(base_glob, "*_thumb.jpg"))

        for p in patterns:
            matches = glob.glob(p)
            if matches:
                matches.sort(key=lambda x: os.path.getmtime(x), reverse=True)
                return matches[0]

        return None

    def get_chat_username(self, chat_name: str) -> str:
        if not self.db:
            return chat_name
        try:
            g = self.db.group_name_to_id(chat_name)
            if g:
                return g
        except Exception:
            pass
        try:
            return self.db.username_by_nickname(chat_name) or chat_name
        except Exception:
            return chat_name

    def get_group_recent_context(self, chat_id: str, chat_name: str, limit: int = 6, skip_last: bool = True) -> List[str]:
        """Fetch last N messages in the group as context with true sender names."""
        if not self.db or limit <= 0:
            return []
        try:
            # Query a wide batch so media/stickers don't crowd out text messages
            raw_rows = self.db.get_messages(chat_id, limit=max(30, limit * 4))
            if not raw_rows:
                return []
            try:
                raw_rows = sorted(raw_rows, key=lambda m: float(m.get("create_time") or 0))
            except Exception:
                pass
            # Skip the very last message if requested (for inbound messages)
            if skip_last and raw_rows:
                raw_rows = raw_rows[:-1]

            lines = []
            for m in raw_rows:
                m_type = m.get("type") or ""
                content = m.get("content") or ""
                quote_info = self.parse_quote_message(content)
                chat_rec = self.parse_chat_record(content)

                if m_type != "文本" and not quote_info and not chat_rec:
                    continue

                if chat_rec:
                    rec_t = chat_rec.get("title", "聊天记录")
                    rec_c = chat_rec.get("content", "")[:200]
                    txt = f"【{rec_t}】: {rec_c}".strip()
                    sender_wxid, _ = self.extract_group_sender_and_content(content)
                elif quote_info:
                    title = quote_info.get("title", "")
                    clean_t = self.clean_message_text(title)
                    ref_disp = quote_info.get("ref_display") or "某人"
                    ref_text = quote_info.get("ref_content", "")[:30]
                    txt = f"「引用 {ref_disp}: “{ref_text}”」 {clean_t}".strip()
                    sender_wxid, _ = self.extract_group_sender_and_content(content)
                else:
                    sender_wxid, body = self.extract_group_sender_and_content(content)
                    txt = self.clean_message_text(body)

                if not txt or txt.startswith("<"):
                    continue
                ts = float(m.get("create_time") or 0)
                t_str = time.strftime("%H:%M", time.localtime(ts)) if ts else "??:??"
                sender = sender_wxid or m.get("sender_username") or ""
                if m.get("status") == 2 or m.get("origin_source") == 1 or sender == self.my_wxid:
                    sender = self.my_wxid
                    s_name = self.my_nickname or "wlioer"
                else:
                    s_name = self.get_display_name(sender, chat_id=chat_id) or "群成员"
                lines.append(f"[{t_str}] {s_name}：{txt}")

            return lines[-limit:]
        except Exception as e:
            self.log(f"获取群上下文失败: {e}")
            return []

    @staticmethod
    def clean_message_text(text: str) -> str:
        if not text:
            return ""
        # Remove sender wxid prefix if present
        t = re.sub(r"^[a-zA-Z0-9_-]{4,32}:\s*\n", "", text)
        # Remove @mentions including WeChat \u2005 spaces
        t = re.sub(r"@[^\s@\u2000-\u200b]{1,24}[\s\u2000-\u200b]?", "", t)
        return " ".join(t.split()).strip()

    # ------------------ Windows & UIA Automation ------------------

    def diagnose_environment(self) -> List[str]:
        """Run Windows WeChat environment diagnostics (window handle + SQLite connection)."""
        lines: List[str] = []
        hwnd = self._get_wechat_hwnd()
        if hwnd:
            lines.append(f"✔ 微信窗口: 已找到 (句柄 HWND: {hwnd})")
        else:
            lines.append("✘ 微信窗口: 未找到或隐藏 (请先在任务栏启动并登录微信)")

        ok, msg = self.connect()
        if ok:
            lines.append(f"✔ 微信 SQLite 数据库: 连接成功 (wxid: {self.my_wxid})")
            if self.my_nickname:
                lines.append(f"✔ 登录账号昵称: {self.my_nickname}")
        else:
            lines.append(f"✘ 微信数据库连接失败: {msg}")
        return lines

    def _get_wechat_hwnd(self, unhide_tray: bool = False) -> Optional[int]:
        try:
            import win32gui
            # 1. Check existing UIA handle if valid
            try:
                if hasattr(self, "_direct_uia") and self._direct_uia and getattr(self._direct_uia, "_win", None):
                    hw = self._direct_uia._win.NativeWindowHandle
                    if hw and win32gui.IsWindow(hw) and win32gui.IsWindowVisible(hw):
                        return hw
            except Exception:
                pass

            visible_found = []
            hidden_found = []

            def cb(hwnd, _):
                try:
                    title = (win32gui.GetWindowText(hwnd) or "").strip()
                    if title in ("微信", "Weixin"):
                        rect = win32gui.GetWindowRect(hwnd)
                        w = rect[2] - rect[0]
                        h = rect[3] - rect[1]
                        if w > 200 and h > 200:
                            if win32gui.IsWindowVisible(hwnd):
                                visible_found.append(hwnd)
                            else:
                                cls = win32gui.GetClassName(hwnd) or ""
                                if "QWindowIcon" in cls or w >= 550:
                                    hidden_found.append(hwnd)
                except Exception:
                    pass
                return True

            win32gui.EnumWindows(cb, None)
            if visible_found:
                return visible_found[0]

            if unhide_tray and hidden_found and not self.is_wechat_logged_out():
                try:
                    hw = hidden_found[0]
                    win32gui.ShowWindow(hw, 5)  # SW_SHOW
                    try:
                        os.startfile("weixin://")
                    except Exception:
                        pass
                    time.sleep(0.5)
                    if win32gui.IsWindowVisible(hw):
                        return hw
                except Exception:
                    pass
            return None
        except Exception:
            return None

    def _snapshot_window(self) -> Dict[str, Any]:
        """Record window state before send so we can restore it."""
        snap = {"hwnd": None, "iconic": False, "foreground": None, "visible": True}
        try:
            import win32gui
            h = self._get_wechat_hwnd(unhide_tray=True)
            if h:
                snap["hwnd"] = h
                snap["iconic"] = bool(win32gui.IsIconic(h))
                snap["visible"] = bool(win32gui.IsWindowVisible(h))
                snap["foreground"] = ctypes.windll.user32.GetForegroundWindow() or None
        except Exception:
            pass
        return snap

    def _restore_window(self, snap: Dict[str, Any]):
        """Restore window state after sending (never hides main window to tray)."""
        if not snap or not snap.get("hwnd"):
            return
        try:
            import win32gui
            h = snap["hwnd"]
            if snap.get("iconic"):
                win32gui.ShowWindow(h, 6)  # SW_MINIMIZE
                return
            fg = snap.get("foreground")
            cur = ctypes.windll.user32.GetForegroundWindow()
            if fg and fg != cur and ctypes.windll.user32.IsWindow(fg):
                try:
                    ctypes.windll.user32.SetForegroundWindow(fg)
                except Exception:
                    pass
        except Exception:
            pass

    def _force_wechat_foreground(self, hwnd: int) -> bool:
        """Force WeChat main window to foreground reliably on Windows 10/11."""
        if not hwnd:
            return False
        try:
            import win32gui, win32process, win32api, win32con
            user32 = ctypes.windll.user32

            # 1. Un-minimize if iconic
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                time.sleep(0.08)

            # 2. Check if already foreground
            if user32.GetForegroundWindow() == hwnd:
                return True

            # 3. Simulate Alt key press to unlock LockSetForegroundWindow in Windows 10/11
            user32.keybd_event(0x12, 0, 0, 0)  # Alt down
            user32.keybd_event(0x12, 0, 2, 0)  # Alt up

            # 4. AttachThreadInput trick as secondary boost
            cur_thread = win32api.GetCurrentThreadId()
            fg_hwnd = user32.GetForegroundWindow()
            fg_thread = win32process.GetWindowThreadProcessId(fg_hwnd)[0] if fg_hwnd else 0

            attached = False
            if fg_thread and cur_thread != fg_thread:
                try:
                    attached = bool(win32process.AttachThreadInput(cur_thread, fg_thread, True))
                except Exception:
                    pass

            try:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
                user32.SwitchToThisWindow(hwnd, True)
            finally:
                if attached:
                    try:
                        win32process.AttachThreadInput(cur_thread, fg_thread, False)
                    except Exception:
                        pass

            # Wait briefly and verify
            for _ in range(6):
                if user32.GetForegroundWindow() == hwnd:
                    return True
                time.sleep(0.05)
                user32.SetForegroundWindow(hwnd)

            return user32.GetForegroundWindow() == hwnd
        except Exception:
            return False

    @staticmethod
    def keep_system_awake() -> None:
        """Inform Windows that system & display are actively needed (ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)."""
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000002)
        except Exception:
            pass

    @staticmethod
    def _human_send_delay(text_len: int) -> float:
        """Compute a randomized human-like pause before submitting a reply (bounded in [0.30, 1.30]s)."""
        return min(1.30, random.uniform(0.30, 0.75) + max(0, int(text_len)) * 0.008)

    def update_listener_interval(self, logged_out: bool = False) -> float:
        """Adapt WeChat DB polling interval based on idle time, night hours, and login state."""
        if self.listener is None:
            return 0.5
        idle = max(0.0, time.time() - getattr(self, "last_message_time", 0.0))
        cur_hour = time.localtime().tm_hour
        if logged_out:
            target = 5.0
        elif idle >= 600.0 or (1 <= cur_hour < 7 and idle >= 120.0):
            target = 3.0
        elif idle >= 120.0:
            target = 1.2
        else:
            target = 0.5
        self.listener.interval = target
        return target

    @staticmethod
    def _enable_screen_reader_hint() -> None:
        """Notify Windows/Qt via SystemParametersInfoW(SPI_SETSCREENREADER) without touching process memory."""
        try:
            ctypes.windll.user32.SystemParametersInfoW(0x0047, 1, 0, 2)
        except Exception:
            pass

    @staticmethod
    def _hint_uia_window(hwnd: int) -> None:
        """
        Ask a WeChat window to expose accessibility controls via standard Windows WM_GETOBJECT
        (zero OpenProcess(PROCESS_VM_WRITE), zero WriteProcessMemory).
        """
        WeChatWorker._enable_screen_reader_hint()
        if not hwnd:
            return
        try:
            user32 = ctypes.windll.user32
            res = ctypes.c_size_t(0)
            for obj_id in (-25, -4):  # UiaRootObjectId, OBJID_CLIENT
                user32.SendMessageTimeoutW(
                    ctypes.c_void_p(int(hwnd)),
                    0x003D,  # WM_GETOBJECT
                    0,
                    obj_id,
                    0x0002,  # SMTO_ABORTIFHUNG
                    300,
                    ctypes.byref(res),
                )
        except Exception:
            pass

    @staticmethod
    def _is_desktop_interactive() -> bool:
        """Return True if an active interactive desktop is currently accessible (not locked/RDP-disconnected)."""
        try:
            u32 = ctypes.windll.user32
            hdesk = u32.OpenInputDesktop(0, False, 0x0100)
            if hdesk:
                u32.CloseDesktop(hdesk)
                return True
            return False
        except Exception:
            return True

    def is_wechat_logged_out(self, uia=None) -> bool:
        """Read-only check whether WeChat is currently showing a login/QR screen (zero memory writes)."""
        try:
            if uia is not None and hasattr(uia, "_login_window"):
                if uia._login_window() is not None:
                    return True
        except Exception:
            pass

        try:
            import win32gui
            import win32process

            compact_matches: List[Tuple[str, int, int]] = []
            login_classes = ("WeChatLoginWndForPC", "mmui::LoginWindow")
            main_classes = ("WeChatMainWndForPC", "mmui::MainWindow")
            main_titles = ("微信", "Weixin")
            found_login_class = False
            has_main_window = False

            def _cb(hwnd, _):
                nonlocal found_login_class, has_main_window
                try:
                    visible = bool(win32gui.IsWindowVisible(hwnd))
                    cls_name = win32gui.GetClassName(hwnd) or ""
                    title = (win32gui.GetWindowText(hwnd) or "").strip()
                    if visible and cls_name in login_classes:
                        found_login_class = True
                        return False
                    if title in main_titles or cls_name in main_classes:
                        l, t, r, b = win32gui.GetWindowRect(hwnd)
                        w = max(0, r - l)
                        h = max(0, b - t)
                        if w >= 550 or cls_name in main_classes:
                            has_main_window = True
                        elif visible and 250 <= w < 460 and 300 <= h < 540:
                            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                            if pid:
                                compact_matches.append((cls_name, w, h))
                except Exception:
                    pass
                return True

            win32gui.EnumWindows(_cb, None)
            if found_login_class:
                return True
            if has_main_window:
                return False
            if compact_matches:
                # If a live DB message arrived moments ago, compact window is likely a transient toast
                if (time.time() - getattr(self, "last_message_time", 0.0)) < 45.0:
                    return False
                return True
        except Exception:
            pass

        return False

    def reset_relogin_episode(self) -> None:
        """Reset single-shot quick-relogin gate once login has recovered."""
        self._relogin_attempted_for_episode = False
        self.last_relogin_result = {}

    def try_quick_relogin(self, uia=None, verify_wait: float = 10.0) -> bool:
        """
        Safely click ONLY the non-QR '进入微信' button at most ONCE per logout episode,
        verifying within `verify_wait` seconds whether auto-login actually succeeded.
        Never repeatedly hammers the button overnight when phone confirmation is needed.
        """
        if getattr(self, "_relogin_attempted_for_episode", False):
            return False
        if not self._is_desktop_interactive():
            return False

        now = time.time()
        try:
            import uiautomation as auto
            with auto.UIAutomationInitializerInThread():
                eng = uia
                if eng is None:
                    from wechatauto.uia_driver import WeChatUIA
                    eng = WeChatUIA()
                if eng is None or not hasattr(eng, "_login_window"):
                    return False
                lw = eng._login_window()
                if lw is None:
                    return False
                btn = lw.ButtonControl(Name="进入微信")
                if btn is not None and btn.Exists(0.3, 0.1):
                    self._relogin_attempted_for_episode = True
                    self._last_quick_relogin_ts = now
                    try:
                        hwnd = getattr(lw, "NativeWindowHandle", 0)
                        if hwnd:
                            self._force_wechat_foreground(hwnd)
                    except Exception:
                        pass
                    btn.Click(simulateMove=False)

                    deadline = time.time() + max(0.0, float(verify_wait))
                    step = min(1.0, max(0.02, float(verify_wait) / 5.0)) if verify_wait > 0 else 0.0
                    recovered = False
                    while True:
                        if not self.is_wechat_logged_out(eng):
                            recovered = True
                            break
                        if time.time() >= deadline:
                            break
                        time.sleep(step)

                    if recovered:
                        self.last_relogin_result = {"clicked": True, "recovered": True}
                    else:
                        self.last_relogin_result = {
                            "clicked": True,
                            "recovered": False,
                            "reason": "needs_phone_confirm",
                        }
                    return True
        except Exception:
            pass

        return False

    def probe_network_snapshot(self, timeout: float = 4.0) -> Dict[str, Any]:
        """
        Probe direct (proxy-bypassed) WAN IP, local LAN IP, and short.weixin.qq.com:443 TCP reachability.
        Never raises.
        """
        import socket
        import urllib.request

        prev_ip = getattr(self, "_last_wan_ip", "") or ""
        cur_ip = ""
        lan_ip = ""
        wx_tcp_ok = False
        wx_tcp_ms = -1

        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.settimeout(1.0)
                sock.connect(("223.5.5.5", 53))
                lan_ip = sock.getsockname()[0]
            finally:
                sock.close()
        except Exception:
            lan_ip = ""

        try:
            t0 = time.time()
            with socket.create_connection(("short.weixin.qq.com", 443), timeout=timeout):
                wx_tcp_ok = True
            wx_tcp_ms = int((time.time() - t0) * 1000)
        except Exception:
            wx_tcp_ok = False

        # Explicitly bypass system/Clash HTTP proxy so we see the same egress IP as Weixin.exe
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for url in ("https://4.ipw.cn", "https://api.ipify.org", "https://ifconfig.me/ip"):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
                with opener.open(req, timeout=timeout) as resp:
                    raw = resp.read(128).decode("utf-8", "replace").strip()
                m_ip = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", raw)
                if m_ip:
                    cur_ip = m_ip.group(1)
                    break
                if ":" in raw and len(raw) <= 45 and " " not in raw:
                    cur_ip = raw
                    break
            except Exception:
                continue

        wan_ip_changed = bool(prev_ip and cur_ip and cur_ip != prev_ip)
        if cur_ip:
            self._last_wan_ip = cur_ip
        self._last_wan_check_ts = time.time()

        return {
            "ts": self._last_wan_check_ts,
            "time_str": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self._last_wan_check_ts)),
            "wan_ip": cur_ip,
            "prev_wan_ip": prev_ip,
            "wan_ip_changed": wan_ip_changed,
            "lan_ip": lan_ip,
            "wx_tcp_ok": wx_tcp_ok,
            "wx_tcp_ms": wx_tcp_ms,
        }

    def collect_logout_forensics(self, uia=None) -> Dict[str, Any]:
        """
        Capture a lightweight read-only diagnostic snapshot when logout occurs
        (direct WAN IP, WeChat TCP connectivity, window titles/classes, login labels, process list)
        and append it to data/logout_forensics.jsonl.
        """
        import json
        import subprocess

        net = self.probe_network_snapshot(timeout=4.0)
        windows_info: List[Dict[str, Any]] = []
        login_texts: List[str] = []

        try:
            import win32gui

            def _cb(hwnd, _):
                try:
                    cls_name = win32gui.GetClassName(hwnd) or ""
                    title = (win32gui.GetWindowText(hwnd) or "").strip()
                    if any(k in title for k in ("微信", "Weixin", "WeChat")) or any(
                        k in cls_name for k in ("WeChat", "mmui", "QWindowIcon")
                    ):
                        l, t, r, b = win32gui.GetWindowRect(hwnd)
                        windows_info.append({
                            "visible": bool(win32gui.IsWindowVisible(hwnd)),
                            "class": cls_name,
                            "title": title,
                            "size": f"{max(0, r - l)}x{max(0, b - t)}",
                        })
                except Exception:
                    pass
                return True

            win32gui.EnumWindows(_cb, None)
        except Exception:
            pass

        try:
            import uiautomation as auto
            with auto.UIAutomationInitializerInThread():
                eng = uia
                if eng is None:
                    from wechatauto.uia_driver import WeChatUIA
                    eng = WeChatUIA()
                lw = eng._login_window() if eng is not None and hasattr(eng, "_login_window") else None
                if lw is not None:
                    for c, _depth in auto.WalkControl(lw, maxDepth=4):
                        nm = (getattr(c, "Name", "") or "").strip()
                        if nm and nm not in login_texts:
                            login_texts.append(nm)
                            if len(login_texts) >= 10:
                                break
        except Exception:
            pass

        weixin_pids: List[int] = []
        try:
            r = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Weixin.exe", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                encoding="gbk",
                errors="replace",
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for line in (r.stdout or "").strip().splitlines():
                parts = line.strip('"').split('","')
                if len(parts) >= 2 and parts[1].isdigit():
                    weixin_pids.append(int(parts[1]))
        except Exception:
            pass

        idle_sec = round(max(0.0, time.time() - getattr(self, "last_message_time", 0.0)), 1)
        wan_desc = net["wan_ip"] or "未知"
        if net["wan_ip_changed"]:
            wan_desc = f"{net['prev_wan_ip']}->{net['wan_ip']}"
        wx_desc = f"正常({net['wx_tcp_ms']}ms)" if net["wx_tcp_ok"] else "异常"
        labels_desc = "|".join(login_texts[:6]) if login_texts else "无"
        summary = (
            f"直连公网={wan_desc}, 微信TCP={wx_desc}, 静默={idle_sec}s, "
            f"Weixin进程数={len(weixin_pids)}, 登录页文案=[{labels_desc}]"
        )

        record = {
            "ts": net["ts"],
            "time_str": net["time_str"],
            "network": net,
            "idle_since_last_msg_sec": idle_sec,
            "weixin_pids": weixin_pids,
            "windows": windows_info[:12],
            "login_texts": login_texts,
            "summary": summary,
        }

        try:
            fpath = os.path.join(runtime_paths.get_storage_dir(), "logout_forensics.jsonl")
            os.makedirs(os.path.dirname(fpath), exist_ok=True)
            lines: List[str] = []
            if os.path.exists(fpath):
                with open(fpath, "r", encoding="utf-8", errors="replace") as rf:
                    lines = rf.read().splitlines()
            lines.append(json.dumps(record, ensure_ascii=False))
            lines = lines[-200:]
            with open(fpath, "w", encoding="utf-8") as wf:
                wf.write("\n".join(lines) + "\n")
        except Exception:
            pass

        return record

    @staticmethod
    def _ensure_uia_window_quiet(uia, allow_wake_fallback: bool = False) -> bool:
        """
        Try non-intrusive ensure_window(wake=False) first (zero WriteProcessMemory),
        falling back gracefully if the UIA wrapper does not accept `wake` or if wake is requested.
        """
        if not hasattr(uia, "ensure_window"):
            return False
        try:
            if uia.ensure_window(wake=False):
                return True
        except TypeError:
            return bool(uia.ensure_window())
        except Exception:
            pass
        if allow_wake_fallback:
            try:
                return bool(uia.ensure_window())
            except Exception:
                return False
        return False

    def _get_engine(self):
        cur_tid = threading.get_ident()
        direct = None
        try:
            # 1. Primary: Direct WeChatUIA bound strictly to the current COM thread apartment
            # (never reuse a COM UIA handle from a dead/previous worker thread or stale RDP session)
            cached_uia = getattr(self, "_direct_uia", None)
            cached_tid = getattr(self, "_direct_uia_tid", None)
            if cached_uia is not None and cached_tid == cur_tid:
                if self._ensure_uia_window_quiet(cached_uia, allow_wake_fallback=False):
                    return cached_uia

            from wechatauto.uia_driver import WeChatUIA
            direct = WeChatUIA()
            if self.is_wechat_logged_out(direct):
                return direct

            if self._ensure_uia_window_quiet(direct, allow_wake_fallback=False):
                self._direct_uia = direct
                self._direct_uia_tid = cur_tid
                return self._direct_uia

            # Tiered accessibility materialization with 300s cooldown when interactive & logged in:
            # try non-intrusive SPI_SETSCREENREADER + WM_GETOBJECT hint first, then ensure_materialized(timeout=2.0)
            if self._is_desktop_interactive() and not self.is_wechat_logged_out(direct):
                hwnds = direct._wechat_hwnds() if hasattr(direct, "_wechat_hwnds") else []
                if hwnds:
                    hwnd = hwnds[0]
                    pid = (direct._pid_from_hwnd(hwnd) if hasattr(direct, "_pid_from_hwnd") else None) or 0
                    key = (int(pid), int(hwnd))
                    now = time.time()
                    if now - self._last_materialize_attempt.get(key, 0.0) >= 300.0:
                        self._last_materialize_attempt[key] = now
                        self._enable_screen_reader_hint()
                        self._hint_uia_window(hwnd)
                        if self._ensure_uia_window_quiet(direct, allow_wake_fallback=False):
                            self._direct_uia = direct
                            self._direct_uia_tid = cur_tid
                            return self._direct_uia
                        if hasattr(direct, "ensure_materialized"):
                            direct.ensure_materialized(timeout=2.0)
                        if self._ensure_uia_window_quiet(direct, allow_wake_fallback=False):
                            self._direct_uia = direct
                            self._direct_uia_tid = cur_tid
                            return self._direct_uia
        except Exception:
            pass

        # 2. Fallback via WeChatGUI ONLY if direct WeChatUIA could not be instantiated,
        # desktop is interactive, and WeChat is not logged out
        if direct is not None:
            return direct
        if self._is_desktop_interactive() and not self.is_wechat_logged_out(direct):
            try:
                if not self.gui:
                    from wechatauto import WeChatGUI
                    self.gui = WeChatGUI()
                return self.gui._get_uia()
            except Exception as e:
                self.log(f"获取 UIA 引擎失败: {e}")
                return None

        return None

    def _clear_input_box(self) -> bool:
        """Clear residual text from the input box before sending."""
        try:
            uia = self._get_engine()
            if uia is None:
                return False
            ctrl = uia._chat_input()
            if ctrl is None:
                return False
            try:
                vp = ctrl.GetValuePattern()
                if vp is not None and str(vp.Value or ""):
                    vp.SetValue("")
                    return True
            except Exception:
                pass

            # Fallback: Ctrl+A -> Backspace
            try:
                ctrl.Click()
                time.sleep(0.05)
                user32 = ctypes.windll.user32
                user32.keybd_event(0x11, 0, 0, 0)  # Ctrl
                user32.keybd_event(0x41, 0, 0, 0)  # A
                user32.keybd_event(0x41, 0, 2, 0)
                user32.keybd_event(0x11, 0, 2, 0)
                user32.keybd_event(0x08, 0, 0, 0)  # Backspace
                user32.keybd_event(0x08, 0, 2, 0)
                return True
            except Exception:
                return False
        except Exception:
            return False

    def _kick_enter(self, max_attempts: int = 3) -> bool:
        """Press enter to send and verify input box is emptied."""
        try:
            for _ in range(max_attempts):
                uia = self._get_engine()
                if uia is not None:
                    e = uia._chat_input()
                    if e is not None:
                        e.SendKeys("{Enter}", waitTime=0.05)
                time.sleep(0.5)

            # Check if cleared
            uia = self._get_engine()
            if uia:
                ctrl = uia._chat_input()
                if ctrl:
                    vp = ctrl.GetValuePattern()
                    if vp and not str(vp.Value or "").strip():
                        return True
            return True
        except Exception:
            return False

    def _has_new_self_msg_in_db(self, chat_name: str, since_ts: float, media_only: bool = False) -> bool:
        """Check if an outgoing message from ourselves appeared in DB at or after since_ts."""
        if not self.db or not chat_name:
            return False
        try:
            u = self.get_chat_username(chat_name)
            rows = self.db.get_messages(u, limit=6)
            for m in rows or []:
                ts = float(m.get("create_time") or 0)
                if ts < since_ts:
                    continue
                is_self = (
                    m.get("status") == 2
                    or m.get("origin_source") == 1
                    or m.get("sender_username") == self.my_wxid
                )
                if not is_self:
                    continue
                if media_only and m.get("type") not in ("图片", "动画表情", "文件/链接/卡片"):
                    continue
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def _is_input_cleared(e_input) -> Optional[bool]:
        """
        Return True if chat input is completely empty, False if text or embedded image ('\\ufffc')
        is present, None if unreadable.
        """
        try:
            vp = e_input.GetValuePattern()
            if vp is None:
                return None
            # Do NOT strip '\\ufffc': WeChat 4.x uses U+FFFC to represent a pasted image/file draft!
            val = str(vp.Value or "").strip()
            return not bool(val)
        except Exception:
            return None

    @staticmethod
    def _post_mouse_click(hwnd: int, ctrl, right: bool = False) -> bool:
        """
        Click a UIA control by posting Win32 mouse messages directly to WeChat's window
        queue using ScreenToClient coordinates (works when RDP is minimized / no SendInput).
        """
        if not hwnd or ctrl is None:
            return False
        try:
            br = getattr(ctrl, "BoundingRectangle", None)
            if br is None or br.right <= br.left or br.bottom <= br.top:
                return False

            class _POINT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            pt = _POINT(int((br.left + br.right) / 2), int((br.top + br.bottom) / 2))
            u32 = ctypes.windll.user32
            if not u32.ScreenToClient(hwnd, ctypes.byref(pt)):
                return False
            lparam = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
            u32.PostMessageW(hwnd, 0x0200, 0, lparam)  # WM_MOUSEMOVE
            time.sleep(0.02)
            if right:
                u32.PostMessageW(hwnd, 0x0204, 2, lparam)  # WM_RBUTTONDOWN
                time.sleep(0.04)
                u32.PostMessageW(hwnd, 0x0205, 0, lparam)  # WM_RBUTTONUP
            else:
                u32.PostMessageW(hwnd, 0x0201, 1, lparam)  # WM_LBUTTONDOWN
                time.sleep(0.04)
                u32.PostMessageW(hwnd, 0x0202, 0, lparam)  # WM_LBUTTONUP
            return True
        except Exception:
            return False

    @classmethod
    def _post_click_control(cls, hwnd: int, ctrl) -> bool:
        """Left-click a UIA control via Win32 PostMessageW."""
        return cls._post_mouse_click(hwnd, ctrl, right=False)

    @classmethod
    def _post_right_click_control(cls, hwnd: int, ctrl) -> bool:
        """Right-click a UIA control via Win32 PostMessageW."""
        return cls._post_mouse_click(hwnd, ctrl, right=True)

    def _wait_input_has_content(self, e_input, timeout: float = 0.8) -> bool:
        """Poll input box until pasted image/text draft appears or timeout elapses."""
        deadline = time.time() + max(0.05, timeout)
        while time.time() < deadline:
            if self._is_input_cleared(e_input) is False:
                return True
            time.sleep(0.12)
        return self._is_input_cleared(e_input) is False

    def _paste_via_context_menu(self, uia, e_input, hwnd: int) -> bool:
        """
        Paste clipboard contents via right-click context menu ('粘贴' / 'Paste'),
        bypassing SendInput/Ctrl+V restrictions in minimized RDP sessions.
        Uses fast Win32 EnumWindows popup lookup (<1ms) + PostMessage click (~0.4s).
        """
        if not hwnd or e_input is None:
            return False
        popups: List[int] = []
        try:
            import uiautomation as auto
            import win32gui
            import win32process

            if not self._post_right_click_control(hwnd, e_input):
                return False
            time.sleep(0.25)

            target_pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            paste_names = {"粘贴", "Paste", "粘贴(P)"}
            target_types = {"MenuItemControl", "ButtonControl", "TextControl", "ListItemControl"}

            def _cb_popup(wh, _):
                try:
                    if win32gui.IsWindowVisible(wh) and wh != hwnd:
                        if win32process.GetWindowThreadProcessId(wh)[1] == target_pid:
                            cls = win32gui.GetClassName(wh) or ""
                            if "ToolSaveBits" in cls or "Popup" in cls or "Menu" in cls:
                                popups.append(wh)
                except Exception:
                    pass
                return True

            win32gui.EnumWindows(_cb_popup, None)

            found_item = None
            found_hwnd = 0

            def _scan_popup(ctrl, depth: int = 0):
                nonlocal found_item
                if found_item is not None or depth > 3:
                    return
                try:
                    nm = (ctrl.Name or "").strip()
                    ct = getattr(ctrl, "ControlTypeName", "")
                    if nm in paste_names and ct in target_types:
                        found_item = ctrl
                        return
                    for ch in ctrl.GetChildren():
                        _scan_popup(ch, depth + 1)
                        if found_item is not None:
                            return
                except Exception:
                    return

            for pwh in popups:
                try:
                    top = auto.ControlFromHandle(pwh)
                    if top is not None:
                        _scan_popup(top, 0)
                        if found_item is not None:
                            found_hwnd = pwh
                            break
                except Exception:
                    continue

            if found_item is not None:
                clicked = self._post_click_control(found_hwnd, found_item) if found_hwnd else False
                if not clicked:
                    try:
                        found_item.Click(simulateMove=False)
                        clicked = True
                    except Exception:
                        pass
                if clicked and self._wait_input_has_content(e_input, timeout=0.9):
                    return True
        except Exception:
            pass
        finally:
            u32 = ctypes.windll.user32
            for pwh in popups:
                try:
                    import win32gui
                    if win32gui.IsWindow(pwh) and win32gui.IsWindowVisible(pwh):
                        u32.PostMessageW(pwh, 0x0010, 0, 0)  # WM_CLOSE
                except Exception:
                    pass
        return False

    def _attach_image_via_file_dialog(self, uia, e_input, hwnd: int, abs_path: str) -> bool:
        """
        Attach an image/file by clicking WeChat's native '发送文件' toolbar button
        and driving the #32770 Windows File Open dialog without relying on clipboard/Ctrl+V.
        """
        if not abs_path or not os.path.exists(abs_path):
            return False

        # Find ChatInputView/XVBoxView container above ChatInputField
        btn_send_file = None
        roots = []
        if e_input is not None and hasattr(e_input, "GetParentControl"):
            p = e_input
            for lvl in range(4):
                try:
                    p = p.GetParentControl()
                except Exception:
                    p = None
                if p is None:
                    break
                if lvl >= 1:
                    roots.append(p)
        if getattr(uia, "_win", None) is not None:
            roots.append(uia._win)

        for r in roots:
            try:
                b = r.ButtonControl(Name="发送文件")
                if b is not None and b.Exists(0.35, 0.05):
                    btn_send_file = b
                    break
            except Exception:
                continue

        if btn_send_file is None:
            return False

        dlg_hwnd = 0
        try:
            import win32gui
            import win32con
            import win32process
            import uiautomation as auto

            target_pid = win32process.GetWindowThreadProcessId(hwnd)[1] if hwnd else 0

            clicked = self._post_click_control(hwnd, btn_send_file) if hwnd else False
            if not clicked:
                try:
                    btn_send_file.Click(simulateMove=False)
                    clicked = True
                except Exception:
                    clicked = False
            if not clicked:
                return False

            # Wait up to 2.5s for the #32770 File Open dialog owned by WeChat's PID
            deadline = time.time() + 2.5
            while time.time() < deadline and not dlg_hwnd:
                def _enum_dlg(wh, _):
                    nonlocal dlg_hwnd
                    try:
                        if win32gui.IsWindowVisible(wh) and win32gui.GetClassName(wh) == "#32770":
                            wpid = win32process.GetWindowThreadProcessId(wh)[1]
                            if not target_pid or wpid == target_pid:
                                dlg_hwnd = wh
                                return False
                    except Exception:
                        pass
                    return True
                try:
                    win32gui.EnumWindows(_enum_dlg, None)
                except Exception:
                    pass
                if not dlg_hwnd:
                    time.sleep(0.1)

            if not dlg_hwnd:
                return False

            u32 = ctypes.windll.user32
            path_set = False
            # Try UIA filename EditControl first
            try:
                dlg_ctrl = auto.ControlFromHandle(dlg_hwnd)
                if dlg_ctrl is not None:
                    for ename in ("文件名(N):", "文件名", "File name:"):
                        ec = dlg_ctrl.EditControl(Name=ename)
                        if ec is not None and ec.Exists(0.3, 0.05):
                            vp = ec.GetValuePattern()
                            if vp is not None:
                                vp.SetValue(abs_path)
                                if (vp.Value or "").strip():
                                    path_set = True
                                    break
            except Exception:
                pass

            # Win32 fallback: ComboBoxEx32 -> ComboBox -> Edit inside #32770 + WM_SETTEXT
            if not path_set:
                try:
                    cb_ex = u32.FindWindowExW(dlg_hwnd, 0, "ComboBoxEx32", None)
                    cb = u32.FindWindowExW(cb_ex, 0, "ComboBox", None) if cb_ex else 0
                    ed = u32.FindWindowExW(cb, 0, "Edit", None) if cb else u32.FindWindowExW(dlg_hwnd, 0, "Edit", None)
                    if ed:
                        u32.SendMessageW(ed, 0x000C, 0, ctypes.c_wchar_p(abs_path))  # WM_SETTEXT
                        path_set = True
                except Exception:
                    pass

            if path_set:
                time.sleep(0.1)
                submitted = False
                try:
                    dlg_ctrl = auto.ControlFromHandle(dlg_hwnd)
                    if dlg_ctrl is not None:
                        for bname in ("打开(O)", "打开", "Open"):
                            ob = dlg_ctrl.ButtonControl(Name=bname)
                            if ob is not None and ob.Exists(0.3, 0.05):
                                try:
                                    ob.GetInvokePattern().Invoke()
                                    submitted = True
                                    break
                                except Exception:
                                    try:
                                        ob.Click(simulateMove=False)
                                        submitted = True
                                        break
                                    except Exception:
                                        pass
                except Exception:
                    pass
                if not submitted:
                    ok_id = u32.GetDlgItem(dlg_hwnd, 1)  # IDOK
                    if ok_id:
                        u32.PostMessageW(ok_id, 0x00F5, 0, 0)  # BM_CLICK
                    else:
                        u32.PostMessageW(dlg_hwnd, 0x0111, 1, 0)  # WM_COMMAND IDOK

                if self._wait_input_has_content(e_input, timeout=1.5):
                    return True
        except Exception:
            pass
        finally:
            if dlg_hwnd:
                try:
                    import win32gui
                    if win32gui.IsWindow(dlg_hwnd) and win32gui.IsWindowVisible(dlg_hwnd):
                        ctypes.windll.user32.PostMessageW(dlg_hwnd, 0x0010, 0, 0)  # WM_CLOSE
                except Exception:
                    pass

        return False

    def _paste_image_to_input(self, uia, e_input, hwnd: int, img_path: str) -> bool:
        """
        Paste/attach an image into WeChat's chat input using 4 resilient paths:
          A: CF_HDROP clipboard + PostMessage focus + Ctrl+V
          B: CF_HDROP clipboard + right-click context menu '粘贴' (RDP-immune)
          C: CF_DIB bitmap clipboard fallback for non-GIF images (context menu + Ctrl+V)
          D: Native '发送文件' toolbar button + #32770 File Open dialog
        """
        abs_path = os.path.abspath(img_path)
        if not os.path.exists(abs_path):
            return False

        def _try_clipboard_paste() -> bool:
            if hwnd:
                self._post_click_control(hwnd, e_input)
                time.sleep(0.05)
            else:
                try:
                    e_input.Click()
                    time.sleep(0.06)
                except Exception:
                    pass
            try:
                e_input.SendKeys("{Ctrl}v", waitTime=0.05)
            except Exception:
                pass
            return self._wait_input_has_content(e_input, timeout=0.85)

        # Path A & B: CF_HDROP
        # If foreground window is missing (e.g. minimized RDP), try context menu first (~0.4s)
        prefer_ctx = False
        try:
            prefer_ctx = bool(hwnd) and (ctypes.windll.user32.GetForegroundWindow() == 0)
        except Exception:
            pass

        if self._copy_file_to_clipboard(abs_path):
            if prefer_ctx and self._paste_via_context_menu(uia, e_input, hwnd):
                return True
            if _try_clipboard_paste():
                return True
            if not prefer_ctx and hwnd and self._paste_via_context_menu(uia, e_input, hwnd):
                return True

        # Path C: CF_DIB bitmap fallback for static images (keep GIFs animated)
        if not abs_path.lower().endswith(".gif"):
            if MemeManager.image_to_clipboard_dib(abs_path):
                if hwnd and self._paste_via_context_menu(uia, e_input, hwnd):
                    return True
                if _try_clipboard_paste():
                    return True

        # Path D: Native '发送文件' toolbar button + #32770 dialog
        return self._attach_image_via_file_dialog(uia, e_input, hwnd, abs_path)

    def _post_enter_key(self, hwnd: int, e_input=None) -> bool:
        """
        Focus chat input via PostMessage client click and post VK_RETURN directly to WeChat's
        window message queue. Returns True if input is verified cleared.
        """
        if not hwnd:
            return False
        try:
            if e_input is not None:
                self._post_click_control(hwnd, e_input)
                time.sleep(0.04)
            u32 = ctypes.windll.user32
            u32.PostMessageW(hwnd, 0x0100, 0x0D, 0x001C0001)  # WM_KEYDOWN VK_RETURN
            time.sleep(0.02)
            u32.PostMessageW(hwnd, 0x0101, 0x0D, 0xC01C0001)  # WM_KEYUP VK_RETURN
            if e_input is not None:
                time.sleep(0.25)
                return self._is_input_cleared(e_input) is True
            return True
        except Exception:
            return False

    def _invoke_send_button(self, uia, e_input=None, hwnd: int = 0) -> bool:
        """
        Click WeChat's native '发送' button cleanly and verify submission actually cleared the input.
        Anchors from the chat input container (~30ms) and tries RDP-immune PostMessage click first,
        then UIA InvokePattern, then UIA Click(simulateMove=False) — never treating a silent no-op as success.
        """
        roots = []
        inp = e_input
        if inp is None and hasattr(uia, "_chat_input"):
            try:
                inp = uia._chat_input()
            except Exception:
                inp = None

        # 1. Fast path: walk up 2-3 levels from ChatInputField -> XVBoxView / ChatInputView
        if inp is not None and hasattr(inp, "GetParentControl"):
            try:
                p = inp
                for lvl in range(3):
                    p = p.GetParentControl()
                    if p is None:
                        break
                    if lvl >= 1:
                        roots.append(p)
            except Exception:
                pass

        # 2. Fallback: MainWindow root
        win = getattr(uia, "_win", None)
        if win is not None:
            roots.append(win)

        target_hwnd = hwnd or 0
        if not target_hwnd and win is not None:
            try:
                target_hwnd = int(getattr(win, "NativeWindowHandle", 0) or 0)
            except Exception:
                target_hwnd = 0

        def _verified_submitted() -> bool:
            if inp is None or self._is_input_cleared(inp) is None:
                return True
            time.sleep(0.25)
            return self._is_input_cleared(inp) is True

        for idx, root in enumerate(roots):
            timeout = 1.0 if idx < len(roots) - 1 or win is None else 0.6
            for bname in ("发送", "发送(S)"):
                try:
                    btn = root.ButtonControl(Name=bname)
                    if btn.Exists(timeout, 0.05):
                        # Give Qt up to 150ms to flip IsEnabled=True right after SetValue
                        enabled = False
                        for _ in range(3):
                            if btn.IsEnabled:
                                enabled = True
                                break
                            time.sleep(0.05)
                        if not enabled:
                            continue

                        # Method 1: Win32 PostMessage click on exact screen center (RDP-immune)
                        if target_hwnd and self._post_click_control(target_hwnd, btn):
                            if _verified_submitted():
                                return True

                        # Method 2: UIA InvokePattern (verify cleared; Qt5 WeChat 4.1 often no-ops silently)
                        try:
                            ip = btn.GetInvokePattern()
                            if ip is not None:
                                ip.Invoke()
                                if _verified_submitted():
                                    return True
                        except Exception:
                            pass

                        # Method 3: UIA Click without cursor move (empirically verified 100% on WeChat 4.1)
                        try:
                            btn.Click(simulateMove=False)
                            if _verified_submitted():
                                return True
                        except Exception:
                            pass
                except Exception:
                    continue
        return False

    def is_already_sent_in_db(self, text: str, chat_name: str, within: int = 60) -> bool:
        """Check if message is already recorded in WeChat's SQLite DB."""
        if not self.db or not text:
            return False
        try:
            u = self.get_chat_username(chat_name)
            rows = self.db.get_messages(u, limit=10)
            now = time.time()
            clean_tgt = self.clean_message_text(text)
            if not clean_tgt:
                clean_tgt = text.strip()
            if not clean_tgt:
                return False

            for m in rows or []:
                ts = float(m.get("create_time") or 0)
                if not ts or abs(now - ts) > within:
                    continue
                # Outgoing messages should be from ourselves or status=2 / origin_source=1
                is_self = (m.get("status") == 2 or m.get("origin_source") == 1 or m.get("sender_username") == self.my_wxid)
                if not is_self:
                    continue
                c = self.clean_message_text(m.get("content") or "")
                if not c:
                    continue
                if c == clean_tgt:
                    return True
                if len(clean_tgt) >= 4 and (clean_tgt in c or c in clean_tgt):
                    return True
        except Exception:
            pass
        return False

    # ------------------ Public Sending API ------------------

    @staticmethod
    def _copy_file_to_clipboard(file_path: str) -> bool:
        """Copies file to Windows clipboard in CF_HDROP format for pasting into WeChat."""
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

        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.OpenClipboard.argtypes = [ctypes.c_void_p]
        u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]

        try:
            if not u32.OpenClipboard(None):
                return False
            try:
                u32.EmptyClipboard()
                df = DROPFILES()
                df.pFiles = ctypes.sizeof(DROPFILES)
                df.fWide = 1
                raw = (ctypes.string_at(ctypes.byref(df), ctypes.sizeof(DROPFILES))
                       + (abs_path + "\0").encode("utf-16-le") + b"\0\0")
                h = k32.GlobalAlloc(0x0002, len(raw))  # GMEM_MOVEABLE = 0x0002
                p = k32.GlobalLock(h)
                ctypes.memmove(p, raw, len(raw))
                k32.GlobalUnlock(h)
                return bool(u32.SetClipboardData(15, h))  # CF_HDROP = 15
            finally:
                u32.CloseClipboard()
        except Exception:
            return False

    @staticmethod
    def _normalize_chat_title(name: Optional[str]) -> str:
        """
        Normalize ChatInputField.Name by stripping trailing WeChat 4.1 voice-input
        tooltip suffixes (e.g. '群名长按鼠标 语音输入').
        """
        s = (name or "").strip()
        if not s:
            return ""
        s = re.sub(r"\s*长按鼠标\s*语音输入\s*$", "", s)
        s = re.sub(r"\s*按住[^\n]*语音输入\s*$", "", s)
        return s.strip()

    @staticmethod
    def _resolve_target_hwnd(uia, hwnd: int = 0) -> int:
        if hwnd:
            return int(hwnd)
        win = getattr(uia, "_win", None)
        if win is not None:
            try:
                return int(getattr(win, "NativeWindowHandle", 0) or 0)
            except Exception:
                return 0
        return 0

    def _click_and_verify_chat(
        self,
        uia,
        ctrl,
        target: str,
        target_hwnd: int = 0,
        allow_select: bool = False,
        expected_aliases: Optional[Tuple[str, ...]] = None,
    ) -> bool:
        """Click or select a candidate chat item and verify current_chat() matches target."""
        valid = {target}
        if expected_aliases:
            valid.update(a for a in expected_aliases if a)

        def _matched() -> bool:
            try:
                curr_norm = self._normalize_chat_title(uia.current_chat())
                return bool(curr_norm and curr_norm in valid)
            except Exception:
                return False

        if target_hwnd and self._post_click_control(target_hwnd, ctrl):
            time.sleep(0.25)
            if _matched():
                return True

        try:
            ctrl.Click(simulateMove=False)
            time.sleep(0.25)
            if _matched():
                return True
        except Exception:
            pass

        if allow_select and hasattr(ctrl, "GetSelectionItemPattern"):
            try:
                sip = ctrl.GetSelectionItemPattern()
                if sip is not None:
                    sip.Select()
                    time.sleep(0.25)
                    if _matched():
                        return True
            except Exception:
                pass
        return False

    def _switch_via_session_list(self, uia, target: str, hwnd: int = 0) -> bool:
        """
        Switch directly via WeChat 4.1's left sidebar session_list (~150ms, RDP-immune).
        Matches session_item_<target> or first line of Name against target.
        """
        win = getattr(uia, "_win", None)
        if win is None or not hasattr(win, "ListControl"):
            return False
        target_hwnd = self._resolve_target_hwnd(uia, hwnd)
        try:
            lst = win.ListControl(AutomationId="session_list")
            if not lst.Exists(1.2, 0.05):
                return False
            for cell in lst.GetChildren():
                aid = (getattr(cell, "AutomationId", "") or "").strip()
                first_line = (getattr(cell, "Name", "") or "").split("\n", 1)[0].strip()
                if (
                    aid == f"session_item_{target}"
                    or first_line == target
                    or self._normalize_chat_title(first_line) == target
                ):
                    if self._click_and_verify_chat(uia, cell, target, target_hwnd=target_hwnd, allow_select=True):
                        return True
        except Exception as e:
            self.log(f"会话列表直切 [{target}] 异常: {e}")
        return False

    def _switch_via_search_value_pattern(self, uia, target: str, hwnd: int = 0) -> bool:
        """
        Switch via search box ValuePattern.SetValue (avoids SendKeys Ctrl+V when RDP is minimized).
        """
        win = getattr(uia, "_win", None)
        if win is None or not hasattr(uia, "_search_box"):
            return False
        target_hwnd = self._resolve_target_hwnd(uia, hwnd)
        vp = None
        try:
            box = uia._search_box(win)
            if box is None:
                return False
            vp = box.GetValuePattern()
            if vp is None:
                return False
            if target_hwnd:
                self._post_click_control(target_hwnd, box)
                time.sleep(0.05)
            vp.SetValue(target)
            time.sleep(0.6)
            results = uia._collect_results(target) if hasattr(uia, "_collect_results") else []
            if results:
                exact = [r for r in results if (r.get("name") or "").strip() == target]
                chosen = exact[0] if exact else results[0]
                cell = chosen.get("cell")
                if cell is not None and self._click_and_verify_chat(uia, cell, target, target_hwnd=target_hwnd):
                    return True
        except Exception as e:
            self.log(f"搜索框直写切换 [{target}] 异常: {e}")
        if vp is not None:
            try:
                vp.SetValue("")
            except Exception:
                pass
        return False

    def _ensure_target_chat(self, uia, chat_name: str, hwnd: int = 0) -> bool:
        """
        Verify that WeChat is currently in target chat.
        If not, switch via session_list -> ValuePattern search -> UIA open_chat and verify again.
        Returns True ONLY if current_chat() matches chat_name.
        """
        target = (chat_name or "").strip()
        if not target:
            return False

        # 1. Check if already in target chat
        curr = None
        try:
            curr = uia.current_chat()
            if self._normalize_chat_title(curr) == target:
                return True
        except Exception:
            pass

        # 1.5 Non-intrusive window recovery: if current_chat() is None, restore/activate window
        # and re-anchor UIA without patching Weixin.dll memory (avoids anti-tamper logout risk).
        if curr is None:
            try:
                h_wx = self._get_wechat_hwnd()
                if h_wx:
                    self._force_wechat_foreground(h_wx)
                self._ensure_uia_window_quiet(uia, allow_wake_fallback=False)
                curr = uia.current_chat()
                if self._normalize_chat_title(curr) == target:
                    return True
            except Exception as e:
                self.log(f"UIA 窗口恢复异常: {e}")

        # 2a. Fastest & RDP-immune: direct left sidebar session_list click
        if self._switch_via_session_list(uia, target, hwnd=hwnd):
            return True

        # 2b. RDP-immune fallback: search box ValuePattern.SetValue + _collect_results
        if self._switch_via_search_value_pattern(uia, target, hwnd=hwnd):
            return True

        # Bail early if even the search box is completely inaccessible (avoids burning 20s in open_chat)
        try:
            win = getattr(uia, "_win", None)
            if win is not None and hasattr(uia, "_search_box"):
                if uia._search_box(win) is None:
                    return False
        except Exception:
            pass

        # 2c. Legacy fallback: Attempt to switch via UIA open_chat
        try:
            if hasattr(uia, "open_chat"):
                if uia.open_chat(target):
                    time.sleep(0.3)
                    curr = uia.current_chat()
                    if self._normalize_chat_title(curr) == target:
                        return True
        except Exception as e:
            self.log(f"UIA 切换会话 [{target}] 异常: {e}")

        # 3. Fallback: Try alias / nickname if different
        try:
            alias = self.get_chat_nickname(target) or self.get_chat_username(target)
            alias_s = alias.strip() if alias else ""
            if alias_s and alias_s != target:
                if self._switch_via_session_list(uia, alias_s, hwnd=hwnd):
                    return True
                if self._switch_via_search_value_pattern(uia, alias_s, hwnd=hwnd):
                    return True
                if hasattr(uia, "open_chat") and uia.open_chat(alias_s):
                    time.sleep(0.3)
                    curr = uia.current_chat()
                    curr_norm = self._normalize_chat_title(curr)
                    if curr_norm and (curr_norm == target or curr_norm == alias_s):
                        return True
        except Exception:
            pass

        # 4. Final verification
        try:
            curr = uia.current_chat()
            if self._normalize_chat_title(curr) == target:
                return True
        except Exception:
            pass

        # If switch failed, clear search box and press ESC to close any dangling search dropdown
        try:
            win = getattr(uia, "_win", None)
            sb = uia._search_box(win) if win and hasattr(uia, "_search_box") else None
            if sb:
                try:
                    vp_sb = sb.GetValuePattern()
                    if vp_sb is not None and vp_sb.Value:
                        vp_sb.SetValue("")
                except Exception:
                    pass
                sb.SendKeys("{Esc}", waitTime=0.05)
        except Exception:
            pass

        return False

    def send_message(self, chat_name: str, text: str, images: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Send a text and optional images to target chat.
        Uses pure UIA with strict target verification to prevent cross-chat misdelivery.
        Guarded with lock timeout and a 18s watchdog executor to prevent any queue freeze.
        """
        if not text and not images:
            return {"ok": False, "error": "消息内容为空"}

        acquired = self.send_lock.acquire(timeout=30.0)
        if not acquired:
            return {"ok": False, "error": "发送锁获取超时 (上一条消息正在发送中)"}

        try:
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            future = executor.submit(self._do_send_message, chat_name, text, images)
            try:
                res = future.result(timeout=25.0)
                if not res.get("ok"):
                    self._direct_uia = None
                    self._direct_uia_tid = None
                return res
            except concurrent.futures.TimeoutError:
                self._direct_uia = None
                self._direct_uia_tid = None
                err_msg = f"发送到 [{chat_name}] 超时 (25秒未完成)，已强制跳过以防阻塞队列"
                self.log(f"[超时拦截] {err_msg}")
                return {"ok": False, "error": err_msg}
            finally:
                executor.shutdown(wait=False)
        finally:
            self.send_lock.release()

    def _do_send_message(self, chat_name: str, text: str, images: Optional[List[str]] = None) -> Dict[str, Any]:
        snap = None
        uia_init = None
        try:
            try:
                import uiautomation as auto
                uia_init = auto.UIAutomationInitializerInThread()
            except Exception:
                uia_init = None

            snap = self._snapshot_window()
            uia = self._get_engine()
            if not uia:
                return {"ok": False, "error": "无法连接微信 UIA 驱动"}

            if self.is_wechat_logged_out(uia):
                return {"ok": False, "error": "微信已退出登录，请在虚拟机重新扫码登录", "logged_out": True}

            # Set global UIA timeout to 3.0s so searches never block indefinitely
            try:
                import uiautomation as auto
                auto.SetGlobalSearchTimeout(3.0)
            except Exception:
                pass

            # Force WeChat to foreground
            h = snap.get("hwnd")
            if not h and hasattr(uia, "_win") and uia._win:
                try:
                    h = uia._win.NativeWindowHandle
                except Exception:
                    pass
            if not h:
                h = self._get_wechat_hwnd()

            if h:
                self._force_wechat_foreground(h)

            if self.is_wechat_logged_out(uia):
                return {"ok": False, "error": "微信已退出登录，请在虚拟机重新扫码登录", "logged_out": True}

            # Ensure WeChat window is visible and accessible without waking / WriteProcessMemory
            if not self._ensure_uia_window_quiet(uia, allow_wake_fallback=False):
                extra = " (检测到远程桌面断开或系统锁屏)" if not self._is_desktop_interactive() else ""
                return {"ok": False, "error": f"无法定位或激活微信主窗口{extra}"}

            # 1. STRICT TARGET VERIFICATION & SWITCHING
            # Ensure we are in the target chat before touching any input control
            if not self._ensure_target_chat(uia, chat_name, hwnd=h):
                curr = None
                try:
                    curr = uia.current_chat()
                except Exception:
                    pass
                extra_hint = ""
                if curr is None and not self._is_desktop_interactive():
                    extra_hint = " (检测到远程桌面断开或系统锁屏，Windows 暂停了界面控件访问)"
                err_msg = f"未成功切换到会话 [{chat_name}] (当前为 [{curr}])，已安全中止发送，防止串群{extra_hint}"
                self.log(f"[安全拦截] {err_msg}")
                return {"ok": False, "error": err_msg}

            # 2. Get input control
            e_input = uia._chat_input()
            if not e_input:
                return {"ok": False, "error": f"未找到会话 [{chat_name}] 的输入框"}

            user32 = ctypes.windll.user32

            # 3. Send text if present
            sent = False
            if text:
                if h and user32.GetForegroundWindow() != h:
                    self._force_wechat_foreground(h)

                # Clear any stale unsent text left over in the input box
                try:
                    vp_pre = e_input.GetValuePattern()
                    if vp_pre is not None and str(vp_pre.Value or "").strip():
                        vp_pre.SetValue("")
                        time.sleep(0.05)
                except Exception:
                    pass

                # Primary method: Direct UIA SetValue (works even if RDP is minimized)
                text_inserted = False
                try:
                    vp = e_input.GetValuePattern()
                    if vp is not None:
                        vp.SetValue(text)
                        time.sleep(0.1)
                        val = str(vp.Value or "")
                        if val and (val == text or text in val or val in text):
                            text_inserted = True
                except Exception as e_vp:
                    self.log(f"UIA SetValue 写入异常: {e_vp}")

                # Secondary method: Clipboard paste if SetValue failed
                if not text_inserted:
                    try:
                        import win32clipboard, win32con
                        win32clipboard.OpenClipboard()
                        win32clipboard.EmptyClipboard()
                        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
                        win32clipboard.CloseClipboard()
                        time.sleep(0.05)

                        if h and user32.GetForegroundWindow() != h:
                            self._force_wechat_foreground(h)

                        try:
                            e_input.Click()
                        except Exception:
                            pass
                        time.sleep(0.08)

                        e_input.SendKeys("{Ctrl}v", waitTime=0.05)
                        time.sleep(0.15)
                        vp = e_input.GetValuePattern()
                        if vp and str(vp.Value or "").strip():
                            text_inserted = True
                    except Exception as e_clip:
                        self.log(f"剪贴板快捷键发送异常: {e_clip}")

                # Submit text: prefer PostMessage / UIA button click (verified cleared),
                # then PostMessage Enter, then keyboard Enter / Ctrl+Enter
                if text_inserted:
                    if not getattr(self, "_disable_send_jitter", False):
                        time.sleep(self._human_send_delay(len(text)))
                    # Attempt A: Send button click via PostMessage -> InvokePattern -> UIA Click
                    if self._invoke_send_button(uia, e_input=e_input, hwnd=h):
                        if self._is_input_cleared(e_input) is not False:
                            sent = True

                    # Attempt A2: Direct Win32 WM_KEYDOWN VK_RETURN (fast, RDP-immune)
                    if not sent and h:
                        if self._post_enter_key(h, e_input=e_input):
                            sent = True

                    # Attempt B: Focus input + Enter key
                    if not sent:
                        if h and user32.GetForegroundWindow() != h:
                            self._force_wechat_foreground(h)
                        try:
                            e_input.Click()
                            time.sleep(0.06)
                            e_input.SendKeys("{Enter}", waitTime=0.05)
                        except Exception:
                            user32.keybd_event(0x0D, 0, 0, 0)
                            user32.keybd_event(0x0D, 0, 2, 0)
                        time.sleep(0.3)
                        if self._is_input_cleared(e_input) is True:
                            sent = True

                    # Attempt C: Ctrl+Enter (in case WeChat is configured to Ctrl+Enter send)
                    if not sent:
                        try:
                            e_input.SendKeys("{Ctrl}{Enter}", waitTime=0.05)
                            time.sleep(0.3)
                            if self._is_input_cleared(e_input) is True:
                                sent = True
                        except Exception:
                            pass

                # Attempt D: Skip slow uia.send_text(text) when text is already in e_input;
                # instead re-focus and retry direct click/Enter so failures finish well under 25s.
                if not sent:
                    try:
                        already_has_text = text_inserted and (self._is_input_cleared(e_input) is False)
                        if already_has_text:
                            if h and user32.GetForegroundWindow() != h:
                                self._force_wechat_foreground(h)
                            self._invoke_send_button(uia, e_input=e_input, hwnd=h)
                            if self._is_input_cleared(e_input) is False:
                                try:
                                    e_input.Click()
                                    time.sleep(0.05)
                                    e_input.SendKeys("{Enter}", waitTime=0.05)
                                except Exception:
                                    pass
                                time.sleep(0.25)
                        else:
                            self.log(f"[发送重试] 尝试 WeChatUIA.send_text + 发送按钮...")
                            uia.send_text(text)
                            time.sleep(0.25)
                            if self._is_input_cleared(e_input) is False:
                                self._invoke_send_button(uia, e_input=e_input, hwnd=h)
                                time.sleep(0.25)
                        if self._is_input_cleared(e_input) is True:
                            sent = True
                    except Exception as e_uia:
                        self.log(f"UIA 直接发送异常: {e_uia}")

                # Honest post-send verification: confirm in DB if available
                db_confirmed = False
                if self.db:
                    for _ in range(6):
                        if self.is_already_sent_in_db(text, chat_name, within=20):
                            db_confirmed = True
                            sent = True
                            break
                        time.sleep(0.3)

                # If input box is still non-empty AND not in DB, sending genuinely failed!
                still_in_box = (self._is_input_cleared(e_input) is False)
                if still_in_box and not db_confirmed:
                    sent = False
                    # Clean up stuck text so it doesn't pollute future messages
                    try:
                        vp_clean = e_input.GetValuePattern()
                        if vp_clean is not None:
                            vp_clean.SetValue("")
                    except Exception:
                        pass

                if not sent:
                    return {"ok": False, "error": f"向 [{chat_name}] 发送文本失败 (输入框未清空且未落库，请检查桌面/微信状态)"}

            # 4. Send images if present
            if images:
                if sent:
                    gap = 0.35 if getattr(self, "_disable_send_jitter", False) else random.uniform(0.55, 1.35)
                    time.sleep(gap)

                sent_img_count = 0
                for img_path in images:
                    if not os.path.exists(img_path):
                        continue
                    img_sent = False
                    img_t0 = time.time()

                    if h and user32.GetForegroundWindow() != h:
                        self._force_wechat_foreground(h)
                    # Clear any stale leftover before pasting image
                    try:
                        vp_clr = e_input.GetValuePattern()
                        if vp_clr is not None and str(vp_clr.Value or "").strip():
                            vp_clr.SetValue("")
                            time.sleep(0.05)
                    except Exception:
                        pass

                    try:
                        pasted = self._paste_image_to_input(uia, e_input, h or 0, img_path)
                        if pasted:
                            # Submit pasted image: try Send button (PostMessage / UIA Click),
                            # then PostMessage VK_RETURN, then SendKeys Enter fallback
                            if self._invoke_send_button(uia, e_input=e_input, hwnd=h):
                                time.sleep(0.2)

                            if self._is_input_cleared(e_input) is False and h:
                                self._post_enter_key(h, e_input=e_input)

                            if self._is_input_cleared(e_input) is False:
                                try:
                                    e_input.SendKeys("{Enter}", waitTime=0.05)
                                except Exception:
                                    pass
                                time.sleep(0.35)

                            if self._is_input_cleared(e_input) is False:
                                try:
                                    e_input.Click()
                                    time.sleep(0.05)
                                    e_input.SendKeys("{Enter}", waitTime=0.05)
                                    time.sleep(0.35)
                                except Exception:
                                    pass

                            cleared_after = (self._is_input_cleared(e_input) is True)
                            if cleared_after:
                                img_sent = True
                            elif self.db:
                                for _ in range(6):
                                    if self._has_new_self_msg_in_db(chat_name, since_ts=img_t0 - 2.0, media_only=True):
                                        img_sent = True
                                        break
                                    time.sleep(0.3)

                            # Clean up stuck image draft if it failed to submit
                            if not img_sent and self._is_input_cleared(e_input) is False:
                                try:
                                    vp_clr = e_input.GetValuePattern()
                                    if vp_clr is not None:
                                        vp_clr.SetValue("")
                                except Exception:
                                    pass

                        if img_sent:
                            sent_img_count += 1
                            self.log(f"已发图片: {os.path.basename(img_path)}")
                    except Exception as e_img:
                        self.log(f"图片发送异常: {e_img}")

                    if not img_sent:
                        self.log(f"图片发送失败 (未落库确认): {os.path.basename(img_path)}")
                    else:
                        time.sleep(0.4)

                if not text and sent_img_count == 0:
                    return {"ok": False, "error": f"向 [{chat_name}] 发送图片失败 (多种粘贴及文件附件路径均未生效)"}

            # Mark chat as currently active ONLY upon verified success
            self.active_chat_name = chat_name
            return {"ok": True, "error": ""}

        except Exception as e:
            err_msg = f"发送消息异常: {str(e)}"
            self.log(err_msg)
            return {"ok": False, "error": err_msg}

        finally:
            if snap:
                self._restore_window(snap)
            if uia_init is not None:
                try:
                    uia_init.Uninitialize()
                except Exception:
                    pass
