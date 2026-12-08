#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dashboard View
Controls bridge start/stop, master switches, optical stat tiles,
and a live streaming log terminal styled with Night Optical Glassmorphism.
"""

from typing import Dict, Any
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QCheckBox, QPlainTextEdit, QLineEdit
)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextCursor

from ui.effects import PulsingStatusDot, GlassPanel


class DashboardView(QWidget):
    start_bridge_requested = Signal()
    stop_bridge_requested = Signal()
    config_changed = Signal(str, str, object)
    log_received = Signal(str)
    status_received = Signal(dict)

    def __init__(self, coordinator, parent=None):
        super().__init__(parent)
        self.coordinator = coordinator
        self.config_mgr = coordinator.config_mgr
        self._init_ui()

        self.log_received.connect(self._append_log)
        self.status_received.connect(self._update_status)

        self.coordinator.add_log_callback(self.log_received.emit)
        self.coordinator.add_status_callback(self.status_received.emit)

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(18)

        # 1. Header Title & Primary Champagne CTA
        header_layout = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(4)

        eyebrow = QLabel("CONTROL CENTER")
        eyebrow.setProperty("class", "eyebrow_label")
        title_box.addWidget(eyebrow)

        title_row = QHBoxLayout()
        title_row.setSpacing(10)

        title = QLabel("运行仪表盘")
        title.setProperty("class", "view_title")
        self.status_dot = PulsingStatusDot("#33517a", is_pulsing=False)

        title_row.addWidget(title)
        title_row.addWidget(self.status_dot)
        title_row.addStretch()
        title_box.addLayout(title_row)

        subtitle = QLabel("监控微信桥接状态、启停控制与实时系统日志")
        subtitle.setProperty("class", "hint_text")
        title_box.addWidget(subtitle)
        header_layout.addLayout(title_box)

        header_layout.addStretch()

        self.btn_toggle_bridge = QPushButton("启动桥接服务")
        self.btn_toggle_bridge.setProperty("class", "btn_success")
        self.btn_toggle_bridge.setMinimumWidth(156)
        self.btn_toggle_bridge.clicked.connect(self._on_toggle_bridge)
        header_layout.addWidget(self.btn_toggle_bridge)

        layout.addLayout(header_layout)

        # 2. Control Switches Glass Panel
        ctrl_card = GlassPanel(variant="card")
        ctrl_layout = QHBoxLayout(ctrl_card)
        ctrl_layout.setContentsMargins(24, 16, 24, 16)
        ctrl_layout.setSpacing(24)

        self.cb_master_switch = QCheckBox("启用总开关 (接收入站消息并响应)")
        self.cb_master_switch.setChecked(self.config_mgr.get("general", "enabled", False))
        self.cb_master_switch.toggled.connect(
            lambda v: self.config_changed.emit("general", "enabled", v)
        )
        ctrl_layout.addWidget(self.cb_master_switch)

        self.cb_dry_run = QCheckBox("试运行模式 (仅在日志显示回复，不向微信窗口发击键)")
        self.cb_dry_run.setChecked(self.config_mgr.get("general", "dry_run", True))
        self.cb_dry_run.toggled.connect(
            lambda v: self.config_changed.emit("general", "dry_run", v)
        )
        ctrl_layout.addWidget(self.cb_dry_run)

        ctrl_layout.addStretch()
        layout.addWidget(ctrl_card)

        # 3. Stat Tiles (Minimal Optical Tiles: white 5% fill, 16px radius)
        stats_layout = QHBoxLayout()
        stats_layout.setSpacing(16)

        self.card_wechat = self._create_stat_card("WECHAT LINK", "未连接", "等待微信客户端握手")
        self.card_received = self._create_stat_card("INBOUND", "0", "累计入站监听消息")
        self.card_replied = self._create_stat_card("REPLIED", "0", "已触发模型/标签回复")
        self.card_ignored = self._create_stat_card("FILTERED", "0", "规则拦截或静默跳过")

        stats_layout.addWidget(self.card_wechat)
        stats_layout.addWidget(self.card_received)
        stats_layout.addWidget(self.card_replied)
        stats_layout.addWidget(self.card_ignored)
        layout.addLayout(stats_layout)

        # 4. Live Terminal Glass Panel
        term_card = GlassPanel(variant="card")
        term_layout = QVBoxLayout(term_card)
        term_layout.setContentsMargins(24, 20, 24, 20)
        term_layout.setSpacing(12)

        term_header = QHBoxLayout()
        term_header.setSpacing(12)
        term_title = QLabel("实时运行日志")
        term_title.setProperty("class", "section_title")
        term_header.addWidget(term_title)

        term_header.addStretch()

        self.log_filter_edit = QLineEdit()
        self.log_filter_edit.setPlaceholderText("过滤日志关键词...")
        self.log_filter_edit.setFixedWidth(180)
        self.log_filter_edit.textChanged.connect(self._filter_logs)
        term_header.addWidget(self.log_filter_edit)

        self.cb_autoscroll = QCheckBox("自动滚屏")
        self.cb_autoscroll.setChecked(True)
        term_header.addWidget(self.cb_autoscroll)

        btn_clear_log = QPushButton("清空日志")
        btn_clear_log.setFixedWidth(96)
        btn_clear_log.clicked.connect(self._clear_logs)
        term_header.addWidget(btn_clear_log)

        term_layout.addLayout(term_header)

        self.log_text_edit = QPlainTextEdit()
        self.log_text_edit.setReadOnly(True)
        self.log_text_edit.setStyleSheet(
            "background-color: rgba(6, 10, 19, 0.78);"
            "border: 1px solid rgba(255, 255, 255, 0.12);"
            "border-radius: 16px;"
            "font-family: 'JetBrains Mono', 'Consolas', monospace;"
            "font-size: 12.5px; color: #dbeafe; padding: 12px;"
        )
        term_layout.addWidget(self.log_text_edit)

        layout.addWidget(term_card, stretch=1)

        self.all_log_lines = []

    def _create_stat_card(self, label_text: str, value: str, sub_caption: str) -> GlassPanel:
        card = GlassPanel(variant="stat")
        l = QVBoxLayout(card)
        l.setContentsMargins(20, 16, 20, 16)
        l.setSpacing(6)

        lbl_t = QLabel(label_text)
        lbl_t.setStyleSheet("font-size: 11px; font-weight: 500; color: #7c9cc4; letter-spacing: 1.8px;")
        l.addWidget(lbl_t)

        lbl_v = QLabel(value)
        lbl_v.setStyleSheet("font-size: 28px; font-weight: 600; color: #ffffff; letter-spacing: -0.5px;")
        l.addWidget(lbl_v)

        l.addSpacing(2)
        lbl_sub = QLabel(sub_caption)
        lbl_sub.setStyleSheet("font-size: 12px; color: #7c9cc4;")
        l.addWidget(lbl_sub)

        card.value_label = lbl_v
        card.sub_label = lbl_sub
        return card

    def _on_toggle_bridge(self):
        if self.coordinator.is_running:
            self.stop_bridge_requested.emit()
        else:
            self.start_bridge_requested.emit()

    def _append_log(self, text: str):
        self.all_log_lines.append(text)
        if len(self.all_log_lines) > 2000:
            self.all_log_lines.pop(0)

        kw = self.log_filter_edit.text().strip().lower()
        if not kw or kw in text.lower():
            self.log_text_edit.appendPlainText(text)
            if self.cb_autoscroll.isChecked():
                self.log_text_edit.moveCursor(QTextCursor.End)

    def _filter_logs(self, text: str):
        kw = text.strip().lower()
        self.log_text_edit.clear()
        for line in self.all_log_lines:
            if not kw or kw in line.lower():
                self.log_text_edit.appendPlainText(line)
        if self.cb_autoscroll.isChecked():
            self.log_text_edit.moveCursor(QTextCursor.End)

    def _clear_logs(self):
        self.all_log_lines.clear()
        self.log_text_edit.clear()

    def _update_status(self, status: Dict[str, Any]):
        running = status.get("is_running", False)
        if running:
            self.btn_toggle_bridge.setText("停止桥接服务")
            self.btn_toggle_bridge.setProperty("class", "btn_danger")
            self.status_dot.set_color("#e4b863", is_pulsing=True)
        else:
            self.btn_toggle_bridge.setText("启动桥接服务")
            self.btn_toggle_bridge.setProperty("class", "btn_success")
            self.status_dot.set_color("#33517a", is_pulsing=False)
        self.btn_toggle_bridge.style().unpolish(self.btn_toggle_bridge)
        self.btn_toggle_bridge.style().polish(self.btn_toggle_bridge)

        if status.get("wechat_connected"):
            nick = status.get("my_nickname") or status.get("my_wxid") or "已登录"
            self.card_wechat.value_label.setText(nick[:10])
            self.card_wechat.value_label.setStyleSheet(
                "font-size: 24px; font-weight: 600; color: #e4b863; letter-spacing: -0.4px;"
            )
            self.card_wechat.sub_label.setText("微信数据库与监听通道就绪")
        else:
            self.card_wechat.value_label.setText("未连接")
            self.card_wechat.value_label.setStyleSheet(
                "font-size: 24px; font-weight: 600; color: #7c9cc4; letter-spacing: -0.4px;"
            )
            self.card_wechat.sub_label.setText("等待微信客户端握手")

        stats = status.get("stats", {})
        self.card_received.value_label.setText(str(stats.get("received_count", 0)))
        self.card_replied.value_label.setText(str(stats.get("replied_count", 0)))
        self.card_ignored.value_label.setText(str(stats.get("ignored_count", 0)))
