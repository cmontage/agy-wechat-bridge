#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Linux WeChat Worker
Implements the WeChatWorker contract on Linux (Debian / Arch / etc.) using:
- Pure-Python + cryptography SQLCipher 4 read-only database decryption & adaptive listener
- Automatic X11 / Wayland desktop automation for sending text and image/sticker messages
- systemd-inhibit / D-Bus idle inhibitor for keeping the host awake
- Linux process + compact-window logout detection & diagnostics
"""

import os
import shutil
import subprocess
import tempfile
import time
import traceback
from typing import Any, Callable, Dict, List, Optional, Tuple

from bridge.base_worker import BaseWeChatWorker
from bridge.linux.sqlcipher_db import (
    LinuxKeyStore,
    LinuxMessageListener,
    LinuxWeChatDB,
    extract_keys_via_pkexec,
    find_linux_wechat_pids,
    scan_process_memory_for_keys,
)
from bridge.linux.ui_automation import LinuxUIAutomator
from core.platform_detect import detect_platform


class LinuxWeChatWorker(BaseWeChatWorker):
    def __init__(self, logger: Optional[Callable[[str], None]] = None):
        super().__init__(logger=logger)
        self.key_store = LinuxKeyStore()
        self.automator = LinuxUIAutomator()
        self._inhibit_proc: Optional[subprocess.Popen] = None

    # ------------------ Connect & Listen ------------------

    def connect(self) -> Tuple[bool, str]:
        """Connect to Linux WeChat 4.x read-only SQLCipher database."""
        try:
            self.keep_system_awake()
            db = LinuxWeChatDB(key_store=self.key_store)
            ok_key, reason = db.ensure_keys_available()
            if not ok_key:
                self.db = db
                self.is_connected = False
                self.log(f"连接 Linux 微信数据库受阻: {reason}")
                return False, reason

            self.db = db
            self.my_wxid = getattr(db, "wxid", "")
            try:
                info = db.get_self_info() or {}
                self.my_nickname = info.get("nick_name") or info.get("remark") or ""
            except Exception:
                self.my_nickname = ""

            self.is_connected = True
            self.log(
                f"Linux 微信数据库已连接 (wxid: {self.my_wxid}, 昵称: {self.my_nickname or '未获取'}, 密钥来源: {reason})"
            )
            return True, f"成功连接 Linux 微信 (wxid: {self.my_wxid})"
        except Exception as e:
            self.is_connected = False
            err = str(e)
            self.log(f"连接 Linux 微信失败: {err}")
            return False, err

    def start_listener(self, on_message_callback: Callable[[Dict[str, Any]], None]) -> bool:
        """Start adaptive polling listener for Linux WeChat DB."""
        if not self.is_connected or self.db is None:
            ok, _ = self.connect()
            if not ok:
                return False

        try:
            def _listener_handler(msg: Dict[str, Any], _listener):
                try:
                    self.last_message_time = time.time()
                    if self.listener is not None and getattr(self.listener, "interval", 0.5) != 0.5:
                        self.listener.interval = 0.5
                    u = msg.get("username", "")
                    if u:
                        self.active_chat_name = self.get_display_name(u) or u
                    on_message_callback(msg)
                except Exception as e:
                    self.log(f"处理新消息回调异常: {e}\n{traceback.format_exc()}")

            self.last_message_time = time.time()
            self.listener = LinuxMessageListener(self.db, interval=0.5)
            self.listener.add_all(_listener_handler)
            self.listener.start()
            self.is_listening = True
            self.log("Linux 微信消息监听已启动 (仅监听启动后的新消息，自适应轮询间隔 0.5s~3.0s)")
            return True
        except Exception as e:
            self.is_listening = False
            self.log(f"启动 Linux 消息监听异常: {e}")
            return False

    def stop_listener(self):
        if self.listener is not None:
            try:
                self.listener.stop()
            except Exception:
                pass
            self.listener = None
        if self._inhibit_proc is not None:
            try:
                self._inhibit_proc.terminate()
            except Exception:
                pass
            self._inhibit_proc = None
        self.is_listening = False
        self.log("Linux 微信消息监听已停止")

    # ------------------ Key Management Helpers ------------------

    def import_sqlcipher_keys(self, raw_text: str) -> Tuple[bool, str]:
        """Import SQLCipher hex key / JSON key map and verify against local DB if available."""
        db_files = None
        if self.db is not None and getattr(self.db, "_db_files", None):
            db_files = self.db._db_files
        else:
            try:
                probe_db = LinuxWeChatDB(key_store=self.key_store)
                db_files = probe_db._db_files
            except Exception:
                db_files = None
        return self.key_store.import_keys(raw_text, db_files=db_files)

    def extract_sqlcipher_keys(self, allow_pkexec: bool = True) -> Tuple[bool, str]:
        """Try in-process /proc scan first; if blocked by yama ptrace_scope, invoke pkexec helper."""
        try:
            db = self.db if self.db is not None else LinuxWeChatDB(key_store=self.key_store)
        except Exception as e:
            return False, str(e)

        pids = find_linux_wechat_pids()
        if not pids:
            return False, "未检测到正在运行的 Linux 微信进程，请先登录微信客户端"

        for pid in pids:
            found, err = scan_process_memory_for_keys(pid, db._db_files)
            if found:
                self.key_store.set_db_keys(found)
                return True, f"成功提取并缓存 {len(found)} 个数据库密钥"
            if not allow_pkexec and err:
                return False, err

        if not allow_pkexec:
            return False, "未能无提权提取密钥"

        tmp_out = os.path.join(tempfile.gettempdir(), f"agy_wx_keys_{os.getpid()}.json")
        try:
            ok, msg = extract_keys_via_pkexec(tmp_out)
            if not ok:
                return False, msg
            with open(tmp_out, "r", encoding="utf-8") as f:
                raw_json = f.read()
            return self.import_sqlcipher_keys(raw_json)
        finally:
            if os.path.exists(tmp_out):
                try:
                    os.remove(tmp_out)
                except Exception:
                    pass

    # ------------------ Contacts, Groups & Context ------------------

    def get_group_display_names(self, chatroom_id: str) -> Dict[str, str]:
        if not chatroom_id or not self.db:
            return {}
        if chatroom_id in self.group_names_cache:
            return self.group_names_cache[chatroom_id]

        mapping: Dict[str, str] = {}
        try:
            conn = self.db._contact_conn()
            if conn:
                try:
                    row = conn.execute(
                        "SELECT ext_buffer FROM chat_room WHERE username=?",
                        (chatroom_id,),
                    ).fetchone()
                    if row and row["ext_buffer"]:
                        mapping = self._parse_chatroom_ext_buffer(bytes(row["ext_buffer"]))
                finally:
                    conn.close()
        except Exception as e:
            self.log(f"解析群成员昵称异常: {e}")

        self.group_names_cache[chatroom_id] = mapping
        return mapping

    def get_display_name(self, username: str, chat_id: Optional[str] = None) -> str:
        if not username:
            return ""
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
        if not self.db:
            return []
        groups: List[Dict[str, Any]] = []
        try:
            for g in self.db.get_groups() or []:
                gid = g.get("username", "")
                if not gid:
                    continue
                name = g.get("name") or self.db.group_id_to_name(gid) or gid
                groups.append({
                    "id": gid,
                    "name": name,
                    "member_count": g.get("member_count", 0),
                    "type": "group",
                })
        except Exception as e:
            self.log(f"获取群聊列表异常: {e}")
        return groups

    def get_available_contacts(self) -> List[Dict[str, Any]]:
        if not self.db:
            return []
        contacts: List[Dict[str, Any]] = []
        seen = set()
        try:
            conn = self.db._contact_conn()
            if conn:
                try:
                    rows = conn.execute(
                        "SELECT username, nick_name, remark FROM contact "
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
                            "type": "contact",
                        })
                finally:
                    conn.close()
        except Exception as e:
            self.log(f"获取联系人列表异常: {e}")

        try:
            for s in self.db.get_sessions() or []:
                uid = s.get("username", "")
                if uid and not uid.endswith("@chatroom") and not uid.startswith("gh_") and uid not in seen:
                    seen.add(uid)
                    disp = self.get_display_name(uid) or uid
                    contacts.append({
                        "id": uid,
                        "name": disp,
                        "nickname": disp,
                        "remark": "",
                        "type": "contact",
                    })
        except Exception:
            pass
        return contacts

    def get_group_recent_context(
        self,
        chat_id: str,
        chat_name: str,
        limit: int = 6,
        skip_last: bool = True,
    ) -> List[str]:
        if not self.db:
            return []
        try:
            fetch_n = limit + (2 if skip_last else 0) + 4
            raw_msgs = self.db.get_messages(chat_id, limit=fetch_n)
            if not raw_msgs:
                return []
            if skip_last and len(raw_msgs) > 1:
                raw_msgs = raw_msgs[:-1]

            lines: List[str] = []
            for m in raw_msgs:
                raw_txt = m.get("content") or m.get("raw_content") or ""
                m_type = m.get("local_type", 1)
                if m_type == 3:
                    txt = "[图片]"
                elif m_type == 47:
                    txt = "[动画表情]"
                elif m_type == 34:
                    txt = "[语音]"
                elif m_type == 43:
                    txt = "[视频]"
                elif m_type == 49:
                    q = self.parse_quote_message(raw_txt)
                    if q and q.get("title"):
                        txt = self.clean_message_text(q["title"])
                    else:
                        txt = "[卡片/链接]"
                else:
                    txt = self.clean_message_text(raw_txt)

                if not txt:
                    continue

                sender_id, _ = self.extract_group_sender_and_content(raw_txt)
                if m.get("status") == 2 or m.get("origin_source") == 1:
                    s_name = self.my_nickname or "我"
                elif sender_id:
                    s_name = self.get_display_name(sender_id, chat_id=chat_id) or sender_id
                else:
                    s_name = self.get_display_name(m.get("sender_username", ""), chat_id=chat_id) or "群友"

                ts = float(m.get("create_time") or time.time())
                t_str = time.strftime("%H:%M", time.localtime(ts))
                lines.append(f"[{t_str}] {s_name}：{txt}")

            return lines[-limit:]
        except Exception as e:
            self.log(f"获取群上下文失败: {e}")
            return []

    def get_user_avatar(self, username: str) -> Optional[str]:
        """Check decrypted head_image DB / local cache if available, else return None for fallback avatar."""
        if not username or not self.db:
            return None
        try:
            conn = self.db._contact_conn()
            if conn:
                try:
                    for tbl in ("contact", "stranger"):
                        try:
                            row = conn.execute(
                                f"SELECT big_head_url, small_head_url FROM {tbl} WHERE username = ?",
                                (username,),
                            ).fetchone()
                            if row:
                                url = (row["small_head_url"] or row["big_head_url"] or "").strip()
                                if url.startswith(("http://", "https://")):
                                    import hashlib
                                    import urllib.request
                                    av_dir = os.path.join(tempfile.gettempdir(), "agy_wechat_avatars")
                                    os.makedirs(av_dir, exist_ok=True)
                                    h = hashlib.md5(username.encode("utf-8")).hexdigest()[:16]
                                    dest = os.path.join(av_dir, f"{h}.jpg")
                                    if os.path.exists(dest) and os.path.getsize(dest) > 100:
                                        return dest
                                    req = urllib.request.Request(url, headers={"User-Agent": "MicroMessenger Client"})
                                    with urllib.request.urlopen(req, timeout=8) as resp:
                                        if resp.status == 200:
                                            data = resp.read()
                                            if len(data) > 100:
                                                with open(dest, "wb") as wf:
                                                    wf.write(data)
                                                return dest
                        except Exception:
                            continue
                finally:
                    conn.close()
        except Exception:
            pass
        return None

    # ------------------ Sending & Power / Logout Guard ------------------

    def send_message(self, chat_name: str, text: str, images: Optional[List[str]] = None) -> Dict[str, Any]:
        with self.send_lock:
            if self.is_wechat_logged_out():
                return {"ok": False, "error": "微信未登录或已退出，请先在 Linux 微信客户端扫码登录"}

            if not self._disable_send_jitter and text:
                time.sleep(self._human_send_delay(len(text)))

            res = self.automator.send_message(chat_name, text, images=images)
            if res.get("ok"):
                if text:
                    self.sent_chunks_cache[text] = time.time()
                self.active_chat_name = chat_name
            return res

    def keep_system_awake(self) -> None:
        """Keep Linux session awake via systemd-inhibit if available (best-effort)."""
        if self._inhibit_proc is not None and self._inhibit_proc.poll() is None:
            return
        if shutil.which("systemd-inhibit"):
            try:
                self._inhibit_proc = subprocess.Popen(
                    [
                        "systemd-inhibit",
                        "--what=idle",
                        "--who=agy-wechat-bridge",
                        "--why=Keep WeChat bridge online",
                        "--mode=block",
                        "sleep",
                        "infinity",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                self._inhibit_proc = None

    def is_wechat_logged_out(self, uia=None) -> bool:
        """Detect logout if WeChat process is absent or compact login window is shown."""
        pids = find_linux_wechat_pids()
        if not pids:
            return True

        # False-positive guard if DB received live messages in the past 60s
        if (time.time() - getattr(self, "last_message_time", 0.0)) < 60.0 and self.is_connected:
            return False

        win = self.automator.find_wechat_window()
        if win:
            w = int(win.get("width") or 0)
            h = int(win.get("height") or 0)
            if 0 < w <= 460 and 0 < h <= 560:
                return True
        return False

    def try_quick_relogin(self, uia=None, verify_wait: float = 10.0) -> bool:
        # Phase 1: Linux quick-relogin is deferred to Phase 2; report clearly and wait for QR scan.
        self.last_relogin_result = {"ok": False, "reason": "linux_phase1_manual_qr"}
        return False

    def diagnose_environment(self) -> List[str]:
        """Return comprehensive Linux environment self-check report."""
        info = detect_platform()
        lines: List[str] = [
            f"✔ 运行平台: {info.distro_pretty} | 显示协议: {info.display_server.upper()}",
        ]

        pids = find_linux_wechat_pids()
        if pids:
            lines.append(f"✔ Linux 微信进程: 运行中 (PID: {', '.join(str(p) for p in pids)})")
        else:
            lines.append("✘ Linux 微信进程: 未运行 (请先启动原生 Linux 微信 4.x)")

        win = self.automator.find_wechat_window()
        if win:
            lines.append(
                f"✔ 微信窗口: 已定位 [{win.get('title') or 'WeChat'}] ({win.get('width')}x{win.get('height')}, {win.get('backend')})"
            )
        else:
            lines.append("⚠ 微信窗口: 未定位到可见主窗口（无头/最小化状态下可能仅可读库不可发消息）")

        lines.extend(self.automator.diagnose_dependencies())

        ok, msg = self.connect()
        if ok:
            lines.append(f"✔ 微信 SQLCipher 数据库: 连接成功 (wxid: {self.my_wxid})")
        else:
            lines.append(f"✘ 微信数据库未就绪: {msg}")

        return lines
