#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WeChat Worker Compatibility Facade
Re-exports BaseWeChatWorker, create_wechat_worker, and platform-resolved WeChatWorker.
"""

import sys
from bridge.base_worker import BaseWeChatWorker
from bridge.worker_factory import create_wechat_worker

if sys.platform.startswith("win"):
    from bridge.windows.wechat_worker import WindowsWeChatWorker as WeChatWorker
elif sys.platform.startswith("linux"):
    from bridge.linux.wechat_worker import LinuxWeChatWorker as WeChatWorker
else:
    WeChatWorker = BaseWeChatWorker

__all__ = ["BaseWeChatWorker", "WeChatWorker", "create_wechat_worker"]
