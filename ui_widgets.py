"""Custom 60fps QPainter widgets and vector icon helpers for Audio Watchdog."""

from __future__ import annotations

import hashlib
import math
from typing import List, Optional, Tuple

from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import ui_theme as T


def _blend(c1: QColor, c2: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(
        int(c1.red() + (c2.red() - c1.red()) * t),
        int(c1.green() + (c2.green() - c1.green()) * t),
        int(c1.blue() + (c2.blue() - c1.blue()) * t),
        int(c1.alpha() + (c2.alpha() - c1.alpha()) * t),
    )


def make_font(size_px: int = 12, weight: int = QFont.Weight.Normal, mono: bool = False) -> QFont:
    t = T.get_theme()
    family = t.mono_family if mono else t.font_family
    f = QFont(family)
    if mono:
        f.setFamilies([t.mono_family, "Consolas", "Courier New"])
        f.setStyleHint(QFont.StyleHint.Monospace)
    else:
        f.setFamilies([t.font_family, "Segoe UI"])
    f.setPixelSize(size_px)
    f.setWeight(weight)
    return f


# ---------------------------------------------------------------------------
# Crisp Vector Icon Painter
# ---------------------------------------------------------------------------
def draw_vector_icon(painter: QPainter, name: str, rect: QRectF, color: QColor, stroke: float = 1.65) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    cx, cy = rect.center().x(), rect.center().y()
    s = min(rect.width(), rect.height())
    r = s * 0.42
    pen = QPen(color, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if name in ("speaker", "speaker_muted"):
        poly = QPainterPath()
        poly.moveTo(cx - r * 0.92, cy - r * 0.34)
        poly.lineTo(cx - r * 0.45, cy - r * 0.34)
        poly.lineTo(cx + r * 0.08, cy - r * 0.78)
        poly.lineTo(cx + r * 0.08, cy + r * 0.78)
        poly.lineTo(cx - r * 0.45, cy + r * 0.34)
        poly.lineTo(cx - r * 0.92, cy + r * 0.34)
        poly.closeSubpath()
        painter.drawPath(poly)
        if name == "speaker":
            w1 = QRectF(cx - r * 0.25, cy - r * 0.42, r * 0.75, r * 0.84)
            painter.drawArc(w1, -48 * 16, 96 * 16)
            w2 = QRectF(cx - r * 0.48, cy - r * 0.76, r * 1.38, r * 1.52)
            painter.drawArc(w2, -45 * 16, 90 * 16)
        else:
            painter.drawLine(QPointF(cx + r * 0.38, cy - r * 0.32), QPointF(cx + r * 0.92, cy + r * 0.32))
            painter.drawLine(QPointF(cx + r * 0.92, cy - r * 0.32), QPointF(cx + r * 0.38, cy + r * 0.32))

    elif name == "close":
        d = r * 0.68
        painter.drawLine(QPointF(cx - d, cy - d), QPointF(cx + d, cy + d))
        painter.drawLine(QPointF(cx + d, cy - d), QPointF(cx - d, cy + d))

    elif name == "settings":
        # Clean minimalist gear
        painter.drawEllipse(QPointF(cx, cy), r * 0.34, r * 0.34)
        painter.drawEllipse(QPointF(cx, cy), r * 0.72, r * 0.72)
        for i in range(6):
            ang = math.radians(i * 60)
            p1 = QPointF(cx + math.cos(ang) * r * 0.72, cy + math.sin(ang) * r * 0.72)
            p2 = QPointF(cx + math.cos(ang) * r * 0.98, cy + math.sin(ang) * r * 0.98)
            painter.drawLine(p1, p2)

    elif name == "expand":
        # Panel expand vertical arrows
        painter.drawRoundedRect(QRectF(cx - r * 0.85, cy - r * 0.85, r * 1.7, r * 1.7), 2.0, 2.0)
        painter.drawLine(QPointF(cx + r * 0.25, cy - r * 0.85), QPointF(cx + r * 0.25, cy + r * 0.85))
        painter.drawLine(QPointF(cx - r * 0.38, cy), QPointF(cx - r * 0.05, cy))
        painter.drawLine(QPointF(cx - r * 0.22, cy - r * 0.22), QPointF(cx - r * 0.04, cy))
        painter.drawLine(QPointF(cx - r * 0.22, cy + r * 0.22), QPointF(cx - r * 0.04, cy))

    elif name == "collapse":
        painter.drawRoundedRect(QRectF(cx - r * 0.85, cy - r * 0.85, r * 1.7, r * 1.7), 2.0, 2.0)
        painter.drawLine(QPointF(cx - r * 0.85, cy + r * 0.15), QPointF(cx + r * 0.85, cy + r * 0.15))
        painter.drawLine(QPointF(cx + r * 0.15, cy - r * 0.45), QPointF(cx + r * 0.15, cy - r * 0.12))

    elif name in ("pin", "pin_filled"):
        painter.translate(cx, cy)
        painter.rotate(35)
        path = QPainterPath()
        path.moveTo(-r * 0.45, -r * 0.72)
        path.lineTo(r * 0.45, -r * 0.72)
        path.lineTo(r * 0.32, -r * 0.08)
        path.lineTo(r * 0.62, r * 0.18)
        path.lineTo(-r * 0.62, r * 0.18)
        path.lineTo(-r * 0.32, -r * 0.08)
        path.closeSubpath()
        if name == "pin_filled":
            painter.setBrush(color)
        painter.drawPath(path)
        painter.drawLine(QPointF(0, r * 0.18), QPointF(0, r * 0.88))

    elif name == "sliders":
        ys = (cy - r * 0.56, cy, cy + r * 0.56)
        xs = (cx - r * 0.25, cx + r * 0.35, cx - r * 0.1)
        for y, kx in zip(ys, xs):
            painter.drawLine(QPointF(cx - r * 0.85, y), QPointF(kx - r * 0.24, y))
            painter.drawLine(QPointF(kx + r * 0.24, y), QPointF(cx + r * 0.85, y))
            painter.drawEllipse(QPointF(kx, y), r * 0.22, r * 0.22)

    elif name == "activity":
        path = QPainterPath()
        path.moveTo(cx - r * 0.9, cy)
        path.lineTo(cx - r * 0.48, cy)
        path.lineTo(cx - r * 0.22, cy - r * 0.75)
        path.lineTo(cx + r * 0.18, cy + r * 0.75)
        path.lineTo(cx + r * 0.48, cy - r * 0.2)
        path.lineTo(cx + r * 0.9, cy)
        painter.drawPath(path)

    elif name == "keyboard":
        painter.drawRoundedRect(QRectF(cx - r * 0.92, cy - r * 0.6, r * 1.84, r * 1.2), 2.2, 2.2)
        for dx in (-0.52, -0.18, 0.18, 0.52):
            painter.drawPoint(QPointF(cx + r * dx, cy - r * 0.2))
            painter.drawPoint(QPointF(cx + r * dx, cy + r * 0.08))
        painter.drawLine(QPointF(cx - r * 0.42, cy + r * 0.34), QPointF(cx + r * 0.42, cy + r * 0.34))

    elif name == "palette":
        painter.drawEllipse(QPointF(cx, cy), r * 0.82, r * 0.82)
        painter.setBrush(color)
        for dx, dy in ((-0.35, -0.22), (0.05, -0.4), (0.38, -0.1), (-0.25, 0.28)):
            painter.drawEllipse(QPointF(cx + r * dx, cy + r * dy), r * 0.12, r * 0.12)

    elif name == "history":
        painter.drawEllipse(QPointF(cx, cy), r * 0.82, r * 0.82)
        painter.drawLine(QPointF(cx, cy - r * 0.45), QPointF(cx, cy + r * 0.02))
        painter.drawLine(QPointF(cx, cy + r * 0.02), QPointF(cx + r * 0.35, cy + r * 0.26))

    elif name == "pause":
        painter.drawLine(QPointF(cx - r * 0.32, cy - r * 0.58), QPointF(cx - r * 0.32, cy + r * 0.58))
        painter.drawLine(QPointF(cx + r * 0.32, cy - r * 0.58), QPointF(cx + r * 0.32, cy + r * 0.58))

    elif name == "play":
        path = QPainterPath()
        path.moveTo(cx - r * 0.35, cy - r * 0.62)
        path.lineTo(cx + r * 0.6, cy)
        path.lineTo(cx - r * 0.35, cy + r * 0.62)
        path.closeSubpath()
        painter.setBrush(color)
        painter.drawPath(path)

    elif name == "snooze":
        painter.drawArc(QRectF(cx - r * 0.72, cy - r * 0.72, r * 1.44, r * 1.44), 50 * 16, 220 * 16)
        painter.drawLine(QPointF(cx - r * 0.18, cy - r * 0.18), QPointF(cx + r * 0.36, cy - r * 0.18))
        painter.drawLine(QPointF(cx + r * 0.36, cy - r * 0.18), QPointF(cx - r * 0.18, cy + r * 0.34))
        painter.drawLine(QPointF(cx - r * 0.18, cy + r * 0.34), QPointF(cx + r * 0.36, cy + r * 0.34))

    elif name == "refresh":
        painter.drawArc(QRectF(cx - r * 0.74, cy - r * 0.74, r * 1.48, r * 1.48), 40 * 16, 290 * 16)
        painter.drawLine(QPointF(cx + r * 0.35, cy - r * 0.78), QPointF(cx + r * 0.62, cy - r * 0.42))
        painter.drawLine(QPointF(cx + r * 0.62, cy - r * 0.42), QPointF(cx + r * 0.2, cy - r * 0.34))

    elif name == "trash":
        painter.drawLine(QPointF(cx - r * 0.7, cy - r * 0.48), QPointF(cx + r * 0.7, cy - r * 0.48))
        painter.drawLine(QPointF(cx - r * 0.25, cy - r * 0.78), QPointF(cx + r * 0.25, cy - r * 0.78))
        painter.drawRoundedRect(QRectF(cx - r * 0.5, cy - r * 0.48, r * 1.0, r * 1.24), 1.6, 1.6)
        painter.drawLine(QPointF(cx - r * 0.18, cy - r * 0.12), QPointF(cx - r * 0.18, cy + r * 0.44))
        painter.drawLine(QPointF(cx + r * 0.18, cy - r * 0.12), QPointF(cx + r * 0.18, cy + r * 0.44))

    elif name == "plus":
        painter.drawLine(QPointF(cx - r * 0.65, cy), QPointF(cx + r * 0.65, cy))
        painter.drawLine(QPointF(cx, cy - r * 0.65), QPointF(cx, cy + r * 0.65))

    elif name == "search":
        painter.drawEllipse(QPointF(cx - r * 0.15, cy - r * 0.15), r * 0.52, r * 0.52)
        painter.drawLine(QPointF(cx + r * 0.24, cy + r * 0.24), QPointF(cx + r * 0.8, cy + r * 0.8))

    elif name == "mic":
        painter.drawRoundedRect(QRectF(cx - r * 0.28, cy - r * 0.78, r * 0.56, r * 0.96), r * 0.28, r * 0.28)
        painter.drawArc(QRectF(cx - r * 0.58, cy - r * 0.42, r * 1.16, r * 0.94), 180 * 16, 180 * 16)
        painter.drawLine(QPointF(cx, cy + r * 0.52), QPointF(cx, cy + r * 0.86))

    elif name == "mic_off":
        painter.drawRoundedRect(QRectF(cx - r * 0.28, cy - r * 0.78, r * 0.56, r * 0.96), r * 0.28, r * 0.28)
        painter.drawLine(QPointF(cx - r * 0.68, cy - r * 0.68), QPointF(cx + r * 0.68, cy + r * 0.68))

    painter.restore()


# ---------------------------------------------------------------------------
# Animated Icon Button
# ---------------------------------------------------------------------------
class IconButton(QAbstractButton):
    def __init__(
        self,
        icon_name: str,
        size: int = 28,
        icon_size: int = 16,
        tooltip: str = "",
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._icon_name = icon_name
        self._btn_size = size
        self._icon_size = icon_size
        self._hover_t = 0.0
        self._active = False
        self._danger = False
        self._custom_fg: Optional[str] = None
        self._custom_bg: Optional[str] = None
        self._custom_border: Optional[str] = None
        self._show_border = False
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            self.setToolTip(tooltip)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(110)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

    def _on_anim(self, val) -> None:
        self._hover_t = float(val)
        self.update()

    def set_icon(self, name: str) -> None:
        if self._icon_name != name:
            self._icon_name = name
            self.update()

    def set_state_style(
        self,
        active: bool = False,
        danger: bool = False,
        show_border: bool = False,
        fg: Optional[str] = None,
        bg: Optional[str] = None,
        border: Optional[str] = None,
    ) -> None:
        self._active = active
        self._danger = danger
        self._show_border = show_border
        self._custom_fg = fg
        self._custom_bg = bg
        self._custom_border = border
        self.update()

    def enterEvent(self, event) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._hover_t)
        self._anim.setEndValue(1.0)
        self._anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._hover_t)
        self._anim.setEndValue(0.0)
        self._anim.start()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        t = T.get_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rad = max(4, t.radius_control - 1)

        if self._danger:
            base_bg = QColor(self._custom_bg or t.danger_dim)
            hover_bg = QColor(t.danger)
            fg = _blend(QColor(self._custom_fg or t.danger), QColor("#FFFFFF"), self._hover_t)
            border = QColor(self._custom_border or t.danger)
            has_border = True
        elif self._active:
            base_bg = QColor(self._custom_bg or t.accent_dim)
            hover_bg = _blend(base_bg, QColor(t.bg_hover), 0.5)
            fg = QColor(self._custom_fg or t.accent)
            border = QColor(self._custom_border or t.accent)
            has_border = True
        else:
            base_bg = QColor(self._custom_bg) if self._custom_bg else QColor(0, 0, 0, 0)
            hover_bg = QColor(t.bg_hover)
            fg = _blend(QColor(self._custom_fg or t.text_secondary), QColor(t.text_primary), self._hover_t)
            border = QColor(self._custom_border or t.border_subtle)
            has_border = self._show_border

        bg = _blend(base_bg, hover_bg, self._hover_t)
        if self.isDown():
            bg = _blend(bg, QColor(t.bg_pressed), 0.45)

        if bg.alpha() > 0:
            p.setBrush(bg)
            p.setPen(QPen(border, 1.0) if has_border else Qt.PenStyle.NoPen)
            p.drawRoundedRect(rect, rad, rad)
        elif has_border:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(border, 1.0))
            p.drawRoundedRect(rect, rad, rad)

        ic_rect = QRectF(
            (self.width() - self._icon_size) / 2.0,
            (self.height() - self._icon_size) / 2.0,
            self._icon_size,
            self._icon_size,
        )
        draw_vector_icon(p, self._icon_name, ic_rect, fg, stroke=1.65)
        p.end()


# ---------------------------------------------------------------------------
# Integrated 60fps Meter + Volume Slider
# ---------------------------------------------------------------------------
class MeterSlider(QWidget):
    """Smooth custom QPainter volume slider with integrated live peak VU meter & peak-hold tick."""

    value_changed = Signal(float)
    drag_started = Signal()
    drag_ended = Signal()

    def __init__(
        self,
        min_val: float = 0.0,
        max_val: float = 1.0,
        value: float = 0.0,
        wheel_step: float = 0.05,
        fine_step: float = 0.01,
        show_meter: bool = True,
        accent_override: Optional[str] = None,
        reset_value: Optional[float] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._min = float(min_val)
        self._max = float(max_val)
        self._value = max(self._min, min(self._max, float(value)))
        self._wheel_step = float(wheel_step)
        self._fine_step = float(fine_step)
        self._show_meter = show_meter
        self._accent_override = accent_override
        self._reset_value = reset_value
        self._muted = False
        self._marker: Optional[float] = None
        self._boost_threshold: Optional[float] = None

        # Peak meter ballistics
        self._peak_target = 0.0
        self._peak_display = 0.0
        self._peak_hold = 0.0
        self._hold_timer = 0.0

        # Interaction / hover animation
        self._dragging = False
        self._hovered = False
        self._thumb_t = 0.0  # 0 normal -> 1 hovered/dragging

        self._thumb_anim = QVariantAnimation(self)
        self._thumb_anim.setDuration(120)
        self._thumb_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._thumb_anim.valueChanged.connect(self._on_thumb_anim)

        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(T.get_theme().slider_height + 4)
        self.setMaximumHeight(28)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _on_thumb_anim(self, val) -> None:
        self._thumb_t = float(val)
        self.update()

    def _animate_thumb(self, expanded: bool) -> None:
        self._thumb_anim.stop()
        self._thumb_anim.setStartValue(self._thumb_t)
        self._thumb_anim.setEndValue(1.0 if expanded else 0.0)
        self._thumb_anim.start()

    def sizeHint(self) -> QSize:
        return QSize(180, T.get_theme().slider_height + 4)

    def value(self) -> float:
        return self._value

    def is_dragging(self) -> bool:
        return self._dragging

    def set_value(self, val: float, emit: bool = False) -> None:
        clamped = max(self._min, min(self._max, float(val)))
        if abs(clamped - self._value) > 1e-5:
            self._value = clamped
            self.update()
            if emit:
                self.value_changed.emit(clamped)

    def set_muted(self, muted: bool) -> None:
        muted = bool(muted)
        if self._muted != muted:
            self._muted = muted
            self.update()

    def set_marker(self, val: Optional[float]) -> None:
        if val != self._marker:
            self._marker = val
            self.update()

    def set_range(self, min_val: float, max_val: float) -> None:
        new_min = float(min_val)
        new_max = float(max_val)
        if abs(new_min - self._min) > 1e-6 or abs(new_max - self._max) > 1e-6:
            self._min = new_min
            self._max = new_max
            self._value = max(self._min, min(self._max, self._value))
            self.update()

    def set_accent_override(self, color: Optional[str]) -> None:
        if color != self._accent_override:
            self._accent_override = color
            self.update()

    def set_boost_threshold(self, val: Optional[float]) -> None:
        if val != self._boost_threshold:
            self._boost_threshold = val
            self.update()

    def set_peak(self, peak: float) -> None:
        p = max(0.0, min(1.0, float(peak)))
        self._peak_target = p
        if p > self._peak_display:
            self._peak_display = p
        if p >= self._peak_hold:
            self._peak_hold = p
            self._hold_timer = 0.65

    def tick_ballistics(self, dt: float) -> bool:
        """Advance meter decay smoothly. Returns True if still animating."""
        if not self._show_meter:
            return False
        changed = False
        # Fast attack already applied in set_peak; smooth exponential decay here
        if self._peak_display > self._peak_target:
            decay = max(0.0, self._peak_display - max(dt * 1.45, (self._peak_display - self._peak_target) * min(1.0, dt * 11.0)))
            new_disp = max(self._peak_target, decay)
            if abs(new_disp - self._peak_display) > 0.002:
                self._peak_display = new_disp
                changed = True
            elif self._peak_display != self._peak_target:
                self._peak_display = self._peak_target
                changed = True
        elif self._peak_display < self._peak_target:
            self._peak_display = self._peak_target
            changed = True

        if self._hold_timer > 0.0:
            self._hold_timer = max(0.0, self._hold_timer - dt)
            changed = True
        elif self._peak_hold > self._peak_display:
            new_hold = max(self._peak_display, self._peak_hold - dt * 0.72)
            if abs(new_hold - self._peak_hold) > 0.002:
                self._peak_hold = new_hold
                changed = True
            else:
                self._peak_hold = self._peak_display
                changed = True

        if changed:
            self.update()
        return self._peak_display > 0.004 or self._peak_hold > 0.004 or self._peak_target > 0.004

    def _track_rect(self) -> QRectF:
        t = T.get_theme()
        pad_x = 9.0
        th = float(t.slider_track_h)
        y = (self.height() - th) / 2.0
        return QRectF(pad_x, y, max(10.0, self.width() - pad_x * 2.0), th)

    def _norm(self, val: float) -> float:
        span = self._max - self._min
        if span <= 0:
            return 0.0
        return max(0.0, min(1.0, (val - self._min) / span))

    def _pos_to_val(self, x: float) -> float:
        tr = self._track_rect()
        ratio = max(0.0, min(1.0, (x - tr.left()) / tr.width()))
        return self._min + ratio * (self._max - self._min)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._animate_thumb(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        if not self._dragging:
            self._animate_thumb(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._animate_thumb(True)
            self.drag_started.emit()
            new_val = self._pos_to_val(event.position().x())
            self.set_value(new_val, emit=True)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            new_val = self._pos_to_val(event.position().x())
            self.set_value(new_val, emit=True)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.drag_ended.emit()
            if not self._hovered:
                self._animate_thumb(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._reset_value is not None:
            self.set_value(self._reset_value, emit=True)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        fine = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        step = self._fine_step if fine else self._wheel_step
        direction = 1.0 if delta > 0 else -1.0
        new_val = round(self._value + direction * step, 4)
        self.set_value(new_val, emit=True)
        event.accept()

    def paintEvent(self, event) -> None:
        t = T.get_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        tr = self._track_rect()
        rad = tr.height() / 2.0

        # 1. Background track
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.meter_bg))
        p.drawRoundedRect(tr, rad, rad)

        # 2. Integrated live VU peak bar (clipped inside track)
        if self._show_meter and self._peak_display > 0.005:
            p.save()
            clip = QPainterPath()
            clip.addRoundedRect(tr, rad, rad)
            p.setClipPath(clip)

            pw = tr.width() * self._peak_display
            peak_rect = QRectF(tr.left(), tr.top(), pw, tr.height())
            if self._muted:
                c = QColor(t.meter_muted)
                c.setAlpha(110)
                p.setBrush(c)
            else:
                grad = QLinearGradient(tr.left(), 0, tr.right(), 0)
                c_low = QColor(t.meter_low)
                c_low.setAlpha(120)
                c_mid = QColor(t.meter_mid)
                c_mid.setAlpha(135)
                c_hi = QColor(t.meter_peak)
                c_hi.setAlpha(165)
                grad.setColorAt(0.0, c_low)
                grad.setColorAt(0.62, c_mid)
                grad.setColorAt(1.0, c_hi)
                p.setBrush(grad)
            p.drawRect(peak_rect)
            p.restore()

        # 3. Volume fill bar (crisp bottom accent band or full overlay)
        ratio = self._norm(self._value)
        is_boosted_fill = (
            self._boost_threshold is not None
            and not self._muted
            and self._value > self._boost_threshold + 0.004
        )
        if ratio > 0.001:
            fw = max(rad * 1.4, tr.width() * ratio)
            fw = min(fw, tr.width())
            fill_rect = QRectF(tr.left(), tr.top(), fw, tr.height())
            accent = QColor(t.meter_muted if self._muted else (self._accent_override or t.accent))
            boost_col = QColor(t.boost)
            if self._show_meter and self._peak_display > 0.02 and not self._muted:
                # Let the VU gradient breathe through slightly while keeping volume unmistakable
                fill_bar = QRectF(tr.left(), tr.bottom() - max(2.5, tr.height() * 0.45), fw, max(2.5, tr.height() * 0.45))
                soft = QColor(boost_col if is_boosted_fill else accent)
                soft.setAlpha(115)
                p.setBrush(soft)
                p.drawRoundedRect(fill_rect, rad, rad)
                p.setBrush(accent)
                p.drawRoundedRect(fill_bar, rad * 0.6, rad * 0.6)
                if is_boosted_fill:
                    thr_x = tr.left() + tr.width() * self._norm(self._boost_threshold)
                    bw = max(0.0, (tr.left() + fw) - thr_x)
                    if bw > 0.5:
                        p.setBrush(boost_col)
                        p.drawRoundedRect(QRectF(thr_x, fill_bar.top(), bw, fill_bar.height()), rad * 0.5, rad * 0.5)
            else:
                p.setBrush(accent)
                p.drawRoundedRect(fill_rect, rad, rad)
                if is_boosted_fill:
                    thr_x = tr.left() + tr.width() * self._norm(self._boost_threshold)
                    bw = max(0.0, (tr.left() + fw) - thr_x)
                    if bw > 0.5:
                        p.save()
                        bclip = QPainterPath()
                        bclip.addRoundedRect(fill_rect, rad, rad)
                        p.setClipPath(bclip)
                        p.setBrush(boost_col)
                        p.drawRect(QRectF(thr_x, tr.top(), bw, tr.height()))
                        p.restore()

        # 3b. Unity (100%) tick mark when slider supports boost above 100%
        if self._boost_threshold is not None and self._max > self._boost_threshold + 0.01:
            ux = tr.left() + tr.width() * self._norm(self._boost_threshold)
            uc = QColor(t.boost)
            uc.setAlpha(185)
            p.setPen(QPen(uc, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(ux, tr.top() - 2.5), QPointF(ux, tr.bottom() + 2.5))
            p.setPen(Qt.PenStyle.NoPen)

        # 4. Peak-hold tick mark
        if self._show_meter and not self._muted and self._peak_hold > 0.03:
            hx = tr.left() + tr.width() * self._peak_hold
            hc = QColor(t.meter_hold)
            hc.setAlpha(200 if self._hold_timer > 0 else 135)
            p.setPen(QPen(hc, 1.5))
            p.drawLine(QPointF(hx, tr.top() - 1.0), QPointF(hx, tr.bottom() + 1.0))
            p.setPen(Qt.PenStyle.NoPen)

        # 5. Optional pinned launch volume marker tick
        if self._marker is not None:
            mx = tr.left() + tr.width() * self._norm(self._marker)
            mc = QColor(t.text_primary)
            mc.setAlpha(135)
            p.setPen(QPen(mc, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(mx, tr.top() - 3.0), QPointF(mx, tr.bottom() + 3.0))
            p.setPen(Qt.PenStyle.NoPen)

        # 6. Animated thumb with soft hover/drag halo
        tx = tr.left() + tr.width() * ratio
        ty = tr.center().y()
        base_r = 5.5 if t.compact_row else 6.0
        thumb_r = base_r + (1.6 * self._thumb_t)
        accent_col = QColor(
            t.meter_muted
            if self._muted
            else (t.boost if is_boosted_fill else (self._accent_override or t.accent))
        )

        if self._thumb_t > 0.01:
            halo = QColor(accent_col)
            halo.setAlpha(int(58 * self._thumb_t))
            p.setBrush(halo)
            p.drawEllipse(QPointF(tx, ty), thumb_r + 4.0 * self._thumb_t, thumb_r + 4.0 * self._thumb_t)

        # Thumb ring + inner core (Win11 / pro mixer look)
        p.setBrush(QColor(t.text_primary))
        ring_col = QColor(t.bg_window)
        p.setPen(QPen(ring_col, 1.4))
        p.drawEllipse(QPointF(tx, ty), thumb_r, thumb_r)

        if self._thumb_t > 0.05 or self._dragging:
            inner_r = max(2.2, thumb_r * (0.48 if not self._dragging else 0.38))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(accent_col)
            p.drawEllipse(QPointF(tx, ty), inner_r, inner_r)

        p.end()


# ---------------------------------------------------------------------------
# Ultra-light inline Peak Bar (used in Settings -> Live Apps)
# ---------------------------------------------------------------------------
class PeakBar(QWidget):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._peak = 0.0
        self.setFixedHeight(4)
        self.setMinimumWidth(56)

    def set_peak(self, peak: float) -> None:
        p = max(0.0, min(1.0, float(peak)))
        if abs(p - self._peak) > 0.01:
            self._peak = p
            self.update()

    def paintEvent(self, event) -> None:
        t = T.get_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        rad = rect.height() / 2.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.meter_bg))
        p.drawRoundedRect(rect, rad, rad)
        if self._peak > 0.01:
            w = max(4.0, rect.width() * self._peak)
            col = QColor(t.meter_peak if self._peak >= 0.72 else t.meter_low)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(0, 0, w, rect.height()), rad, rad)
        p.end()


# ---------------------------------------------------------------------------
# Animated Pill Toggle Switch
# ---------------------------------------------------------------------------
class ToggleSwitch(QAbstractButton):
    def __init__(self, checked: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self._pos = 1.0 if checked else 0.0
        self._hover = False
        self.setFixedSize(42, 22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._start_anim)

    def _on_anim(self, val) -> None:
        self._pos = float(val)
        self.update()

    def _start_anim(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def set_checked_instant(self, checked: bool) -> None:
        self._anim.stop()
        self.blockSignals(True)
        self.setChecked(checked)
        self.blockSignals(False)
        self._pos = 1.0 if checked else 0.0
        self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        t = T.get_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        rad = rect.height() / 2.0

        off_bg = QColor(t.bg_sunken)
        on_bg = QColor(t.accent)
        track_col = _blend(off_bg, on_bg, self._pos)
        border_col = _blend(QColor(t.border_strong if self._hover else t.border_subtle), on_bg, self._pos)

        p.setBrush(track_col)
        p.setPen(QPen(border_col, 1.0))
        p.drawRoundedRect(rect, rad, rad)

        margin = 3.0
        d = rect.height() - margin * 2.0
        travel = rect.width() - margin * 2.0 - d
        tx = rect.left() + margin + travel * self._pos
        ty = rect.top() + margin
        thumb_col = _blend(QColor(t.text_secondary if not self._hover else t.text_primary), QColor(t.accent_text if t.key == "studio" else "#FFFFFF"), self._pos)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(thumb_col)
        p.drawEllipse(QRectF(tx, ty, d, d))
        p.end()


# ---------------------------------------------------------------------------
# Smooth Sliding Segmented Control
# ---------------------------------------------------------------------------
class SegmentedControl(QWidget):
    changed = Signal(str)

    def __init__(self, options: List[str], value: Optional[str] = None, height: int = 32, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._options = list(options)
        self._index = 0
        if value in self._options:
            self._index = self._options.index(value)
        self._pill_pos = float(self._index)
        self._hover_idx = -1
        self.setFixedHeight(height)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

    def _on_anim(self, val) -> None:
        self._pill_pos = float(val)
        self.update()

    def value(self) -> str:
        return self._options[self._index] if self._options else ""

    def set_value(self, val: str, animate: bool = True) -> None:
        if val not in self._options:
            return
        idx = self._options.index(val)
        if idx == self._index:
            return
        self._index = idx
        self._anim.stop()
        if animate:
            self._anim.setStartValue(self._pill_pos)
            self._anim.setEndValue(float(idx))
            self._anim.start()
        else:
            self._pill_pos = float(idx)
            self.update()

    def _idx_at(self, x: float) -> int:
        if not self._options:
            return -1
        pad = 3.0
        seg_w = (self.width() - pad * 2.0) / len(self._options)
        idx = int((x - pad) / max(1.0, seg_w))
        return max(0, min(len(self._options) - 1, idx))

    def mouseMoveEvent(self, event) -> None:
        idx = self._idx_at(event.position().x())
        if idx != self._hover_idx:
            self._hover_idx = idx
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_idx = -1
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._idx_at(event.position().x())
            if 0 <= idx < len(self._options) and idx != self._index:
                self._index = idx
                self._anim.stop()
                self._anim.setStartValue(self._pill_pos)
                self._anim.setEndValue(float(idx))
                self._anim.start()
                self.changed.emit(self._options[idx])
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        t = T.get_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(QColor(t.bg_sunken))
        p.setPen(QPen(QColor(t.border_subtle), 1.0))
        p.drawRoundedRect(rect, t.radius_control, t.radius_control)

        if not self._options:
            p.end()
            return

        pad = 3.0
        n = len(self._options)
        seg_w = (self.width() - pad * 2.0) / n
        seg_h = self.height() - pad * 2.0

        # Hover highlight on unselected
        if 0 <= self._hover_idx < n and self._hover_idx != self._index:
            hr = QRectF(pad + self._hover_idx * seg_w, pad, seg_w, seg_h)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t.bg_elevated))
            p.drawRoundedRect(hr, max(3, t.radius_control - 2), max(3, t.radius_control - 2))

        # Sliding active pill
        pr = QRectF(pad + self._pill_pos * seg_w, pad, seg_w, seg_h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.accent))
        p.drawRoundedRect(pr, max(3, t.radius_control - 2), max(3, t.radius_control - 2))

        p.setFont(make_font(11, QFont.Weight.DemiBold))
        for i, label in enumerate(self._options):
            lr = QRectF(pad + i * seg_w, pad, seg_w, seg_h)
            # Blend text color smoothly based on proximity to pill
            dist = min(1.0, abs(self._pill_pos - i))
            fg = _blend(QColor(t.accent_text), QColor(t.text_secondary), dist)
            p.setPen(fg)
            p.drawText(lr, Qt.AlignmentFlag.AlignCenter, label)
        p.end()


# ---------------------------------------------------------------------------
# Status Pill with Gentle Live Pulse
# ---------------------------------------------------------------------------
class StatusPill(QWidget):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._label = "Watching"
        self._dot_color = T.get_theme().status_idle
        self._bg_color = T.get_theme().status_idle_bg
        self._pulse_phase = 0.0
        self._should_pulse = False
        self.setFixedHeight(22)
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._on_tick)

    def _on_tick(self) -> None:
        if not self.isVisible() or not self._should_pulse:
            self._timer.stop()
            return
        self._pulse_phase = (self._pulse_phase + 0.14) % (math.pi * 2.0)
        self.update()

    def set_status(self, raw_text: str, max_len: int = 20) -> None:
        dot, bg, label = T.status_style(raw_text)
        if len(label) > max_len:
            label = label[: max_len - 1] + "…"
        key = T.status_key(raw_text)
        self._should_pulse = key in ("duck", "pause")
        if label != self._label or dot != self._dot_color or bg != self._bg_color:
            self._label = label
            self._dot_color = dot
            self._bg_color = bg
            self.updateGeometry()
            self.update()
        if self._should_pulse and self.isVisible() and not self._timer.isActive():
            self._timer.start()
        elif not self._should_pulse and self._timer.isActive():
            self._timer.stop()
            self._pulse_phase = 0.0
            self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._should_pulse and not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(make_font(10, QFont.Weight.DemiBold))
        return QSize(fm.horizontalAdvance(self._label) + 28, 22)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._bg_color))
        p.drawRoundedRect(rect, rect.height() / 2.0, rect.height() / 2.0)

        dot_c = QColor(self._dot_color)
        cx, cy = 10.5, rect.center().y()
        if self._should_pulse:
            pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)
            halo = QColor(dot_c)
            halo.setAlpha(int(45 + 65 * pulse))
            p.setBrush(halo)
            p.drawEllipse(QPointF(cx, cy), 5.8 + 1.5 * pulse, 5.8 + 1.5 * pulse)
        p.setBrush(dot_c)
        p.drawEllipse(QPointF(cx, cy), 3.3, 3.3)

        p.setFont(make_font(10, QFont.Weight.DemiBold))
        p.setPen(dot_c)
        text_rect = QRectF(19, 0, rect.width() - 26, rect.height())
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._label)
        p.end()


# ---------------------------------------------------------------------------
# Role Cycle Chip (Quick Mixer)
# ---------------------------------------------------------------------------
class RoleChip(QAbstractButton):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._short = "AUTO"
        self._fg = T.get_theme().text_secondary
        self._bg = T.get_theme().bg_elevated
        self._hover = False
        self._clickable = True
        self.setFixedHeight(19)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_role(self, role_label: str) -> None:
        meta = T.role_style(role_label)
        self._short = meta["short"]
        self._fg = meta["fg"]
        self._bg = meta["bg"]
        self._clickable = role_label != "Main Source"
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._clickable else Qt.CursorShape.ArrowCursor)
        self.setToolTip("Click to cycle role (R)" if self._clickable else "Main Source process")
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(make_font(9, QFont.Weight.Bold))
        return QSize(max(38, fm.horizontalAdvance(self._short) + 12), 19)

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        t = T.get_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        bg = QColor(self._bg)
        if self._hover and self._clickable:
            bg = _blend(bg, QColor(self._fg), 0.22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        rad = max(3, min(5, t.radius_pill // 2))
        p.drawRoundedRect(QRectF(self.rect()), rad, rad)
        p.setFont(make_font(9, QFont.Weight.Bold))
        p.setPen(QColor(self._fg))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._short)
        p.end()


# ---------------------------------------------------------------------------
# App Icon Badge (cached QPixmap or styled monogram fallback)
# ---------------------------------------------------------------------------
class AppBadgeIcon(QWidget):
    _MONOG_PALETTE = ("#0EA5E9", "#8B5CF6", "#10B981", "#F59E0B", "#EC4899", "#6366F1", "#14B8A6")

    def __init__(self, display_name: str, size: int = 20, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._display_name = display_name
        self._size = size
        self._pixmap: Optional[QPixmap] = None
        self.setFixedSize(size, size)

    def set_qimage(self, qimg: Optional[QImage]) -> None:
        if qimg is None or qimg.isNull():
            self._pixmap = None
        else:
            dpr = max(1.0, float(self.devicePixelRatioF()))
            target = int(round(self._size * dpr))
            scaled = qimg.scaled(
                target,
                target,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            pm = QPixmap.fromImage(scaled)
            pm.setDevicePixelRatio(dpr)
            self._pixmap = pm
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if self._pixmap is not None:
            p.drawPixmap(0, 0, self._size, self._size, self._pixmap)
        else:
            digest = hashlib.md5(self._display_name.lower().encode("utf-8")).digest()
            base = QColor(self._MONOG_PALETTE[digest[0] % len(self._MONOG_PALETTE)])
            bg = QColor(base)
            bg.setAlpha(48)
            p.setBrush(bg)
            p.setPen(QPen(QColor(base.red(), base.green(), base.blue(), 110), 1.0))
            rad = max(4, self._size * 0.28)
            p.drawRoundedRect(QRectF(0.5, 0.5, self._size - 1, self._size - 1), rad, rad)
            ch = (self._display_name[:1] or "?").upper()
            p.setFont(make_font(max(9, int(self._size * 0.55)), QFont.Weight.Bold))
            p.setPen(base)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, ch)
        p.end()


# ---------------------------------------------------------------------------
# Smooth Damped Scroll Area (silky wheel scrolling, 0% idle CPU)
# ---------------------------------------------------------------------------
class SmoothScrollArea(QScrollArea):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.viewport().setAutoFillBackground(False)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self._target_y = 0.0
        self._current_y = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(12)  # ~83Hz smooth interpolation
        self._timer.timeout.connect(self._step_scroll)

    def _step_scroll(self) -> None:
        sb = self.verticalScrollBar()
        max_v = float(sb.maximum())
        self._target_y = max(0.0, min(max_v, self._target_y))
        diff = self._target_y - self._current_y
        if abs(diff) < 0.7:
            self._current_y = self._target_y
            sb.setValue(int(round(self._current_y)))
            self._timer.stop()
            return
        self._current_y += diff * 0.28
        sb.setValue(int(round(self._current_y)))

    def wheelEvent(self, event) -> None:
        sb = self.verticalScrollBar()
        if sb.maximum() <= 0:
            event.ignore()
            return
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        if not self._timer.isActive():
            self._current_y = float(sb.value())
            self._target_y = self._current_y
        self._target_y = max(0.0, min(float(sb.maximum()), self._target_y - (delta * 0.75)))
        if not self._timer.isActive():
            self._timer.start()
        event.accept()

    def stop_scroll_anim(self) -> None:
        self._timer.stop()


# ---------------------------------------------------------------------------
# Styled Card Container
# ---------------------------------------------------------------------------
class CardFrame(QFrame):
    def __init__(self, elevated: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._elevated = elevated
        self._accent_border = False
        self.refresh_style()

    def set_accent_border(self, active: bool) -> None:
        if self._accent_border != active:
            self._accent_border = active
            self.refresh_style()

    def refresh_style(self) -> None:
        t = T.get_theme()
        bg = t.bg_elevated if self._elevated else t.bg_surface
        border = t.accent if self._accent_border else t.border_subtle
        self.setStyleSheet(
            f"CardFrame {{ background-color: {bg}; border: 1px solid {border}; border-radius: {t.radius_card}px; }}"
        )


# ---------------------------------------------------------------------------
# Theme-Matched Modal Input Dialog
# ---------------------------------------------------------------------------
class ThemedInputDialog(QDialog):
    def __init__(self, title: str, prompt: str, placeholder: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setFixedWidth(360)
        self.result_text = ""

        t = T.get_theme()
        self.setStyleSheet(
            f"QDialog {{ background-color: {t.bg_window}; }}" + T.build_qss(t)
        )
        T.apply_dwm_style(int(self.winId()), t)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        lbl = QLabel(prompt)
        lbl.setFont(make_font(12, QFont.Weight.DemiBold))
        lbl.setStyleSheet(f"color: {t.text_primary};")
        lbl.setWordWrap(True)
        lay.addWidget(lbl)

        self.entry = QLineEdit()
        self.entry.setPlaceholderText(placeholder)
        self.entry.setMinimumHeight(34)
        self.entry.returnPressed.connect(self._accept)
        lay.addWidget(self.entry)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch()

        cancel = QPushButton("Cancel")
        cancel.setObjectName("secondaryBtn")
        cancel.setMinimumHeight(30)
        cancel.clicked.connect(self.reject)
        btns.addWidget(cancel)

        ok = QPushButton("Create")
        ok.setObjectName("primaryBtn")
        ok.setMinimumHeight(30)
        ok.clicked.connect(self._accept)
        btns.addWidget(ok)

        lay.addLayout(btns)
        self.entry.setFocus()

    def _accept(self) -> None:
        self.result_text = self.entry.text().strip()
        self.accept()
