#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Chat & Contact Picker Dialog
Allows selecting WeChat chatrooms, personal contacts, or group members without manual wxid entry.
Styled with Night Optical Glassmorphism.
"""

from typing import Optional, List, Dict, Any
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QTableWidget, QTableWidgetItem, QHeaderView,
    QFrame, QMessageBox
)
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QPainter, QColor

from ui.effects import paint_night_optical_backdrop


class ChatPickerDialog(QDialog):
    def __init__(self, parent=None, coordinator=None, mode: str = "all", title: str = "选择微信会话"):
        super().__init__(parent)
        self.coordinator = coordinator
        self.mode = mode  # "all", "group", "contact"
        self.all_items: List[Dict[str, Any]] = []
        self.current_filter_type = "all"
        self.selected_result: Optional[Dict[str, Any]] = None

        self.setWindowTitle(title)
        self.resize(640, 540)
        self.setStyleSheet("""
            QPushButton[selected="true"] {
                background-color: rgba(228, 184, 99, 0.18);
                border: 1px solid rgba(228, 184, 99, 0.55);
                color: #ffffff;
                font-weight: 600;
            }
        """)

        self._init_ui(title)
        self._load_data()

    def paintEvent(self, event):
        painter = QPainter(self)
        paint_night_optical_backdrop(painter, QRectF(self.rect()), subtle=True)
        super().paintEvent(event)

    def _init_ui(self, title_text: str):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)

        # Header
        h_layout = QVBoxLayout()
        h_layout.setSpacing(4)
        eyebrow = QLabel("WECHAT PICKER")
        eyebrow.setProperty("class", "eyebrow_label")
        lbl_title = QLabel(title_text)
        lbl_title.setStyleSheet("font-size: 18px; font-weight: 600; color: #ffffff;")
        lbl_sub = QLabel("直接从当前微信已连接的会话或好友中选择，无需手动查找或输入 wxid。")
        lbl_sub.setProperty("class", "hint_text")
        h_layout.addWidget(eyebrow)
        h_layout.addWidget(lbl_title)
        h_layout.addWidget(lbl_sub)
        layout.addLayout(h_layout)

        # Filter row
        filter_card = QFrame()
        f_layout = QVBoxLayout(filter_card)
        f_layout.setContentsMargins(0, 4, 0, 4)
        f_layout.setSpacing(10)

        self.edit_search = QLineEdit()
        self.edit_search.setPlaceholderText("🔍 快速搜索群名、好友昵称、备注或 ID...")
        self.edit_search.textChanged.connect(self._apply_filter)
        f_layout.addWidget(self.edit_search)

        if self.mode == "all":
            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            self.btn_tab_all = QPushButton("全部")
            self.btn_tab_all.setProperty("selected", "true")
            self.btn_tab_all.clicked.connect(lambda: self._set_type_filter("all"))

            self.btn_tab_groups = QPushButton("👥 群聊")
            self.btn_tab_groups.clicked.connect(lambda: self._set_type_filter("group"))

            self.btn_tab_contacts = QPushButton("👤 好友/联系人")
            self.btn_tab_contacts.clicked.connect(lambda: self._set_type_filter("contact"))

            btn_row.addWidget(self.btn_tab_all)
            btn_row.addWidget(self.btn_tab_groups)
            btn_row.addWidget(self.btn_tab_contacts)
            btn_row.addStretch()
            f_layout.addLayout(btn_row)

        layout.addWidget(filter_card)

        # Table
        self.table = QTableWidget()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["名称 / 备注", "类型", "会话 ID / WXID"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.itemDoubleClicked.connect(self._on_double_click)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.table, stretch=1)

        # Manual / selected input row
        manual_row = QHBoxLayout()
        manual_row.setSpacing(10)
        lbl_manual = QLabel("当前选中 / 手动输入:")
        lbl_manual.setProperty("class", "hint_text")
        self.edit_manual_id = QLineEdit()
        self.edit_manual_id.setPlaceholderText("双击列表行快速选中，或在此直接粘贴 ID...")
        manual_row.addWidget(lbl_manual)
        manual_row.addWidget(self.edit_manual_id, stretch=1)
        layout.addLayout(manual_row)

        # Bottom buttons
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(10)
        bottom_row.addStretch()

        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_confirm = QPushButton("确定选择")
        self.btn_confirm.setProperty("class", "btn_primary")
        self.btn_confirm.clicked.connect(self._on_confirm)

        bottom_row.addWidget(self.btn_cancel)
        bottom_row.addWidget(self.btn_confirm)
        layout.addLayout(bottom_row)

    def _set_type_filter(self, ftype: str):
        self.current_filter_type = ftype
        if hasattr(self, "btn_tab_all"):
            self.btn_tab_all.setProperty("selected", "true" if ftype == "all" else "false")
            self.btn_tab_groups.setProperty("selected", "true" if ftype == "group" else "false")
            self.btn_tab_contacts.setProperty("selected", "true" if ftype == "contact" else "false")
            self.btn_tab_all.style().unpolish(self.btn_tab_all)
            self.btn_tab_all.style().polish(self.btn_tab_all)
            self.btn_tab_groups.style().unpolish(self.btn_tab_groups)
            self.btn_tab_groups.style().polish(self.btn_tab_groups)
            self.btn_tab_contacts.style().unpolish(self.btn_tab_contacts)
            self.btn_tab_contacts.style().polish(self.btn_tab_contacts)
        self._apply_filter()

    def _load_data(self):
        items = []
        worker = getattr(self.coordinator, "wechat_worker", None) if self.coordinator else None

        if worker and hasattr(worker, "get_available_groups") and self.mode in ("all", "group"):
            groups = worker.get_available_groups()
            for g in groups:
                items.append({
                    "id": g["id"],
                    "name": g["name"],
                    "type": "group",
                    "desc": f"👥 群聊 ({g.get('member_count', '')}人)" if g.get("member_count") else "👥 群聊"
                })

        if worker and hasattr(worker, "get_available_contacts") and self.mode in ("all", "contact"):
            contacts = worker.get_available_contacts()
            for c in contacts:
                items.append({
                    "id": c["id"],
                    "name": c["name"],
                    "type": "contact",
                    "desc": f"👤 好友 ({c.get('remark')})" if c.get("remark") else "👤 联系人"
                })

        if not items and self.coordinator and hasattr(self.coordinator, "session_mgr"):
            sessions = self.coordinator.session_mgr.list_sessions()
            for s in sessions:
                cid = s.get("chat_id", "")
                is_grp = cid.endswith("@chatroom")
                if self.mode == "group" and not is_grp:
                    continue
                if self.mode == "contact" and is_grp:
                    continue
                items.append({
                    "id": cid,
                    "name": s.get("chat_name") or cid,
                    "type": "group" if is_grp else "contact",
                    "desc": "👥 群聊" if is_grp else "👤 好友"
                })

        self.all_items = items
        self._apply_filter()

    def _apply_filter(self):
        search = self.edit_search.text().strip().lower()
        filtered = []
        for it in self.all_items:
            if self.mode == "group" or self.current_filter_type == "group":
                if it["type"] != "group":
                    continue
            elif self.mode == "contact" or self.current_filter_type == "contact":
                if it["type"] != "contact":
                    continue

            if search:
                name_match = search in it["name"].lower()
                id_match = search in it["id"].lower()
                desc_match = search in it.get("desc", "").lower()
                if not (name_match or id_match or desc_match):
                    continue

            filtered.append(it)

        self.table.setRowCount(len(filtered))
        for row, it in enumerate(filtered):
            item_name = QTableWidgetItem(str(it["name"]))
            item_name.setData(Qt.UserRole, it)

            item_type = QTableWidgetItem(it.get("desc", "群聊" if it["type"] == "group" else "联系人"))
            item_type.setTextAlignment(Qt.AlignCenter)

            item_id = QTableWidgetItem(str(it["id"]))
            item_id.setForeground(QColor("#7c9cc4"))

            self.table.setItem(row, 0, item_name)
            self.table.setItem(row, 1, item_type)
            self.table.setItem(row, 2, item_id)

        if len(filtered) > 0 and self.table.currentRow() < 0:
            self.table.selectRow(0)

    def _on_selection_changed(self):
        row = self.table.currentRow()
        if row >= 0:
            item = self.table.item(row, 0)
            if item:
                data = item.data(Qt.UserRole)
                if data:
                    self.edit_manual_id.setText(data["id"])

    def _on_double_click(self, item):
        self._on_confirm()

    def _on_confirm(self):
        manual = self.edit_manual_id.text().strip()
        row = self.table.currentRow()

        if row >= 0:
            item = self.table.item(row, 0)
            if item:
                data = item.data(Qt.UserRole)
                if data:
                    self.selected_result = data
                    if manual and manual != data["id"]:
                        self.selected_result = {
                            "id": manual,
                            "name": manual,
                            "type": "group" if manual.endswith("@chatroom") else "contact"
                        }
                    self.accept()
                    return

        if manual:
            self.selected_result = {
                "id": manual,
                "name": manual,
                "type": "group" if manual.endswith("@chatroom") else "contact"
            }
            self.accept()
        else:
            QMessageBox.information(self, "提示", "请选择一个会话或输入 ID！")

    def get_selected(self) -> Optional[Dict[str, Any]]:
        return self.selected_result

    @classmethod
    def pick_chat(cls, parent, coordinator, mode="all", title="选择微信会话") -> Optional[Dict[str, Any]]:
        dlg = cls(parent, coordinator, mode=mode, title=title)
        if dlg.exec():
            return dlg.get_selected()
        return None

    @classmethod
    def pick_id(cls, parent, coordinator, mode="all", title="选择微信会话") -> Optional[str]:
        res = cls.pick_chat(parent, coordinator, mode=mode, title=title)
        return res["id"] if res else None
