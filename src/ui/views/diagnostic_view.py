#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Diagnostic View
Tools for debugging: testing real WeChat message sending, AGY CLI calls,
meme keyword matching and image preview, and WeChat environment self-check.
"""

import os
import threading
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QTextEdit, QMessageBox
)
from PySide6.QtGui import QPixmap
from PySide6.QtCore import Qt, Signal

from ui.effects import GlassPanel
from core.platform_detect import detect_platform


class DiagnosticView(QWidget):
    test_finished = Signal(dict)
    key_extract_finished = Signal(bool, str)

    def __init__(self, coordinator, parent=None):
        super().__init__(parent)
        self.coordinator = coordinator
        self.wechat_worker = coordinator.wechat_worker
        self.agy_driver = coordinator.agy_driver
        self.meme_mgr = coordinator.meme_mgr
        self.platform_info = detect_platform()
        self._init_ui()
        self.test_finished.connect(self._on_test_finished)
        self.key_extract_finished.connect(self._on_key_extract_finished)

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(18)

        # Header
        header_layout = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(4)

        eyebrow = QLabel("DIAGNOSTICS")
        eyebrow.setProperty("class", "eyebrow_label")
        title_box.addWidget(eyebrow)

        title = QLabel("系统诊断与自检测试")
        title.setProperty("class", "view_title")
        subtitle = QLabel("测试微信打字贴图、单独调用 Antigravity CLI、测试表情包匹配与环境自检")
        subtitle.setProperty("class", "hint_text")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header_layout.addLayout(title_box)
        layout.addLayout(header_layout)

        # Grid of Glass Panels
        content_layout = QHBoxLayout()
        content_layout.setSpacing(18)

        # Left Column: WeChat & Meme tests
        left_col = QVBoxLayout()
        left_col.setSpacing(16)

        # 1. Environment Self-Check
        chk_card = GlassPanel(variant="card")
        chk_layout = QVBoxLayout(chk_card)
        chk_layout.setContentsMargins(22, 18, 22, 18)
        chk_layout.setSpacing(10)
        chk_title = QLabel("微信底座自检")
        chk_title.setProperty("class", "section_title")
        chk_layout.addWidget(chk_title)

        self.lbl_chk_result = QLabel("点击下方按钮开始检测微信客户端与 SQLite 数据库...")
        self.lbl_chk_result.setStyleSheet("color: #7c9cc4; font-size: 12.5px;")
        self.lbl_chk_result.setWordWrap(True)
        chk_layout.addWidget(self.lbl_chk_result)

        btn_run_chk = QPushButton("运行环境自检")
        btn_run_chk.clicked.connect(self._run_env_check)
        chk_layout.addWidget(btn_run_chk)

        # Linux-only SQLCipher key helper (secondary buttons only; single primary CTA stays on AGY card)
        if hasattr(self.wechat_worker, "import_sqlcipher_keys"):
            key_row = QHBoxLayout()
            key_row.setSpacing(8)
            self.edit_linux_key = QLineEdit()
            self.edit_linux_key.setPlaceholderText("粘贴 Linux SQLCipher 密钥 (64/96位hex 或 JSON)...")
            btn_import_key = QPushButton("导入密钥")
            btn_import_key.clicked.connect(self._import_linux_key)
            self.btn_extract_key = QPushButton("自动提取密钥")
            self.btn_extract_key.clicked.connect(self._extract_linux_key)
            key_row.addWidget(self.edit_linux_key, stretch=1)
            key_row.addWidget(btn_import_key)
            key_row.addWidget(self.btn_extract_key)
            chk_layout.addLayout(key_row)

        left_col.addWidget(chk_card)

        # 2. Test Real Send Card
        send_card = GlassPanel(variant="card")
        s_layout = QVBoxLayout(send_card)
        s_layout.setContentsMargins(22, 18, 22, 18)
        s_layout.setSpacing(10)
        if self.platform_info.os_name == "linux":
            proto = self.platform_info.display_server.upper()
            s_title_text = f"测试真实发送 (Linux {proto})"
        else:
            s_title_text = "测试真实发送 (Windows UIA)"
        s_title = QLabel(s_title_text)
        s_title.setProperty("class", "section_title")
        s_layout.addWidget(s_title)

        self.edit_send_target = QLineEdit()
        self.edit_send_target.setPlaceholderText("聊天对象 (如: 文件传输助手 / 朋友昵称)")
        self.edit_send_target.setText("文件传输助手")
        s_layout.addWidget(self.edit_send_target)

        self.edit_send_content = QLineEdit()
        self.edit_send_content.setPlaceholderText("发送内容 (如: 这是一条 Antigravity 诊断测试)")
        self.edit_send_content.setText("这是一条 Antigravity 微信桥接测试消息")
        s_layout.addWidget(self.edit_send_content)

        btn_send_now = QPushButton("发送测试消息 (真实打字)")
        btn_send_now.clicked.connect(self._test_send_wechat)
        s_layout.addWidget(btn_send_now)
        left_col.addWidget(send_card)

        # 3. Test Meme Matching
        meme_card = GlassPanel(variant="card")
        m_layout = QVBoxLayout(meme_card)
        m_layout.setContentsMargins(22, 18, 22, 18)
        m_layout.setSpacing(10)
        m_title = QLabel("表情包关键词测试")
        m_title.setProperty("class", "section_title")
        m_layout.addWidget(m_title)

        m_input_row = QHBoxLayout()
        m_input_row.setSpacing(8)
        self.edit_meme_query = QLineEdit()
        self.edit_meme_query.setPlaceholderText("输入表情描述 (如: 开心 / 傲娇 / 问号)")
        btn_test_meme = QPushButton("匹配表情")
        btn_test_meme.clicked.connect(self._test_meme)
        m_input_row.addWidget(self.edit_meme_query)
        m_input_row.addWidget(btn_test_meme)
        m_layout.addLayout(m_input_row)

        self.lbl_meme_info = QLabel("未测试")
        self.lbl_meme_info.setProperty("class", "hint_text")
        m_layout.addWidget(self.lbl_meme_info)

        self.lbl_meme_preview = QLabel()
        self.lbl_meme_preview.setFixedSize(80, 80)
        self.lbl_meme_preview.setStyleSheet(
            "border: 1px dashed rgba(255, 255, 255, 0.22); border-radius: 14px;"
            "background-color: rgba(255, 255, 255, 0.04);"
        )
        self.lbl_meme_preview.setAlignment(Qt.AlignCenter)
        m_layout.addWidget(self.lbl_meme_preview)

        self.lbl_meme_emotions = QLabel()
        self.lbl_meme_emotions.setProperty("class", "hint_text")
        self.lbl_meme_emotions.setWordWrap(True)
        self.lbl_meme_emotions.setStyleSheet("color: #7c9cc4; font-size: 11.5px; margin-top: 4px;")
        m_layout.addWidget(self.lbl_meme_emotions)
        self._refresh_emotions_display()

        left_col.addWidget(meme_card)
        content_layout.addLayout(left_col, stretch=1)

        # Right Column: AGY CLI Execution Test (Single Champagne CTA)
        right_col = QVBoxLayout()
        agy_card = GlassPanel(variant="card")
        a_layout = QVBoxLayout(agy_card)
        a_layout.setContentsMargins(24, 20, 24, 20)
        a_layout.setSpacing(12)

        a_title = QLabel("Antigravity (AGY) 独立执行测试")
        a_title.setProperty("class", "section_title")
        a_layout.addWidget(a_title)

        self.edit_agy_prompt = QTextEdit()
        self.edit_agy_prompt.setPlaceholderText("输入直接送入 agy 的 Prompt...")
        self.edit_agy_prompt.setPlainText("你好！请以极简一句话做个自我介绍。")
        self.edit_agy_prompt.setFixedHeight(88)
        a_layout.addWidget(self.edit_agy_prompt)

        btn_run_agy = QPushButton("运行 AGY 测试")
        btn_run_agy.setProperty("class", "btn_primary")
        btn_run_agy.clicked.connect(self._test_agy_cli)
        a_layout.addWidget(btn_run_agy)

        lbl_out = QLabel("输出响应结果")
        lbl_out.setProperty("class", "hint_text")
        a_layout.addWidget(lbl_out)

        self.txt_agy_output = QTextEdit()
        self.txt_agy_output.setReadOnly(True)
        self.txt_agy_output.setStyleSheet(
            "background-color: rgba(6, 10, 19, 0.78);"
            "border: 1px solid rgba(255, 255, 255, 0.12);"
            "border-radius: 16px;"
            "font-family: 'JetBrains Mono', 'Consolas', monospace;"
            "font-size: 12.5px; color: #dbeafe; padding: 12px;"
        )
        a_layout.addWidget(self.txt_agy_output, stretch=1)

        right_col.addWidget(agy_card)
        content_layout.addLayout(right_col, stretch=1)

        layout.addLayout(content_layout)

    def _run_env_check(self):
        lines = []
        if hasattr(self.wechat_worker, "diagnose_environment"):
            lines.extend(self.wechat_worker.diagnose_environment())
        else:
            ok, msg = self.wechat_worker.connect()
            if ok:
                lines.append(f"✔ 微信 SQLite 数据库: 连接成功 (wxid: {self.wechat_worker.my_wxid})")
                if self.wechat_worker.my_nickname:
                    lines.append(f"✔ 登录账号昵称: {self.wechat_worker.my_nickname}")
            else:
                lines.append(f"✘ 微信数据库连接失败: {msg}")

        agy_ok, agy_msg = self.agy_driver.test_cli()
        if agy_ok:
            lines.append(f"✔ {agy_msg}")
        else:
            lines.append(f"✘ {agy_msg}")

        self.lbl_chk_result.setText("\n".join(lines))

    def _import_linux_key(self):
        if not hasattr(self.wechat_worker, "import_sqlcipher_keys"):
            return
        raw = self.edit_linux_key.text().strip()
        ok, msg = self.wechat_worker.import_sqlcipher_keys(raw)
        if ok:
            self.edit_linux_key.clear()
            QMessageBox.information(self, "导入成功", msg)
            self._run_env_check()
        else:
            QMessageBox.warning(self, "导入失败", msg)

    def _extract_linux_key(self):
        if not hasattr(self.wechat_worker, "extract_sqlcipher_keys"):
            return
        self.btn_extract_key.setEnabled(False)
        self.lbl_chk_result.setText("正在扫描 Linux 微信进程或调用 pkexec 提取 SQLCipher 密钥，请稍候...")

        def _worker():
            ok, msg = self.wechat_worker.extract_sqlcipher_keys(allow_pkexec=True)
            self.key_extract_finished.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_key_extract_finished(self, ok: bool, msg: str):
        if hasattr(self, "btn_extract_key"):
            self.btn_extract_key.setEnabled(True)
        if ok:
            QMessageBox.information(self, "提取成功", msg)
            self._run_env_check()
        else:
            QMessageBox.warning(self, "提取未成功", msg)
            self._run_env_check()

    def _test_send_wechat(self):
        target = self.edit_send_target.text().strip()
        content = self.edit_send_content.text().strip()
        if not target or not content:
            QMessageBox.warning(self, "提示", "请填写目标聊天对象与发送内容！")
            return

        res = self.wechat_worker.send_message(target, content)
        if res.get("ok"):
            QMessageBox.information(self, "成功", f"测试消息已成功发送至 [{target}]！")
        else:
            QMessageBox.critical(self, "失败", f"发送失败: {res.get('error')}")

    def _refresh_emotions_display(self):
        if self.meme_mgr:
            emotions = self.meme_mgr.get_available_emotions()
            if emotions:
                self.lbl_meme_emotions.setText(f"库内已识别情绪 ({len(emotions)}个):\n" + "、".join(emotions))
            else:
                self.lbl_meme_emotions.setText("当前表情包目录未发现有效图片")

    def _test_meme(self):
        q = self.edit_meme_query.text().strip()
        if not q:
            return
        self.meme_mgr.reload()
        self._refresh_emotions_display()
        path = self.meme_mgr.match_meme(q)
        if path and os.path.exists(path):
            self.lbl_meme_info.setText(f"匹配成功: {os.path.basename(path)}")
            pix = QPixmap(path)
            if not pix.isNull():
                self.lbl_meme_preview.setPixmap(
                    pix.scaled(80, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                )
        else:
            self.lbl_meme_info.setText("未在表情目录找到相匹配的表情包图片")
            self.lbl_meme_preview.clear()
            self.lbl_meme_preview.setText("无图片")

    def _test_agy_cli(self):
        prompt = self.edit_agy_prompt.toPlainText().strip()
        if not prompt:
            return

        self.txt_agy_output.setPlainText("正在调用 Antigravity CLI，请稍候...")

        def _worker():
            cfg = self.coordinator.config_mgr
            res = self.agy_driver.execute_prompt(
                prompt=prompt,
                model=cfg.get("agy", "model") or None,
                effort=cfg.get("agy", "effort") or None,
                skip_permissions=cfg.get("agy", "skip_permissions", True),
                extra_args=cfg.get("agy", "extra_args") or None,
            )
            self.test_finished.emit(res)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_test_finished(self, res: dict):
        if res.get("success"):
            self.txt_agy_output.setPlainText(
                f"【调用成功 - 耗时 {res.get('duration', 0):.2f}s】\n"
                f"Conversation ID: {res.get('conversation_id')}\n\n"
                f"{res.get('response')}"
            )
        else:
            self.txt_agy_output.setPlainText(
                f"【调用失败 - 耗时 {res.get('duration', 0):.2f}s】\n"
                f"错误信息:\n{res.get('error')}"
            )
