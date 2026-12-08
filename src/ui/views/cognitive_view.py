#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cognitive View
Visual management interface for user profiles, long-term memories, and TODO tasks
with full create, inspect, and in-place editing support.
"""

import time
from typing import Optional, Dict, Any
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTabWidget, QTableWidget, QTableWidgetItem, QHeaderView,
    QListWidget, QListWidgetItem, QLineEdit, QTextEdit,
    QMessageBox, QInputDialog, QComboBox, QSplitter,
    QDialog, QSpinBox
)
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QPainter

from ui.chat_picker_dialog import ChatPickerDialog
from ui.effects import GlassPanel, paint_night_optical_backdrop


class MemoryEditDialog(QDialog):
    """Optical glass dialog for creating or editing a long-term memory record."""

    def __init__(
        self,
        parent=None,
        coordinator=None,
        memory: Optional[Dict[str, Any]] = None,
        preset_chat_id: str = "",
        title: str = "编辑长期记忆",
    ):
        super().__init__(parent)
        self.coordinator = coordinator
        self._memory = memory or {}
        self.setWindowTitle(title)
        self.resize(520, 410)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 22)
        root.setSpacing(14)

        eyebrow = QLabel("MEMORY RECORD")
        eyebrow.setProperty("class", "eyebrow_label")
        root.addWidget(eyebrow)

        lbl_head = QLabel(title)
        lbl_head.setProperty("class", "view_title")
        root.addWidget(lbl_head)

        panel = GlassPanel(variant="card", interactive=False)
        form = QVBoxLayout(panel)
        form.setContentsMargins(20, 18, 20, 18)
        form.setSpacing(12)

        # Chat ID row
        chat_lbl = QLabel("所属会话 / Chat ID")
        chat_lbl.setProperty("class", "hint_text")
        form.addWidget(chat_lbl)

        chat_row = QHBoxLayout()
        chat_row.setSpacing(8)
        self.edit_chat_id = QLineEdit()
        self.edit_chat_id.setPlaceholderText("输入群聊或联系人 Chat ID...")
        self.edit_chat_id.setText(str(self._memory.get("chat_id") or preset_chat_id or ""))
        chat_row.addWidget(self.edit_chat_id, stretch=1)

        btn_pick_chat = QPushButton("从微信选择...")
        btn_pick_chat.clicked.connect(self._pick_chat)
        chat_row.addWidget(btn_pick_chat)
        form.addLayout(chat_row)

        # Content
        cnt_lbl = QLabel("记忆事实 / 约定内容")
        cnt_lbl.setProperty("class", "hint_text")
        form.addWidget(cnt_lbl)

        self.edit_content = QTextEdit()
        self.edit_content.setPlaceholderText("例如: 约定周六下午两点老地方见")
        self.edit_content.setPlainText(str(self._memory.get("content") or ""))
        self.edit_content.setMinimumHeight(96)
        form.addWidget(self.edit_content)

        # Category, Importance & Status row
        meta_row = QHBoxLayout()
        meta_row.setSpacing(12)

        cat_box = QVBoxLayout()
        cat_box.setSpacing(4)
        cat_lbl = QLabel("分类标签")
        cat_lbl.setProperty("class", "hint_text")
        self.edit_category = QLineEdit()
        self.edit_category.setPlaceholderText("如 约定 / 事实 / 偏好")
        self.edit_category.setText(str(self._memory.get("category") or "general"))
        cat_box.addWidget(cat_lbl)
        cat_box.addWidget(self.edit_category)
        meta_row.addLayout(cat_box, stretch=2)

        imp_box = QVBoxLayout()
        imp_box.setSpacing(4)
        imp_lbl = QLabel("权重 (1-5)")
        imp_lbl.setProperty("class", "hint_text")
        self.spin_importance = QSpinBox()
        self.spin_importance.setRange(1, 5)
        try:
            imp_val = int(self._memory.get("importance", 3) or 3)
        except Exception:
            imp_val = 3
        self.spin_importance.setValue(max(1, min(5, imp_val)))
        imp_box.addWidget(imp_lbl)
        imp_box.addWidget(self.spin_importance)
        meta_row.addLayout(imp_box, stretch=1)

        st_box = QVBoxLayout()
        st_box.setSpacing(4)
        st_lbl = QLabel("状态")
        st_lbl.setProperty("class", "hint_text")
        self.combo_status = QComboBox()
        self.combo_status.addItem("生效中", 1)
        self.combo_status.addItem("已失效", 0)
        is_active = 1 if self._memory.get("is_active", 1) == 1 else 0
        self.combo_status.setCurrentIndex(0 if is_active == 1 else 1)
        st_box.addWidget(st_lbl)
        st_box.addWidget(self.combo_status)
        meta_row.addLayout(st_box, stretch=1)

        form.addLayout(meta_row)
        root.addWidget(panel, stretch=1)

        # Bottom buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_save = QPushButton("保存修改")
        self.btn_save.setProperty("class", "btn_primary")
        self.btn_save.clicked.connect(self._on_accept)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_save)
        root.addLayout(btn_row)

    def paintEvent(self, event):
        painter = QPainter(self)
        paint_night_optical_backdrop(painter, QRectF(self.rect()), subtle=True)
        super().paintEvent(event)

    def _pick_chat(self):
        picked = ChatPickerDialog.pick_chat(self, self.coordinator, mode="all", title="选择绑定会话")
        if picked:
            self.edit_chat_id.setText(picked["id"])

    def _on_accept(self):
        if not self.edit_chat_id.text().strip():
            QMessageBox.warning(self, "提示", "请填写或选择所属会话 Chat ID！")
            return
        if not self.edit_content.toPlainText().strip():
            QMessageBox.warning(self, "提示", "记忆事实 / 约定内容不能为空！")
            return
        self.accept()

    def get_data(self) -> Dict[str, Any]:
        return {
            "chat_id": self.edit_chat_id.text().strip(),
            "content": self.edit_content.toPlainText().strip(),
            "category": self.edit_category.text().strip() or "general",
            "importance": self.spin_importance.value(),
            "is_active": int(self.combo_status.currentData()),
        }


class TodoEditDialog(QDialog):
    """Optical glass dialog for creating or editing a TODO task record."""

    def __init__(
        self,
        parent=None,
        coordinator=None,
        todo: Optional[Dict[str, Any]] = None,
        preset_chat_id: str = "",
        title: str = "编辑待办任务",
    ):
        super().__init__(parent)
        self.coordinator = coordinator
        self._todo = todo or {}
        self.setWindowTitle(title)
        self.resize(500, 350)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 22)
        root.setSpacing(14)

        eyebrow = QLabel("TODO TRACKER")
        eyebrow.setProperty("class", "eyebrow_label")
        root.addWidget(eyebrow)

        lbl_head = QLabel(title)
        lbl_head.setProperty("class", "view_title")
        root.addWidget(lbl_head)

        panel = GlassPanel(variant="card", interactive=False)
        form = QVBoxLayout(panel)
        form.setContentsMargins(20, 18, 20, 18)
        form.setSpacing(12)

        chat_lbl = QLabel("所属会话 / Chat ID")
        chat_lbl.setProperty("class", "hint_text")
        form.addWidget(chat_lbl)

        chat_row = QHBoxLayout()
        chat_row.setSpacing(8)
        self.edit_chat_id = QLineEdit()
        self.edit_chat_id.setPlaceholderText("输入群聊或联系人 Chat ID...")
        self.edit_chat_id.setText(str(self._todo.get("chat_id") or preset_chat_id or ""))
        chat_row.addWidget(self.edit_chat_id, stretch=1)

        btn_pick_chat = QPushButton("从微信选择...")
        btn_pick_chat.clicked.connect(self._pick_chat)
        chat_row.addWidget(btn_pick_chat)
        form.addLayout(chat_row)

        task_lbl = QLabel("待办任务内容")
        task_lbl.setProperty("class", "hint_text")
        form.addWidget(task_lbl)

        self.edit_task = QTextEdit()
        self.edit_task.setPlaceholderText("输入待办任务内容...")
        self.edit_task.setPlainText(str(self._todo.get("task_text") or ""))
        self.edit_task.setMinimumHeight(88)
        form.addWidget(self.edit_task)

        st_lbl = QLabel("任务状态")
        st_lbl.setProperty("class", "hint_text")
        form.addWidget(st_lbl)

        self.combo_status = QComboBox()
        self.combo_status.addItem("进行中", "pending")
        self.combo_status.addItem("已完成", "completed")
        st_val = str(self._todo.get("status") or "pending").lower()
        self.combo_status.setCurrentIndex(1 if st_val == "completed" else 0)
        form.addWidget(self.combo_status)

        root.addWidget(panel, stretch=1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_save = QPushButton("保存修改")
        self.btn_save.setProperty("class", "btn_primary")
        self.btn_save.clicked.connect(self._on_accept)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_save)
        root.addLayout(btn_row)

    def paintEvent(self, event):
        painter = QPainter(self)
        paint_night_optical_backdrop(painter, QRectF(self.rect()), subtle=True)
        super().paintEvent(event)

    def _pick_chat(self):
        picked = ChatPickerDialog.pick_chat(self, self.coordinator, mode="all", title="选择所属会话")
        if picked:
            self.edit_chat_id.setText(picked["id"])

    def _on_accept(self):
        if not self.edit_chat_id.text().strip():
            QMessageBox.warning(self, "提示", "请填写或选择所属会话 Chat ID！")
            return
        if not self.edit_task.toPlainText().strip():
            QMessageBox.warning(self, "提示", "待办任务内容不能为空！")
            return
        self.accept()

    def get_data(self) -> Dict[str, Any]:
        return {
            "chat_id": self.edit_chat_id.text().strip(),
            "task_text": self.edit_task.toPlainText().strip(),
            "status": str(self.combo_status.currentData()),
        }


class CognitiveView(QWidget):
    def __init__(self, coordinator, parent=None):
        super().__init__(parent)
        self.coordinator = coordinator
        self.ce = coordinator.cognitive_engine
        self._init_ui()
        self.refresh_all()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(18)

        # Header
        header_layout = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(4)

        eyebrow = QLabel("COGNITIVE MEMORY")
        eyebrow.setProperty("class", "eyebrow_label")
        title_box.addWidget(eyebrow)

        title = QLabel("认知沉淀与记忆中枢")
        title.setProperty("class", "view_title")
        subtitle = QLabel("管理各微信用户的特征画像、跨会话长期沉淀记忆及多步骤 TODO 任务追踪（支持双击编辑）")
        subtitle.setProperty("class", "hint_text")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header_layout.addLayout(title_box)

        header_layout.addStretch()

        self.btn_refresh = QPushButton("全部刷新")
        self.btn_refresh.setMinimumWidth(112)
        self.btn_refresh.clicked.connect(self.refresh_all)
        header_layout.addWidget(self.btn_refresh)

        layout.addLayout(header_layout)

        # Tabs
        self.tabs = QTabWidget()
        self.tab_profiles = QWidget()
        self.tab_memories = QWidget()
        self.tab_todos = QWidget()

        self._init_profiles_tab()
        self._init_memories_tab()
        self._init_todos_tab()

        self.tabs.addTab(self.tab_profiles, "用户特征画像")
        self.tabs.addTab(self.tab_memories, "长期记忆沉淀")
        self.tabs.addTab(self.tab_todos, "任务待办跟踪")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        layout.addWidget(self.tabs, stretch=1)

    def refresh_all(self):
        self.refresh_profiles()
        self.refresh_memories()
        self.refresh_todos()

    def _on_tab_changed(self, idx: int):
        if idx == 0:
            self.refresh_profiles()
        elif idx == 1:
            self.refresh_memories()
        elif idx == 2:
            self.refresh_todos()

    # ==========================================
    # Tab 1: User Profiles
    # ==========================================

    def _init_profiles_tab(self):
        tab_layout = QVBoxLayout(self.tab_profiles)
        tab_layout.setContentsMargins(16, 16, 16, 16)
        tab_layout.setSpacing(14)

        # Search bar Glass Panel
        bar_card = GlassPanel(variant="card")
        bar_layout = QHBoxLayout(bar_card)
        bar_layout.setContentsMargins(18, 12, 18, 12)
        bar_layout.setSpacing(10)

        self.edit_search_profile = QLineEdit()
        self.edit_search_profile.setPlaceholderText("按微信昵称、真实 WXID 或特征关键词搜索...")
        self.edit_search_profile.textChanged.connect(self.refresh_profiles)
        bar_layout.addWidget(self.edit_search_profile, stretch=1)

        btn_add_user = QPushButton("手动录入用户")
        btn_add_user.setProperty("class", "btn_primary")
        btn_add_user.clicked.connect(self._manual_add_user)
        bar_layout.addWidget(btn_add_user)

        tab_layout.addWidget(bar_card)

        # Splitter: Left User List, Right Detail Pane
        splitter = QSplitter(Qt.Horizontal)

        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)

        self.table_users = QTableWidget()
        self.table_users.setColumnCount(4)
        self.table_users.setHorizontalHeaderLabels(["昵称", "WXID", "特征数", "更新时间"])
        self.table_users.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table_users.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table_users.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table_users.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table_users.setSelectionBehavior(QTableWidget.SelectRows)
        self.table_users.setSelectionMode(QTableWidget.SingleSelection)
        self.table_users.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table_users.itemSelectionChanged.connect(self._on_user_selected)
        left_layout.addWidget(self.table_users)

        splitter.addWidget(left_widget)

        # Right: Tag details Glass Panel
        right_card = GlassPanel(variant="card")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(20, 18, 20, 18)
        right_layout.setSpacing(12)

        user_head_row = QHBoxLayout()
        self.lbl_selected_user = QLabel("请在左侧选择一个用户查看画像详情")
        self.lbl_selected_user.setProperty("class", "section_title")
        user_head_row.addWidget(self.lbl_selected_user, stretch=1)

        self.btn_edit_nickname = QPushButton("修改昵称")
        self.btn_edit_nickname.clicked.connect(self._edit_selected_user_nickname)
        self.btn_edit_nickname.setEnabled(False)
        user_head_row.addWidget(self.btn_edit_nickname)
        right_layout.addLayout(user_head_row)

        self.list_tags = QListWidget()
        self.list_tags.itemDoubleClicked.connect(lambda _item: self._edit_selected_tag())
        right_layout.addWidget(self.list_tags, stretch=1)

        btn_box = QHBoxLayout()
        btn_box.setSpacing(8)
        self.btn_add_tag = QPushButton("添加标签")
        self.btn_add_tag.clicked.connect(self._add_tag_to_user)
        self.btn_add_tag.setEnabled(False)
        btn_box.addWidget(self.btn_add_tag)

        self.btn_edit_tag = QPushButton("编辑标签")
        self.btn_edit_tag.clicked.connect(self._edit_selected_tag)
        self.btn_edit_tag.setEnabled(False)
        btn_box.addWidget(self.btn_edit_tag)

        self.btn_del_tag = QPushButton("删除标签")
        self.btn_del_tag.clicked.connect(self._delete_selected_tag)
        self.btn_del_tag.setEnabled(False)
        btn_box.addWidget(self.btn_del_tag)

        self.btn_clear_profile = QPushButton("清空画像")
        self.btn_clear_profile.setProperty("class", "btn_danger")
        self.btn_clear_profile.clicked.connect(self._clear_selected_user_profile)
        self.btn_clear_profile.setEnabled(False)
        btn_box.addWidget(self.btn_clear_profile)

        right_layout.addLayout(btn_box)

        splitter.addWidget(right_card)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        tab_layout.addWidget(splitter, stretch=1)

    def refresh_profiles(self):
        search = self.edit_search_profile.text().strip()
        profiles = self.ce.list_profiles(search=search if search else None)

        cur_uid = getattr(self, "_selected_uid", None)

        self.table_users.setRowCount(len(profiles))
        select_row = -1

        for row, p in enumerate(profiles):
            uid = p["user_id"]
            nick = p["nickname"] or "未知昵称"
            tag_count = str(len(p.get("tags", [])))
            t_str = time.strftime("%m-%d %H:%M", time.localtime(p["updated_at"])) if p.get("updated_at") else "-"

            item_nick = QTableWidgetItem(nick)
            item_uid = QTableWidgetItem(uid)
            item_cnt = QTableWidgetItem(tag_count)
            item_cnt.setTextAlignment(Qt.AlignCenter)
            item_time = QTableWidgetItem(t_str)
            item_time.setTextAlignment(Qt.AlignCenter)

            self.table_users.setItem(row, 0, item_nick)
            self.table_users.setItem(row, 1, item_uid)
            self.table_users.setItem(row, 2, item_cnt)
            self.table_users.setItem(row, 3, item_time)

            if cur_uid and uid == cur_uid:
                select_row = row

        if select_row >= 0:
            self.table_users.selectRow(select_row)
            self._on_user_selected()
        elif len(profiles) > 0 and self.table_users.currentRow() < 0:
            self.table_users.selectRow(0)
        elif len(profiles) == 0:
            self._selected_uid = None
            self.lbl_selected_user.setText("未检索到用户画像数据")
            self.list_tags.clear()
            self.btn_edit_nickname.setEnabled(False)
            self.btn_add_tag.setEnabled(False)
            self.btn_edit_tag.setEnabled(False)
            self.btn_del_tag.setEnabled(False)
            self.btn_clear_profile.setEnabled(False)

    def _on_user_selected(self):
        sel_items = self.table_users.selectedItems()
        if not sel_items:
            return
        row = self.table_users.currentRow()
        if row < 0:
            return

        nick = self.table_users.item(row, 0).text()
        uid = self.table_users.item(row, 1).text()
        self._selected_uid = uid
        self._selected_nick = nick

        self.lbl_selected_user.setText(f"交谈对象: {nick} ({uid})")
        self.btn_edit_nickname.setEnabled(True)
        self.btn_add_tag.setEnabled(True)
        self.btn_edit_tag.setEnabled(True)
        self.btn_del_tag.setEnabled(True)
        self.btn_clear_profile.setEnabled(True)

        prof = self.ce.get_profile(uid)
        self.list_tags.clear()
        if prof and prof.get("raw_tags"):
            for t in prof["raw_tags"]:
                tag_text = t.get("tag", "") if isinstance(t, dict) else str(t)
                ts = t.get("created_at") if isinstance(t, dict) else None
                ts_str = f" ({time.strftime('%m-%d %H:%M', time.localtime(ts))})" if ts else ""
                item = QListWidgetItem(f"🏷️ {tag_text}{ts_str}")
                item.setData(Qt.UserRole, tag_text)
                self.list_tags.addItem(item)
        elif prof and prof.get("tags"):
            for tag_text in prof["tags"]:
                item = QListWidgetItem(f"🏷️ {tag_text}")
                item.setData(Qt.UserRole, tag_text)
                self.list_tags.addItem(item)
        else:
            self.list_tags.addItem("（暂无沉淀标签）")

    def _edit_selected_user_nickname(self):
        uid = getattr(self, "_selected_uid", None)
        nick = getattr(self, "_selected_nick", "")
        if not uid:
            return

        new_nick, ok = QInputDialog.getText(
            self, "修改用户昵称", f"修改【{uid}】的显示昵称:", text=nick
        )
        if ok and new_nick.strip() and new_nick.strip() != nick:
            self.ce.update_profile_nickname(uid, new_nick.strip())
            self._selected_nick = new_nick.strip()
            self.refresh_profiles()

    def _add_tag_to_user(self):
        uid = getattr(self, "_selected_uid", None)
        nick = getattr(self, "_selected_nick", "")
        if not uid:
            return

        text, ok = QInputDialog.getText(self, "添加特征标签", f"为用户【{nick}】新增标签 (例如: 职业: 前端工程师 / 喜欢打球):")
        if ok and text.strip():
            self.ce.update_profile_tag(uid, nick, text.strip())
            self.refresh_profiles()

    def _edit_selected_tag(self):
        uid = getattr(self, "_selected_uid", None)
        if not uid:
            return
        cur_item = self.list_tags.currentItem()
        if not cur_item:
            QMessageBox.information(self, "提示", "请先在上方标签列表中选中要编辑的标签")
            return
        old_tag = cur_item.data(Qt.UserRole)
        if not old_tag:
            return

        new_tag, ok = QInputDialog.getText(
            self, "编辑特征标签", "修改特征标签内容:", text=str(old_tag)
        )
        if ok and new_tag.strip() and new_tag.strip() != str(old_tag):
            self.ce.edit_profile_tag(uid, str(old_tag), new_tag.strip())
            self.refresh_profiles()

    def _delete_selected_tag(self):
        uid = getattr(self, "_selected_uid", None)
        if not uid:
            return
        cur_item = self.list_tags.currentItem()
        if not cur_item:
            QMessageBox.information(self, "提示", "请先在上方标签列表中选中要删除的标签")
            return
        tag = cur_item.data(Qt.UserRole)
        if not tag:
            return

        reply = QMessageBox.question(self, "确认删除", f"确定要删除标签【{tag}】吗？", QMessageBox.Yes | QMessageBox.No)
        if reply == QMessageBox.Yes:
            self.ce.delete_profile_tag(uid, tag)
            self.refresh_profiles()

    def _clear_selected_user_profile(self):
        uid = getattr(self, "_selected_uid", None)
        nick = getattr(self, "_selected_nick", "")
        if not uid:
            return

        reply = QMessageBox.question(self, "清空画像", f"确定要彻底清空【{nick}】({uid}) 的全部画像数据吗？", QMessageBox.Yes | QMessageBox.No)
        if reply == QMessageBox.Yes:
            self.ce.clear_profile(uid)
            self.refresh_profiles()

    def _manual_add_user(self):
        picked = ChatPickerDialog.pick_chat(self, self.coordinator, mode="contact", title="录入用户画像 - 选择微信联系人")
        if not picked:
            return
        uid = picked["id"]
        nick = picked["name"]

        tag, ok = QInputDialog.getText(self, "添加特征标签", f"为用户【{nick}】输入初始特征标签 (例如: 职业: 程序员 / 喜欢摄影):")
        tag_val = tag.strip() if (ok and tag.strip()) else "日常好友"
        self.ce.update_profile_tag(uid, nick, tag_val)
        self._selected_uid = uid
        self.refresh_profiles()

    # ==========================================
    # Tab 2: Long-Term Memories
    # ==========================================

    def _init_memories_tab(self):
        tab_layout = QVBoxLayout(self.tab_memories)
        tab_layout.setContentsMargins(16, 16, 16, 16)
        tab_layout.setSpacing(14)

        bar_card = GlassPanel(variant="card")
        bar_layout = QHBoxLayout(bar_card)
        bar_layout.setContentsMargins(18, 12, 18, 12)
        bar_layout.setSpacing(10)

        self.edit_search_memory = QLineEdit()
        self.edit_search_memory.setPlaceholderText("按记忆内容、分类或会话 ID 搜索...")
        self.edit_search_memory.textChanged.connect(self.refresh_memories)
        bar_layout.addWidget(self.edit_search_memory, stretch=1)

        btn_add_mem = QPushButton("新建记忆")
        btn_add_mem.setProperty("class", "btn_primary")
        btn_add_mem.clicked.connect(self._create_memory)
        bar_layout.addWidget(btn_add_mem)

        self.btn_edit_memory = QPushButton("编辑记忆")
        self.btn_edit_memory.clicked.connect(self._edit_selected_memory)
        bar_layout.addWidget(self.btn_edit_memory)

        btn_toggle_active = QPushButton("切换有效/失效")
        btn_toggle_active.clicked.connect(self._toggle_memory_active)
        bar_layout.addWidget(btn_toggle_active)

        btn_del_mem = QPushButton("删除记忆")
        btn_del_mem.setProperty("class", "btn_danger")
        btn_del_mem.clicked.connect(self._delete_selected_memory)
        bar_layout.addWidget(btn_del_mem)

        tab_layout.addWidget(bar_card)

        self.table_memories = QTableWidget()
        self.table_memories.setColumnCount(7)
        self.table_memories.setHorizontalHeaderLabels(["ID", "所属会话 / Chat ID", "记忆事实 / 约定内容", "分类", "权重", "状态", "记录时间"])
        self.table_memories.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table_memories.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table_memories.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table_memories.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table_memories.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table_memories.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.table_memories.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeToContents)
        self.table_memories.setSelectionBehavior(QTableWidget.SelectRows)
        self.table_memories.setSelectionMode(QTableWidget.SingleSelection)
        self.table_memories.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table_memories.itemDoubleClicked.connect(lambda _item: self._edit_selected_memory())

        tab_layout.addWidget(self.table_memories, stretch=1)

    def refresh_memories(self, select_id: Optional[int] = None):
        search = self.edit_search_memory.text().strip()
        mems = self.ce.list_memories(search=search if search else None)

        self.table_memories.setRowCount(len(mems))
        select_row = -1
        for row, m in enumerate(mems):
            mid = str(m["id"])
            chat_id = m["chat_id"]
            content = m["content"]
            category = m.get("category", "general")
            importance = str(m.get("importance", 3))
            is_active = "🟢 生效中" if m.get("is_active", 1) == 1 else "⚪ 已失效"
            t_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(m["created_at"])) if m.get("created_at") else "-"

            i0 = QTableWidgetItem(mid)
            i0.setTextAlignment(Qt.AlignCenter)
            i0.setData(Qt.UserRole, m)
            i1 = QTableWidgetItem(chat_id)
            i2 = QTableWidgetItem(content)
            i3 = QTableWidgetItem(category)
            i3.setTextAlignment(Qt.AlignCenter)
            i4 = QTableWidgetItem(importance)
            i4.setTextAlignment(Qt.AlignCenter)
            i5 = QTableWidgetItem(is_active)
            i5.setTextAlignment(Qt.AlignCenter)
            i6 = QTableWidgetItem(t_str)
            i6.setTextAlignment(Qt.AlignCenter)

            self.table_memories.setItem(row, 0, i0)
            self.table_memories.setItem(row, 1, i1)
            self.table_memories.setItem(row, 2, i2)
            self.table_memories.setItem(row, 3, i3)
            self.table_memories.setItem(row, 4, i4)
            self.table_memories.setItem(row, 5, i5)
            self.table_memories.setItem(row, 6, i6)

            if select_id is not None and m["id"] == select_id:
                select_row = row

        if select_row >= 0:
            self.table_memories.selectRow(select_row)

    def _create_memory(self):
        picked = ChatPickerDialog.pick_chat(self, self.coordinator, mode="all", title="新建长期记忆 - 选择绑定会话")
        if not picked:
            return
        dlg = MemoryEditDialog(
            self,
            coordinator=self.coordinator,
            preset_chat_id=picked["id"],
            title=f"新建长期记忆 - {picked['name']}",
        )
        if dlg.exec():
            data = dlg.get_data()
            mid = self.ce.add_memory(
                data["chat_id"],
                data["content"],
                category=data["category"],
                importance=data["importance"],
            )
            if data["is_active"] == 0 and mid > 0:
                self.ce.update_memory(mid, is_active=0)
            self.refresh_memories(select_id=mid if mid > 0 else None)

    def _edit_selected_memory(self):
        row = self.table_memories.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选中要编辑的记忆项")
            return
        item0 = self.table_memories.item(row, 0)
        mem_dict = item0.data(Qt.UserRole) if item0 else None
        if not isinstance(mem_dict, dict):
            return

        dlg = MemoryEditDialog(self, coordinator=self.coordinator, memory=mem_dict, title="编辑长期记忆")
        if dlg.exec():
            data = dlg.get_data()
            mid = int(mem_dict["id"])
            self.ce.update_memory(
                mid,
                content=data["content"],
                is_active=data["is_active"],
                category=data["category"],
                importance=data["importance"],
                chat_id=data["chat_id"],
            )
            self.refresh_memories(select_id=mid)

    def _toggle_memory_active(self):
        row = self.table_memories.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选中要切换状态的记忆项")
            return
        mid = int(self.table_memories.item(row, 0).text())
        status_text = self.table_memories.item(row, 5).text()
        new_active = 0 if "生效中" in status_text else 1
        self.ce.update_memory(mid, is_active=new_active)
        self.refresh_memories(select_id=mid)

    def _delete_selected_memory(self):
        row = self.table_memories.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选中要删除的记忆项")
            return
        mid = int(self.table_memories.item(row, 0).text())
        content = self.table_memories.item(row, 2).text()
        reply = QMessageBox.question(self, "确认删除", f"确定彻底删除记忆【{content[:30]}】吗？", QMessageBox.Yes | QMessageBox.No)
        if reply == QMessageBox.Yes:
            self.ce.delete_memory(mid)
            self.refresh_memories()

    # ==========================================
    # Tab 3: Tasks & TODOs
    # ==========================================

    def _init_todos_tab(self):
        tab_layout = QVBoxLayout(self.tab_todos)
        tab_layout.setContentsMargins(16, 16, 16, 16)
        tab_layout.setSpacing(14)

        bar_card = GlassPanel(variant="card")
        bar_layout = QHBoxLayout(bar_card)
        bar_layout.setContentsMargins(18, 12, 18, 12)
        bar_layout.setSpacing(10)

        btn_add_todo = QPushButton("新建待办")
        btn_add_todo.setProperty("class", "btn_primary")
        btn_add_todo.clicked.connect(self._create_todo)
        bar_layout.addWidget(btn_add_todo)

        self.btn_edit_todo = QPushButton("编辑待办")
        self.btn_edit_todo.clicked.connect(self._edit_selected_todo)
        bar_layout.addWidget(self.btn_edit_todo)

        btn_mark_done = QPushButton("标记完成")
        btn_mark_done.clicked.connect(self._complete_selected_todo)
        bar_layout.addWidget(btn_mark_done)

        btn_del_todo = QPushButton("删除待办")
        btn_del_todo.setProperty("class", "btn_danger")
        btn_del_todo.clicked.connect(self._delete_selected_todo)
        bar_layout.addWidget(btn_del_todo)

        bar_layout.addStretch()

        btn_clear_chat_todos = QPushButton("清空选中会话全部待办")
        btn_clear_chat_todos.setProperty("class", "btn_danger")
        btn_clear_chat_todos.clicked.connect(self._clear_selected_chat_todos)
        bar_layout.addWidget(btn_clear_chat_todos)

        tab_layout.addWidget(bar_card)

        self.table_todos = QTableWidget()
        self.table_todos.setColumnCount(6)
        self.table_todos.setHorizontalHeaderLabels(["ID", "状态", "所属会话 / Chat ID", "待办任务内容", "创建时间", "完成时间"])
        self.table_todos.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table_todos.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table_todos.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table_todos.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table_todos.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table_todos.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.table_todos.setSelectionBehavior(QTableWidget.SelectRows)
        self.table_todos.setSelectionMode(QTableWidget.SingleSelection)
        self.table_todos.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table_todos.itemDoubleClicked.connect(lambda _item: self._edit_selected_todo())

        tab_layout.addWidget(self.table_todos, stretch=1)

    def refresh_todos(self, select_id: Optional[int] = None):
        todos = self.ce.list_todos()
        self.table_todos.setRowCount(len(todos))
        select_row = -1

        for row, t in enumerate(todos):
            tid = str(t["id"])
            status = "⏳ 进行中" if t["status"] == "pending" else "✅ 已完成"
            chat_id = t["chat_id"]
            task = t["task_text"]
            t_create = time.strftime("%m-%d %H:%M", time.localtime(t["created_at"])) if t.get("created_at") else "-"
            t_done = time.strftime("%m-%d %H:%M", time.localtime(t["completed_at"])) if t.get("completed_at") else "-"

            i0 = QTableWidgetItem(tid)
            i0.setTextAlignment(Qt.AlignCenter)
            i0.setData(Qt.UserRole, t)
            i1 = QTableWidgetItem(status)
            i1.setTextAlignment(Qt.AlignCenter)
            i2 = QTableWidgetItem(chat_id)
            i3 = QTableWidgetItem(task)
            i4 = QTableWidgetItem(t_create)
            i4.setTextAlignment(Qt.AlignCenter)
            i5 = QTableWidgetItem(t_done)
            i5.setTextAlignment(Qt.AlignCenter)

            self.table_todos.setItem(row, 0, i0)
            self.table_todos.setItem(row, 1, i1)
            self.table_todos.setItem(row, 2, i2)
            self.table_todos.setItem(row, 3, i3)
            self.table_todos.setItem(row, 4, i4)
            self.table_todos.setItem(row, 5, i5)

            if select_id is not None and t["id"] == select_id:
                select_row = row

        if select_row >= 0:
            self.table_todos.selectRow(select_row)

    def _create_todo(self):
        picked = ChatPickerDialog.pick_chat(self, self.coordinator, mode="all", title="新建待办 - 选择所属会话")
        if not picked:
            return
        chat_id = picked["id"]
        chat_name = picked["name"]

        task, ok2 = QInputDialog.getText(self, "新建待办", f"为会话【{chat_name}】输入待办任务内容:")
        if not ok2 or not task.strip():
            return

        tid = self.ce.add_todo(chat_id, task.strip())
        self.refresh_todos(select_id=tid if tid > 0 else None)

    def _edit_selected_todo(self):
        row = self.table_todos.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选中要编辑的待办项")
            return
        item0 = self.table_todos.item(row, 0)
        todo_dict = item0.data(Qt.UserRole) if item0 else None
        if not isinstance(todo_dict, dict):
            return

        dlg = TodoEditDialog(self, coordinator=self.coordinator, todo=todo_dict, title="编辑待办任务")
        if dlg.exec():
            data = dlg.get_data()
            tid = int(todo_dict["id"])
            self.ce.update_todo(
                tid,
                task_text=data["task_text"],
                status=data["status"],
                chat_id=data["chat_id"],
            )
            self.refresh_todos(select_id=tid)

    def _complete_selected_todo(self):
        row = self.table_todos.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选中要标记完成的待办项")
            return
        tid = int(self.table_todos.item(row, 0).text())
        chat_id = self.table_todos.item(row, 2).text()
        task = self.table_todos.item(row, 3).text()
        self.ce.complete_todo(chat_id, task)
        self.refresh_todos(select_id=tid)

    def _delete_selected_todo(self):
        row = self.table_todos.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选中要删除的待办项")
            return
        tid = int(self.table_todos.item(row, 0).text())
        task = self.table_todos.item(row, 3).text()
        reply = QMessageBox.question(self, "确认删除", f"确定删除待办【{task}】吗？", QMessageBox.Yes | QMessageBox.No)
        if reply == QMessageBox.Yes:
            self.ce.delete_todo(tid)
            self.refresh_todos()

    def _clear_selected_chat_todos(self):
        row = self.table_todos.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选中某一行以获取其会话 Chat ID")
            return
        chat_id = self.table_todos.item(row, 2).text()
        reply = QMessageBox.question(self, "清空待办", f"确定清空会话【{chat_id}】下的所有进行中待办吗？", QMessageBox.Yes | QMessageBox.No)
        if reply == QMessageBox.Yes:
            count = self.ce.clear_todos(chat_id)
            QMessageBox.information(self, "完成", f"已清空 {count} 项进行中待办")
            self.refresh_todos()
