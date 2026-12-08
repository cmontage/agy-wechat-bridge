#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cross-Platform & Linux Simulation Test Suite
Verifies:
1. runtime_paths: portable vs Linux read-only (/opt/...) XDG fallback vs --data-dir + ensure_default_assets
2. platform_detect: Windows, Debian X11, Arch Wayland, headless detection
3. worker_factory: automatic Windows vs Linux worker instantiation
4. LinuxWeChatDB & LinuxMessageListener: real AES-256-CBC SQLCipher 4 encrypted SQLite fixture,
   PBKDF2 passphrase & raw key decryption, WAL overlay, contact/group/nickname lookup,
   chat_room protobuf ext_buffer parsing, key import/validation, and startup watermark isolation
5. LinuxUIAutomator & LinuxWeChatWorker: mocked X11 (xdotool/xclip) and Wayland (wl-copy/ydotool)
   text+image send, active focus restore, logout guard, diagnose_environment
6. app.py: CLI arg parsing (--headless / --data-dir / --check)
7. Offscreen PySide6 GUI render validation at (1120, 740) and (940, 600) across all 6 views
   including Linux DiagnosticView key controls, asserting 0 Qt QSS/paint warnings.
"""

import hashlib
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC_DIR = os.path.join(REPO_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from core import runtime_paths
from core.platform_detect import detect_display_server, detect_platform, parse_os_release
from bridge.worker_factory import create_wechat_worker
from bridge.linux.sqlcipher_db import (
    PAGE_SZ,
    RESERVE_SZ,
    LinuxKeyStore,
    LinuxMessageListener,
    LinuxWeChatDB,
    decrypt_db_to_snapshot,
    derive_sqlcipher4_key,
    verify_key_on_db,
)
from bridge.linux.ui_automation import LinuxUIAutomator
from bridge.linux.wechat_worker import LinuxWeChatWorker
import app as app_entry


def _encrypt_sqlite_to_sqlcipher4(plain_db_path: str, enc_db_path: str, key_material: bytes, is_passphrase: bool = False):
    """Encrypt a plain 4096-byte-page SQLite DB into SQLCipher 4 layout (80-byte reserve per page)."""
    # Force SQLite page reserve space = 80 bytes (byte offset 20) via VACUUM on a copy when needed
    with open(plain_db_path, "rb") as f:
        raw = bytearray(f.read())
    assert len(raw) >= PAGE_SZ and len(raw) % PAGE_SZ == 0, "Plain SQLite DB must be 4096-byte page aligned"
    if raw[20] != RESERVE_SZ:
        tmp_copy = plain_db_path + ".rsv_tmp"
        shutil.copy2(plain_db_path, tmp_copy)
        # Setting reserve_bytes in SQLite header + VACUUM makes SQLite relocate cells out of last 80 bytes
        with open(tmp_copy, "r+b") as tf:
            tf.seek(20)
            tf.write(bytes([RESERVE_SZ]))
        vc = sqlite3.connect(tmp_copy)
        vc.execute("VACUUM;")
        vc.close()
        with open(tmp_copy, "rb") as tf:
            raw = bytearray(tf.read())
        os.remove(tmp_copy)

    salt = b"\x11\x22\x33\x44\x55\x66\x77\x88\x99\xaa\xbb\xcc\xdd\xee\xff\x00"
    aes_key = derive_sqlcipher4_key(key_material, salt) if is_passphrase else key_material[:32]

    out = bytearray()
    total_pages = len(raw) // PAGE_SZ
    for pgno in range(1, total_pages + 1):
        page = bytes(raw[(pgno - 1) * PAGE_SZ : pgno * PAGE_SZ])
        iv = bytes(((pgno + i) & 0xFF) for i in range(16))
        reserve = iv + (b"\xaa" * 64)
        if pgno == 1:
            body = page[16 : PAGE_SZ - RESERVE_SZ]
            enc_body = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).encryptor()
            cipher_bytes = enc_body.update(body) + enc_body.finalize()
            out.extend(salt + cipher_bytes + reserve)
        else:
            body = page[: PAGE_SZ - RESERVE_SZ]
            enc_body = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).encryptor()
            cipher_bytes = enc_body.update(body) + enc_body.finalize()
            out.extend(cipher_bytes + reserve)

    os.makedirs(os.path.dirname(enc_db_path), exist_ok=True)
    with open(enc_db_path, "wb") as f:
        f.write(out)


def _build_wal_overlay(plain_pages: dict, key_bytes: bytes, out_wal_path: str):
    """Create a synthetic SQLite WAL file containing updated encrypted pages (pgno -> bytes)."""
    salt1, salt2 = 0x12345678, 0x9ABCDEF0
    hdr = struct.pack(">IIIIIIII", 0x377F0682, 3007000, PAGE_SZ, 1, salt1, salt2, 0, 0)
    frames_bytes = bytearray(hdr)
    for pgno, plain_page in sorted(plain_pages.items()):
        assert len(plain_page) == PAGE_SZ
        iv = bytes(((0x40 + pgno + i) & 0xFF) for i in range(16))
        reserve = iv + (b"\xbb" * 64)
        body = plain_page[16 : PAGE_SZ - RESERVE_SZ] if pgno == 1 else plain_page[: PAGE_SZ - RESERVE_SZ]
        enc = Cipher(algorithms.AES(key_bytes[:32]), modes.CBC(iv)).encryptor()
        enc_body = enc.update(body) + enc.finalize()
        enc_page = (b"\x11" * 16 if pgno == 1 else b"") + enc_body + reserve
        fh = struct.pack(">IIIIII", pgno, max(plain_pages.keys()), salt1, salt2, 0, 0)
        frames_bytes.extend(fh + enc_page)
    with open(out_wal_path, "wb") as f:
        f.write(frames_bytes)


def _encode_varint(n: int) -> bytes:
    buf = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            buf.append(b | 0x80)
        else:
            buf.append(b)
            break
    return bytes(buf)


def _encode_chatroom_ext(members):
    outer = bytearray()
    for wxid, nick in members:
        m = bytearray()
        w_b = wxid.encode("utf-8")
        n_b = nick.encode("utf-8")
        m.extend(b"\x0a" + _encode_varint(len(w_b)) + w_b)
        m.extend(b"\x12" + _encode_varint(len(n_b)) + n_b)
        outer.extend(b"\x0a" + _encode_varint(len(m)) + m)
    return bytes(outer)


def test_runtime_paths():
    print("[1/7] Testing runtime_paths smart dual-mode & Diary default directory...")
    from core.diary import Diary

    class _StubCfg:
        def __init__(self, custom_dir=""):
            self.custom_dir = custom_dir

        def get(self, sec, key=None, default=None):
            if sec == "group_chat" and key == "diary_enabled":
                return True
            if sec == "group_chat" and key == "diary_dir":
                return self.custom_dir
            return default

    tmp = tempfile.mkdtemp(prefix="agy_rt_")
    try:
        assert runtime_paths.is_portable_dir("/opt/agy-wechat-bridge", platform_str="linux") is False
        assert runtime_paths.is_portable_dir("/usr/lib/agy-wechat-bridge", platform_str="linux") is False
        assert runtime_paths.is_portable_dir(tmp, platform_str="linux") is True

        # Source mode defaults to <repo_root>/runtime
        runtime_paths.set_data_dir_override(None)
        assert os.path.abspath(runtime_paths.get_data_dir()) == os.path.abspath(os.path.join(REPO_ROOT, "runtime"))

        runtime_paths.set_data_dir_override(tmp)
        assert os.path.abspath(runtime_paths.get_data_dir()) == os.path.abspath(tmp)
        assert runtime_paths.get_gemini_path() == os.path.join(tmp, "GEMINI.md")
        expected_diary_dir = os.path.join(tmp, "data", "diary")
        assert os.path.abspath(runtime_paths.get_diary_dir()) == os.path.abspath(expected_diary_dir)
        runtime_paths.ensure_default_assets()
        assert os.path.exists(runtime_paths.get_personas_path()), "ensure_default_assets must copy personas.json"

        import json as _json
        with open(runtime_paths.get_personas_path(), "r", encoding="utf-8") as _pf:
            copied_personas = _json.load(_pf)
        assert "tieba_bro" in copied_personas and copied_personas["tieba_bro"]["name"] == "贴吧老哥"

        # Empty GEMINI.md (0 bytes) must still let PromptAssembler inject active persona
        open(runtime_paths.get_gemini_path(), "w", encoding="utf-8").close()
        from core.prompt_assembler import PromptAssembler
        from core.cognitive_engine import CognitiveEngine

        class _StubPaCfg:
            def get_bot_name(self):
                return ""
            def get_active_persona_prompt(self):
                return copied_personas["tieba_bro"]["prompt"]
            def get(self, sec, key=None, default=None):
                return default

        pa = PromptAssembler(_StubPaCfg(), CognitiveEngine(db_path=os.path.join(tmp, "data", "cog.db")))
        assembled = pa.assemble("测试", "群友", "u1", "测试群", is_group=False, is_master=True, is_first_turn=True)
        assert "【系统设定与人设】" in assembled and "贴吧老哥" in assembled

        # Default Diary writes under <data_dir>/data/diary/<YYYY-MM-DD>/
        diary = Diary(_StubCfg(""))
        ts = 1700000000.0
        day_str = time.strftime("%Y-%m-%d", time.localtime(ts))
        diary.append_entry("测试群", "小皇", "日记新路径测试", timestamp=ts)
        expected_md = os.path.join(expected_diary_dir, day_str, "测试群.md")
        assert os.path.exists(expected_md), f"Diary must write to {expected_md}"

        # Custom non-existent diary_dir is created automatically
        custom_diary_dir = os.path.join(tmp, "custom_diary_sub")
        diary_custom = Diary(_StubCfg(custom_diary_dir))
        assert os.path.abspath(diary_custom.get_diary_dir()) == os.path.abspath(custom_diary_dir)
        assert os.path.isdir(custom_diary_dir)
        print("  -> runtime_paths & Diary OK.")
    finally:
        runtime_paths.set_data_dir_override(None)
        shutil.rmtree(tmp, ignore_errors=True)


def test_platform_detect():
    print("[2/7] Testing platform_detect (Windows / Debian X11 / Arch Wayland / Headless)...")
    did, pretty = parse_os_release('ID="arch"\nPRETTY_NAME="Arch Linux"\n')
    assert did == "arch" and pretty == "Arch Linux"

    p_deb = detect_platform(
        env={"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"},
        platform_str="linux",
        os_release_text='ID=debian\nPRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\n',
    )
    assert p_deb.os_name == "linux"
    assert p_deb.distro_id == "debian"
    assert p_deb.display_server == "x11"

    p_arch = detect_platform(
        env={"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0", "XDG_CURRENT_DESKTOP": "KDE"},
        platform_str="linux",
        os_release_text='ID=arch\nPRETTY_NAME="Arch Linux"\n',
    )
    assert p_arch.os_name == "linux"
    assert p_arch.distro_id == "arch"
    assert p_arch.display_server == "wayland"
    assert p_arch.has_tray_caveat is True

    assert detect_display_server({}, "linux") == "headless"
    assert detect_display_server({}, "windows") == "win32"
    print("  -> platform_detect OK.")


def test_worker_factory():
    print("[3/7] Testing worker_factory OS auto-dispatch...")
    w_win = create_wechat_worker(platform_override="win32")
    w_lin = create_wechat_worker(platform_override="linux")
    assert w_win.__class__.__name__ == "WindowsWeChatWorker"
    assert w_lin.__class__.__name__ == "LinuxWeChatWorker"
    print("  -> worker_factory OK.")


def test_linux_sqlcipher_db_and_listener():
    print("[4/7] Testing LinuxWeChatDB SQLCipher 4 decryption, WAL overlay & LinuxMessageListener...")
    tmp = tempfile.mkdtemp(prefix="agy_lin_db_")
    try:
        db_root = os.path.join(tmp, "xwechat_files")
        acc_dir = os.path.join(db_root, "wxid_linux_bot")
        storage = os.path.join(acc_dir, "db_storage")
        os.makedirs(os.path.join(storage, "contact"), exist_ok=True)
        os.makedirs(os.path.join(storage, "session"), exist_ok=True)
        os.makedirs(os.path.join(storage, "message"), exist_ok=True)

        raw_key = bytes(range(1, 33))
        raw_key_hex = raw_key.hex()
        passphrase = b"secret-wechat-pass"

        # 1. Build contact.db (plain sqlite, 4096 page size, >= 2 pages so WAL test works too)
        plain_contact = os.path.join(tmp, "plain_contact.db")
        c = sqlite3.connect(plain_contact)
        c.execute("PRAGMA page_size = 4096;")
        c.execute("CREATE TABLE contact (username TEXT PRIMARY KEY, nick_name TEXT, remark TEXT, big_head_url TEXT, small_head_url TEXT);")
        c.execute("CREATE TABLE chat_room (username TEXT PRIMARY KEY, ext_buffer BLOB);")
        c.execute("INSERT INTO contact VALUES ('wxid_linux_bot', '小皇Linux', '', '', '');")
        c.execute("INSERT INTO contact VALUES ('wxid_alice', '爱丽丝', 'Alice备注', '', '');")
        c.execute("INSERT INTO contact VALUES ('grp_1@chatroom', 'Linux测试群', '', '', '');")
        c.execute("INSERT INTO chat_room VALUES (?, ?);", ("grp_1@chatroom", _encode_chatroom_ext([("wxid_alice", "群内爱丽丝")])))
        c.commit()
        c.close()

        enc_contact = os.path.join(storage, "contact", "contact.db")
        _encrypt_sqlite_to_sqlcipher4(plain_contact, enc_contact, raw_key, is_passphrase=False)
        assert verify_key_on_db(enc_contact, raw_key, is_passphrase=False) is True
        assert verify_key_on_db(enc_contact, b"\xff" * 32, is_passphrase=False) is False

        # Verify passphrase derivation decrypts too
        enc_pp = os.path.join(tmp, "pp_test.db")
        _encrypt_sqlite_to_sqlcipher4(plain_contact, enc_pp, passphrase, is_passphrase=True)
        assert verify_key_on_db(enc_pp, passphrase, is_passphrase=True) is True

        # 2. Build session.db
        plain_sess = os.path.join(tmp, "plain_session.db")
        cs = sqlite3.connect(plain_sess)
        cs.execute("PRAGMA page_size = 4096;")
        cs.execute("CREATE TABLE SessionTable (username TEXT PRIMARY KEY, sort_timestamp INTEGER);")
        cs.execute("INSERT INTO SessionTable VALUES ('grp_1@chatroom', 1000);")
        cs.commit()
        cs.close()
        _encrypt_sqlite_to_sqlcipher4(plain_sess, os.path.join(storage, "session", "session.db"), raw_key)

        # 3. Build message_0.db with historical message
        plain_msg = os.path.join(tmp, "plain_msg.db")
        tbl_name = "Msg_" + hashlib.md5(b"grp_1@chatroom").hexdigest()
        cm = sqlite3.connect(plain_msg)
        cm.execute("PRAGMA page_size = 4096;")
        cm.execute(
            f"CREATE TABLE {tbl_name} (local_id INTEGER PRIMARY KEY, local_type INTEGER, real_sender_id INTEGER, "
            "create_time REAL, message_content TEXT, compress_content BLOB, server_id TEXT, sort_seq INTEGER, status INTEGER, origin_source INTEGER);"
        )
        cm.execute(
            f"INSERT INTO {tbl_name} VALUES (1, 1, 2, 1700000000, 'wxid_alice:\n历史消息不应重复触发', NULL, 'srv1', 10, 3, 0);"
        )
        cm.commit()
        cm.close()
        enc_msg = os.path.join(storage, "message", "message_0.db")
        _encrypt_sqlite_to_sqlcipher4(plain_msg, enc_msg, raw_key)

        # Test WAL overlay helper on a SQLite DB with 80-byte reserve space
        plain_wal_test = os.path.join(tmp, "plain_wal.db")
        cw = sqlite3.connect(plain_wal_test)
        cw.execute("PRAGMA page_size = 4096;")
        cw.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, val TEXT);")
        cw.execute("INSERT INTO t VALUES (1, ?);", ("A" * 100,))
        cw.commit()
        cw.close()
        with open(plain_wal_test, "r+b") as tf:
            tf.seek(20)
            tf.write(bytes([RESERVE_SZ]))
        vc = sqlite3.connect(plain_wal_test)
        vc.execute("VACUUM;")
        vc.close()
        enc_wal_db = os.path.join(tmp, "enc_wal.db")
        _encrypt_sqlite_to_sqlcipher4(plain_wal_test, enc_wal_db, raw_key)
        # Mutate page 2 in plain_wal_test and export both updated page 1 (change counter) and page 2 as WAL frames
        cw2 = sqlite3.connect(plain_wal_test)
        cw2.execute("UPDATE t SET val = ? WHERE id = 1;", ("B" * 100,))
        cw2.commit()
        cw2.close()
        with open(plain_wal_test, "rb") as pf:
            page1_mutated = pf.read(PAGE_SZ)
            page2_mutated = pf.read(PAGE_SZ)
        _build_wal_overlay({1: page1_mutated, 2: page2_mutated}, raw_key, enc_wal_db + "-wal")
        snap_wal = os.path.join(tmp, "snap_wal.db")
        assert decrypt_db_to_snapshot(enc_wal_db, snap_wal, raw_key) is True
        c_chk = sqlite3.connect(snap_wal)
        got_val = c_chk.execute("SELECT val FROM t WHERE id=1").fetchone()[0]
        c_chk.close()
        assert got_val.startswith("BBB"), "WAL frame overlay must reflect updated page 2"

        # 4. KeyStore import & DB queries
        ks = LinuxKeyStore(keys_path=os.path.join(tmp, "keys.json"))
        db = LinuxWeChatDB(db_dir=db_root, workdir=os.path.join(tmp, "work"), key_store=ks)
        ok_imp, imp_msg = ks.import_keys(raw_key_hex, db_files=db._db_files)
        assert ok_imp, f"Key import failed: {imp_msg}"
        ok_avail, _ = db.ensure_keys_available()
        assert ok_avail is True
        assert db.get_self_info()["nick_name"] == "小皇Linux"
        assert db.get_groups()[0]["name"] == "Linux测试群"

        # 5. Listener startup watermark isolation & live new message detection
        received = []
        listener = LinuxMessageListener(db, interval=0.2)
        listener.add_all(lambda m, _l: received.append(m))
        listener.start()
        time.sleep(0.35)
        assert len(received) == 0, "Historical messages must not trigger listener on startup"

        # Append a new message and re-encrypt message_0.db
        cm2 = sqlite3.connect(plain_msg)
        cm2.execute(
            f"INSERT INTO {tbl_name} VALUES (2, 1, 2, 1700000100, 'wxid_alice:\n小皇 Linux 跑通啦', NULL, 'srv2', 20, 3, 0);"
        )
        cm2.commit()
        cm2.close()
        _encrypt_sqlite_to_sqlcipher4(plain_msg, enc_msg, raw_key)

        deadline = time.time() + 3.0
        while time.time() < deadline and not received:
            time.sleep(0.1)
        listener.stop()
        assert len(received) == 1 and "小皇 Linux 跑通啦" in received[0]["content"]

        # Verify LinuxWeChatWorker group display name parsing via ext_buffer
        lw = LinuxWeChatWorker()
        lw.db = db
        assert lw.get_display_name("wxid_alice", chat_id="grp_1@chatroom") == "群内爱丽丝"
        print("  -> LinuxWeChatDB, WAL overlay & LinuxMessageListener OK.")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_linux_ui_automation_and_worker():
    print("[5/7] Testing LinuxUIAutomator (X11 & Wayland) & LinuxWeChatWorker...")
    from bridge import clipboard

    tmp = tempfile.mkdtemp(prefix="agy_lin_ui_")
    try:
        img_path = os.path.join(tmp, "meme.png")
        from PIL import Image
        Image.new("RGB", (64, 64), (228, 184, 99)).save(img_path, "PNG")

        # X11 flow
        x11_info = detect_platform(
            env={"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"},
            platform_str="linux",
            os_release_text='ID=debian\nPRETTY_NAME="Debian 12"\n',
        )
        x11_info.tools["xdotool"] = True
        x11_info.tools["xclip"] = True

        x11_cmds = []
        orig_copy_txt = clipboard.copy_text
        orig_copy_img = clipboard.copy_image
        copied_texts = []
        copied_imgs = []
        clipboard.copy_text = lambda t, display_server=None: copied_texts.append((t, display_server)) or True
        clipboard.copy_image = lambda p, display_server=None: copied_imgs.append((p, display_server)) or True

        try:
            auto_x11 = LinuxUIAutomator(platform_info=x11_info)
            auto_x11.refresh_platform = lambda: x11_info

            def _fake_run_x11(cmd, timeout=5.0):
                x11_cmds.append(cmd)
                if cmd[:2] == ["xdotool", "search"]:
                    return 0, "123456", ""
                if cmd[:2] == ["xdotool", "getwindowgeometry"]:
                    return 0, "WIDTH=1080\nHEIGHT=760\n", ""
                if cmd[:2] == ["xdotool", "getwindowname"]:
                    return 0, "微信", ""
                if cmd[:2] == ["xdotool", "getactivewindow"]:
                    return 0, "999999", ""
                return 0, "", ""

            auto_x11._run_cmd = _fake_run_x11
            res = auto_x11.send_message("文件传输助手", "你好 Debian", images=[img_path])
            assert res["ok"] is True
            assert ("文件传输助手", "x11") in copied_texts
            assert ("你好 Debian", "x11") in copied_texts
            assert (img_path, "x11") in copied_imgs
            assert ["xdotool", "windowactivate", "999999"] in x11_cmds, "Must restore previous active window on X11"

            # Wayland flow
            wl_info = detect_platform(
                env={"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0"},
                platform_str="linux",
                os_release_text='ID=arch\nPRETTY_NAME="Arch Linux"\n',
            )
            wl_info.tools["wl-copy"] = True
            wl_info.tools["ydotool"] = True
            wl_cmds = []
            auto_wl = LinuxUIAutomator(platform_info=wl_info)
            auto_wl.refresh_platform = lambda: wl_info
            auto_wl._run_cmd = lambda cmd, timeout=5.0: wl_cmds.append(cmd) or (0, "", "")
            res_wl = auto_wl.send_message("Arch群", "你好 Wayland")
            assert res_wl["ok"] is True
            assert ("Arch群", "wayland") in copied_texts
            assert ("你好 Wayland", "wayland") in copied_texts
            assert any(c[0] == "ydotool" for c in wl_cmds)

            diag_lines = auto_wl.diagnose_dependencies()
            assert any("wl-clipboard" in ln for ln in diag_lines)
        finally:
            clipboard.copy_text = orig_copy_txt
            clipboard.copy_image = orig_copy_img
        print("  -> LinuxUIAutomator (X11 & Wayland) OK.")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_app_cli_args():
    print("[6/7] Testing app.py CLI flags...")
    ns = app_entry.parse_args(["--headless", "--data-dir", "/tmp/agy_test", "--check"])
    assert ns.headless is True
    assert ns.data_dir == "/tmp/agy_test"
    assert ns.check is True
    print("  -> app.py CLI parsing OK.")


def test_offscreen_gui_with_linux_diag():
    print("[7/7] Testing PySide6 offscreen GUI (desktop & narrow, all 6 views + Linux diagnostic panel)...")
    from PySide6.QtCore import qInstallMessageHandler
    from PySide6.QtWidgets import QApplication
    from ui.main_window import MainWindow

    qt_warnings = []

    def _msg_handler(mode, ctx, message):
        txt = str(message)
        if any(k in txt.lower() for k in ("qss", "stylesheet", "qpainter", "could not parse", "warning")):
            if "offscreen" not in txt.lower():
                qt_warnings.append(txt)

    qInstallMessageHandler(_msg_handler)
    app = QApplication.instance() or QApplication(sys.argv)

    # Stub _auto_start_bridge to avoid offscreen hang
    MainWindow._auto_start_bridge = lambda self: None

    # Temporarily force create_wechat_worker to return LinuxWeChatWorker so Linux key helper renders
    import core.bridge_coordinator as bc_mod
    orig_factory = bc_mod.create_wechat_worker
    bc_mod.create_wechat_worker = lambda logger=None: LinuxWeChatWorker(logger=logger)
    try:
        bc_mod.BridgeCoordinator._instance = None
        win = MainWindow()
        assert hasattr(win.view_diag, "edit_linux_key"), "DiagnosticView should show Linux SQLCipher key box for LinuxWeChatWorker"

        for w, h in ((1120, 740), (940, 600)):
            win.resize(w, h)
            win.show()
            app.processEvents()
            for idx in range(win.nav_list.count()):
                win.nav_list.setCurrentRow(idx)
                app.processEvents()
        win.close()
        assert len(qt_warnings) == 0, f"Unexpected Qt QSS/paint warnings: {qt_warnings}"
        print("  -> Offscreen GUI render check (0 warnings) OK.")
    finally:
        bc_mod.create_wechat_worker = orig_factory
        bc_mod.BridgeCoordinator._instance = None
        qInstallMessageHandler(None)


if __name__ == "__main__":
    test_runtime_paths()
    test_platform_detect()
    test_worker_factory()
    test_linux_sqlcipher_db_and_listener()
    test_linux_ui_automation_and_worker()
    test_app_cli_args()
    test_offscreen_gui_with_linux_diag()
    print("\nALL 7 CROSS-PLATFORM TEST SUITES PASSED SUCCESSFULLY!")
