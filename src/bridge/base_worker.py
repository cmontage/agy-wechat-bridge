#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Base WeChat Worker
Platform-neutral base class and pure-Python protocol/message parsers shared
across WindowsWeChatWorker and LinuxWeChatWorker.
"""

import os
import re
import time
import random
from typing import Dict, Any, List, Optional, Tuple, Callable


class BaseWeChatWorker:
    def __init__(self, logger: Optional[Callable[[str], None]] = None):
        self.logger = logger or (lambda msg: print(f"[WeChatWorker] {msg}"))

        self.db = None
        self.gui = None
        self.listener = None
        self.my_wxid = ""
        self.my_nickname = ""

        self.is_connected = False
        self.is_listening = False

        import threading
        self.send_lock = threading.Lock()

        self.name_cache: Dict[str, str] = {}
        self.group_names_cache: Dict[str, Dict[str, str]] = {}
        self.sent_chunks_cache: Dict[str, float] = {}
        self.active_chat_name: Optional[str] = None
        self._last_materialize_attempt: Dict[Tuple[int, int], float] = {}
        self.last_message_time: float = time.time()
        self._last_quick_relogin_ts: float = 0.0
        self._relogin_attempted_for_episode: bool = False
        self.last_relogin_result: Dict[str, Any] = {}
        self._last_wan_ip: str = ""
        self._last_wan_check_ts: float = 0.0
        self._disable_send_jitter: bool = False

    def log(self, *args):
        msg = " ".join(str(x) for x in args)
        self.logger(msg)

    # ------------------ Abstract / Default Lifecycle & Ops ------------------

    def connect(self) -> Tuple[bool, str]:
        raise NotImplementedError

    def start_listener(self, on_message_callback: Callable[[Dict[str, Any]], None]) -> bool:
        raise NotImplementedError

    def stop_listener(self):
        self.is_listening = False

    def send_message(self, chat_name: str, text: str, images: Optional[List[str]] = None) -> Dict[str, Any]:
        raise NotImplementedError

    def get_available_groups(self) -> List[Dict[str, Any]]:
        return []

    def get_available_contacts(self) -> List[Dict[str, Any]]:
        return []

    def get_all_available_chats(self) -> List[Dict[str, Any]]:
        return self.get_available_groups() + self.get_available_contacts()

    def get_group_display_names(self, chatroom_id: str) -> Dict[str, str]:
        return {}

    def get_display_name(self, username: str, chat_id: Optional[str] = None) -> str:
        return username or ""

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

    def get_chat_username(self, chat_name: str) -> str:
        if not chat_name:
            return ""
        for item in self.get_all_available_chats():
            if item.get("name") == chat_name or item.get("id") == chat_name:
                return item.get("id", "")
        return ""

    def get_recent_messages(self, chat_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        if self.db is not None and hasattr(self.db, "get_messages"):
            try:
                return self.db.get_messages(chat_id, limit=limit) or []
            except Exception:
                return []
        return []

    def get_group_recent_context(self, chat_id: str, chat_name: str, limit: int = 6, skip_last: bool = True) -> List[str]:
        return []

    def get_user_avatar(self, username: str) -> Optional[str]:
        return None

    def resolve_message_image(
        self,
        chat_id: str,
        msg_dict: Optional[Dict[str, Any]] = None,
        svrid: str = "",
        createtime: str = "",
    ) -> Optional[str]:
        return None

    def find_quoted_image(self, chat_id: str, svrid: str = "", createtime: str = "") -> Optional[str]:
        return None

    @staticmethod
    def keep_system_awake() -> None:
        return None

    def is_wechat_logged_out(self, uia=None) -> bool:
        return False

    def update_listener_interval(self, logged_out: bool = False) -> float:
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

    def collect_logout_forensics(self, uia=None) -> Dict[str, Any]:
        return {"ts": time.time(), "summary": "unavailable"}

    def try_quick_relogin(self, uia=None, verify_wait: float = 10.0) -> bool:
        return False

    def reset_relogin_episode(self) -> None:
        self._relogin_attempted_for_episode = False

    def diagnose_environment(self) -> List[str]:
        return ["⚠️ 当前平台未实现环境自检"]

    # ------------------ Shared Pure-Python Parsers ------------------

    @staticmethod
    def _parse_chatroom_ext_buffer(data: bytes) -> Dict[str, str]:
        """Parse chatroom member in-group nicknames from SQLite chat_room.ext_buffer protobuf."""
        mapping: Dict[str, str] = {}
        if not data:
            return mapping
        pos = 0
        total_len = len(data)
        while pos < total_len:
            b = data[pos]
            wire = b & 7
            tag = b >> 3
            pos += 1
            if wire == 2:
                length = 0
                shift = 0
                while pos < total_len:
                    byte = data[pos]
                    pos += 1
                    length |= (byte & 0x7F) << shift
                    if not (byte & 0x80):
                        break
                    shift += 7
                field_data = data[pos : pos + length]
                pos += length
                if tag == 1:
                    m_pos = 0
                    m_len_total = len(field_data)
                    m_wxid = ""
                    m_nick = ""
                    while m_pos < m_len_total:
                        m_b = field_data[m_pos]
                        m_wire = m_b & 7
                        m_tag = m_b >> 3
                        m_pos += 1
                        if m_wire == 2:
                            m_len = 0
                            m_shift = 0
                            while m_pos < m_len_total:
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
                            while m_pos < m_len_total and (field_data[m_pos] & 0x80):
                                m_pos += 1
                            m_pos += 1
                        else:
                            break
                    if m_wxid and m_nick:
                        mapping[m_wxid] = m_nick
            elif wire == 0:
                while pos < total_len and (data[pos] & 0x80):
                    pos += 1
                pos += 1
            else:
                break
        return mapping

    @staticmethod
    def extract_group_sender_and_content(raw_content: str) -> Tuple[Optional[str], str]:
        """
        Extract real sender wxid and message body from group raw content.
        WeChat group message format: "wxid_xxx:\\nMessage body"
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
        if (
            "<type>19</type>" not in raw_content
            and "<type>24</type>" not in raw_content
            and "聊天记录" not in raw_content
            and "<recorditem>" not in raw_content
        ):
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
                            clean_desc = (
                                data_desc.replace("&amp;", "&")
                                .replace("&lt;", "<")
                                .replace("&gt;", ">")
                                .replace("&#x0A;", "\n")
                                .strip()
                            )
                            lines.append(f"{src_name}: {clean_desc}" if src_name else clean_desc)

                if not lines and des:
                    clean_des = (
                        des.replace("&amp;", "&")
                        .replace("&lt;", "<")
                        .replace("&gt;", ">")
                        .replace("&#x0A;", "\n")
                        .strip()
                    )
                    lines.append(clean_des)

                content_text = "\n".join(lines).strip()
                if content_text or title:
                    return {
                        "title": title or "合并转发的聊天记录",
                        "content": content_text,
                    }
        except Exception:
            m_title = re.search(r"<title>(.*?)</title>", xml_str, re.DOTALL)
            m_des = re.search(r"<des>(.*?)</des>", xml_str, re.DOTALL)
            t = m_title.group(1).strip() if m_title else ""
            d = m_des.group(1).strip() if m_des else ""
            items = []
            for m_item in re.finditer(
                r"(?:<sourcename>|&lt;sourcename&gt;)(.*?)(?:</sourcename>|&lt;/sourcename&gt;).*?(?:<datadesc>|&lt;datadesc&gt;)(.*?)(?:</datadesc>|&lt;/datadesc&gt;)",
                xml_str,
                re.DOTALL,
            ):
                s_name = m_item.group(1).strip()
                s_desc = m_item.group(2).strip()
                if s_desc:
                    s_clean = (
                        s_desc.replace("&amp;", "&")
                        .replace("&lt;", "<")
                        .replace("&gt;", ">")
                        .replace("&#x0A;", "\n")
                        .strip()
                    )
                    items.append(f"{s_name}: {s_clean}" if s_name else s_clean)
            if items:
                content_text = "\n".join(items).strip()
            else:
                content_text = (
                    d.replace("&amp;", "&")
                    .replace("&lt;", "<")
                    .replace("&gt;", ">")
                    .replace("&#x0A;", "\n")
                    .strip()
                )

            if "聊天记录" in t or (content_text and ("\n" in content_text or len(items) > 0)):
                return {
                    "title": t or "合并转发的聊天记录",
                    "content": content_text,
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

        if info.get("cdnurl"):
            data = _download(info["cdnurl"])
            ext = self._detect_image_ext(data) if data else None
            if data and ext:
                img_bytes = data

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

    @staticmethod
    def clean_message_text(text: str) -> str:
        if not text:
            return ""
        t = re.sub(r"^[a-zA-Z0-9_-]{4,32}:\s*\n", "", text)
        t = re.sub(r"@[^\s@\u2000-\u200b]{1,24}[\s\u2000-\u200b]?", "", t)
        return " ".join(t.split()).strip()

    @staticmethod
    def _human_send_delay(text_len: int) -> float:
        """Compute a randomized human-like pause before submitting a reply (bounded in [0.30, 1.30]s)."""
        return min(1.30, random.uniform(0.30, 0.75) + max(0, int(text_len)) * 0.008)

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
