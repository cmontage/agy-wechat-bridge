#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Session View
Displays known WeChat contacts & groups, their bound AGY conversation IDs,
and provides context reset / manual bind operations.
"""

import time
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView,
    QLineEdit, QInputDialog, QMessageBox
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from ui.effects import GlassPanel


class SessionView(QWidget):
    def __init__(self, coordinator, parent=None):
        super().__init__(parent)
        self.coordinator = coordinator
        self.session_mgr = coordinator.session_mgr
        self._init_ui()
        self.refresh_table()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(18)

        # Header
        header_layout = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(4)

        eyebrow = QLabel("SESSION BINDING")
        eyebrow.setProperty("class", "eyebrow_label")
        title_box.addWidget(eyebrow)

        title = QLabel("会话绑定与记忆管理")
        title.setProperty("class", "view_title")
        subtitle = QLabel("管理各个微信联系人/群聊与 Antigravity 会话 (Conversation ID) 的绑定记忆")
        subtitle.setProperty("class", "hint_text")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header_layout.addLayout(title_box)

        header_layout.addStretch()

        self.btn_refresh = QPushButton("刷新列表")
        self.btn_refresh.setMinimumWidth(112)
        self.btn_refresh.clicked.connect(self.refresh_table)
        header_layout.addWidget(self.btn_refresh)

        layout.addLayout(header_layout)

        # Control Bar Glass Panel
        bar_card = GlassPanel(variant="card")
        bar_layout = QHBoxLayout(bar_card)
        bar_layout.setContentsMargins(20, 14, 20, 14)
        bar_layout.setSpacing(10)

        self.edit_search = QLineEdit()
        self.edit_search.setPlaceholderText("按聊天名称或 WXID 搜索...")
        self.edit_search.textChanged.connect(self.refresh_table)
        bar_layout.addWidget(self.edit_search, stretch=1)

        btn_reset_ctx = QPushButton("清空选中记忆 (/new)")
        btn_reset_ctx.clicked.connect(self._reset_selected_memory)
        bar_layout.addWidget(btn_reset_ctx)

        btn_bind_conv = QPushButton("手动绑定 AGY 会话")
        btn_bind_conv.clicked.connect(self._bind_selected_conv)
        bar_layout.addWidget(btn_bind_conv)

        btn_delete = QPushButton("删除记录")
        btn_delete.setProperty("class", "btn_danger")
        btn_delete.clicked.connect(self._delete_selected)
        bar_layout.addWidget(btn_delete)

        layout.addWidget(bar_card)

        # Table
        self.table = QTableWidget()
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([
            "聊天名称", "类型", "微信标识 (ID)", "AGY Conversation ID", "交互次数", "最后活跃"
        ])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)

        layout.addWidget(self.table, stretch=1)

    def refresh_table(self):
        sessions = self.session_mgr.list_sessions()
        filter_kw = self.edit_search.text().strip().lower()

        filtered = []
        for s in sessions:
            name = s.get("chat_name", "")
            cid = s.get("chat_id", "")
            if not filter_kw or (filter_kw in name.lower() or filter_kw in cid.lower()):
                filtered.append(s)

        self.table.setRowCount(len(filtered))
        for row, s in enumerate(filtered):
            item_name = QTableWidgetItem(s.get("chat_name", ""))
            item_name.setData(Qt.UserRole, s.get("chat_id", ""))
            self.table.setItem(row, 0, item_name)

            c_type = "群聊" if s.get("chat_type") == "group" else "私聊"
            item_type = QTableWidgetItem(c_type)
            item_type.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 1, item_type)

            item_id = QTableWidgetItem(s.get("chat_id", ""))
            self.table.setItem(row, 2, item_id)

            conv_id = s.get("conversation_id", "") or "（新消息将自动创建）"
            item_conv = QTableWidgetItem(conv_id)
            if not s.get("conversation_id"):
                item_conv.setForeground(QColor("#7c9cc4"))
            self.table.setItem(row, 3, item_conv)

            item_cnt = QTableWidgetItem(str(s.get("message_count", 0)))
            item_cnt.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 4, item_cnt)

            last_ts = s.get("last_active_at", 0)
            t_str = time.strftime("%m-%d %H:%M", time.localtime(last_ts)) if last_ts else "-"
            item_time = QTableWidgetItem(t_str)
            item_time.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 5, item_time)

    def _get_selected_chat_id(self):
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.warning(self, "提示", "请先在列表中选中一行！")
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.UserRole) if item else None

    def _reset_selected_memory(self):
        chat_id = self._get_selected_chat_id()
        if not chat_id:
            return
        old_id = self.session_mgr.reset_conversation(chat_id)
        self.refresh_table()
        QMessageBox.information(
            self, "完成",
            f"已清空该聊天的上下文记忆！\n原会话ID: {old_id or '无'}\n下次对方发言将开启全新会话。"
        )

    def _bind_selected_conv(self):
        chat_id = self._get_selected_chat_id()
        if not chat_id:
            return
        new_conv_id, ok = QInputDialog.getText(
            self, "手动绑定会话", "请输入要绑定的 Antigravity Conversation ID (UUID):"
        )
        if ok and new_conv_id.strip():
            self.session_mgr.bind_conversation(chat_id, new_conv_id.strip())
            self.refresh_table()
            QMessageBox.information(self, "完成", "已成功更新绑定的 Conversation ID！")

    def _delete_selected(self):
        chat_id = self._get_selected_chat_id()
        if not chat_id:
            return
        ret = QMessageBox.question(self, "确认删除", f"确定要从记录中移除聊天 {chat_id} 吗？")
        if ret == QMessageBox.Yes:
            self.session_mgr.delete_session(chat_id)
            self.refresh_table()
