#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Linux WeChat 4.x SQLCipher 4 Read-Only Database Engine
Pure Python + cryptography page-by-page decryption (no pysqlcipher3 C extension needed).
Supports:
- Auto-detecting ~/.local/share/xwechat_files (or custom dir)
- PBKDF2-HMAC-SHA512 (256,000 iterations) SQLCipher 4 key derivation & AES-256-CBC decryption
- Supporting both 32-byte raw keys, 48-byte key+salt plaintext-header keys, and passphrases
- Accompanying -wal frame overlay into atomic SQLite read-only snapshots
- Local key cache (~/.local/share/agy-wechat-bridge/data/linux_wechat_keys.json, chmod 0600)
- Process memory scanning (/proc/<pid>/maps + mem) + optional pkexec elevation helper
- Adaptive polling LinuxMessageListener with startup watermark isolation
"""

import glob
import hashlib
import hmac as hmac_mod
import json
import os
import re
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Tuple

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from core import runtime_paths

PAGE_SZ = 4096
RESERVE_SZ = 80  # 16-byte IV + 64-byte HMAC-SHA512
KDF_ITER = 256000
SQLITE_MAGIC = b"SQLite format 3\x00"
HEX_LITERAL_RE = re.compile(rb"[xX]'([0-9a-fA-F]{64,96})'")
CONFIG_CIPHER_MARKER = b"com.Tencent.WCDB.Config.Cipher"

_db_open_lock = threading.RLock()
_ZSTD_MODULE = None


def _get_zstd_module():
    global _ZSTD_MODULE
    if _ZSTD_MODULE is not None:
        return _ZSTD_MODULE or None
    for mod_name in ("zstandard", "zstd"):
        try:
            _ZSTD_MODULE = __import__(mod_name)
            return _ZSTD_MODULE
        except Exception:
            continue
    _ZSTD_MODULE = False
    return None


def _zstd_decompress(content: bytes) -> Optional[str]:
    zstd = _get_zstd_module()
    if not zstd or not content:
        return None
    try:
        if hasattr(zstd, "ZstdDecompressor"):
            raw = zstd.ZstdDecompressor().decompress(content, max_output_size=262144)
        else:
            raw = zstd.decompress(content)
        txt = raw.decode("utf-8", errors="ignore").strip()
        return txt if txt else None
    except Exception:
        return None


def _looks_like_text(t: str) -> bool:
    if not t:
        return False
    bad = 0
    printable = 0
    for ch in t:
        if ch in "\n\r\t":
            printable += 1
            continue
        if unicodedata.category(ch) in ("Cc", "Co", "Cs", "Cn"):
            bad += 1
        else:
            printable += 1
    if printable / len(t) < 0.7:
        return False
    return bad / len(t) <= 0.1


def _extract_text_from_blob(content: bytes) -> Optional[str]:
    def _try_off(off: int) -> Optional[str]:
        if off >= len(content):
            return None
        chunk = content[off:]
        if b"\x01\x00" in chunk:
            chunk = chunk.split(b"\x01\x00")[0]
        try:
            t = chunk.decode("utf-8")
        except UnicodeDecodeError:
            return None
        t = re.sub(r"[\x00-\x09\x0b\x0c\x0e-\x1f\x7f]+", "", t).strip()
        if not t or not _looks_like_text(t):
            return None
        return t

    for off in (10, 0, 1, 2, 4, 8, 9, 11, 12):
        res = _try_off(off)
        if res:
            return res
    return None


def _decode_message_payload(raw_val: Any, compress_val: Any = None) -> str:
    """Decode Linux WeChat 4.x text/zstd/container message payloads cleanly."""
    for candidate in (compress_val, raw_val):
        if isinstance(candidate, (bytes, bytearray)):
            b = bytes(candidate)
            # Check zstd magic (0x28 0xB5 0x2F 0xFD)
            if len(b) >= 4 and b[:4] == b"\x28\xb5\x2f\xfd":
                dec = _zstd_decompress(b)
                if dec:
                    return dec
            ext = _extract_text_from_blob(b)
            if ext:
                return ext
            try:
                txt = b.decode("utf-8", errors="ignore").strip()
                if txt and _looks_like_text(txt):
                    return txt
            except Exception:
                pass
        elif isinstance(candidate, str) and candidate.strip():
            return candidate
    if isinstance(raw_val, str):
        return raw_val
    return ""


def derive_sqlcipher4_key(passphrase: bytes, salt: bytes) -> bytes:
    """Derive 32-byte AES-256 key from passphrase + 16-byte salt (SQLCipher 4 default)."""
    return hashlib.pbkdf2_hmac("sha512", passphrase, salt, KDF_ITER, dklen=32)


def _aes_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    cipher = Cipher(algorithms.AES(key[:32]), modes.CBC(iv[:16]))
    dec = cipher.decryptor()
    return dec.update(data) + dec.finalize()


def _resolve_aes_key(key_material: bytes, page1_salt: bytes, is_passphrase: bool = False) -> bytes:
    if is_passphrase:
        return derive_sqlcipher4_key(key_material, page1_salt)
    if len(key_material) in (32, 48):
        return key_material[:32]
    return derive_sqlcipher4_key(key_material, page1_salt)


def decrypt_page(
    key_material: bytes,
    page: bytes,
    pgno: int,
    is_passphrase: bool = False,
    page1_salt: Optional[bytes] = None,
) -> bytes:
    """Decrypt a single 4096-byte SQLCipher 4 page into plain SQLite format 3."""
    if len(page) != PAGE_SZ:
        raise ValueError(f"Expected {PAGE_SZ}-byte page, got {len(page)}")

    salt = page1_salt if page1_salt is not None else page[:16]
    aes_key = _resolve_aes_key(key_material, salt, is_passphrase=is_passphrase)
    iv = page[PAGE_SZ - RESERVE_SZ : PAGE_SZ - RESERVE_SZ + 16]

    if pgno == 1:
        enc = page[16 : PAGE_SZ - RESERVE_SZ]
        plain_body = _aes_cbc_decrypt(aes_key, iv, enc)
        if len(key_material) == 48 and not is_passphrase:
            return page[:16] + plain_body + (b"\x00" * RESERVE_SZ)
        return SQLITE_MAGIC + plain_body + (b"\x00" * RESERVE_SZ)

    enc = page[: PAGE_SZ - RESERVE_SZ]
    return _aes_cbc_decrypt(aes_key, iv, enc) + (b"\x00" * RESERVE_SZ)


def verify_key_on_db(db_path: str, key_material: bytes, is_passphrase: bool = False) -> bool:
    """Verify whether `key_material` cleanly decrypts page 1 of `db_path`."""
    try:
        if not os.path.exists(db_path) or os.path.getsize(db_path) < PAGE_SZ:
            return False
        with open(db_path, "rb") as f:
            page1 = f.read(PAGE_SZ)
        if page1[:16] == SQLITE_MAGIC:
            return True
        plain1 = decrypt_page(key_material, page1, pgno=1, is_passphrase=is_passphrase, page1_salt=page1[:16])
        if plain1[:16] != SQLITE_MAGIC:
            return False
        page_sz_hdr = struct.unpack_from(">H", plain1, 16)[0]
        return page_sz_hdr == PAGE_SZ or page_sz_hdr == 1
    except Exception:
        return False


def _wal_frame_checksum(data: bytes, s0: int, s1: int, big_endian: bool) -> Tuple[int, int]:
    fmt = ">II" if big_endian else "<II"
    for i in range(0, len(data), 8):
        x0, x1 = struct.unpack_from(fmt, data, i)
        s0 = (s0 + x0 + s1) & 0xFFFFFFFF
        s1 = (s1 + x1 + s0) & 0xFFFFFFFF
    return s0, s1


def _read_wal_frames(wal_path: str) -> Dict[int, bytes]:
    """Read committed/matching encrypted page frames from a SQLite -wal file."""
    frames: Dict[int, bytes] = {}
    if not os.path.exists(wal_path):
        return frames
    try:
        sz = os.path.getsize(wal_path)
        if sz < 32 + 24 + PAGE_SZ:
            return frames
        with open(wal_path, "rb") as f:
            hdr = f.read(32)
            if len(hdr) < 32:
                return frames
            magic = struct.unpack_from(">I", hdr, 0)[0]
            if magic not in (0x377F0682, 0x377F0683):
                return frames
            wal_pgsz = struct.unpack_from(">I", hdr, 8)[0]
            if wal_pgsz != PAGE_SZ:
                return frames
            wal_salt1, wal_salt2 = struct.unpack_from(">II", hdr, 16)
            while True:
                fh = f.read(24)
                if len(fh) < 24:
                    break
                pgno, _commit_sz, fs1, fs2 = struct.unpack_from(">IIII", fh, 0)
                page_bytes = f.read(PAGE_SZ)
                if len(page_bytes) < PAGE_SZ:
                    break
                if (fs1, fs2) != (wal_salt1, wal_salt2):
                    break
                if pgno >= 1:
                    frames[pgno] = page_bytes
    except Exception:
        return {}
    return frames


def _build_stamp(src_db: str) -> str:
    st_db = os.stat(src_db)
    wal_path = src_db + "-wal"
    if os.path.exists(wal_path):
        st_wal = os.stat(wal_path)
        wal_part = f"{st_wal.st_mtime_ns}:{st_wal.st_size}"
    else:
        wal_part = "0:0"
    return f"v1,{st_db.st_mtime_ns},{st_db.st_size},{wal_part}"


def decrypt_db_to_snapshot(
    src_db: str,
    dst_db: str,
    key_material: bytes,
    is_passphrase: bool = False,
) -> bool:
    """Decrypt SQLCipher 4 database (plus -wal overlay) into an atomic plain SQLite snapshot."""
    if not os.path.exists(src_db):
        return False

    stamp_path = dst_db + ".stamp"
    cur_stamp = _build_stamp(src_db)
    try:
        if os.path.exists(dst_db) and os.path.exists(stamp_path):
            with open(stamp_path, "r", encoding="utf-8") as sf:
                if sf.read().strip() == cur_stamp:
                    return True
    except Exception:
        pass

    os.makedirs(os.path.dirname(dst_db), exist_ok=True)
    tmp_dst = f"{dst_db}.tmp.{os.getpid()}.{threading.get_ident()}"

    try:
        file_size = os.path.getsize(src_db)
        if file_size < PAGE_SZ:
            return False

        with open(src_db, "rb") as src_f:
            first_page = src_f.read(PAGE_SZ)
        is_already_plain = (first_page[:16] == SQLITE_MAGIC)
        page1_salt = first_page[:16]

        wal_frames = _read_wal_frames(src_db + "-wal")
        total_pages = max(file_size // PAGE_SZ, max(wal_frames.keys(), default=0))

        with open(src_db, "rb") as src_f, open(tmp_dst, "wb") as out_f:
            for pgno in range(1, total_pages + 1):
                file_page = src_f.read(PAGE_SZ) if (pgno - 1) * PAGE_SZ < file_size else b""
                raw_page = wal_frames.get(pgno, file_page)
                if len(raw_page) != PAGE_SZ:
                    continue
                if is_already_plain:
                    out_f.write(raw_page)
                else:
                    out_f.write(
                        decrypt_page(
                            key_material,
                            raw_page,
                            pgno=pgno,
                            is_passphrase=is_passphrase,
                            page1_salt=page1_salt,
                        )
                    )

        # Quick SQLite integrity check on decrypted snapshot
        conn = sqlite3.connect(f"file:{tmp_dst}?mode=ro", uri=True)
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
            if not row or str(row[0]).lower() != "ok":
                return False
        finally:
            conn.close()

        os.replace(tmp_dst, dst_db)
        with open(stamp_path, "w", encoding="utf-8") as sf:
            sf.write(cur_stamp)
        return True
    except Exception:
        return False
    finally:
        if os.path.exists(tmp_dst):
            try:
                os.remove(tmp_dst)
            except Exception:
                pass


class LinuxKeyStore:
    """Persists and parses SQLCipher database keys for Linux WeChat 4.x."""

    def __init__(self, keys_path: Optional[str] = None):
        self.keys_path = keys_path or runtime_paths.get_linux_keys_path()
        self.data: Dict[str, Any] = {"keys": {}, "master_key": "", "passphrase": ""}
        self.load()

    def load(self) -> Dict[str, Any]:
        if os.path.exists(self.keys_path):
            try:
                with open(self.keys_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self.data["keys"] = dict(loaded.get("keys", {}) or {})
                    self.data["master_key"] = str(loaded.get("master_key", "") or "")
                    self.data["passphrase"] = str(loaded.get("passphrase", "") or "")
            except Exception:
                pass
        return self.data

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.keys_path), exist_ok=True)
        with open(self.keys_path, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        if os.name == "posix":
            try:
                os.chmod(self.keys_path, 0o600)
            except Exception:
                pass

    def has_any_key(self) -> bool:
        return bool(self.data.get("keys") or self.data.get("master_key") or self.data.get("passphrase"))

    def get_key_for_db(self, rel_path: str) -> Tuple[Optional[bytes], bool]:
        """Return (key_bytes, is_passphrase) for a given relative db path."""
        norm = rel_path.replace("\\", "/")
        keys_map: Dict[str, str] = self.data.get("keys", {}) or {}
        hex_val = keys_map.get(norm) or keys_map.get(os.path.basename(norm))
        if hex_val:
            try:
                return bytes.fromhex(hex_val.strip()), False
            except ValueError:
                pass
        mk = (self.data.get("master_key") or "").strip()
        if mk:
            try:
                return bytes.fromhex(mk), False
            except ValueError:
                return mk.encode("utf-8"), True
        pp = (self.data.get("passphrase") or "").strip()
        if pp:
            return pp.encode("utf-8"), True
        return None, False

    def set_db_keys(self, per_db_hex: Dict[str, str], master_key: str = "", passphrase: str = "") -> None:
        if per_db_hex:
            self.data.setdefault("keys", {}).update(per_db_hex)
        if master_key:
            self.data["master_key"] = master_key.strip()
        if passphrase:
            self.data["passphrase"] = passphrase.strip()
        self.save()

    def import_keys(
        self,
        raw_text: str,
        db_files: Optional[Dict[str, str]] = None,
    ) -> Tuple[bool, str]:
        """
        Parse user-provided key payload (JSON dict, 64/96-char hex string, or key=value lines),
        optionally verify against local db_files, and persist to LinuxKeyStore.
        """
        text = (raw_text or "").strip()
        if not text:
            return False, "输入为空，请粘贴 JSON 密钥映射或 64/96 位十六进制密钥"

        parsed_per_db: Dict[str, str] = {}
        parsed_master = ""
        parsed_passphrase = ""

        # 1. Try JSON payload
        if text.startswith("{"):
            try:
                obj = json.loads(text)
                if isinstance(obj, dict):
                    if isinstance(obj.get("keys"), dict):
                        for k, v in obj["keys"].items():
                            if isinstance(v, str) and re.fullmatch(r"[0-9a-fA-F]{64,96}", v.strip()):
                                parsed_per_db[str(k).replace("\\", "/")] = v.strip().lower()
                    if isinstance(obj.get("master_key"), str) and obj["master_key"].strip():
                        parsed_master = obj["master_key"].strip()
                    if isinstance(obj.get("passphrase"), str) and obj["passphrase"].strip():
                        parsed_passphrase = obj["passphrase"].strip()
                    # Flat map {"contact/contact.db": "<hex>", ...}
                    for k, v in obj.items():
                        if k not in ("keys", "master_key", "passphrase") and isinstance(v, str):
                            if re.fullmatch(r"[0-9a-fA-F]{64,96}", v.strip()):
                                parsed_per_db[str(k).replace("\\", "/")] = v.strip().lower()
            except Exception as e:
                return False, f"JSON 格式解析失败: {e}"
        # 2. Single 64/96-char raw hex key (supports x'...' wrapper)
        else:
            m_hex = re.fullmatch(r"(?:[xX]')?([0-9a-fA-F]{64}|[0-9a-fA-F]{96})'?", text)
            if m_hex:
                parsed_master = m_hex.group(1).lower()
            else:
                # 3. key=hex lines
                for line in text.splitlines():
                    ln = line.strip()
                    if not ln or "=" not in ln:
                        continue
                    k, v = ln.split("=", 1)
                    k = k.strip().replace("\\", "/")
                    v = v.strip().strip("'\"")
                    if re.fullmatch(r"[0-9a-fA-F]{64,96}", v):
                        parsed_per_db[k] = v.lower()
                if not parsed_per_db:
                    return False, "未识别到有效的 64/96 位十六进制 SQLCipher 密钥或 JSON 配置"

        verified_count = 0
        if db_files:
            if parsed_per_db:
                for rel, full in db_files.items():
                    h = parsed_per_db.get(rel) or parsed_per_db.get(os.path.basename(rel))
                    if h and verify_key_on_db(full, bytes.fromhex(h), is_passphrase=False):
                        verified_count += 1
            elif parsed_master:
                kb = bytes.fromhex(parsed_master)
                for rel, full in db_files.items():
                    if verify_key_on_db(full, kb, is_passphrase=False):
                        parsed_per_db[rel] = parsed_master
                        verified_count += 1
            elif parsed_passphrase:
                pb = parsed_passphrase.encode("utf-8")
                for rel, full in db_files.items():
                    if verify_key_on_db(full, pb, is_passphrase=True):
                        verified_count += 1

            if verified_count == 0:
                return False, "提供的密钥无法通过当前本地微信数据库首页校验，请确认密钥与当前账号匹配"

        self.set_db_keys(parsed_per_db, master_key=parsed_master, passphrase=parsed_passphrase)
        detail = f"已校验 {verified_count} 个数据库" if db_files else "已保存密钥（待连接数据库时校验）"
        return True, f"SQLCipher 密钥导入成功 ({detail})"


def find_linux_wechat_pids() -> List[int]:
    """Locate running native Linux WeChat PIDs via /proc."""
    pids: List[int] = []
    if not os.path.isdir("/proc"):
        return pids
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            comm_path = f"/proc/{pid}/comm"
            cmd_path = f"/proc/{pid}/cmdline"
            comm = ""
            cmdline = ""
            if os.path.exists(comm_path):
                with open(comm_path, "r", encoding="utf-8", errors="ignore") as f:
                    comm = f.read().strip().lower()
            if os.path.exists(cmd_path):
                with open(cmd_path, "rb") as f:
                    cmdline = f.read().replace(b"\x00", b" ").decode("utf-8", errors="ignore").lower()
            if comm in ("wechat", "weixin") or "/wechat" in cmdline or "wechat-universal" in cmdline:
                if "agy-wechat-bridge" not in cmdline and "python" not in comm:
                    pids.append(pid)
        except Exception:
            continue
    return pids


def scan_process_memory_for_keys(
    pid: int,
    db_files: Dict[str, str],
) -> Tuple[Dict[str, str], Optional[str]]:
    """
    Scan /proc/<pid>/mem read-write regions for SQLCipher hex keys or WCDB config keys,
    validating candidates directly against `db_files` via verify_key_on_db.
    """
    found: Dict[str, str] = {}
    if not db_files:
        return found, "未发现本地微信数据库文件"

    maps_path = f"/proc/{pid}/maps"
    mem_path = f"/proc/{pid}/mem"
    if not os.path.exists(maps_path) or not os.path.exists(mem_path):
        return found, f"进程 {pid} 不存在或无 /proc 访问权限"

    regions: List[Tuple[int, int]] = []
    try:
        with open(maps_path, "r", encoding="utf-8", errors="ignore") as mf:
            for line in mf:
                parts = line.split()
                if len(parts) < 2:
                    continue
                perms = parts[1]
                if "r" not in perms or "w" not in perms:
                    continue
                addr_range = parts[0].split("-")
                if len(addr_range) != 2:
                    continue
                start = int(addr_range[0], 16)
                end = int(addr_range[1], 16)
                size = end - start
                if 0 < size <= 128 * 1024 * 1024:
                    regions.append((start, size))
    except PermissionError:
        return found, "权限不足（yama ptrace_scope=1），无法读取进程内存"
    except Exception as e:
        return found, f"读取内存映射失败: {e}"

    candidates: set[bytes] = set()
    try:
        with open(mem_path, "rb") as memf:
            for start, size in regions:
                try:
                    memf.seek(start)
                    buf = memf.read(size)
                except PermissionError:
                    return found, "权限不足（ptrace 受限），无法读取 /proc/<pid>/mem，请点击提权提取或手动导入密钥"
                except Exception:
                    continue

                for m in HEX_LITERAL_RE.finditer(buf):
                    hex_bytes = m.group(1)
                    try:
                        raw = bytes.fromhex(hex_bytes.decode("ascii"))
                        if len(raw) in (32, 48):
                            candidates.add(raw)
                    except Exception:
                        pass

                pos = 0
                while True:
                    idx = buf.find(CONFIG_CIPHER_MARKER, pos)
                    if idx < 0:
                        break
                    pos = idx + len(CONFIG_CIPHER_MARKER)
                    window = buf[max(0, idx - 512) : min(len(buf), idx + 1024)]
                    for off in range(0, max(0, len(window) - 32), 8):
                        chunk = window[off : off + 32]
                        if len(set(chunk)) >= 12:
                            candidates.add(chunk)
    except PermissionError:
        return found, "权限不足（ptrace 受限），请通过 pkexec 提权提取或手动导入密钥"
    except Exception as e:
        return found, f"扫描内存失败: {e}"

    for rel, full in db_files.items():
        for cand in candidates:
            if verify_key_on_db(full, cand, is_passphrase=False):
                found[rel] = cand.hex()
                break

    if not found:
        return found, (
            "未在运行内存中匹配到可解密数据库的密钥（微信 4.1+ 可能仅在登录瞬间衍生密钥）。"
            "建议使用外部开源密钥工具提取后在此手动导入。"
        )
    return found, None


def extract_keys_via_pkexec(out_json_path: str, timeout: int = 45) -> Tuple[bool, str]:
    """Invoke `pkexec` to run `--extract-linux-keys <out_json_path>` with elevated ptrace privileges."""
    if not sys.platform.startswith("linux"):
        return False, "仅 Linux 支持 pkexec 密钥提取"
    import shutil
    if not shutil.which("pkexec"):
        return False, "系统未安装 pkexec（polkit），请手动赋权 CAP_SYS_PTRACE 或粘贴导入密钥"

    if runtime_paths.is_frozen():
        cmd = ["pkexec", sys.executable, "--extract-linux-keys", out_json_path, "--data-dir", runtime_paths.get_data_dir()]
    else:
        app_py = os.path.join(runtime_paths.get_src_dir(), "app.py")
        cmd = ["pkexec", sys.executable, app_py, "--extract-linux-keys", out_json_path, "--data-dir", runtime_paths.get_data_dir()]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode == 0 and os.path.exists(out_json_path):
            return True, (proc.stdout or "").strip() or "提权提取完成"
        err = (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip()
        return False, f"提权提取未成功: {err}"
    except Exception as e:
        return False, f"执行 pkexec 异常: {e}"


def run_privileged_key_extract_cli(out_json_path: str) -> int:
    """CLI handler invoked under pkexec (`--extract-linux-keys`) to extract keys and write JSON."""
    db_dir = auto_detect_linux_db_dir()
    if not db_dir:
        print("未找到 Linux 微信 xwechat_files 目录", file=sys.stderr)
        return 2
    accounts = _find_account_dirs(db_dir)
    if not accounts:
        print("未找到有效账号 db_storage 目录", file=sys.stderr)
        return 3
    db_files = collect_db_files(accounts[-1])
    pids = find_linux_wechat_pids()
    if not pids:
        print("未检测到正在运行的 Linux 微信进程", file=sys.stderr)
        return 4

    merged: Dict[str, str] = {}
    last_err = None
    for pid in pids:
        found, err = scan_process_memory_for_keys(pid, db_files)
        if found:
            merged.update(found)
        if err:
            last_err = err

    if not merged:
        print(last_err or "未能提取到有效数据库密钥", file=sys.stderr)
        return 5

    os.makedirs(os.path.dirname(os.path.abspath(out_json_path)), exist_ok=True)
    with open(out_json_path, "w", encoding="utf-8") as f:
        json.dump({"keys": merged}, f, ensure_ascii=False, indent=2)
    try:
        os.chmod(out_json_path, 0o644)
    except Exception:
        pass
    print(f"Extracted {len(merged)} database keys.")
    return 0


def auto_detect_linux_db_dir(custom_dir: str = "") -> Optional[str]:
    """Locate Linux WeChat 4.x xwechat_files directory."""
    candidates: List[str] = []
    if custom_dir:
        candidates.append(os.path.expanduser(custom_dir))
    xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    candidates.extend([
        os.path.join(xdg_data, "xwechat_files"),
        os.path.expanduser("~/.local/share/xwechat_files"),
        os.path.expanduser("~/Documents/xwechat_files"),
        os.path.expanduser("~/xwechat_files"),
        os.path.expanduser("~/.var/app/com.tencent.WeChat/data/xwechat_files"),
        os.path.expanduser("~/.var/app/com.tencent.WeChat/Documents/xwechat_files"),
    ])
    for cand in candidates:
        if cand and os.path.isdir(cand) and _find_account_dirs(cand):
            return os.path.abspath(cand)
    return None


def _find_account_dirs(db_dir: str) -> List[str]:
    out: List[str] = []
    try:
        for name in os.listdir(db_dir):
            full = os.path.join(db_dir, name)
            if os.path.isdir(os.path.join(full, "db_storage")):
                out.append(full)
    except OSError:
        pass
    return sorted(out)


def collect_db_files(account_dir: str) -> Dict[str, str]:
    """Collect relative -> absolute paths of key .db files under db_storage."""
    storage = os.path.join(account_dir, "db_storage")
    files: Dict[str, str] = {}
    if not os.path.isdir(storage):
        return files
    for root, _, names in os.walk(storage):
        for fn in sorted(names):
            if fn.endswith(".db") and not fn.endswith("-wal") and not fn.endswith("-shm"):
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, storage).replace("\\", "/")
                files[rel] = full
    return files


class LinuxWeChatDB:
    """Read-only decrypted SQLite access layer for Linux WeChat 4.x."""

    def __init__(
        self,
        db_dir: Optional[str] = None,
        account: Optional[str] = None,
        workdir: Optional[str] = None,
        key_store: Optional[LinuxKeyStore] = None,
    ):
        self.db_dir = db_dir or auto_detect_linux_db_dir()
        if not self.db_dir:
            raise RuntimeError(
                "未找到 Linux 微信数据目录 (xwechat_files)，请确认已安装并登录原生 Linux 微信 4.x"
            )
        self.account = account or self._pick_account()
        self.wxid = self.account
        self.account_dir = os.path.join(self.db_dir, self.account)
        self.workdir = workdir or os.path.join(tempfile.gettempdir(), "agy_linux_wechat_db", self.account)
        os.makedirs(self.workdir, exist_ok=True)
        self.key_store = key_store or LinuxKeyStore()
        self._db_files = collect_db_files(self.account_dir)
        self._msg_shards = sorted(
            [rel for rel in self._db_files if rel.startswith("message/message_") and rel.endswith(".db")]
        )
        if not self._msg_shards:
            self._msg_shards = sorted([rel for rel in self._db_files if "message" in rel and rel.endswith(".db")])

    def _pick_account(self) -> str:
        accounts = _find_account_dirs(self.db_dir)
        if not accounts:
            raise RuntimeError(f"在 {self.db_dir} 下未发现有效账号 db_storage 目录")
        best = accounts[0]
        best_mtime = -1.0
        for acc in accounts:
            storage = os.path.join(acc, "db_storage")
            latest = 0.0
            for root, _, fns in os.walk(storage):
                for fn in fns:
                    try:
                        latest = max(latest, os.path.getmtime(os.path.join(root, fn)))
                    except OSError:
                        pass
            if latest >= best_mtime:
                best_mtime = latest
                best = acc
        return os.path.basename(best)

    def ensure_keys_available(self) -> Tuple[bool, str]:
        """Verify at least one core DB can be opened with cached keys or safe in-process scan."""
        test_rel = next(
            (r for r in ("contact/contact.db", "session/session.db") if r in self._db_files),
            next(iter(self._db_files), None),
        )
        if not test_rel:
            return False, "未在 db_storage 中发现任何 .db 文件"

        src_path = self._db_files[test_rel]
        key_bytes, is_pp = self.key_store.get_key_for_db(test_rel)
        if key_bytes and verify_key_on_db(src_path, key_bytes, is_passphrase=is_pp):
            return True, "cached"

        # Plaintext test fixture or unencrypted DB
        try:
            with open(src_path, "rb") as f:
                if f.read(16) == SQLITE_MAGIC:
                    return True, "plaintext"
        except Exception:
            pass

        # Attempt non-privileged /proc scan if WeChat is running
        pids = find_linux_wechat_pids()
        if pids:
            for pid in pids:
                found, err = scan_process_memory_for_keys(pid, self._db_files)
                if found:
                    self.key_store.set_db_keys(found)
                    return True, "scanned"
                if err:
                    return False, err

        return False, (
            "缺少 SQLCipher 数据库密钥：请在「系统诊断」页面点击「尝试自动提取密钥」，"
            "或粘贴外部工具提取的 64/96 位十六进制密钥导入。"
        )

    def _open(self, rel: str) -> Optional[sqlite3.Connection]:
        norm = rel.replace("\\", "/")
        src = self._db_files.get(norm)
        if not src:
            return None
        with _db_open_lock:
            dst = os.path.join(self.workdir, norm.replace("/", "__"))
            key_bytes, is_pp = self.key_store.get_key_for_db(norm)
            if not key_bytes:
                # Allow unencrypted sqlite directly (or fallback snapshot if already exists)
                try:
                    with open(src, "rb") as f:
                        is_plain = f.read(16) == SQLITE_MAGIC
                except Exception:
                    is_plain = False
                if not is_plain:
                    if os.path.exists(dst):
                        conn = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
                        conn.row_factory = sqlite3.Row
                        return conn
                    return None
                key_bytes = b"\x00" * 32

            ok = decrypt_db_to_snapshot(src, dst, key_bytes, is_passphrase=is_pp)
            if not ok and not os.path.exists(dst):
                return None
            conn = sqlite3.connect(f"file:{dst}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            return conn

    def _contact_conn(self) -> Optional[sqlite3.Connection]:
        return self._open("contact/contact.db")

    def _session_conn(self) -> Optional[sqlite3.Connection]:
        return self._open("session/session.db")

    def get_self_info(self) -> Dict[str, Any]:
        conn = self._contact_conn()
        if not conn:
            return {"username": self.wxid, "nick_name": ""}
        try:
            row = conn.execute(
                "SELECT username, nick_name, remark FROM contact WHERE username = ?",
                (self.wxid,),
            ).fetchone()
            if row:
                return dict(row)
        except Exception:
            pass
        finally:
            conn.close()
        return {"username": self.wxid, "nick_name": ""}

    def get_nickname(self, username: str) -> str:
        conn = self._contact_conn()
        if not conn:
            return ""
        try:
            for tbl in ("contact", "stranger"):
                try:
                    row = conn.execute(
                        f"SELECT remark, nick_name FROM {tbl} WHERE username = ?",
                        (username,),
                    ).fetchone()
                    if row:
                        return (row["remark"] or row["nick_name"] or "").strip()
                except Exception:
                    continue
        finally:
            conn.close()
        return ""

    def group_id_to_name(self, gid: str) -> str:
        conn = self._contact_conn()
        if not conn:
            return ""
        try:
            row = conn.execute(
                "SELECT remark, nick_name FROM contact WHERE username = ?",
                (gid,),
            ).fetchone()
            if row:
                return (row["remark"] or row["nick_name"] or "").strip()
        except Exception:
            pass
        finally:
            conn.close()
        return ""

    def get_groups(self) -> List[Dict[str, Any]]:
        conn = self._contact_conn()
        if not conn:
            return []
        groups: List[Dict[str, Any]] = []
        try:
            rows = conn.execute(
                "SELECT username, nick_name, remark FROM contact WHERE username LIKE '%@chatroom'"
            ).fetchall()
            for r in rows or []:
                gid = r["username"]
                name = (r["remark"] or r["nick_name"] or gid).strip()
                groups.append({"username": gid, "name": name, "member_count": 0})
        except Exception:
            pass
        finally:
            conn.close()
        return groups

    def get_sessions(self) -> List[Dict[str, Any]]:
        conn = self._session_conn()
        if not conn:
            return []
        sessions: List[Dict[str, Any]] = []
        try:
            for tbl in ("SessionTable", "session"):
                try:
                    rows = conn.execute(f"SELECT username FROM {tbl} ORDER BY sort_timestamp DESC").fetchall()
                    for r in rows or []:
                        sessions.append({"username": r["username"]})
                    break
                except Exception:
                    continue
        finally:
            conn.close()
        return sessions

    @staticmethod
    def _msg_table_for_username(username: str) -> str:
        md5_hex = hashlib.md5(username.encode("utf-8")).hexdigest()
        return f"Msg_{md5_hex}"

    def _list_msg_tables(self, conn: sqlite3.Connection) -> List[str]:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'"
        ).fetchall()
        return [r[0] for r in rows]

    def _row_to_msg_dict(self, username: str, r: sqlite3.Row) -> Dict[str, Any]:
        keys = set(r.keys())
        raw_content = r["message_content"] if "message_content" in keys else ""
        comp_content = r["compress_content"] if "compress_content" in keys else None
        text_content = _decode_message_payload(raw_content, comp_content)
        local_type = int(r["local_type"] or 0) if "local_type" in keys else 1
        create_time = float(r["create_time"] or 0) if "create_time" in keys else 0.0
        sort_seq = int(r["sort_seq"] or 0) if "sort_seq" in keys else int(create_time * 1000)
        status = int(r["status"] or 0) if "status" in keys else 0
        origin_source = int(r["origin_source"] or 0) if "origin_source" in keys else 0
        server_id = str(r["server_id"] or "") if "server_id" in keys else ""

        sender_username = ""
        if status == 2 or origin_source == 1:
            sender_username = self.wxid
        elif not username.endswith("@chatroom"):
            sender_username = username

        return {
            "username": username,
            "sender_username": sender_username,
            "local_id": r["local_id"] if "local_id" in keys else 0,
            "local_type": local_type,
            "content": text_content,
            "raw_content": text_content,
            "create_time": create_time,
            "sort_seq": sort_seq,
            "server_id": server_id,
            "status": status,
            "origin_source": origin_source,
        }

    def get_messages(self, username: str, limit: int = 20) -> List[Dict[str, Any]]:
        if not username:
            return []
        target_table = self._msg_table_for_username(username)
        out: List[Dict[str, Any]] = []
        for shard in self._msg_shards:
            conn = self._open(shard)
            if not conn:
                continue
            try:
                tables = self._list_msg_tables(conn)
                if target_table not in tables:
                    continue
                rows = conn.execute(
                    f"SELECT * FROM {target_table} ORDER BY create_time DESC, sort_seq DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
                for r in reversed(rows):
                    out.append(self._row_to_msg_dict(username, r))
            except Exception:
                continue
            finally:
                conn.close()
        out.sort(key=lambda m: (m.get("create_time", 0), m.get("sort_seq", 0)))
        return out[-limit:]

    def scan_new_messages_since(self, watermarks: Dict[str, Tuple[float, int]]) -> List[Dict[str, Any]]:
        """Poll all Msg_* tables across shards and return messages newer than per-table watermarks."""
        new_msgs: List[Dict[str, Any]] = []
        # Map md5(username) -> username from contact + session DBs
        hash_to_user: Dict[str, str] = {}
        for g in self.get_groups():
            u = g.get("username", "")
            if u:
                hash_to_user[self._msg_table_for_username(u)] = u
        for s in self.get_sessions():
            u = s.get("username", "")
            if u:
                hash_to_user[self._msg_table_for_username(u)] = u
        conn_c = self._contact_conn()
        if conn_c:
            try:
                for r in conn_c.execute("SELECT username FROM contact").fetchall():
                    u = r["username"]
                    if u:
                        hash_to_user[self._msg_table_for_username(u)] = u
            except Exception:
                pass
            finally:
                conn_c.close()

        for shard in self._msg_shards:
            conn = self._open(shard)
            if not conn:
                continue
            try:
                for tbl in self._list_msg_tables(conn):
                    uname = hash_to_user.get(tbl, tbl)
                    last_ct, last_seq = watermarks.get(tbl, (0.0, 0))
                    try:
                        rows = conn.execute(
                            f"SELECT * FROM {tbl} WHERE create_time > ? OR (create_time = ? AND sort_seq > ?) "
                            "ORDER BY create_time ASC, sort_seq ASC",
                            (last_ct, last_ct, last_seq),
                        ).fetchall()
                    except Exception:
                        continue
                    for r in rows:
                        d = self._row_to_msg_dict(uname, r)
                        new_msgs.append(d)
                        ct = float(d.get("create_time") or 0.0)
                        sq = int(d.get("sort_seq") or 0)
                        if (ct, sq) > watermarks.get(tbl, (0.0, 0)):
                            watermarks[tbl] = (ct, sq)
            finally:
                conn.close()

        new_msgs.sort(key=lambda m: (m.get("create_time", 0), m.get("sort_seq", 0)))
        return new_msgs

    def init_watermarks(self) -> Dict[str, Tuple[float, int]]:
        """Initialize watermarks to each Msg_* table's current latest message (prevents replay on startup)."""
        watermarks: Dict[str, Tuple[float, int]] = {}
        for shard in self._msg_shards:
            conn = self._open(shard)
            if not conn:
                continue
            try:
                for tbl in self._list_msg_tables(conn):
                    try:
                        row = conn.execute(
                            f"SELECT create_time, sort_seq FROM {tbl} ORDER BY create_time DESC, sort_seq DESC LIMIT 1"
                        ).fetchone()
                        if row:
                            watermarks[tbl] = (float(row[0] or 0.0), int(row[1] or 0))
                        else:
                            watermarks[tbl] = (0.0, 0)
                    except Exception:
                        watermarks[tbl] = (0.0, 0)
            finally:
                conn.close()
        return watermarks


class LinuxMessageListener:
    """Adaptive background polling listener for LinuxWeChatDB."""

    def __init__(self, db: LinuxWeChatDB, interval: float = 0.5):
        self.db = db
        self.interval = interval
        self._callbacks: List[Callable[[Dict[str, Any], Any], None]] = []
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._watermarks: Dict[str, Tuple[float, int]] = {}

    def add_all(self, cb: Callable[[Dict[str, Any], Any], None]) -> None:
        if cb not in self._callbacks:
            self._callbacks.append(cb)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._watermarks = self.db.init_watermarks()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                msgs = self.db.scan_new_messages_since(self._watermarks)
                for m in msgs:
                    if self._stop_event.is_set():
                        break
                    for cb in self._callbacks:
                        try:
                            cb(m, self)
                        except Exception:
                            pass
            except Exception:
                pass
            self._stop_event.wait(max(0.2, float(self.interval)))
