#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WeChat Worker Factory
Automatically selects the platform-native worker implementation
(WindowsWeChatWorker on Windows, LinuxWeChatWorker on Linux).
"""

import sys
from typing import Callable, Optional
from bridge.base_worker import BaseWeChatWorker


def create_wechat_worker(
    logger: Optional[Callable[[str], None]] = None,
    platform_override: Optional[str] = None,
) -> BaseWeChatWorker:
    """Instantiate the appropriate WeChat worker for the current (or overridden) platform."""
    plat = (platform_override or sys.platform).lower()
    if plat.startswith("win"):
        from bridge.windows.wechat_worker import WindowsWeChatWorker
        return WindowsWeChatWorker(logger=logger)
    if plat.startswith("linux"):
        from bridge.linux.wechat_worker import LinuxWeChatWorker
        return LinuxWeChatWorker(logger=logger)
    raise RuntimeError(f"Unsupported platform for WeChatWorker: {plat}")
