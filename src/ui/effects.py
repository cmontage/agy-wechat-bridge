#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Night Optical Glassmorphism Effects & Animations
Implements native Windows 11 DWM Acrylic / Mica blur, window rounded corners,
deep-night radial orb backdrop canvas, 3-layer directional optical GlassPanel,
slow optical cross-fade transitions, and Champagne status indicators.
"""

import sys
import ctypes
from ctypes import c_int, byref
from PySide6.QtWidgets import (
    QWidget, QFrame, QStackedWidget, QGraphicsOpacityEffect
)
from PySide6.QtCore import (
    Qt, QPropertyAnimation, QVariantAnimation, QEasingCurve, QTimer, QRectF, QPointF
)
from PySide6.QtGui import (
    QPainter, QColor, QLinearGradient, QRadialGradient, QBrush, QPen, QPainterPath
)


# ==========================================
# Native Windows 10/11 DWM Backdrop & Corners
# ==========================================

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_CAPTION_COLOR = 35
DWMWA_SYSTEMBACKDROP_TYPE = 38

# Backdrop Types (Win11 22H2+)
DWMSBT_AUTO = 0
DWMSBT_NONE = 1
DWMSBT_MAINWINDOW = 2        # Mica
DWMSBT_TRANSIENTWINDOW = 3   # Acrylic (Frosted blur)
DWMSBT_TABBEDWINDOW = 4      # Mica Alt

# Corner Preferences
DWMWCP_DEFAULT = 0
DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2             # Large round corners
DWMWCP_ROUNDSMALL = 3        # Small round corners


def apply_modern_window_effects(hwnd: int, backdrop: str = "acrylic", dark_mode: bool = True, round_corners: bool = True) -> bool:
    """
    Applies Windows 11 native Acrylic/Mica backdrop, immersive dark title bar
    matched to Night Deep (#060a13), and large rounded corners via dwmapi.dll.
    Fails gracefully on older Windows builds without crashing.
    """
    if sys.platform != "win32":
        return False

    try:
        dwm = ctypes.windll.dwmapi
        DwmSetWindowAttribute = dwm.DwmSetWindowAttribute

        if dark_mode:
            val = c_int(1)
            DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, byref(val), ctypes.sizeof(val))

        if round_corners:
            corner_val = c_int(DWMWCP_ROUND)
            DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, byref(corner_val), ctypes.sizeof(corner_val))

        bt = DWMSBT_TRANSIENTWINDOW if backdrop == "acrylic" else DWMSBT_MAINWINDOW
        backdrop_val = c_int(bt)
        hr = DwmSetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, byref(backdrop_val), ctypes.sizeof(backdrop_val))

        # Windows COLORREF is 0x00BBGGRR -> Night Deep #060a13 => 0x00130a06
        caption_color = c_int(0x00130a06)
        DwmSetWindowAttribute(hwnd, DWMWA_CAPTION_COLOR, byref(caption_color), ctypes.sizeof(caption_color))

        return hr == 0
    except Exception:
        return False


# ==========================================
# Night Optical Backdrop & Ambient Orbs
# ==========================================

def paint_night_optical_backdrop(painter: QPainter, rect: QRectF, subtle: bool = False):
    """
    Paint Night Deep (#060a13) -> Night (#0b1322) gradient backdrop
    with large-radius Moon Steel (#33517a), Champagne (#e4b863), and Moonlight (#7c9cc4)
    radial light orbs so translucent glass panels refract real light.
    """
    w = float(rect.width())
    h = float(rect.height())
    if w <= 0 or h <= 0:
        return

    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)

    # 1. Base Deep Night Gradient (#060a13 -> #0b1322)
    base_grad = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
    base_grad.setColorAt(0.0, QColor("#060a13"))
    base_grad.setColorAt(0.55, QColor("#0b1322"))
    base_grad.setColorAt(1.0, QColor("#060a13"))
    painter.fillRect(rect, QBrush(base_grad))

    max_dim = max(w, h)
    scale = 0.72 if subtle else 1.0

    # 2. Top-left Moon Steel Ambient Orb (#33517a)
    c1 = QPointF(rect.left() + w * 0.16, rect.top() + h * 0.18)
    r1 = max_dim * 0.56
    g1 = QRadialGradient(c1, r1)
    g1.setColorAt(0.0, QColor(51, 81, 122, int(86 * scale)))
    g1.setColorAt(0.45, QColor(51, 81, 122, int(36 * scale)))
    g1.setColorAt(1.0, QColor(51, 81, 122, 0))
    painter.fillRect(rect, QBrush(g1))

    # 3. Top-right Champagne Light Orb (#e4b863)
    c2 = QPointF(rect.left() + w * 0.85, rect.top() + h * 0.17)
    r2 = max_dim * 0.44
    g2 = QRadialGradient(c2, r2)
    g2.setColorAt(0.0, QColor(228, 184, 99, int(52 * scale)))
    g2.setColorAt(0.42, QColor(228, 184, 99, int(20 * scale)))
    g2.setColorAt(1.0, QColor(228, 184, 99, 0))
    painter.fillRect(rect, QBrush(g2))

    # 4. Bottom-center/right Moonlight-Steel Orb (#33517a -> #7c9cc4)
    c3 = QPointF(rect.left() + w * 0.60, rect.top() + h * 0.88)
    r3 = max_dim * 0.52
    g3 = QRadialGradient(c3, r3)
    g3.setColorAt(0.0, QColor(124, 156, 196, int(44 * scale)))
    g3.setColorAt(0.45, QColor(51, 81, 122, int(28 * scale)))
    g3.setColorAt(1.0, QColor(22, 35, 58, 0))
    painter.fillRect(rect, QBrush(g3))

    painter.restore()


class NightOpticalCanvas(QWidget):
    """Full-surface Night Optical background container with ambient radial light orbs."""

    def __init__(self, parent=None, subtle: bool = False):
        super().__init__(parent)
        self._subtle = subtle
        self.setAutoFillBackground(False)

    def paintEvent(self, event):
        painter = QPainter(self)
        paint_night_optical_backdrop(painter, QRectF(self.rect()), subtle=self._subtle)
        super().paintEvent(event)


# ==========================================
# Optical Glass Panel (3-Layer Directional Light)
# ==========================================

class GlassPanel(QFrame):
    """
    Optical glass container adhering to Night Optical Glassmorphism:
    - Neutral white translucent fill (5%-14%, never opaque or colored)
    - 1px white border (15% rest -> 30% hover)
    - 3-layer directional lighting: outer deep shadow + top 1px white specular highlight + bottom 1px dark rim
    - 500ms OutExpo hover transition
    """

    _VARIANTS = {
        "card": {
            "radius": 24.0,
            "fill_rest": 0.08,
            "fill_hover": 0.14,
            "border_rest": 0.15,
            "border_hover": 0.30,
            "top_rest": 0.22,
            "top_hover": 0.32,
        },
        "stat": {
            "radius": 16.0,
            "fill_rest": 0.05,
            "fill_hover": 0.11,
            "border_rest": 0.14,
            "border_hover": 0.28,
            "top_rest": 0.20,
            "top_hover": 0.30,
        },
        "panel": {
            "radius": 28.0,
            "fill_rest": 0.07,
            "fill_hover": 0.12,
            "border_rest": 0.15,
            "border_hover": 0.28,
            "top_rest": 0.22,
            "top_hover": 0.30,
        },
    }

    def __init__(self, parent=None, variant: str = "card", interactive: bool = True):
        super().__init__(parent)
        self._variant = variant if variant in self._VARIANTS else "card"
        self._interactive = interactive
        self._hover_progress = 0.0
        self.setObjectName("glass_panel")
        self.setFrameShape(QFrame.NoFrame)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setAutoFillBackground(False)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(500)
        self._anim.setEasingCurve(QEasingCurve.OutExpo)
        self._anim.valueChanged.connect(self._on_anim_value)

    def _on_anim_value(self, value):
        self._hover_progress = float(value)
        self.update()

    def enterEvent(self, event):
        if self._interactive:
            self._anim.stop()
            self._anim.setStartValue(self._hover_progress)
            self._anim.setEndValue(1.0)
            self._anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._interactive:
            self._anim.stop()
            self._anim.setStartValue(self._hover_progress)
            self._anim.setEndValue(0.0)
            self._anim.start()
        super().leaveEvent(event)

    def paintEvent(self, event):
        spec = self._VARIANTS[self._variant]
        t = self._hover_progress
        radius = spec["radius"]

        fill_alpha = spec["fill_rest"] + (spec["fill_hover"] - spec["fill_rest"]) * t
        border_alpha = spec["border_rest"] + (spec["border_hover"] - spec["border_rest"]) * t
        top_alpha = spec["top_rest"] + (spec["top_hover"] - spec["top_rest"]) * t

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        # Leave small outer margin for soft dark elevation shadow
        outer = QRectF(self.rect()).adjusted(2.0, 2.0, -2.0, -3.0)
        if outer.width() <= 4 or outer.height() <= 4:
            return

        # 1. Outer deep shadow layers (rgba(3, 7, 18, ...))
        shadow_steps = [
            (2.5, 1.0, int(14 + 10 * t)),
            (1.5, 0.5, int(28 + 14 * t)),
            (0.6, 0.2, int(46 + 16 * t)),
        ]
        for expand_y, expand_x, alpha in shadow_steps:
            s_rect = outer.adjusted(-expand_x, 0.0, expand_x, expand_y)
            s_path = QPainterPath()
            s_path.addRoundedRect(s_rect, radius + 1.0, radius + 1.0)
            painter.fillPath(s_path, QColor(3, 7, 18, alpha))

        # 2. Neutral translucent white glass fill (5% - 14%)
        panel_path = QPainterPath()
        panel_path.addRoundedRect(outer, radius, radius)
        painter.fillPath(panel_path, QColor(255, 255, 255, int(round(fill_alpha * 255))))

        # 3. Inner directional rim lighting clipped to rounded panel silhouette
        painter.save()
        painter.setClipPath(panel_path)

        # Top inner specular white highlight (22% -> 32%)
        top_rect = outer.adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(255, 255, 255, int(round(top_alpha * 255))), 1.0))
        painter.drawLine(
            QPointF(top_rect.left() + radius * 0.45, top_rect.top() + 0.5),
            QPointF(top_rect.right() - radius * 0.45, top_rect.top() + 0.5),
        )

        # Bottom inner dark rim (35% deep night)
        painter.setPen(QPen(QColor(2, 6, 16, int(round(0.35 * 255))), 1.0))
        painter.drawLine(
            QPointF(top_rect.left() + radius * 0.45, top_rect.bottom() - 0.5),
            QPointF(top_rect.right() - radius * 0.45, top_rect.bottom() - 0.5),
        )
        painter.restore()

        # 4. Crisp 1px outer glass border (15% -> 30%)
        painter.setPen(QPen(QColor(255, 255, 255, int(round(border_alpha * 255))), 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(outer.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


# ==========================================
# Animated Stacked Widget (Optical Cross-Fade)
# ==========================================

class AnimatedStackedWidget(QStackedWidget):
    """
    Smooth slow optical cross-fade animation when switching pages in QStackedWidget.
    Uses OutExpo easing aligned with the 420-500ms glass transition language.
    """

    def __init__(self, parent=None, duration=420):
        super().__init__(parent)
        self.fade_duration = duration
        self._is_animating = False

    def setCurrentIndex(self, index: int):
        if index == self.currentIndex():
            return

        if not self.isVisible() or self._is_animating:
            super().setCurrentIndex(index)
            return

        next_widget = self.widget(index)
        if not next_widget:
            super().setCurrentIndex(index)
            return

        self._is_animating = True

        effect = QGraphicsOpacityEffect(next_widget)
        next_widget.setGraphicsEffect(effect)
        effect.setOpacity(0.0)

        super().setCurrentIndex(index)

        anim = QPropertyAnimation(effect, b"opacity", self)
        anim.setDuration(self.fade_duration)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutExpo)

        def _on_finished():
            next_widget.setGraphicsEffect(None)
            self._is_animating = False

        anim.finished.connect(_on_finished)
        anim.start(QPropertyAnimation.DeleteWhenStopped)


# ==========================================
# Pulsing Breathing Glow Status Dot
# ==========================================

class PulsingStatusDot(QWidget):
    """
    Animated breathing glow status indicator.
    Emits soft optical pulsing ripples when active, static Moon Steel dot when idle.
    """

    def __init__(self, color_hex: str = "#e4b863", is_pulsing: bool = True, parent=None):
        super().__init__(parent)
        self.setFixedSize(22, 22)
        self.color_hex = color_hex
        self.is_pulsing = is_pulsing
        self._phase = 0.0

        self.timer = QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self._tick)
        if self.is_pulsing:
            self.timer.start()

    def set_color(self, color_hex: str, is_pulsing: bool = True):
        self.color_hex = color_hex
        self.is_pulsing = is_pulsing
        if self.is_pulsing and not self.timer.isActive():
            self.timer.start()
        elif not self.is_pulsing and self.timer.isActive():
            self.timer.stop()
            self._phase = 0.0
        self.update()

    def _tick(self):
        self._phase = (self._phase + 0.035) % 1.0
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        center = QPointF(self.width() / 2.0, self.height() / 2.0)
        base_color = QColor(self.color_hex)

        if self.is_pulsing:
            ripple_radius = 5.0 + self._phase * 5.5
            ripple_alpha = int(130 * (1.0 - self._phase))
            ripple_color = QColor(base_color.red(), base_color.green(), base_color.blue(), ripple_alpha)
            painter.setBrush(QBrush(ripple_color))
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(center, ripple_radius, ripple_radius)

        halo_color = QColor(base_color.red(), base_color.green(), base_color.blue(), 65)
        painter.setBrush(QBrush(halo_color))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(center, 6.0, 6.0)

        painter.setBrush(QBrush(base_color))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(center, 4.0, 4.0)

        specular_color = QColor(255, 255, 255, 195)
        painter.setBrush(QBrush(specular_color))
        painter.drawEllipse(QPointF(center.x() - 1.2, center.y() - 1.2), 1.2, 1.2)
