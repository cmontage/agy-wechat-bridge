#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Antigravity WeChat Bridge - Application Entry Point
Starts the PySide6 desktop application (with optional system tray) or `--headless` daemon,
and supports `--data-dir`, `--check`, and `--extract-linux-keys`.
"""

import argparse
import os
import signal
import sys
import threading
import traceback
from typing import List, Optional

# Ensure src/ is in sys.path before importing local packages
SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from core import runtime_paths

# Reconfigure stdout/stderr to UTF-8 on Windows
if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_POSIX_LOCK_FD = None
_WIN_MUTEX_HANDLE = None


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="agy-wechat-bridge",
        description="Antigravity WeChat Bridge (Windows / Linux)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run bridge service without GUI (suitable for systemd / SSH).",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Override writable data directory for config/data/memes/GEMINI.md/logs.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Run non-interactive environment diagnostic check and exit.",
    )
    parser.add_argument(
        "--extract-linux-keys",
        default=None,
        help="Internal helper (Linux): extract SQLCipher keys from WeChat process to target JSON path.",
    )
    return parser.parse_args(argv)


def acquire_single_instance_lock() -> bool:
    """Prevent duplicate running instances on both Windows and POSIX."""
    global _POSIX_LOCK_FD, _WIN_MUTEX_HANDLE
    if sys.platform == "win32":
        try:
            import win32event
            import win32api
            import winerror

            _WIN_MUTEX_HANDLE = win32event.CreateMutex(
                None, False, "Global\\AntigravityWeChatBridge_Instance_Mutex"
            )
            if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
                return False
        except Exception:
            pass
        return True

    try:
        import fcntl

        lock_path = runtime_paths.get_lockfile_path()
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        fd = open(lock_path, "a+", encoding="utf-8")
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fd.seek(0)
        fd.truncate()
        fd.write(str(os.getpid()))
        fd.flush()
        _POSIX_LOCK_FD = fd
        return True
    except BlockingIOError:
        return False
    except Exception:
        return True


def excepthook(exc_type, exc_value, exc_tb):
    """Global uncaught exception handler."""
    err_msg = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    print(f"[FATAL UNCAUGHT EXCEPTION]\n{err_msg}", file=sys.stderr)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        if QApplication.instance() is not None:
            QMessageBox.critical(None, "程序发生未捕获异常", f"详细信息:\n{err_msg[:400]}")
    except Exception:
        pass


def run_check() -> int:
    """Print platform, WeChat backend, and AGY CLI diagnostics, then exit."""
    from core.platform_detect import detect_platform
    from core.config_manager import ConfigManager
    from core.agy_driver import AgyDriver
    from bridge.worker_factory import create_wechat_worker

    pinfo = detect_platform()
    cfg = ConfigManager()
    worker = create_wechat_worker(logger=lambda m: print(f"[Check] {m}"))
    agy = AgyDriver(
        cli_path=cfg.get("agy", "cli_path", "agy"),
        timeout=cfg.get("agy", "timeout_seconds", 90),
    )

    lines = [
        "=== Antigravity WeChat Bridge Environment Check ===",
        f"OS: {pinfo.os_name} ({pinfo.distro_pretty}) | Display: {pinfo.display_server}",
        f"Data Dir: {runtime_paths.get_data_dir()}",
        f"App Dir:  {runtime_paths.get_app_dir()}",
    ]
    lines.extend(worker.diagnose_environment())
    agy_ok, agy_msg = agy.test_cli()
    lines.append(f"{'✔' if agy_ok else '✘'} {agy_msg}")

    report_text = "\n".join(lines) + "\n"
    print(report_text, end="", flush=True)
    try:
        report_path = os.path.join(runtime_paths.get_data_dir(), "last_check_report.txt")
        with open(report_path, "w", encoding="utf-8") as rf:
            rf.write(report_text)
    except Exception:
        pass
    return 0 if (worker.is_connected and agy_ok) else 1


def run_headless() -> int:
    """Run the bridge service without Qt GUI until SIGINT/SIGTERM."""
    from core.bridge_coordinator import BridgeCoordinator

    print("=" * 60)
    print("   Antigravity WeChat Bridge (Headless Daemon Mode)")
    print("=" * 60, flush=True)

    coord = BridgeCoordinator()
    ok, msg = coord.start_bridge()
    if not ok:
        print(f"[Headless] 启动桥接失败: {msg}", file=sys.stderr, flush=True)
        return 1

    stop_evt = threading.Event()

    def _on_signal(signum, _frame):
        print(f"\n[Headless] 收到退出信号 ({signum})，正在停止桥接...", flush=True)
        stop_evt.set()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except Exception:
                pass

    try:
        while not stop_evt.wait(timeout=1.0):
            pass
    finally:
        coord.stop_bridge()
    return 0


def main(argv: Optional[List[str]] = None):
    args = parse_args(argv)
    if args.data_dir:
        runtime_paths.set_data_dir_override(args.data_dir)

    if args.extract_linux_keys:
        if not sys.platform.startswith("linux"):
            print("Linux key extraction is only supported on Linux.", file=sys.stderr)
            sys.exit(2)
        from bridge.linux.sqlcipher_db import run_privileged_key_extract_cli
        sys.exit(run_privileged_key_extract_cli(args.extract_linux_keys))

    runtime_paths.ensure_default_assets()
    data_dir = runtime_paths.get_data_dir()
    try:
        os.chdir(data_dir)
    except Exception:
        pass

    if args.check:
        sys.exit(run_check())

    if not acquire_single_instance_lock():
        print("[提示] 检测到桥接控制台已在运行中，请勿重复运行多个实例！", flush=True)
        sys.exit(0)

    if args.headless:
        sys.exit(run_headless())

    sys.excepthook = excepthook

    print("=" * 60)
    print("       Antigravity WeChat Bridge (微信桥接控制台)")
    print("=" * 60)
    print(f"[系统状态] 数据目录: {data_dir}")
    print("[系统状态] 正在加载微信桥接图形界面与后台服务...")
    print("[控制台日志] 本窗口将实时输出微信消息收发、AI 推理与底层诊断信息")
    print("-" * 60, flush=True)

    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    from ui.main_window import MainWindow

    try:
        from PySide6.QtCore import __version_info__
        if __version_info__[0] < 6:
            if hasattr(Qt, "AA_EnableHighDpiScaling"):
                QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
            if hasattr(Qt, "AA_UseHighDpiPixmaps"):
                QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    except Exception:
        pass

    app = QApplication(sys.argv)
    app.setApplicationName("Antigravity WeChat Bridge")
    app.setOrganizationName("Antigravity")

    window = MainWindow()
    app.setQuitOnLastWindowClosed(not getattr(window, "_tray_available", False))
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
