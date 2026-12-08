#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Rules View
Manage permissions, master IDs, whitelist/blocklist, group chat reply rules,
proactive chat, daily diaries, and tag macros with clean scrollable layouts.
"""

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QCheckBox, QFrame, QLineEdit, QSpinBox, QListWidget,
    QFileDialog, QMessageBox, QTabWidget, QTableWidget,
    QTableWidgetItem, QHeaderView, QScrollArea, QGridLayout,
    QComboBox, QInputDialog, QSlider
)
from PySide6.QtCore import Qt, Signal
import os
from typing import Optional
from core import runtime_paths
from core.config_manager import DEFAULT_REPEAT_ROASTS
from core.tag_manager import TagManager
from ui.effects import GlassPanel


class RulesView(QWidget):
    saved = Signal()

    def __init__(self, coordinator, parent=None):
        super().__init__(parent)
        self.coordinator = coordinator
        self.config_mgr = coordinator.config_mgr
        self.tag_mgr = TagManager()
        self._init_ui()
        self._load_data()

    def _wrap_in_scroll(self, content_widget: QWidget) -> QScrollArea:
        """Wraps any tab content widget in a seamless, smooth scroll area."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.viewport().setAutoFillBackground(False)
        content_widget.setAutoFillBackground(False)
        scroll.setWidget(content_widget)
        return scroll

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(28, 24, 28, 24)
        main_layout.setSpacing(18)

        # Header Title & Save Button (Single Champagne CTA)
        header_layout = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(4)
        eyebrow = QLabel("RULES & SAFETY")
        eyebrow.setProperty("class", "eyebrow_label")
        title_box.addWidget(eyebrow)
        title = QLabel("回复规则与权限")
        title.setProperty("class", "view_title")
        subtitle = QLabel("配置主人权限、陌生人防范围栏、群聊点名唤醒频率、白名单及标签问答")
        subtitle.setProperty("class", "hint_text")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header_layout.addLayout(title_box)

        header_layout.addStretch()

        self.btn_save = QPushButton("💾 保存全部规则")
        self.btn_save.setProperty("class", "btn_primary")
        self.btn_save.setMinimumWidth(156)
        self.btn_save.clicked.connect(self._save_data)
        header_layout.addWidget(self.btn_save)

        main_layout.addLayout(header_layout)

        # Tab Widget
        tabs = QTabWidget()

        # ==========================================
        # Tab 1: Permissions & Security
        # ==========================================
        tab_perm_content = QWidget()
        tab_perm_layout = QVBoxLayout(tab_perm_content)
        tab_perm_layout.setContentsMargins(18, 16, 18, 16)
        tab_perm_layout.setSpacing(16)

        # Stranger guard card
        guard_card = GlassPanel(variant="card")
        gc_layout = QVBoxLayout(guard_card)
        gc_layout.setContentsMargins(22, 18, 22, 18)
        gc_layout.setSpacing(10)

        gc_title = QLabel("🛡️ 外人防范围栏机制")
        gc_title.setProperty("class", "section_title")
        gc_layout.addWidget(gc_title)

        self.cb_stranger_only = QCheckBox("外人仅允许纯聊天 (非主人对话启用严格安全围栏)")
        self.cb_stranger_only.setChecked(True)
        gc_layout.addWidget(self.cb_stranger_only)

        gc_desc = QLabel("开启后，非主人发言将自动注入安全防范围栏，禁止执行工具调用、系统指令或管理命令。只有在「主人名单」中的账号才可让 AI 触发带执行能力的操作。")
        gc_desc.setProperty("class", "hint_text")
        gc_desc.setWordWrap(True)
        gc_layout.addWidget(gc_desc)
        tab_perm_layout.addWidget(guard_card)

        # Master List Editor
        master_box = self._create_list_editor(
            title_text="👑 系统主人名单 (拥有最高执行与管理权限)",
            hint_text="主人发言不受任何安全围栏限制，可自由指示小皇执行敏感工具与管理操作：",
            picker_mode="contact"
        )
        self.list_masters = master_box["list"]
        self.edit_master_input = master_box["input"]
        tab_perm_layout.addWidget(master_box["frame"])

        # Inbound Whitelist Editor
        white_box = self._create_list_editor(
            title_text="📋 入站私聊与群聊白名单 (留空 = 允许所有人/群交谈)",
            hint_text="若列表为空，则任何私聊或群聊均可触发 AI 回复；填入后仅名单内的联系人或群聊才会触发回复：",
            picker_mode="all"
        )
        self.list_whitelist = white_box["list"]
        self.edit_white_input = white_box["input"]
        tab_perm_layout.addWidget(white_box["frame"])

        tab_perm_layout.addStretch()
        tabs.addTab(self._wrap_in_scroll(tab_perm_content), "权限与安全")

        # ==========================================
        # Tab 2: Group Chat Rules & Daily Diary
        # ==========================================
        tab_group_content = QWidget()
        tab_group_layout = QVBoxLayout(tab_group_content)
        tab_group_layout.setContentsMargins(18, 16, 18, 16)
        tab_group_layout.setSpacing(16)

        # Group Trigger & Freq Card
        group_card = GlassPanel(variant="card")
        g_layout = QVBoxLayout(group_card)
        g_layout.setContentsMargins(22, 18, 22, 18)
        g_layout.setSpacing(12)

        g_title = QLabel("⚙️ 群聊回复频率与上下文策略")
        g_title.setProperty("class", "section_title")
        g_layout.addWidget(g_title)

        g_desc = QLabel("合理配置前置聊天行数与冷却时间，可显著提升对话上下文质量并防止群内刷屏失控。")
        g_desc.setProperty("class", "hint_text")
        g_layout.addWidget(g_desc)

        # 3-Column Grid for Spinners
        spin_grid = QGridLayout()
        spin_grid.setHorizontalSpacing(16)
        spin_grid.setVerticalSpacing(8)

        # Context lines
        ctx_box = QVBoxLayout()
        ctx_box.setSpacing(4)
        ctx_lbl = QLabel("💬 上下文窗口条数")
        ctx_lbl.setStyleSheet("font-weight: 600; color: #ffffff;")
        ctx_hint = QLabel("回复时附带的最近群聊前情行数")
        ctx_hint.setProperty("class", "hint_text")
        self.spin_group_context = QSpinBox()
        self.spin_group_context.setRange(0, 50)
        self.spin_group_context.setValue(6)
        self.spin_group_context.setSuffix(" 条")
        self.spin_group_context.setMinimumHeight(34)
        ctx_box.addWidget(ctx_lbl)
        ctx_box.addWidget(ctx_hint)
        ctx_box.addWidget(self.spin_group_context)
        spin_grid.addLayout(ctx_box, 0, 0)

        # Interval Seconds
        sec_box = QVBoxLayout()
        sec_box.setSpacing(4)
        sec_lbl = QLabel("⏱️ 回复冷却间隔")
        sec_lbl.setStyleSheet("font-weight: 600; color: #ffffff;")
        sec_hint = QLabel("同一群聊两次回复之间的最小间隔")
        sec_hint.setProperty("class", "hint_text")
        self.spin_reply_interval = QSpinBox()
        self.spin_reply_interval.setRange(0, 3600)
        self.spin_reply_interval.setValue(30)
        self.spin_reply_interval.setSuffix(" 秒")
        self.spin_reply_interval.setMinimumHeight(34)
        sec_box.addWidget(sec_lbl)
        sec_box.addWidget(sec_hint)
        sec_box.addWidget(self.spin_reply_interval)
        spin_grid.addLayout(sec_box, 0, 1)

        # Max Hourly
        hour_box = QVBoxLayout()
        hour_box.setSpacing(4)
        hour_lbl = QLabel("🛑 每小时回复上限")
        hour_lbl.setStyleSheet("font-weight: 600; color: #ffffff;")
        hour_hint = QLabel("单群一小时内最多自动回复的次数")
        hour_hint.setProperty("class", "hint_text")
        self.spin_max_hourly = QSpinBox()
        self.spin_max_hourly.setRange(0, 1000)
        self.spin_max_hourly.setValue(6)
        self.spin_max_hourly.setSuffix(" 次")
        self.spin_max_hourly.setMinimumHeight(34)
        hour_box.addWidget(hour_lbl)
        hour_box.addWidget(hour_hint)
        hour_box.addWidget(self.spin_max_hourly)
        spin_grid.addLayout(hour_box, 0, 2)

        g_layout.addLayout(spin_grid)
        tab_group_layout.addWidget(group_card)

        # Aliases List Editor
        alias_box = self._create_list_editor(
            title_text="📢 群聊点名与别名唤醒词",
            hint_text="在群聊中，发言正文包含以下任意词汇或昵称（如「小皇」「皇哥」），即触发 AI 回复：",
            picker_mode=None
        )
        self.list_aliases = alias_box["list"]
        self.edit_alias_input = alias_box["input"]
        tab_group_layout.addWidget(alias_box["frame"])

        # Active Groups List Editor
        active_box = self._create_list_editor(
            title_text="👥 活跃群聊白名单 (留空 = 允许所有群聊触发回复)",
            hint_text="留空时所有群聊在满足唤醒条件时均可回复；填入后仅列表内的群聊才会触发回复：",
            picker_mode="group"
        )
        self.list_active_groups = active_box["list"]
        self.edit_active_groups_input = active_box["input"]
        tab_group_layout.addWidget(active_box["frame"])

        # Proactive Chat Card
        proactive_card = GlassPanel(variant="card")
        p_layout = QVBoxLayout(proactive_card)
        p_layout.setContentsMargins(22, 18, 22, 18)
        p_layout.setSpacing(10)

        p_title = QLabel("📣 群聊主动搭话策略")
        p_title.setProperty("class", "section_title")
        p_layout.addWidget(p_title)

        self.cb_proactive = QCheckBox("启用群聊主动搭话功能")
        self.cb_proactive.setStyleSheet("font-weight: 600; color: #ffffff;")
        p_layout.addWidget(self.cb_proactive)

        p_desc = QLabel("当群内热聊或冷场达到设定间隔时，机器人根据最近聊天记录随和自然地接话参与讨论（人不犯我我不犯人，不无故攻击群友）。")
        p_desc.setProperty("class", "hint_text")
        p_layout.addWidget(p_desc)

        p_row = QHBoxLayout()
        p_row.setSpacing(12)
        p_lbl = QLabel("搭话巡检间隔时间:")
        p_lbl.setStyleSheet("color: #7c9cc4; font-weight: 500;")
        self.spin_proactive_interval = QSpinBox()
        self.spin_proactive_interval.setRange(1, 1440)
        self.spin_proactive_interval.setValue(30)
        self.spin_proactive_interval.setSuffix(" 分钟")
        self.spin_proactive_interval.setFixedWidth(130)
        self.spin_proactive_interval.setMinimumHeight(34)
        p_row.addWidget(p_lbl)
        p_row.addWidget(self.spin_proactive_interval)

        p_tip = QLabel("（建议设为 15~60 分钟，群内有最新聊天且超过此间隔无人点名时触发）")
        p_tip.setProperty("class", "hint_text")
        p_row.addWidget(p_tip)
        p_row.addStretch()
        p_layout.addLayout(p_row)

        tab_group_layout.addWidget(proactive_card)

        # Repeat Buster Rules & Custom Roast Replies Card
        repeat_card = GlassPanel(variant="card")
        rb_layout = QVBoxLayout(repeat_card)
        rb_layout.setContentsMargins(22, 18, 22, 18)
        rb_layout.setSpacing(10)

        rb_title = QLabel("🔁 群聊复读检测与秒怼规则")
        rb_title.setProperty("class", "section_title")
        rb_layout.addWidget(rb_title)

        self.cb_repeat_buster = QCheckBox("启用群聊复读检测与秒怼（绕过 AI 直接秒回）")
        self.cb_repeat_buster.setStyleSheet("font-weight: 600; color: #ffffff;")
        self.cb_repeat_buster.setChecked(True)
        rb_layout.addWidget(self.cb_repeat_buster)

        rb_desc = QLabel(
            "触发规则：在设定时间窗口内，群内连续出现相同文本（忽略标点与空格）达到触发条数时立即触发，每轮复读仅回复一次。"
        )
        rb_desc.setProperty("class", "hint_text")
        rb_desc.setWordWrap(True)
        rb_layout.addWidget(rb_desc)

        rb_grid = QGridLayout()
        rb_grid.setHorizontalSpacing(16)
        rb_grid.setVerticalSpacing(6)

        cnt_box = QVBoxLayout()
        cnt_box.setSpacing(4)
        cnt_lbl = QLabel("🔢 触发条数")
        cnt_lbl.setStyleSheet("font-weight: 600; color: #ffffff;")
        self.spin_repeat_count = QSpinBox()
        self.spin_repeat_count.setRange(2, 20)
        self.spin_repeat_count.setValue(2)
        self.spin_repeat_count.setSuffix(" 条")
        self.spin_repeat_count.setMinimumHeight(34)
        cnt_box.addWidget(cnt_lbl)
        cnt_box.addWidget(self.spin_repeat_count)
        rb_grid.addLayout(cnt_box, 0, 0)

        win_box = QVBoxLayout()
        win_box.setSpacing(4)
        win_lbl = QLabel("⏳ 检测时间窗口")
        win_lbl.setStyleSheet("font-weight: 600; color: #ffffff;")
        self.spin_repeat_window = QSpinBox()
        self.spin_repeat_window.setRange(10, 3600)
        self.spin_repeat_window.setValue(180)
        self.spin_repeat_window.setSuffix(" 秒")
        self.spin_repeat_window.setMinimumHeight(34)
        win_box.addWidget(win_lbl)
        win_box.addWidget(self.spin_repeat_window)
        rb_grid.addLayout(win_box, 0, 1)

        mode_box = QVBoxLayout()
        mode_box.setSpacing(4)
        mode_lbl = QLabel("🎯 触发回复模式")
        mode_lbl.setStyleSheet("font-weight: 600; color: #ffffff;")
        self.combo_repeat_mode = QComboBox()
        self.combo_repeat_mode.setMinimumHeight(34)
        self.combo_repeat_mode.addItem("随机（50% 跟随复读 / 50% 秒怼）", "random")
        self.combo_repeat_mode.addItem("仅发送秒怼语句", "roast_only")
        self.combo_repeat_mode.addItem("仅跟随复读原话", "echo_only")
        mode_box.addWidget(mode_lbl)
        mode_box.addWidget(self.combo_repeat_mode)
        rb_grid.addLayout(mode_box, 0, 2)

        rb_layout.addLayout(rb_grid)

        roast_lbl = QLabel("💬 自定义秒怼语句库（命中秒怼时随机抽取以下语句，双击条目可编辑）：")
        roast_lbl.setStyleSheet("color: #7c9cc4; font-weight: 500;")
        rb_layout.addWidget(roast_lbl)

        self.list_repeat_roasts = QListWidget()
        self.list_repeat_roasts.setMinimumHeight(120)
        self.list_repeat_roasts.setMaximumHeight(180)
        self.list_repeat_roasts.itemDoubleClicked.connect(self._edit_repeat_roast)
        rb_layout.addWidget(self.list_repeat_roasts)

        roast_row = QHBoxLayout()
        roast_row.setSpacing(8)

        self.edit_repeat_roast = QLineEdit()
        self.edit_repeat_roast.setPlaceholderText("输入自定义秒怼语句，回车或点击添加...")
        self.edit_repeat_roast.setMinimumHeight(34)
        self.edit_repeat_roast.returnPressed.connect(self._add_repeat_roast)
        roast_row.addWidget(self.edit_repeat_roast, stretch=1)

        btn_add_roast = QPushButton("➕ 添加")
        btn_add_roast.setMinimumHeight(34)
        btn_add_roast.setFixedWidth(85)
        btn_add_roast.clicked.connect(self._add_repeat_roast)
        roast_row.addWidget(btn_add_roast)

        btn_edit_roast = QPushButton("✏️ 编辑")
        btn_edit_roast.setMinimumHeight(34)
        btn_edit_roast.setFixedWidth(80)
        btn_edit_roast.clicked.connect(self._edit_repeat_roast)
        roast_row.addWidget(btn_edit_roast)

        btn_del_roast = QPushButton("🗑️ 移除选中")
        btn_del_roast.setProperty("class", "btn_danger")
        btn_del_roast.setMinimumHeight(34)
        btn_del_roast.setFixedWidth(95)
        btn_del_roast.clicked.connect(self._remove_repeat_roast)
        roast_row.addWidget(btn_del_roast)

        btn_reset_roast = QPushButton("↩️ 恢复默认")
        btn_reset_roast.setMinimumHeight(34)
        btn_reset_roast.setFixedWidth(95)
        btn_reset_roast.clicked.connect(self._reset_repeat_roasts)
        roast_row.addWidget(btn_reset_roast)

        rb_layout.addLayout(roast_row)
        tab_group_layout.addWidget(repeat_card)

        # Meme Output Probability Card
        meme_card = GlassPanel(variant="card")
        meme_layout = QVBoxLayout(meme_card)
        meme_layout.setContentsMargins(22, 18, 22, 18)
        meme_layout.setSpacing(10)

        meme_title = QLabel("😄 表情包输出概率控制")
        meme_title.setProperty("class", "section_title")
        meme_layout.addWidget(meme_title)

        self.cb_memes_enabled = QCheckBox("启用 AI 回复附带表情包")
        self.cb_memes_enabled.setStyleSheet("font-weight: 600; color: #ffffff;")
        self.cb_memes_enabled.setChecked(True)
        meme_layout.addWidget(self.cb_memes_enabled)

        meme_prob_row = QHBoxLayout()
        meme_prob_row.setSpacing(12)
        meme_prob_lbl = QLabel("表情包输出概率:")
        meme_prob_lbl.setStyleSheet("color: #7c9cc4; font-weight: 500;")
        meme_prob_row.addWidget(meme_prob_lbl)

        self.slider_meme_prob = QSlider(Qt.Horizontal)
        self.slider_meme_prob.setRange(0, 100)
        self.slider_meme_prob.setTickInterval(10)
        self.slider_meme_prob.setTickPosition(QSlider.TicksBelow)
        self.slider_meme_prob.setValue(35)
        meme_prob_row.addWidget(self.slider_meme_prob, stretch=1)

        self.spin_meme_prob = QSpinBox()
        self.spin_meme_prob.setRange(0, 100)
        self.spin_meme_prob.setSuffix(" %")
        self.spin_meme_prob.setFixedWidth(90)
        self.spin_meme_prob.setMinimumHeight(34)
        self.spin_meme_prob.setValue(35)
        meme_prob_row.addWidget(self.spin_meme_prob)

        self.slider_meme_prob.valueChanged.connect(self.spin_meme_prob.setValue)
        self.spin_meme_prob.valueChanged.connect(self.slider_meme_prob.setValue)

        def _toggle_meme_prob_controls(checked: bool):
            self.slider_meme_prob.setEnabled(checked)
            self.spin_meme_prob.setEnabled(checked)

        self.cb_memes_enabled.toggled.connect(_toggle_meme_prob_controls)
        meme_layout.addLayout(meme_prob_row)

        meme_tip = QLabel("0% 表示不附带表情包，100% 表示每次输出表情标签都发图（建议 20%~40%）；快捷问答标签的语录/图片不受此概率限制。")
        meme_tip.setProperty("class", "hint_text")
        meme_tip.setWordWrap(True)
        meme_layout.addWidget(meme_tip)

        tab_group_layout.addWidget(meme_card)

        # Diary Settings Card
        diary_card = GlassPanel(variant="card")
        d_layout = QVBoxLayout(diary_card)
        d_layout.setContentsMargins(22, 18, 22, 18)
        d_layout.setSpacing(10)

        d_title = QLabel("📖 群聊每日日记自动归档")
        d_title.setProperty("class", "section_title")
        d_layout.addWidget(d_title)

        self.cb_diary = QCheckBox("开启群聊每日日记自动归档")
        self.cb_diary.setStyleSheet("font-weight: 600; color: #ffffff;")
        self.cb_diary.setChecked(True)
        d_layout.addWidget(self.cb_diary)

        d_desc = QLabel("每日自动将所有群聊按日期与群名称整理归档为本地 Markdown 格式文件。")
        d_desc.setProperty("class", "hint_text")
        d_layout.addWidget(d_desc)

        d_path_row = QHBoxLayout()
        d_path_row.setSpacing(10)
        d_path_lbl = QLabel("日记保存目录:")
        d_path_lbl.setStyleSheet("color: #7c9cc4; font-weight: 500;")
        self.edit_diary_dir = QLineEdit()
        self.edit_diary_dir.setPlaceholderText(f"留空默认保存在 {runtime_paths.get_diary_dir()}")
        self.edit_diary_dir.setMinimumHeight(34)

        btn_browse_diary = QPushButton("📁 浏览目录...")
        btn_browse_diary.setFixedWidth(110)
        btn_browse_diary.setMinimumHeight(34)
        btn_browse_diary.clicked.connect(self._browse_diary_dir)

        d_path_row.addWidget(d_path_lbl)
        d_path_row.addWidget(self.edit_diary_dir, stretch=1)
        d_path_row.addWidget(btn_browse_diary)
        d_layout.addLayout(d_path_row)

        tab_group_layout.addWidget(diary_card)

        tab_group_layout.addStretch()
        tabs.addTab(self._wrap_in_scroll(tab_group_content), "群聊与日记")

        # ==========================================
        # Tab 3: Blocklist
        # ==========================================
        tab_block_content = QWidget()
        tab_block_layout = QVBoxLayout(tab_block_content)
        tab_block_layout.setContentsMargins(18, 16, 18, 16)
        tab_block_layout.setSpacing(16)

        block_box = self._create_list_editor(
            title_text="🚫 消息屏蔽黑名单 (命中的联系人/公众号/群聊将被静默丢弃)",
            hint_text="黑名单中的对象发来的任何消息都将被直接丢弃，不记日记、不触发 AI 推理：",
            picker_mode="all"
        )
        self.list_blocklist = block_box["list"]
        self.edit_block_input = block_box["input"]
        tab_block_layout.addWidget(block_box["frame"])

        tab_block_layout.addStretch()
        tabs.addTab(self._wrap_in_scroll(tab_block_content), "屏蔽名单")

        # ==========================================
        # Tab 4: Tag Macros
        # ==========================================
        tab_tags_content = QWidget()
        tab_tags_layout = QVBoxLayout(tab_tags_content)
        tab_tags_layout.setContentsMargins(18, 16, 18, 16)
        tab_tags_layout.setSpacing(16)

        # Tag Info Card
        tag_info_card = GlassPanel(variant="card")
        ti_layout = QVBoxLayout(tag_info_card)
        ti_layout.setContentsMargins(22, 18, 22, 18)
        ti_layout.setSpacing(8)

        ti_title = QLabel("💡 快捷问答标签功能说明")
        ti_title.setProperty("class", "section_title")
        ti_desc = QLabel(
            "• 微信端收录：主人在微信群中引用任意文本或图片发送「标记【xx】」，机器人会自动收录。\n"
            "• 秒级触发：后续任何群友或联系人发送【xx】时，机器人将绕过模型思考，秒级直接输出预设文本或发送图片。"
        )
        ti_desc.setProperty("class", "hint_text")
        ti_layout.addWidget(ti_title)
        ti_layout.addWidget(ti_desc)
        tab_tags_layout.addWidget(tag_info_card)

        # Tag Table Card
        tag_tbl_card = GlassPanel(variant="card")
        tt_layout = QVBoxLayout(tag_tbl_card)
        tt_layout.setContentsMargins(22, 18, 22, 18)
        tt_layout.setSpacing(10)

        tt_title = QLabel("📚 已收录标签列表")
        tt_title.setProperty("class", "section_title")
        tt_layout.addWidget(tt_title)

        self.tag_table = QTableWidget()
        self.tag_table.setColumnCount(5)
        self.tag_table.setHorizontalHeaderLabels(["标签名", "类型", "预设内容 / 文件路径", "添加人", "添加时间"])
        self.tag_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.tag_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tag_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.tag_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.tag_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.tag_table.setMinimumHeight(240)
        self.tag_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.tag_table.setSelectionMode(QTableWidget.SingleSelection)
        tt_layout.addWidget(self.tag_table)
        tab_tags_layout.addWidget(tag_tbl_card)

        # Add / Edit Tag Card
        tag_add_card = GlassPanel(variant="card")
        ta_layout = QVBoxLayout(tag_add_card)
        ta_layout.setContentsMargins(22, 18, 22, 18)
        ta_layout.setSpacing(10)

        ta_title = QLabel("➕ 手动录入与创建新标签")
        ta_title.setProperty("class", "section_title")
        ta_layout.addWidget(ta_title)

        # Row 1: Name + Content + Browse
        row1 = QHBoxLayout()
        row1.setSpacing(10)

        lbl_tname = QLabel("标签名称:")
        lbl_tname.setStyleSheet("color: #7c9cc4; font-weight: 500;")
        self.edit_new_tag_name = QLineEdit()
        self.edit_new_tag_name.setPlaceholderText("例如: 进群须知 或 攻略")
        self.edit_new_tag_name.setFixedWidth(180)
        self.edit_new_tag_name.setMinimumHeight(34)

        lbl_tcontent = QLabel("回复内容 / 图片路径:")
        lbl_tcontent.setStyleSheet("color: #7c9cc4; font-weight: 500;")
        self.edit_new_tag_content = QLineEdit()
        self.edit_new_tag_content.setPlaceholderText("输入预设文字回复，或点击右侧选择图片...")
        self.edit_new_tag_content.setMinimumHeight(34)

        btn_browse_img = QPushButton("🖼️ 选择图片...")
        btn_browse_img.setFixedWidth(110)
        btn_browse_img.setMinimumHeight(34)
        btn_browse_img.clicked.connect(self._browse_tag_image)

        row1.addWidget(lbl_tname)
        row1.addWidget(self.edit_new_tag_name)
        row1.addWidget(lbl_tcontent)
        row1.addWidget(self.edit_new_tag_content, stretch=1)
        row1.addWidget(btn_browse_img)
        ta_layout.addLayout(row1)

        # Row 2: Actions
        row2 = QHBoxLayout()
        row2.setSpacing(10)
        row2.addStretch()

        btn_add_tag = QPushButton("➕ 添加标签")
        btn_add_tag.setFixedWidth(110)
        btn_add_tag.setMinimumHeight(34)
        btn_add_tag.clicked.connect(self._add_gui_tag)

        btn_del_tag = QPushButton("🗑️ 删除选中")
        btn_del_tag.setProperty("class", "btn_danger")
        btn_del_tag.setFixedWidth(110)
        btn_del_tag.setMinimumHeight(34)
        btn_del_tag.clicked.connect(self._delete_gui_tag)

        btn_refresh_tags = QPushButton("🔄 刷新表格")
        btn_refresh_tags.setFixedWidth(100)
        btn_refresh_tags.setMinimumHeight(34)
        btn_refresh_tags.clicked.connect(self._refresh_tag_table)

        row2.addWidget(btn_add_tag)
        row2.addWidget(btn_del_tag)
        row2.addWidget(btn_refresh_tags)
        ta_layout.addLayout(row2)

        tab_tags_layout.addWidget(tag_add_card)

        tab_tags_layout.addStretch()
        tabs.addTab(self._wrap_in_scroll(tab_tags_content), "标签问答库")

        self.tabs = tabs
        self.tabs.setCurrentIndex(1)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        main_layout.addWidget(self.tabs)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_tag_table()

    def _on_tab_changed(self, _index: int):
        self._refresh_tag_table()

    def _create_list_editor(self, title_text: str, hint_text: str = "", picker_mode: Optional[str] = None) -> dict:
        frame = GlassPanel(variant="card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(10)

        lbl_title = QLabel(title_text)
        lbl_title.setProperty("class", "section_title")
        layout.addWidget(lbl_title)

        if hint_text:
            lbl_hint = QLabel(hint_text)
            lbl_hint.setProperty("class", "hint_text")
            lbl_hint.setWordWrap(True)
            layout.addWidget(lbl_hint)

        list_widget = QListWidget()
        list_widget.setMinimumHeight(110)
        list_widget.setMaximumHeight(160)
        layout.addWidget(list_widget)

        input_row = QHBoxLayout()
        input_row.setSpacing(8)

        edit_input = QLineEdit()
        edit_input.setPlaceholderText(
            "手动输入昵称或 ID..." if not picker_mode else (
                "选择或手动输入群聊名称 / ID..." if picker_mode == "group" else "选择或手动输入联系人 / 群聊..."
            )
        )
        edit_input.setMinimumHeight(34)
        input_row.addWidget(edit_input, stretch=1)

        if picker_mode:
            btn_pick = QPushButton("👥 从微信选择...")
            btn_pick.setMinimumHeight(34)
            btn_pick.setFixedWidth(115)
            input_row.addWidget(btn_pick)

            def _pick():
                from ui.chat_picker_dialog import ChatPickerDialog
                picked = ChatPickerDialog.pick_chat(
                    self, self.coordinator, mode=picker_mode,
                    title=f"从微信选择并添加 - {title_text[:12]}"
                )
                if picked:
                    cid = picked["id"]
                    for i in range(list_widget.count()):
                        if list_widget.item(i).text() == cid:
                            return
                    list_widget.addItem(cid)

            btn_pick.clicked.connect(_pick)

        btn_add = QPushButton("➕ 添加")
        btn_add.setMinimumHeight(34)
        btn_add.setFixedWidth(85)
        input_row.addWidget(btn_add)

        btn_remove = QPushButton("🗑️ 移除选中")
        btn_remove.setProperty("class", "btn_danger")
        btn_remove.setMinimumHeight(34)
        btn_remove.setFixedWidth(95)
        input_row.addWidget(btn_remove)

        layout.addLayout(input_row)

        def _add():
            t = edit_input.text().strip()
            if t:
                for i in range(list_widget.count()):
                    if list_widget.item(i).text() == t:
                        return
                list_widget.addItem(t)
                edit_input.clear()

        def _remove():
            for item in list_widget.selectedItems():
                list_widget.takeItem(list_widget.row(item))

        btn_add.clicked.connect(_add)
        btn_remove.clicked.connect(_remove)
        edit_input.returnPressed.connect(_add)

        return {"frame": frame, "list": list_widget, "input": edit_input}

    def _browse_diary_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择日记保存目录")
        if d:
            self.edit_diary_dir.setText(d)

    def _add_repeat_roast(self):
        t = self.edit_repeat_roast.text().strip()
        if not t:
            return
        for i in range(self.list_repeat_roasts.count()):
            if self.list_repeat_roasts.item(i).text().strip() == t:
                self.edit_repeat_roast.clear()
                return
        self.list_repeat_roasts.addItem(t)
        self.edit_repeat_roast.clear()

    def _edit_repeat_roast(self, item=None):
        target_item = item if (item is not None and not isinstance(item, bool)) else self.list_repeat_roasts.currentItem()
        if target_item is None:
            QMessageBox.information(self, "提示", "请先选择要编辑的秒怼语句！")
            return
        new_text, ok = QInputDialog.getText(
            self, "编辑秒怼语句", "修改触发复读秒怼时的回复内容:", text=target_item.text()
        )
        if not ok:
            return
        cleaned = new_text.strip()
        if not cleaned:
            return
        for i in range(self.list_repeat_roasts.count()):
            other = self.list_repeat_roasts.item(i)
            if other is not target_item and other.text().strip() == cleaned:
                QMessageBox.information(self, "提示", "该秒怼语句已存在。")
                return
        target_item.setText(cleaned)

    def _remove_repeat_roast(self):
        for item in self.list_repeat_roasts.selectedItems():
            self.list_repeat_roasts.takeItem(self.list_repeat_roasts.row(item))

    def _reset_repeat_roasts(self):
        self.list_repeat_roasts.clear()
        for line in DEFAULT_REPEAT_ROASTS:
            self.list_repeat_roasts.addItem(line)

    def _load_data(self):
        # Perms
        self.cb_stranger_only.setChecked(self.config_mgr.get("permissions", "stranger_chat_only", True))

        self.list_masters.clear()
        for m in self.config_mgr.get("permissions", "masters", []):
            self.list_masters.addItem(str(m))

        self.list_whitelist.clear()
        for w in self.config_mgr.get("permissions", "inbound_whitelist", []):
            self.list_whitelist.addItem(str(w))

        # Group
        self.spin_group_context.setValue(self.config_mgr.get("group_chat", "context_history_count", 6))
        self.spin_reply_interval.setValue(int(self.config_mgr.get("group_chat", "reply_interval_seconds", 30)))
        self.spin_max_hourly.setValue(int(self.config_mgr.get("group_chat", "max_replies_per_hour", 6)))

        self.list_aliases.clear()
        for a in self.config_mgr.get("group_chat", "aliases", []):
            self.list_aliases.addItem(str(a))

        self.list_active_groups.clear()
        for g in self.config_mgr.get("group_chat", "active_groups", []):
            self.list_active_groups.addItem(str(g))

        self.cb_diary.setChecked(self.config_mgr.get("group_chat", "diary_enabled", True))
        self.edit_diary_dir.setText(self.config_mgr.get("group_chat", "diary_dir", ""))

        proactive = self.config_mgr.get("group_chat", "proactive_chat", {})
        self.cb_proactive.setChecked(bool(proactive.get("enabled", False)))
        self.spin_proactive_interval.setValue(int(proactive.get("interval_minutes", 30)))

        # Repeat Buster
        repeat_cfg = self.config_mgr.get("group_chat", "repeat_buster", {}) or {}
        self.cb_repeat_buster.setChecked(bool(repeat_cfg.get("enabled", True)))
        self.spin_repeat_count.setValue(max(2, int(repeat_cfg.get("trigger_count", 2) or 2)))
        self.spin_repeat_window.setValue(max(10, int(repeat_cfg.get("window_seconds", 180) or 180)))
        mode_val = str(repeat_cfg.get("mode", "random") or "random")
        mode_idx = self.combo_repeat_mode.findData(mode_val)
        self.combo_repeat_mode.setCurrentIndex(mode_idx if mode_idx >= 0 else 0)

        self.list_repeat_roasts.clear()
        roast_items = repeat_cfg.get("roast_replies")
        if not isinstance(roast_items, list):
            roast_items = DEFAULT_REPEAT_ROASTS
        for r_line in roast_items:
            cleaned = str(r_line).strip()
            if cleaned:
                self.list_repeat_roasts.addItem(cleaned)

        # Memes probability
        memes_enabled = bool(self.config_mgr.get("memes", "enabled", True))
        try:
            meme_prob = int(round(float(self.config_mgr.get("memes", "send_probability", 35))))
        except Exception:
            meme_prob = 35
        meme_prob = max(0, min(100, meme_prob))
        self.cb_memes_enabled.setChecked(memes_enabled)
        self.spin_meme_prob.setValue(meme_prob)
        self.slider_meme_prob.setValue(meme_prob)
        self.slider_meme_prob.setEnabled(memes_enabled)
        self.spin_meme_prob.setEnabled(memes_enabled)

        # Blocklist
        self.list_blocklist.clear()
        for b in self.config_mgr.get("permissions", "blocklist", []):
            self.list_blocklist.addItem(str(b))

        # Tags
        self._refresh_tag_table()

    def _save_data(self):
        masters = [self.list_masters.item(i).text() for i in range(self.list_masters.count())]
        whitelist = [self.list_whitelist.item(i).text() for i in range(self.list_whitelist.count())]
        blocklist = [self.list_blocklist.item(i).text() for i in range(self.list_blocklist.count())]
        aliases = [self.list_aliases.item(i).text() for i in range(self.list_aliases.count())]
        active_groups = [self.list_active_groups.item(i).text() for i in range(self.list_active_groups.count())]

        self.config_mgr.update_section("permissions", {
            "stranger_chat_only": self.cb_stranger_only.isChecked(),
            "masters": masters,
            "inbound_whitelist": whitelist,
            "blocklist": blocklist
        }, auto_save=False)

        proactive_cfg = {
            "enabled": self.cb_proactive.isChecked(),
            "interval_minutes": self.spin_proactive_interval.value()
        }

        roast_replies = [
            self.list_repeat_roasts.item(i).text().strip()
            for i in range(self.list_repeat_roasts.count())
            if self.list_repeat_roasts.item(i).text().strip()
        ]
        repeat_buster_cfg = {
            "enabled": self.cb_repeat_buster.isChecked(),
            "trigger_count": self.spin_repeat_count.value(),
            "window_seconds": self.spin_repeat_window.value(),
            "mode": self.combo_repeat_mode.currentData() or "random",
            "roast_replies": roast_replies,
        }

        self.config_mgr.update_section("memes", {
            "enabled": self.cb_memes_enabled.isChecked(),
            "send_probability": self.spin_meme_prob.value(),
        }, auto_save=False)

        self.config_mgr.update_section("group_chat", {
            "context_history_count": self.spin_group_context.value(),
            "reply_interval_seconds": float(self.spin_reply_interval.value()),
            "max_replies_per_hour": self.spin_max_hourly.value(),
            "aliases": aliases,
            "active_groups": active_groups,
            "diary_enabled": self.cb_diary.isChecked(),
            "diary_dir": self.edit_diary_dir.text().strip(),
            "proactive_chat": proactive_cfg,
            "repeat_buster": repeat_buster_cfg,
        }, auto_save=True)

        QMessageBox.information(self, "成功", "全部规则已成功保存！")
        self.saved.emit()

    def _browse_tag_image(self):
        f, _ = QFileDialog.getOpenFileName(self, "选择标签图片", "", "图片文件 (*.jpg *.png *.jpeg *.gif *.webp)")
        if f:
            self.edit_new_tag_content.setText(f)

    def _add_gui_tag(self):
        tag_name = self.edit_new_tag_name.text().strip()
        tag_val = self.edit_new_tag_content.text().strip()
        if not tag_name:
            QMessageBox.warning(self, "提示", "请输入标签名！")
            return
        if not tag_val:
            QMessageBox.warning(self, "提示", "请输入文本内容或选择图片路径！")
            return

        tag_type = "image" if os.path.exists(tag_val) and os.path.isfile(tag_val) else "text"
        ok = self.tag_mgr.add_tag(tag=tag_name, tag_type=tag_type, content=tag_val, created_by="GUI管理员")
        if ok:
            self.edit_new_tag_name.clear()
            self.edit_new_tag_content.clear()
            self._refresh_tag_table()
            QMessageBox.information(self, "成功", f"标签【{tag_name}】已成功添加！")
        else:
            QMessageBox.warning(self, "失败", "添加标签失败")

    def _delete_gui_tag(self):
        selected_rows = sorted(set(index.row() for index in self.tag_table.selectedIndexes()), reverse=True)
        if not selected_rows:
            QMessageBox.information(self, "提示", "请先在表格中选择要删除的标签行！")
            return

        for r in selected_rows:
            item = self.tag_table.item(r, 0)
            if item:
                tag_name = item.text()
                self.tag_mgr.delete_tag(tag_name)
        self._refresh_tag_table()
        QMessageBox.information(self, "成功", "选中的标签已删除！")

    def _refresh_tag_table(self):
        self.tag_mgr.load()
        tags = self.tag_mgr.list_tags()
        self.tag_table.setRowCount(len(tags))
        for row, t in enumerate(tags):
            self.tag_table.setItem(row, 0, QTableWidgetItem(str(t.get("tag", ""))))
            if t.get("type") == "image":
                type_label = "图片"
            elif t.get("card_path"):
                type_label = "语录图"
            else:
                type_label = "文本"
            self.tag_table.setItem(row, 1, QTableWidgetItem(type_label))
            self.tag_table.setItem(row, 2, QTableWidgetItem(str(t.get("content", ""))))
            self.tag_table.setItem(row, 3, QTableWidgetItem(str(t.get("created_by", ""))))
            self.tag_table.setItem(row, 4, QTableWidgetItem(str(t.get("created_at", ""))))
