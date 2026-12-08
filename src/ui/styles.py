#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Night Optical Glassmorphism QSS Stylesheet
Colors:
  - Night Deep:  #060a13
  - Night:       #0b1322
  - Night Steel: #16233a
  - Moon Steel:  #33517a
  - Moonlight:   #7c9cc4
  - Champagne:   #e4b863 (Exclusive Accent for Primary CTA & Key Spotlight)
  - Glass Fill:  rgba(255, 255, 255, 0.08)
"""

DARK_THEME_QSS = """
/* Base Window & Dialogs */
QMainWindow {
    background-color: #060a13;
    color: #ffffff;
    font-family: "Inter", "SF Pro Display", "Segoe UI Variable Display", "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei", sans-serif;
    font-size: 14px;
}

QDialog, QMessageBox, QInputDialog {
    background-color: #0b1322;
    color: #ffffff;
    font-family: "Inter", "SF Pro Display", "Segoe UI Variable Display", "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei", sans-serif;
    font-size: 14px;
}

QWidget {
    color: #ffffff;
    background-color: transparent;
    font-family: "Inter", "SF Pro Display", "Segoe UI Variable Display", "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei", sans-serif;
}

/* Translucent Glass Sidebar */
QWidget#sidebar {
    background-color: rgba(255, 255, 255, 0.04);
    border-right: 1px solid rgba(255, 255, 255, 0.10);
}

QListWidget#nav_bar {
    background-color: transparent;
    border: none;
    padding: 4px 0px;
    outline: none;
}

QListWidget#nav_bar::item {
    height: 42px;
    border-radius: 16px;
    padding-left: 14px;
    color: #7c9cc4;
    font-size: 14px;
    font-weight: 500;
    margin: 3px 2px;
    border: 1px solid transparent;
}

QListWidget#nav_bar::item:hover {
    background-color: rgba(255, 255, 255, 0.07);
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 0.12);
}

QListWidget#nav_bar::item:selected {
    background-color: rgba(255, 255, 255, 0.12);
    color: #ffffff;
    font-weight: 600;
    border: 1px solid rgba(228, 184, 99, 0.45);
}

/* Fallback Optical Glass Frames */
QFrame.card_frame {
    background-color: rgba(255, 255, 255, 0.08);
    border: 1px solid rgba(255, 255, 255, 0.15);
    border-top: 1px solid rgba(255, 255, 255, 0.22);
    border-bottom: 1px solid rgba(2, 6, 16, 0.42);
    border-radius: 24px;
    padding: 16px;
}

QFrame.stat_card {
    background-color: rgba(255, 255, 255, 0.05);
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-top: 1px solid rgba(255, 255, 255, 0.20);
    border-bottom: 1px solid rgba(2, 6, 16, 0.40);
    border-radius: 16px;
    padding: 16px;
}

/* Typography Scale */
QLabel.eyebrow_label {
    font-size: 11px;
    font-weight: 500;
    color: #7c9cc4;
    letter-spacing: 2px;
}

QLabel.view_title {
    font-size: 24px;
    font-weight: 600;
    color: #ffffff;
    letter-spacing: -0.3px;
}

QLabel.section_title {
    font-size: 15px;
    font-weight: 600;
    color: #ffffff;
    margin-top: 2px;
    margin-bottom: 2px;
}

QLabel.hint_text {
    font-size: 12.5px;
    font-weight: 400;
    color: #7c9cc4;
}

/* Glass Buttons */
QPushButton {
    background-color: rgba(255, 255, 255, 0.07);
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-top: 1px solid rgba(255, 255, 255, 0.24);
    border-bottom: 1px solid rgba(2, 6, 16, 0.38);
    border-radius: 16px;
    padding: 8px 18px;
    font-size: 13.5px;
    font-weight: 500;
    min-height: 22px;
}

QPushButton:hover {
    background-color: rgba(255, 255, 255, 0.14);
    border-color: rgba(255, 255, 255, 0.30);
}

QPushButton:pressed {
    background-color: rgba(255, 255, 255, 0.05);
}

QPushButton:disabled {
    background-color: rgba(255, 255, 255, 0.03);
    border-color: rgba(255, 255, 255, 0.06);
    color: #33517a;
}

/* Champagne CTA Pill (Single Primary Action per Page) */
QPushButton.btn_primary, QPushButton.btn_success {
    background-color: #e4b863;
    color: #060a13;
    border: 1px solid rgba(255, 255, 255, 0.22);
    border-radius: 19px;
    padding: 8px 24px;
    font-size: 14px;
    font-weight: 600;
    min-height: 24px;
}

QPushButton.btn_primary:hover, QPushButton.btn_success:hover {
    background-color: #ecc577;
    border-color: rgba(255, 255, 255, 0.45);
}

QPushButton.btn_primary:pressed, QPushButton.btn_success:pressed {
    background-color: #d4a650;
}

/* Restrained Destructive Glass Button */
QPushButton.btn_danger {
    background-color: rgba(244, 63, 94, 0.13);
    color: #fda4af;
    border: 1px solid rgba(244, 63, 94, 0.32);
    border-radius: 16px;
    font-weight: 500;
}

QPushButton.btn_danger:hover {
    background-color: rgba(244, 63, 94, 0.24);
    border-color: rgba(251, 113, 133, 0.55);
    color: #ffffff;
}

/* Glass Input Controls */
QLineEdit, QComboBox {
    background-color: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.15);
    border-radius: 14px;
    padding: 6px 14px;
    color: #ffffff;
    min-height: 26px;
    font-size: 13.5px;
    selection-background-color: #33517a;
    selection-color: #ffffff;
}

QTextEdit, QPlainTextEdit {
    background-color: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.15);
    border-radius: 14px;
    padding: 10px 14px;
    color: #ffffff;
    min-height: 60px;
    font-size: 13.5px;
    selection-background-color: #33517a;
    selection-color: #ffffff;
}

QSpinBox, QDoubleSpinBox {
    background-color: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.15);
    border-radius: 14px;
    padding: 6px 28px 6px 12px;
    color: #ffffff;
    min-height: 26px;
    font-size: 13.5px;
    font-weight: 500;
    selection-background-color: #33517a;
    selection-color: #ffffff;
}

QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 1px solid rgba(255, 255, 255, 0.42);
    background-color: rgba(255, 255, 255, 0.08);
}

QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    margin-top: 2px;
    margin-right: 2px;
    border-top-right-radius: 12px;
    background-color: rgba(255, 255, 255, 0.05);
}

QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover {
    background-color: rgba(228, 184, 99, 0.25);
}

QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    margin-bottom: 2px;
    margin-right: 2px;
    border-bottom-right-radius: 12px;
    background-color: rgba(255, 255, 255, 0.05);
}

QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background-color: rgba(228, 184, 99, 0.25);
}

QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    width: 0;
    height: 0;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-bottom: 5px solid #7c9cc4;
}

QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    width: 0;
    height: 0;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid #7c9cc4;
}

QComboBox::drop-down {
    border: none;
    width: 26px;
    padding-right: 6px;
}

QComboBox::down-arrow {
    width: 0;
    height: 0;
    border-left: 5px solid transparent;
    border-right: 5px solid transparent;
    border-top: 5px solid #7c9cc4;
}

QComboBox QAbstractItemView {
    background-color: #16233a;
    border: 1px solid rgba(255, 255, 255, 0.18);
    border-radius: 14px;
    selection-background-color: rgba(228, 184, 99, 0.24);
    selection-color: #ffffff;
    color: #ffffff;
    outline: none;
    padding: 6px;
}

/* Unified Optical Glass List Widget */
QListWidget {
    background-color: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 16px;
    padding: 6px;
    outline: none;
}

QListWidget::item {
    min-height: 30px;
    padding: 6px 12px;
    border-radius: 12px;
    margin-bottom: 3px;
    color: #ffffff;
    font-size: 13.5px;
    border: 1px solid transparent;
}

QListWidget::item:hover {
    background-color: rgba(255, 255, 255, 0.08);
}

QListWidget::item:selected {
    background-color: rgba(228, 184, 99, 0.16);
    color: #ffffff;
    border: 1px solid rgba(228, 184, 99, 0.45);
    font-weight: 500;
}

/* Transparent Scroll Areas */
QScrollArea {
    background-color: transparent;
    border: none;
}

QScrollArea > QWidget > QWidget {
    background-color: transparent;
}

/* Checkboxes */
QCheckBox {
    spacing: 10px;
    color: #ffffff;
    font-size: 13.5px;
    font-weight: 500;
}

QCheckBox::indicator {
    width: 19px;
    height: 19px;
    border-radius: 7px;
    border: 1px solid rgba(255, 255, 255, 0.24);
    background-color: rgba(255, 255, 255, 0.05);
}

QCheckBox::indicator:hover {
    border-color: rgba(255, 255, 255, 0.45);
    background-color: rgba(255, 255, 255, 0.10);
}

QCheckBox::indicator:checked {
    background-color: #e4b863;
    border-color: #e4b863;
}

/* Sliders */
QSlider::groove:horizontal {
    height: 6px;
    background-color: rgba(255, 255, 255, 0.10);
    border-radius: 3px;
}

QSlider::sub-page:horizontal {
    background-color: #e4b863;
    border-radius: 3px;
}

QSlider::handle:horizontal {
    background-color: #e4b863;
    border: 2px solid #060a13;
    width: 16px;
    height: 16px;
    margin: -6px 0;
    border-radius: 9px;
}

QSlider::handle:horizontal:hover {
    background-color: #ecc577;
}

/* Optical Glass Tables */
QTableWidget {
    background-color: rgba(255, 255, 255, 0.05);
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 18px;
    gridline-color: rgba(51, 81, 122, 0.28);
    color: #ffffff;
    selection-background-color: rgba(228, 184, 99, 0.18);
    selection-color: #ffffff;
    outline: none;
    padding: 4px;
}

QTableWidget::item {
    padding: 8px 10px;
    border-radius: 8px;
}

QTableWidget::item:hover {
    background-color: rgba(255, 255, 255, 0.06);
}

QTableWidget::item:selected {
    background-color: rgba(228, 184, 99, 0.20);
    color: #ffffff;
}

QHeaderView::section {
    background-color: rgba(22, 35, 58, 0.72);
    color: #7c9cc4;
    padding: 10px 12px;
    border: none;
    border-right: 1px solid rgba(255, 255, 255, 0.06);
    border-bottom: 1px solid rgba(255, 255, 255, 0.12);
    font-weight: 600;
    font-size: 12px;
}

/* Segmented Glass Tabs */
QTabWidget::pane {
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 24px;
    background-color: rgba(255, 255, 255, 0.05);
    top: -1px;
}

QTabBar::tab {
    background-color: rgba(255, 255, 255, 0.04);
    color: #7c9cc4;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-bottom: none;
    border-top-left-radius: 14px;
    border-top-right-radius: 14px;
    padding: 9px 20px;
    margin-right: 6px;
    font-size: 13.5px;
    font-weight: 500;
}

QTabBar::tab:selected {
    background-color: rgba(255, 255, 255, 0.12);
    color: #ffffff;
    border: 1px solid rgba(228, 184, 99, 0.45);
    border-bottom: none;
    font-weight: 600;
}

QTabBar::tab:hover:!selected {
    background-color: rgba(255, 255, 255, 0.08);
    color: #ffffff;
}

/* Capsule Scrollbars */
QScrollBar:vertical {
    background-color: transparent;
    width: 8px;
    margin: 4px 2px 4px 0;
    border-radius: 4px;
}

QScrollBar::handle:vertical {
    background-color: rgba(124, 156, 196, 0.28);
    min-height: 28px;
    border-radius: 4px;
}

QScrollBar::handle:vertical:hover {
    background-color: rgba(228, 184, 99, 0.55);
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QScrollBar:horizontal {
    background-color: transparent;
    height: 8px;
    margin: 0 4px 2px 4px;
    border-radius: 4px;
}

QScrollBar::handle:horizontal {
    background-color: rgba(124, 156, 196, 0.28);
    min-width: 28px;
    border-radius: 4px;
}

QScrollBar::handle:horizontal:hover {
    background-color: rgba(228, 184, 99, 0.55);
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}

/* Splitter */
QSplitter::handle {
    background-color: rgba(255, 255, 255, 0.08);
    width: 2px;
    border-radius: 1px;
}

QSplitter::handle:hover {
    background-color: #e4b863;
}
"""
