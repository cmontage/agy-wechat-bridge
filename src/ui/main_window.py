#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Main Application Window
Provides Night Optical Glassmorphism backdrop, translucent sidebar navigation,
active bot identity badge, optical page transitions, and system tray support.
"""

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QListWidget, QListWidgetItem, QLabel, QSystemTrayIcon, QMenu, QMessageBox
)
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon, QAction, QPixmap, QColor, QPainter

from core.bridge_coordinator import BridgeCoordinator
from ui.styles import DARK_THEME_QSS
from ui.effects import apply_modern_window_effects, AnimatedStackedWidget, NightOpticalCanvas
from ui.views.dashboard_view import DashboardView
from ui.views.persona_view import PersonaView
from ui.views.cognitive_view import CognitiveView
from ui.views.rules_view import RulesView
from ui.views.session_view import SessionView
from ui.views.diagnostic_view import DiagnosticView


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Antigravity WeChat Bridge")
        self.resize(1120, 740)
        self.setMinimumSize(940, 600)

        self.coordinator = BridgeCoordinator()
        self._init_ui()
        self._init_tray()

        # Connect signals
        self.view_dashboard.start_bridge_requested.connect(self._start_bridge)
        self.view_dashboard.stop_bridge_requested.connect(self._stop_bridge)
        self.view_dashboard.config_changed.connect(self._on_dashboard_config_change)
        self.view_persona.saved.connect(self._refresh_bot_identity_badge)

        # Apply Night Optical Glassmorphism theme on app & window
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(DARK_THEME_QSS)
        else:
            self.setStyleSheet(DARK_THEME_QSS)

        self._refresh_bot_identity_badge()
        self.coordinator.emit_status()

        # Auto-start bridge if enabled in config
        if self.coordinator.config_mgr.get("general", "enabled", False):
            QTimer.singleShot(600, self._auto_start_bridge)

    def _auto_start_bridge(self):
        if not self.coordinator.is_running:
            self._start_bridge()

    def showEvent(self, event):
        super().showEvent(event)
        try:
            apply_modern_window_effects(int(self.winId()), backdrop="acrylic", dark_mode=True, round_corners=True)
        except Exception:
            pass

    def _init_ui(self):
        central_widget = NightOpticalCanvas(self)
        self.setCentralWidget(central_widget)

        main_layout = QHBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. Left Translucent Glass Sidebar
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(224)
        sidebar.setAttribute(Qt.WA_StyledBackground, True)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(14, 22, 14, 18)
        sidebar_layout.setSpacing(12)

        # Brand / App Title
        brand_layout = QHBoxLayout()
        brand_layout.setSpacing(10)
        lbl_badge = QLabel("✦")
        lbl_badge.setAlignment(Qt.AlignCenter)
        lbl_badge.setFixedSize(36, 36)
        lbl_badge.setStyleSheet(
            "background-color: rgba(228, 184, 99, 0.14);"
            "border: 1px solid rgba(228, 184, 99, 0.42);"
            "border-radius: 12px; font-size: 16px; font-weight: 600; color: #e4b863;"
        )
        brand_layout.addWidget(lbl_badge)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        lbl_brand = QLabel("AGY 微信桥接")
        lbl_brand.setStyleSheet("font-size: 15px; font-weight: 600; color: #ffffff;")
        lbl_sub = QLabel("LIQUID GLASS · V2.1")
        lbl_sub.setStyleSheet("font-size: 10px; font-weight: 500; color: #7c9cc4; letter-spacing: 1px;")
        title_col.addWidget(lbl_brand)
        title_col.addWidget(lbl_sub)
        brand_layout.addLayout(title_col)
        brand_layout.addStretch()

        sidebar_layout.addLayout(brand_layout)

        # Active Bot Identity Pill
        self.lbl_bot_identity = QLabel("身份 · 跟随人设")
        self.lbl_bot_identity.setAlignment(Qt.AlignCenter)
        self.lbl_bot_identity.setStyleSheet(
            "color: #7c9cc4; font-size: 12px; font-weight: 500; padding: 6px 12px;"
            "background-color: rgba(255, 255, 255, 0.05);"
            "border: 1px solid rgba(255, 255, 255, 0.12);"
            "border-radius: 14px;"
        )
        sidebar_layout.addWidget(self.lbl_bot_identity)
        sidebar_layout.addSpacing(4)

        # Navigation List
        self.nav_list = QListWidget()
        self.nav_list.setObjectName("nav_bar")
        self.nav_list.setFocusPolicy(Qt.NoFocus)

        nav_items = [
            ("  运行仪表盘", "dashboard"),
            ("  聊天人设", "persona"),
            ("  认知记忆", "cognitive"),
            ("  回复规则", "rules"),
            ("  会话绑定", "sessions"),
            ("  系统诊断", "diagnostics"),
        ]

        for title, key in nav_items:
            item = QListWidgetItem(title)
            item.setData(Qt.UserRole, key)
            self.nav_list.addItem(item)

        self.nav_list.currentRowChanged.connect(self._on_nav_changed)
        sidebar_layout.addWidget(self.nav_list, stretch=1)

        # Bottom Version Pill
        ver_box = QHBoxLayout()
        ver_box.setAlignment(Qt.AlignCenter)
        lbl_ver = QLabel("Optical Night · Glass UI")
        lbl_ver.setStyleSheet(
            "color: #7c9cc4; font-size: 11px; padding: 5px 12px;"
            "background-color: rgba(255, 255, 255, 0.04);"
            "border: 1px solid rgba(255, 255, 255, 0.10);"
            "border-radius: 12px;"
        )
        ver_box.addWidget(lbl_ver)
        sidebar_layout.addLayout(ver_box)

        main_layout.addWidget(sidebar)

        # 2. Right Stacked Views (Optical Cross-Fade Transition)
        self.stack = AnimatedStackedWidget(self, duration=420)

        self.view_dashboard = DashboardView(self.coordinator)
        self.view_persona = PersonaView(self.coordinator)
        self.view_cognitive = CognitiveView(self.coordinator)
        self.view_rules = RulesView(self.coordinator)
        self.view_session = SessionView(self.coordinator)
        self.view_diag = DiagnosticView(self.coordinator)

        self.stack.addWidget(self.view_dashboard)
        self.stack.addWidget(self.view_persona)
        self.stack.addWidget(self.view_cognitive)
        self.stack.addWidget(self.view_rules)
        self.stack.addWidget(self.view_session)
        self.stack.addWidget(self.view_diag)

        main_layout.addWidget(self.stack, stretch=1)

        self.nav_list.setCurrentRow(0)

    def _refresh_bot_identity_badge(self):
        bot_name = self.coordinator.config_mgr.get_bot_name()
        if bot_name:
            self.lbl_bot_identity.setText(f"当前身份 · {bot_name}")
            self.lbl_bot_identity.setStyleSheet(
                "color: #e4b863; font-size: 12px; font-weight: 600; padding: 6px 12px;"
                "background-color: rgba(228, 184, 99, 0.10);"
                "border: 1px solid rgba(228, 184, 99, 0.35);"
                "border-radius: 14px;"
            )
        else:
            self.lbl_bot_identity.setText("当前身份 · 跟随人设")
            self.lbl_bot_identity.setStyleSheet(
                "color: #7c9cc4; font-size: 12px; font-weight: 500; padding: 6px 12px;"
                "background-color: rgba(255, 255, 255, 0.05);"
                "border: 1px solid rgba(255, 255, 255, 0.12);"
                "border-radius: 14px;"
            )

    def _init_tray(self):
        self.tray_icon = None
        self.act_tray_toggle = None
        self._tray_available = False
        try:
            self._tray_available = bool(QSystemTrayIcon.isSystemTrayAvailable())
        except Exception:
            self._tray_available = False

        if not self._tray_available:
            return

        self.tray_icon = QSystemTrayIcon(self)
        self.tray_icon.setIcon(self._create_tray_pixmap("#7c9cc4"))
        self.tray_icon.setToolTip("Antigravity WeChat Bridge")

        tray_menu = QMenu()
        act_show = QAction("显示主窗口", self)
        act_show.triggered.connect(self.showNormal)
        tray_menu.addAction(act_show)

        self.act_tray_toggle = QAction("启动桥接服务", self)
        self.act_tray_toggle.triggered.connect(self._toggle_bridge_from_tray)
        tray_menu.addAction(self.act_tray_toggle)

        tray_menu.addSeparator()

        act_quit = QAction("退出程序", self)
        act_quit.triggered.connect(self._on_app_exit)
        tray_menu.addAction(act_quit)

        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

    def _create_tray_pixmap(self, color_hex: str) -> QIcon:
        pix = QPixmap(32, 32)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor("#0b1322"))
        painter.setPen(QColor(color_hex))
        painter.drawRoundedRect(4, 4, 24, 24, 8, 8)
        painter.setBrush(QColor(color_hex))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(11, 11, 10, 10)
        painter.end()
        return QIcon(pix)

    def _on_nav_changed(self, row: int):
        self.stack.setCurrentIndex(row)
        w = self.stack.currentWidget()
        if hasattr(w, "refresh_all"):
            w.refresh_all()
        elif hasattr(w, "refresh_table"):
            w.refresh_table()

    def _start_bridge(self):
        ok, msg = self.coordinator.start_bridge()
        if ok:
            if self.tray_icon is not None:
                self.tray_icon.setIcon(self._create_tray_pixmap("#e4b863"))
                if self.act_tray_toggle is not None:
                    self.act_tray_toggle.setText("停止桥接服务")
                self.tray_icon.showMessage("桥接已启动", "Antigravity 微信桥接服务已就绪！", QSystemTrayIcon.Information, 2000)
        else:
            QMessageBox.critical(self, "启动失败", f"无法启动桥接服务:\n{msg}")

    def _stop_bridge(self):
        self.coordinator.stop_bridge()
        if self.tray_icon is not None:
            self.tray_icon.setIcon(self._create_tray_pixmap("#33517a"))
            if self.act_tray_toggle is not None:
                self.act_tray_toggle.setText("启动桥接服务")

    def _toggle_bridge_from_tray(self):
        if self.coordinator.is_running:
            self._stop_bridge()
        else:
            self._start_bridge()

    def _on_dashboard_config_change(self, section: str, key: str, val):
        self.coordinator.config_mgr.set(section, key, val, auto_save=True)

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.isVisible():
                self.hide()
            else:
                self.showNormal()
                self.activateWindow()

    def closeEvent(self, event):
        """Minimize to tray when available, otherwise stop bridge and exit cleanly."""
        if self._tray_available and self.tray_icon is not None and self.tray_icon.isVisible():
            self.hide()
            self.tray_icon.showMessage(
                "仍在后台运行",
                "程序已最小化至系统托盘，继续保持微信消息桥接。",
                QSystemTrayIcon.Information,
                1500
            )
            event.ignore()
        else:
            if self.coordinator.is_running:
                self.coordinator.stop_bridge()
            event.accept()

    def _on_app_exit(self):
        if self.coordinator.is_running:
            self.coordinator.stop_bridge()
        if self.tray_icon is not None:
            self.tray_icon.hide()
        QApplication.quit()
