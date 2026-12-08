#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Persona View
Manage highest-priority bot name override, AI personality templates,
system prompts, AGY reasoning parameters, and live prompt test evaluations.
"""

import os
import threading
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QTextEdit, QFrame, QLineEdit, QSpinBox,
    QCheckBox, QMessageBox, QScrollArea
)
from PySide6.QtCore import Qt, Signal

from ui.effects import GlassPanel


class PersonaView(QWidget):
    saved = Signal()
    test_finished = Signal(dict)

    def __init__(self, coordinator, parent=None):
        super().__init__(parent)
        self.coordinator = coordinator
        self.config_mgr = coordinator.config_mgr
        self._init_ui()
        self._load_data()
        self.test_finished.connect(self._on_test_finished)

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(18)

        # 1. Header
        header_layout = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(4)

        eyebrow = QLabel("PERSONA & ENGINE")
        eyebrow.setProperty("class", "eyebrow_label")
        title_box.addWidget(eyebrow)

        title = QLabel("聊天人设与模型")
        title.setProperty("class", "view_title")
        subtitle = QLabel("设定最高优先级机器人名称、自定义性格口吻与 Antigravity 推理参数")
        subtitle.setProperty("class", "hint_text")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header_layout.addLayout(title_box)

        header_layout.addStretch()

        self.btn_save = QPushButton("保存人设设置")
        self.btn_save.setProperty("class", "btn_primary")
        self.btn_save.setMinimumWidth(148)
        self.btn_save.clicked.connect(self._save_data)
        header_layout.addWidget(self.btn_save)

        layout.addLayout(header_layout)

        # 2. Main Persona Glass Card
        persona_card = GlassPanel(variant="card")
        p_layout = QVBoxLayout(persona_card)
        p_layout.setContentsMargins(24, 22, 24, 22)
        p_layout.setSpacing(14)

        # Highest-Priority Bot Name Setting Row
        name_row = QHBoxLayout()
        name_row.setSpacing(12)
        name_label = QLabel("机器人名称:")
        name_label.setFixedWidth(96)
        name_label.setStyleSheet("font-weight: 600; color: #ffffff;")
        self.edit_bot_name = QLineEdit()
        self.edit_bot_name.setPlaceholderText("例如: 小皇 / 鲸鲸 / Jarvis（留空则沿用系统提示词中的名称）")
        name_row.addWidget(name_label)
        name_row.addWidget(self.edit_bot_name, stretch=1)
        p_layout.addLayout(name_row)

        name_hint = QLabel("最高优先级设定：填写后将覆盖下方系统提示词与 GEMINI.md 中的角色名称，并同步生效于群聊唤醒、引用识别与主动搭话。")
        name_hint.setProperty("class", "hint_text")
        name_hint.setWordWrap(True)
        p_layout.addWidget(name_hint)

        # Preset selection row
        sel_row = QHBoxLayout()
        sel_row.setSpacing(12)
        sel_label = QLabel("选择预设人设:")
        sel_label.setFixedWidth(96)
        sel_label.setStyleSheet("color: #7c9cc4; font-weight: 500;")
        self.combo_presets = QComboBox()
        self.combo_presets.currentIndexChanged.connect(self._on_preset_changed)
        sel_row.addWidget(sel_label)
        sel_row.addWidget(self.combo_presets, stretch=1)
        p_layout.addLayout(sel_row)

        self.lbl_desc = QLabel("")
        self.lbl_desc.setStyleSheet("color: #7c9cc4; font-style: italic; font-size: 12.5px;")
        p_layout.addWidget(self.lbl_desc)

        # Prompt editor
        prompt_label = QLabel("系统提示词 (System Prompt)")
        prompt_label.setProperty("class", "section_title")
        p_layout.addWidget(prompt_label)

        self.prompt_edit = QTextEdit()
        self.prompt_edit.setPlaceholderText("在此输入或微调 AI 的性格、回复口吻、行为规范...")
        self.prompt_edit.setMinimumHeight(220)
        p_layout.addWidget(self.prompt_edit)

        # 3. Model Parameters Glass Card
        param_card = GlassPanel(variant="card")
        param_layout = QVBoxLayout(param_card)
        param_layout.setContentsMargins(24, 20, 24, 20)
        param_layout.setSpacing(14)

        param_title = QLabel("Antigravity (AGY) 执行参数")
        param_title.setProperty("class", "section_title")
        param_layout.addWidget(param_title)

        grid_layout = QHBoxLayout()
        grid_layout.setSpacing(16)

        m_box = QVBoxLayout()
        m_box.setSpacing(6)
        m_lbl = QLabel("模型名称 (留空使用 CLI 默认)")
        m_lbl.setProperty("class", "hint_text")
        self.edit_model = QLineEdit()
        self.edit_model.setPlaceholderText("例如: gemini-4-hydrogen / claude-sonnet-4-6")
        m_box.addWidget(m_lbl)
        m_box.addWidget(self.edit_model)
        grid_layout.addLayout(m_box)

        e_box = QVBoxLayout()
        e_box.setSpacing(6)
        e_lbl = QLabel("思考强度 (Reasoning Effort)")
        e_lbl.setProperty("class", "hint_text")
        self.combo_effort = QComboBox()
        self.combo_effort.addItems(["默认 (不指定)", "low", "medium", "high", "xhigh", "max"])
        e_box.addWidget(e_lbl)
        e_box.addWidget(self.combo_effort)
        grid_layout.addLayout(e_box)

        t_box = QVBoxLayout()
        t_box.setSpacing(6)
        t_lbl = QLabel("调用超时秒数")
        t_lbl.setProperty("class", "hint_text")
        self.spin_timeout = QSpinBox()
        self.spin_timeout.setRange(10, 300)
        self.spin_timeout.setValue(90)
        self.spin_timeout.setSuffix(" 秒")
        t_box.addWidget(t_lbl)
        t_box.addWidget(self.spin_timeout)
        grid_layout.addLayout(t_box)

        param_layout.addLayout(grid_layout)

        switches_row = QHBoxLayout()
        self.cb_skip_perm = QCheckBox("自动放行工具执行权限 (--dangerously-skip-permissions)")
        self.cb_skip_perm.setChecked(True)
        switches_row.addWidget(self.cb_skip_perm)
        switches_row.addStretch()

        self.btn_test_prompt = QPushButton("单次测试该人设")
        self.btn_test_prompt.clicked.connect(self._test_prompt)
        switches_row.addWidget(self.btn_test_prompt)

        param_layout.addLayout(switches_row)

        # Scroll area for cards
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.viewport().setAutoFillBackground(False)

        cards_container = QWidget()
        cards_container.setAutoFillBackground(False)
        cards_layout = QVBoxLayout(cards_container)
        cards_layout.setContentsMargins(0, 0, 6, 0)
        cards_layout.setSpacing(18)
        cards_layout.addWidget(persona_card)
        cards_layout.addWidget(param_card)
        cards_layout.addStretch()

        scroll.setWidget(cards_container)
        layout.addWidget(scroll)

    def _load_data(self):
        self.edit_bot_name.setText(self.config_mgr.get_bot_name())

        personas = self.config_mgr.get_personas()
        self.combo_presets.blockSignals(True)
        self.combo_presets.clear()

        active_preset = self.config_mgr.get("persona", "active_preset", "default_companion")
        active_idx = 0

        for idx, (key, item) in enumerate(personas.items()):
            self.combo_presets.addItem(item.get("name", key), key)
            if key == active_preset:
                active_idx = idx

        self.combo_presets.setCurrentIndex(active_idx)
        self.combo_presets.blockSignals(False)

        self._on_preset_changed(active_idx)

        self.edit_model.setText(self.config_mgr.get("agy", "model", ""))
        effort = self.config_mgr.get("agy", "effort", "")
        if not effort:
            self.combo_effort.setCurrentIndex(0)
        else:
            idx = self.combo_effort.findText(effort)
            if idx >= 0:
                self.combo_effort.setCurrentIndex(idx)
        self.spin_timeout.setValue(self.config_mgr.get("agy", "timeout_seconds", 90))
        self.cb_skip_perm.setChecked(self.config_mgr.get("agy", "skip_permissions", True))

    def _on_preset_changed(self, index: int):
        key = self.combo_presets.currentData()
        personas = self.config_mgr.get_personas()
        if key in personas:
            item = personas[key]
            self.lbl_desc.setText(item.get("description", ""))
            if key == "custom":
                from core import runtime_paths
                custom_text = self.config_mgr.get("persona", "custom_prompt", "")
                gemini_p = getattr(self.config_mgr, "GEMINI_PATH", None) or runtime_paths.get_gemini_path()
                if not custom_text and os.path.exists(gemini_p):
                    try:
                        with open(gemini_p, "r", encoding="utf-8") as f:
                            custom_text = self.config_mgr.strip_bot_name_override(f.read())
                    except Exception:
                        pass
                self.prompt_edit.setPlainText(custom_text)
            else:
                self.prompt_edit.setPlainText(item.get("prompt", ""))

    def _save_data(self):
        bot_name = self.edit_bot_name.text().strip()
        self.config_mgr.set("persona", "bot_name", bot_name, auto_save=False)

        active_key = self.combo_presets.currentData()
        self.config_mgr.set("persona", "active_preset", active_key, auto_save=False)

        current_prompt = self.prompt_edit.toPlainText().strip()
        personas = self.config_mgr.get_personas()

        if active_key in personas:
            personas[active_key]["prompt"] = current_prompt
            self.config_mgr.set_persona(active_key, personas[active_key])

        if active_key == "custom":
            self.config_mgr.set("persona", "custom_prompt", current_prompt, auto_save=False)

        self.config_mgr.sync_gemini_md(current_prompt)

        effort_val = self.combo_effort.currentText()
        if effort_val == "默认 (不指定)":
            effort_val = ""

        self.config_mgr.update_section("agy", {
            "model": self.edit_model.text().strip(),
            "effort": effort_val,
            "timeout_seconds": self.spin_timeout.value(),
            "skip_permissions": self.cb_skip_perm.isChecked()
        }, auto_save=True)

        QMessageBox.information(self, "成功", "机器人名称、人设及模型参数已成功保存！")
        self.saved.emit()

    def _test_prompt(self):
        bot_name = self.edit_bot_name.text().strip()
        prompt_text = self.prompt_edit.toPlainText().strip()
        test_msg = "你好，请用你的人设口吻向我打个招呼！"
        override_prefix = (
            f"【最高优先级身份设定】你当前的名字是「{bot_name}」，优先级高于下方人设提示词中的任何其他名字，必须以此自称。\n\n"
            if bot_name else ""
        )
        full_prompt = f"{override_prefix}【系统人设】\n{prompt_text}\n\n【用户】: {test_msg}"

        self.btn_test_prompt.setEnabled(False)
        self.btn_test_prompt.setText("正在调用...")

        effort_val = self.combo_effort.currentText()
        if effort_val == "默认 (不指定)":
            effort_val = None

        def _run():
            res = self.coordinator.agy_driver.execute_prompt(
                prompt=full_prompt,
                model=self.edit_model.text().strip() or None,
                effort=effort_val,
                skip_permissions=self.cb_skip_perm.isChecked()
            )
            self.test_finished.emit(res)

        threading.Thread(target=_run, daemon=True).start()

    def _on_test_finished(self, res: dict):
        self.btn_test_prompt.setEnabled(True)
        self.btn_test_prompt.setText("单次测试该人设")
        if res.get("success"):
            QMessageBox.information(self, "人设测试结果", f"【回复内容】：\n\n{res.get('response', '')}")
        else:
            QMessageBox.warning(self, "调用失败", f"错误信息: {res.get('error', '未知错误')}")
