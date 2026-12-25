"""PySide6 Quick Mixer flyout and Win32 global hotkey manager for Audio Watchdog."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import threading
import time
from typing import Callable, Dict, List, Optional, Set

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRect,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QImage, QKeyEvent, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import ui_theme as T
from audio_worker import (
    AudioBridgeWorker,
    MAX_BOOST_FACTOR,
    format_app_name,
    format_boost_label,
    get_cached_exe_qimage,
    next_boost_preset,
)
from ui_widgets import (
    AppBadgeIcon,
    CardFrame,
    IconButton,
    MeterSlider,
    RoleChip,
    SmoothScrollArea,
    StatusPill,
    make_font,
)


# ---------------------------------------------------------------------------
# Win32 Constants & Global Hotkey Manager (kept 100% compatible)
# ---------------------------------------------------------------------------
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_APP_RELOAD_HOTKEYS = 0x8001
SPI_GETWORKAREA = 0x0030
VK_Z = 0x5A

HOTKEY_SLOT_IDS = {
    "toggle_flyout": 1,
    "toggle_watchdog_pause": 2,
    "snooze_active_trigger": 3,
    "toggle_mic_guard": 4,
}
HOTKEY_ID_TO_SLOT = {v: k for k, v in HOTKEY_SLOT_IDS.items()}

_SPECIAL_VK_MAP = {
    "SPACE": 0x20,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "BACKSPACE": 0x08,
    "DELETE": 0x2E,
    "DEL": 0x2E,
    "INSERT": 0x2D,
    "INS": 0x2D,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PGUP": 0x21,
    "PRIOR": 0x21,
    "PAGEDOWN": 0x22,
    "PGDN": 0x22,
    "NEXT": 0x22,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "MINUS": 0xBD,
    "OEM_MINUS": 0xBD,
    "EQUALS": 0xBB,
    "EQUAL": 0xBB,
    "PLUS": 0xBB,
    "OEM_PLUS": 0xBB,
    "COMMA": 0xBC,
    "OEM_COMMA": 0xBC,
    "PERIOD": 0xBE,
    "OEM_PERIOD": 0xBE,
    "SLASH": 0xBF,
    "BACKSLASH": 0xDC,
    "SEMICOLON": 0xBA,
    "QUOTE": 0xDE,
    "APOSTROPHE": 0xDE,
    "QUOTEDBL": 0xDE,
    "GRAVE": 0xC0,
    "BACKQUOTE": 0xC0,
    "ASCIITILDE": 0xC0,
    "BRACKETLEFT": 0xDB,
    "LBRACKET": 0xDB,
    "BRACKETRIGHT": 0xDD,
    "RBRACKET": 0xDD,
    "PAUSE": 0x13,
    "SCROLLLOCK": 0x91,
    "NUMLOCK": 0x90,
    "CAPSLOCK": 0x14,
}


def parse_hotkey_string(hotkey_str: str):
    """Parse a string like 'Ctrl+Shift+Z' into Win32 (modifiers, vk_code) or None."""
    if not hotkey_str or not isinstance(hotkey_str, str):
        return None
    parts = [p.strip() for p in hotkey_str.split("+") if p.strip()]
    if not parts:
        return None

    mods = 0
    key_token = None
    for part in parts:
        up = part.upper()
        if up in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif up == "SHIFT":
            mods |= MOD_SHIFT
        elif up == "ALT":
            mods |= MOD_ALT
        elif up in ("WIN", "SUPER", "META", "WINDOWS"):
            mods |= MOD_WIN
        else:
            if key_token is not None:
                return None
            key_token = up

    if not key_token:
        return None

    vk = None
    if len(key_token) == 1 and ("A" <= key_token <= "Z" or "0" <= key_token <= "9"):
        vk = ord(key_token)
    elif key_token.startswith("F") and key_token[1:].isdigit():
        fn = int(key_token[1:])
        if 1 <= fn <= 24:
            vk = 0x70 + (fn - 1)
    elif key_token.startswith("NUM") and key_token[3:].isdigit():
        n = int(key_token[3:])
        if 0 <= n <= 9:
            vk = 0x60 + n
    elif key_token in _SPECIAL_VK_MAP:
        vk = _SPECIAL_VK_MAP[key_token]

    if vk is None:
        return None

    is_fn_key = 0x70 <= vk <= 0x87
    if mods == 0 and not is_fn_key:
        return None

    return (mods, vk)


def normalize_hotkey_string(hotkey_str: str) -> str:
    """Return a canonical display/comparison string like 'Ctrl+Shift+Z', or ''."""
    if not hotkey_str or not isinstance(hotkey_str, str):
        return ""
    parts = [p.strip() for p in hotkey_str.split("+") if p.strip()]
    if not parts:
        return ""
    has_ctrl = has_shift = has_alt = has_win = False
    key = ""
    for p in parts:
        up = p.upper()
        if up in ("CTRL", "CONTROL"):
            has_ctrl = True
        elif up == "SHIFT":
            has_shift = True
        elif up == "ALT":
            has_alt = True
        elif up in ("WIN", "SUPER", "META", "WINDOWS"):
            has_win = True
        else:
            key = p.upper() if len(p) == 1 or (p.upper().startswith("F") and p[1:].isdigit()) else p.capitalize()
    ordered = []
    if has_ctrl:
        ordered.append("Ctrl")
    if has_shift:
        ordered.append("Shift")
    if has_alt:
        ordered.append("Alt")
    if has_win:
        ordered.append("Win")
    if key:
        ordered.append(key)
    return "+".join(ordered)


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


def get_work_area():
    rect = RECT()
    ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    return rect.left, rect.top, rect.right, rect.bottom


def get_logical_work_area(widget: QWidget) -> QRect:
    """Return the primary/cursor screen's available work area in Qt logical pixels."""
    from PySide6.QtGui import QCursor, QGuiApplication

    scr = QGuiApplication.screenAt(QCursor.pos())
    if scr is None:
        scr = widget.screen() or QGuiApplication.primaryScreen()
    if scr is not None:
        return scr.availableGeometry()
    left, top, right, bottom = get_work_area()
    return QRect(left, top, max(400, right - left), max(300, bottom - top))


class GlobalHotkeyManager:
    """Dynamically registers and dispatches multiple Win32 global hotkeys in a daemon thread."""

    def __init__(self, callbacks: dict, initial_hotkeys: dict = None, on_status_change=None):
        self._callbacks = dict(callbacks or {})
        self._hotkeys = {k: str((initial_hotkeys or {}).get(k, "") or "").strip() for k in HOTKEY_SLOT_IDS}
        self._on_status_change = on_status_change
        self._lock = threading.Lock()
        self._thread_id = None
        self._thread = None
        self._registered_ids = set()
        self._ready = threading.Event()
        self._last_errors = {}

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._thread = threading.Thread(target=self._listener, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return self._thread

    def get_errors(self) -> dict:
        with self._lock:
            return dict(self._last_errors)

    def reload_hotkeys(self, hotkeys_dict: dict):
        with self._lock:
            for slot in HOTKEY_SLOT_IDS:
                if slot in hotkeys_dict:
                    val = hotkeys_dict.get(slot)
                    self._hotkeys[slot] = str(val).strip() if val is not None else ""
            tid = self._thread_id
        if tid is not None:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, WM_APP_RELOAD_HOTKEYS, 0, 0)
            except Exception:
                pass

    def _register_all(self, user32):
        for hk_id in list(self._registered_ids):
            try:
                user32.UnregisterHotKey(None, hk_id)
            except Exception:
                pass
        self._registered_ids.clear()

        with self._lock:
            snapshot = dict(self._hotkeys)

        errors = {}
        seen_combos = {}

        for slot, hk_id in HOTKEY_SLOT_IDS.items():
            combo = (snapshot.get(slot) or "").strip()
            if not combo:
                continue

            parsed = parse_hotkey_string(combo)
            if parsed is None:
                errors[slot] = f"Invalid shortcut: {combo}"
                continue

            norm = normalize_hotkey_string(combo)
            if norm in seen_combos:
                other_slot = seen_combos[norm]
                errors[slot] = f"Duplicate shortcut ({norm}) — conflicts with {other_slot}"
                continue
            seen_combos[norm] = slot

            mods, vk = parsed
            ok = bool(user32.RegisterHotKey(None, hk_id, mods | MOD_NOREPEAT, vk))
            if not ok:
                ok = bool(user32.RegisterHotKey(None, hk_id, mods, vk))

            if ok:
                self._registered_ids.add(hk_id)
            else:
                errors[slot] = f"Could not register {norm} (already in use by another app)"

        with self._lock:
            self._last_errors = dict(errors)

        if self._on_status_change is not None:
            try:
                self._on_status_change(dict(errors))
            except Exception:
                pass

    def _listener(self):
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        with self._lock:
            self._thread_id = kernel32.GetCurrentThreadId()

        self._register_all(user32)
        self._ready.set()

        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_APP_RELOAD_HOTKEYS:
                    self._register_all(user32)
                elif msg.message == WM_HOTKEY:
                    slot = HOTKEY_ID_TO_SLOT.get(int(msg.wParam))
                    cb = self._callbacks.get(slot) if slot else None
                    if cb is not None:
                        try:
                            cb()
                        except Exception:
                            pass
        finally:
            for hk_id in list(self._registered_ids):
                try:
                    user32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
            self._registered_ids.clear()


# ---------------------------------------------------------------------------
# Compact Boost Chip Button (left-click cycles, right-click disables)
# ---------------------------------------------------------------------------
class _BoostChipButton(QPushButton):
    right_clicked = Signal()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton and self.rect().contains(event.position().toPoint()):
            self.right_clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


# ---------------------------------------------------------------------------
# Quick Mixer Application Row (Pooled & Reused)
# ---------------------------------------------------------------------------
class _MixerAppRow(CardFrame):
    volume_edited = Signal(str, float)
    mute_clicked = Signal(str)
    pin_clicked = Signal(str)
    boost_clicked = Signal(str)
    boost_reset_clicked = Signal(str)
    role_clicked = Signal(str)
    drag_state_changed = Signal(bool)

    def __init__(self, proc_name: str, display_name: str, exe_path: str = "", parent: Optional[QWidget] = None):
        super().__init__(elevated=False, parent=parent)
        self.proc_name = proc_name
        self.display_name = display_name
        self.exe_path = exe_path
        self._vol = 1.0
        self._boost_cap = 1.0
        self._active_gain = 1.0
        self._muted = False
        self._playing = False
        self._role_label = "Default"
        self._pin_val: Optional[float] = None
        self._selected = False
        self._peak_live = 0.0

        self._root = QVBoxLayout(self)
        self._top = QHBoxLayout()
        self._bottom = QHBoxLayout()

        # Live indicator dot
        self.live_dot = QFrame()
        self.live_dot.setFixedSize(7, 7)

        # App icon badge
        self.icon_badge = AppBadgeIcon(display_name, size=20)
        cached_img = get_cached_exe_qimage(exe_path, size=48)
        if cached_img is not None:
            self.icon_badge.set_qimage(cached_img)

        # App display name
        self.name_lbl = QLabel(display_name)
        self.name_lbl.setMinimumWidth(44)
        self.name_lbl.setToolTip(display_name)

        # Role chip
        self.role_chip = RoleChip()
        self.role_chip.clicked.connect(lambda: self.role_clicked.emit(self.proc_name))

        # Boost chip (left-click cycles Off -> 1.5x -> 2x -> 2.5x -> 3x -> Off, right-click resets)
        self.boost_btn = _BoostChipButton("Boost")
        self.boost_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.boost_btn.setFixedHeight(19)
        self.boost_btn.setToolTip("Boost app volume above 100% (B). Click to cycle, right-click to turn off.")
        self.boost_btn.clicked.connect(lambda: self.boost_clicked.emit(self.proc_name))
        self.boost_btn.right_clicked.connect(lambda: self.boost_reset_clicked.emit(self.proc_name))

        # Pin button (compact chip button so "PIN 50%" is crisp and readable)
        self.pin_btn = QPushButton("Pin")
        self.pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_btn.setFixedHeight(19)
        self.pin_btn.setToolTip("Pin launch volume (P)")
        self.pin_btn.clicked.connect(lambda: self.pin_clicked.emit(self.proc_name))

        # Percentage readout (monospace/tabular width wide enough for 300%)
        self.pct_lbl = QLabel("100%")
        self.pct_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.pct_lbl.setFixedWidth(46)

        # Mute icon button
        self.mute_btn = IconButton("speaker", size=24, icon_size=14, tooltip="Mute / Unmute (M)")
        self.mute_btn.clicked.connect(lambda: self.mute_clicked.emit(self.proc_name))

        # Integrated volume + VU meter slider
        self.slider = MeterSlider(0.0, 1.0, 1.0, wheel_step=0.05, fine_step=0.01, show_meter=True)
        self.slider.value_changed.connect(self._on_slider_val)
        self.slider.drag_started.connect(lambda: self.drag_state_changed.emit(True))
        self.slider.drag_ended.connect(lambda: self.drag_state_changed.emit(False))

        self._top.setSpacing(5)
        self._top.addWidget(self.live_dot)
        self._top.addWidget(self.icon_badge)
        self._top.addWidget(self.name_lbl, 1)
        self._top.addWidget(self.role_chip)
        self._top.addWidget(self.boost_btn)
        self._top.addWidget(self.pin_btn)
        self._top.addWidget(self.pct_lbl)

        self._bottom.setSpacing(7)
        self._bottom.addWidget(self.mute_btn)
        self._bottom.addWidget(self.slider, 1)

        self._root.addLayout(self._top)
        self._root.addLayout(self._bottom)

        self.apply_theme()

    def _on_slider_val(self, val: float) -> None:
        self._vol = val
        self._update_pct()
        self._style_boost()
        self.volume_edited.emit(self.proc_name, val)

    def _update_pct(self) -> None:
        t = T.get_theme()
        txt = f"{int(round(self._vol * 100))}%"
        if self.pct_lbl.text() != txt:
            self.pct_lbl.setText(txt)
        if self._muted:
            col = t.danger
        elif self._vol > 1.005:
            col = t.boost
        else:
            col = t.text_primary
        self.pct_lbl.setStyleSheet(f"color: {col}; background: transparent; border: none;")

    def _style_dot(self) -> None:
        t = T.get_theme()
        col = t.status_idle if self._playing else t.border_strong
        self.live_dot.setStyleSheet(f"background-color: {col}; border-radius: 3px; border: none;")

    def _style_boost(self) -> None:
        t = T.get_theme()
        if self._boost_cap > 1.005:
            lbl = format_boost_label(self._boost_cap)
            limited = (self._vol > self._active_gain + 0.03) and (self._active_gain < self._vol - 0.03)
            self.boost_btn.setText(lbl)
            rad = max(3, min(5, t.radius_pill // 2))
            if limited:
                fg, bg, border = t.status_duck, t.status_duck_bg, t.status_duck
                self.boost_btn.setToolTip(
                    f"Boost target: {int(round(self._vol * 100))}% (ceiling {lbl}) · "
                    f"Limited by Master headroom to ~{int(round(self._active_gain * 100))}%. "
                    f"Lower Master Output for more boost."
                )
            else:
                fg, bg, border = t.boost, t.boost_bg, t.boost
                self.boost_btn.setToolTip(
                    f"Boost ceiling: {lbl} ({int(round(self._boost_cap * 100))}%) · "
                    f"Click to cycle (B), right-click to disable."
                )
            self.boost_btn.setStyleSheet(
                f"QPushButton {{ background-color: {bg}; color: {fg}; "
                f"border: 1px solid {border}; border-radius: {rad}px; "
                f"padding: 0px 6px; font-size: 9px; font-weight: 700; }}"
                f"QPushButton:hover {{ background-color: {t.bg_hover}; }}"
            )
            self.slider.set_range(0.0, self._boost_cap)
            self.slider.set_boost_threshold(1.0)
        else:
            self.boost_btn.setText("Boost")
            self.boost_btn.setToolTip("Boost app volume above 100% (B). Click to cycle 1.5×–3×, right-click to turn off.")
            self.boost_btn.setStyleSheet(
                f"QPushButton {{ background-color: {t.bg_elevated}; color: {t.text_muted}; "
                f"border: 1px solid {t.border_subtle}; border-radius: {max(3, min(5, t.radius_pill // 2))}px; "
                f"padding: 0px 5px; font-size: 9px; font-weight: 600; }}"
                f"QPushButton:hover {{ background-color: {t.bg_hover}; color: {t.text_primary}; border-color: {t.border_strong}; }}"
            )
            self.slider.set_range(0.0, 1.0)
            self.slider.set_boost_threshold(None)

    def _style_pin(self) -> None:
        t = T.get_theme()
        if self._pin_val is not None:
            pct = int(round(self._pin_val * 100))
            self.pin_btn.setText(f"PIN {pct}%")
            self.pin_btn.setStyleSheet(
                f"QPushButton {{ background-color: {t.accent_dim}; color: {t.accent}; "
                f"border: 1px solid {t.accent}; border-radius: {max(3, min(5, t.radius_pill // 2))}px; "
                f"padding: 0px 6px; font-size: 9px; font-weight: 700; }}"
                f"QPushButton:hover {{ background-color: {t.bg_hover}; }}"
            )
            self.slider.set_marker(self._pin_val)
        else:
            self.pin_btn.setText("Pin")
            self.pin_btn.setStyleSheet(
                f"QPushButton {{ background-color: {t.bg_elevated}; color: {t.text_muted}; "
                f"border: 1px solid {t.border_subtle}; border-radius: {max(3, min(5, t.radius_pill // 2))}px; "
                f"padding: 0px 6px; font-size: 9px; font-weight: 600; }}"
                f"QPushButton:hover {{ background-color: {t.bg_hover}; color: {t.text_primary}; border-color: {t.border_strong}; }}"
            )
            self.slider.set_marker(None)

    def _style_mute(self) -> None:
        t = T.get_theme()
        self.mute_btn.set_icon("speaker_muted" if self._muted else "speaker")
        if self._muted:
            self.mute_btn.set_state_style(danger=True, fg=t.danger, bg=t.danger_dim, border=t.danger)
        else:
            self.mute_btn.set_state_style(show_border=True, fg=t.text_secondary, bg=t.bg_elevated, border=t.border_subtle)

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self.set_accent_border(selected)

    def set_boost_state(self, boost_cap: float, active_gain: float, new_vol: Optional[float] = None) -> None:
        self._boost_cap = max(1.0, min(MAX_BOOST_FACTOR, float(boost_cap)))
        self._active_gain = max(1.0, float(active_gain))
        self._style_boost()
        if new_vol is not None and not self.slider.is_dragging():
            self._vol = max(0.0, min(self._boost_cap, float(new_vol)))
            self.slider.set_value(self._vol, emit=False)
        self._update_pct()

    def apply_theme(self) -> None:
        t = T.get_theme()
        self.refresh_style()
        self._root.setContentsMargins(t.row_pad_h, t.row_pad_v, t.row_pad_h, t.row_pad_v)
        self._root.setSpacing(2 if t.compact_row else 4)
        self.name_lbl.setFont(make_font(11 if t.compact_row else 12, QFont.Weight.DemiBold))
        self.name_lbl.setStyleSheet(f"color: {t.text_primary}; background: transparent; border: none;")
        self.pct_lbl.setFont(make_font(11, QFont.Weight.DemiBold, mono=True))
        self.slider.setMinimumHeight(t.slider_height + 2)
        self.role_chip.set_role(self._role_label)
        self._style_dot()
        self._style_boost()
        self._style_pin()
        self._style_mute()
        self._update_pct()

    def update_data(
        self,
        exe_path: str,
        vol: float,
        muted: bool,
        is_playing: bool,
        role_label: str,
        pin_val: Optional[float],
        boost_cap: float = 1.0,
        active_gain: float = 1.0,
    ) -> None:
        if exe_path and exe_path != self.exe_path:
            self.exe_path = exe_path
            qimg = get_cached_exe_qimage(exe_path, size=48)
            if qimg is not None:
                self.icon_badge.set_qimage(qimg)

        boost_changed = abs(self._boost_cap - boost_cap) > 0.004 or abs(self._active_gain - active_gain) > 0.004
        if boost_changed:
            self._boost_cap = max(1.0, min(MAX_BOOST_FACTOR, float(boost_cap)))
            self._active_gain = max(1.0, float(active_gain))
            self._style_boost()

        if not self.slider.is_dragging():
            if abs(self._vol - vol) > 0.004:
                self._vol = vol
                self.slider.set_value(vol, emit=False)
                self._update_pct()
                if self._boost_cap > 1.005:
                    self._style_boost()
        elif boost_changed:
            self._update_pct()

        if self._muted != muted:
            self._muted = muted
            self.slider.set_muted(muted)
            self._style_mute()
            self._update_pct()

        if self._playing != is_playing:
            self._playing = is_playing
            self._style_dot()

        if self._role_label != role_label:
            self._role_label = role_label
            self.role_chip.set_role(role_label)

        if self._pin_val != pin_val:
            self._pin_val = pin_val
            self._style_pin()

    def set_icon_if_match(self, exe_path: str, qimg: QImage) -> None:
        if self.exe_path and self.exe_path.lower() == exe_path.lower():
            self.icon_badge.set_qimage(qimg)

    def set_peak(self, peak: float, is_playing: bool) -> None:
        self._peak_live = peak
        self.slider.set_peak(0.0 if self._muted else peak)
        if self._playing != is_playing:
            self._playing = is_playing
            self._style_dot()

    def set_external_state(self, vol: float, muted: bool) -> None:
        if not self.slider.is_dragging():
            self._vol = vol
            self.slider.set_value(vol, emit=False)
        self._muted = muted
        self.slider.set_muted(muted)
        self._style_mute()
        self._update_pct()


# ---------------------------------------------------------------------------
# Quick Mixer Flyout Window
# ---------------------------------------------------------------------------
class QuickMixerFlyout(QWidget):
    """60fps floating Quick Volume Mixer with Compact Card and Full-Height Drawer modes."""

    WIDTH_STANDARD = 416
    WIDTH_STUDIO = 392
    COMPACT_MAX_H = 680
    COMPACT_MIN_H = 260
    SCROLL_STEP = 0.05

    def __init__(
        self,
        worker: AudioBridgeWorker,
        config_ref: dict,
        config_lock: threading.RLock,
        save_config_fn: Callable[[], None],
        open_settings_fn: Callable[[], None],
        get_status_fn: Callable[[], str],
        get_live_fn: Callable[[], dict],
        log_event_fn: Optional[Callable[[str, str], None]] = None,
        on_role_changed_fn: Optional[Callable[[], None]] = None,
        on_layout_changed_fn: Optional[Callable[[str], None]] = None,
        on_duck_volume_changed_fn: Optional[Callable[[float], None]] = None,
        audio_threshold: float = 0.01,
        is_watchdog_paused_fn: Optional[Callable[[], bool]] = None,
        on_toggle_watchdog_pause_fn: Optional[Callable[[str], None]] = None,
        get_snooze_state_fn: Optional[Callable[[], tuple]] = None,
        on_snooze_trigger_fn: Optional[Callable[[str], None]] = None,
    ):
        super().__init__(None)
        self.worker = worker
        self.config_ref = config_ref
        self.config_lock = config_lock
        self.save_config_fn = save_config_fn
        self.open_settings_fn = open_settings_fn
        self.get_status_fn = get_status_fn
        self.get_live_fn = get_live_fn
        self.log_event_fn = log_event_fn
        self.on_role_changed_fn = on_role_changed_fn
        self.on_layout_changed_fn = on_layout_changed_fn
        self.on_duck_volume_changed_fn = on_duck_volume_changed_fn
        self.audio_threshold = audio_threshold
        self.is_watchdog_paused_fn = is_watchdog_paused_fn
        self.on_toggle_watchdog_pause_fn = on_toggle_watchdog_pause_fn
        self.get_snooze_state_fn = get_snooze_state_fn
        self.on_snooze_trigger_fn = on_snooze_trigger_fn

        self._visible = False
        self._hiding = False
        self._last_hidden_at = 0.0
        self._layout_mode = self._read_layout_mode()
        self._master_vol = 1.0
        self._master_hw_vol = 1.0
        self._active_boost_gain = 1.0
        self._master_mute = False
        self._master_name = "Master Output"
        self._duck_vol = 0.5
        self._rows: Dict[str, _MixerAppRow] = {}
        self._active_procs: Set[str] = set()
        self._packed_order: List[str] = []
        self._row_order: List[str] = ["__duck__", "__master__"]
        self._selected_idx = 0
        self._any_dragging = False
        self._last_ctrl_sig = None
        self._last_ballistic_ts = time.monotonic()
        self._pending_sessions_cache = None

        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        # Build UI shell
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 0, 0)

        self.shell = QFrame(self)
        self.shell.setObjectName("flyoutShell")
        self._outer.addWidget(self.shell)

        self._main_lay = QVBoxLayout(self.shell)
        self._main_lay.setContentsMargins(14, 12, 14, 10)
        self._main_lay.setSpacing(8)

        self._build_header()
        self._build_quick_controls()
        self._build_duck_card()
        self._build_master_card()
        self._build_apps_section()
        self._build_footer()

        # Connect worker signals (Qt queues safely across threads)
        self.worker.sessions_ready.connect(self._on_sessions_ready)
        self.worker.peaks_ready.connect(self._on_peaks_ready)
        self.worker.master_changed.connect(self._on_master_external)
        self.worker.app_state_changed.connect(self._on_app_external)
        self.worker.icon_ready.connect(self._on_icon_ready)
        self.worker.boost_state_changed.connect(self._on_boost_state_changed)

        # 60fps ballistics timer (ONLY runs while flyout is visible and meters move!)
        self._ballistics_timer = QTimer(self)
        self._ballistics_timer.setInterval(16)
        self._ballistics_timer.timeout.connect(self._tick_ballistics)

        # Lightweight status badge sync while visible
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(250)
        self._status_timer.timeout.connect(self._sync_status_and_controls)

        # Smooth show/hide animations
        self._show_group = QParallelAnimationGroup(self)
        self._pos_anim = QPropertyAnimation(self, b"pos")
        self._pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pos_anim.setDuration(155)
        self._opacity_anim = QPropertyAnimation(self, b"windowOpacity")
        self._opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._opacity_anim.setDuration(140)
        self._show_group.addAnimation(self._pos_anim)
        self._show_group.addAnimation(self._opacity_anim)

        self._hide_anim = QPropertyAnimation(self, b"windowOpacity")
        self._hide_anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._hide_anim.setDuration(105)
        self._hide_anim.finished.connect(self._finish_hide)

        self.apply_theme()
        self.hide()

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        hdr = QHBoxLayout()
        hdr.setSpacing(6)

        self.accent_dot = QFrame()
        self.accent_dot.setFixedSize(8, 8)
        hdr.addWidget(self.accent_dot)

        self.title_lbl = QLabel("Quick Mixer")
        hdr.addWidget(self.title_lbl)

        hdr.addSpacing(4)
        self.status_pill = StatusPill()
        hdr.addWidget(self.status_pill)
        hdr.addStretch()

        self.layout_btn = IconButton("expand", size=26, icon_size=14, tooltip="Toggle Compact / Side Drawer")
        self.layout_btn.clicked.connect(self._toggle_layout_mode)
        hdr.addWidget(self.layout_btn)

        self.settings_btn = IconButton("settings", size=26, icon_size=14, tooltip="Open Settings")
        self.settings_btn.clicked.connect(self._open_settings)
        hdr.addWidget(self.settings_btn)

        self.close_btn = IconButton("close", size=26, icon_size=14, tooltip="Close (Esc)")
        self.close_btn.clicked.connect(self.hide_flyout)
        hdr.addWidget(self.close_btn)

        self._main_lay.addLayout(hdr)

    def _build_quick_controls(self) -> None:
        row = QHBoxLayout()
        row.setSpacing(8)

        self.pause_wd_btn = QPushButton("Pause Watchdog")
        self.pause_wd_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pause_wd_btn.setFixedHeight(28)
        self.pause_wd_btn.clicked.connect(self._on_click_pause_wd)
        row.addWidget(self.pause_wd_btn, 1)

        self.snooze_btn = QPushButton("Snooze Trigger")
        self.snooze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.snooze_btn.setFixedHeight(28)
        self.snooze_btn.clicked.connect(self._on_click_snooze)
        row.addWidget(self.snooze_btn, 1)

        self._main_lay.addLayout(row)

    def _build_duck_card(self) -> None:
        self.duck_card = CardFrame(elevated=False)
        lay = QVBoxLayout(self.duck_card)
        lay.setContentsMargins(12, 8, 12, 7)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.duck_badge = QLabel("DUCK")
        self.duck_badge.setFixedHeight(19)
        self.duck_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(self.duck_badge)

        self.duck_title_lbl = QLabel("Duck Level")
        self.duck_title_lbl.setMinimumWidth(80)
        top.addWidget(self.duck_title_lbl, 1)

        self.duck_pct_lbl = QLabel("50%")
        self.duck_pct_lbl.setFixedWidth(44)
        self.duck_pct_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.duck_pct_lbl)
        lay.addLayout(top)

        self.duck_slider = MeterSlider(
            0.0, 1.0, 0.5,
            wheel_step=0.05,
            fine_step=0.01,
            show_meter=False,
            accent_override=T.get_theme().status_duck,
        )
        self.duck_slider.setMinimumHeight(18)
        self.duck_slider.value_changed.connect(self._on_duck_slider)
        self.duck_slider.drag_started.connect(lambda: self._set_dragging(True))
        self.duck_slider.drag_ended.connect(lambda: self._set_dragging(False))
        lay.addWidget(self.duck_slider)

        self._main_lay.addWidget(self.duck_card)

    def _build_master_card(self) -> None:
        self.master_card = CardFrame(elevated=False)
        lay = QVBoxLayout(self.master_card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.out_badge = QLabel("OUT")
        self.out_badge.setFixedHeight(19)
        self.out_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(self.out_badge)

        self.master_name_lbl = QLabel("Master Output")
        self.master_name_lbl.setMinimumWidth(70)
        top.addWidget(self.master_name_lbl, 1)

        self.master_boost_lbl = QLabel("")
        self.master_boost_lbl.setFixedHeight(18)
        self.master_boost_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.master_boost_lbl.hide()
        top.addWidget(self.master_boost_lbl)

        self.master_pct_lbl = QLabel("100%")
        self.master_pct_lbl.setFixedWidth(44)
        self.master_pct_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.master_pct_lbl)
        lay.addLayout(top)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)
        self.master_mute_btn = IconButton("speaker", size=26, icon_size=15, tooltip="Mute Master Output (M)")
        self.master_mute_btn.clicked.connect(self._toggle_master_mute)
        ctrl.addWidget(self.master_mute_btn)

        self.master_slider = MeterSlider(0.0, 1.0, 1.0, wheel_step=0.05, fine_step=0.01, show_meter=True)
        self.master_slider.value_changed.connect(self._on_master_slider)
        self.master_slider.drag_started.connect(lambda: self._set_dragging(True))
        self.master_slider.drag_ended.connect(lambda: self._set_dragging(False))
        ctrl.addWidget(self.master_slider, 1)
        lay.addLayout(ctrl)

        self._main_lay.addWidget(self.master_card)

    def _build_apps_section(self) -> None:
        sec = QHBoxLayout()
        sec.setContentsMargins(2, 2, 2, 0)
        sec.setSpacing(6)
        self.apps_hdr_lbl = QLabel("APPLICATIONS")
        sec.addWidget(self.apps_hdr_lbl)
        sec.addStretch()

        self.cap_unpinned_btn = QPushButton("Cap Unpinned · 50%")
        self.cap_unpinned_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cap_unpinned_btn.setFixedHeight(20)
        self.cap_unpinned_btn.clicked.connect(self._reset_unpinned_to_default_cap)
        sec.addWidget(self.cap_unpinned_btn)

        self._cap_feedback_timer = QTimer(self)
        self._cap_feedback_timer.setSingleShot(True)
        self._cap_feedback_timer.setInterval(1400)
        self._cap_feedback_timer.timeout.connect(self._sync_cap_unpinned_btn)

        self.app_count_lbl = QLabel("0 apps")
        sec.addWidget(self.app_count_lbl)
        self._main_lay.addLayout(sec)

        self.scroll = SmoothScrollArea(self)
        self.apps_host = QWidget()
        self.apps_host.setObjectName("flatRow")
        self.apps_lay = QVBoxLayout(self.apps_host)
        self.apps_lay.setContentsMargins(0, 0, 2, 0)
        self.apps_lay.setSpacing(T.get_theme().row_gap)

        self.empty_card = CardFrame(elevated=False)
        el = QVBoxLayout(self.empty_card)
        el.setContentsMargins(16, 20, 16, 20)
        el.setSpacing(4)
        self.empty_title = QLabel("No active audio apps")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_sub = QLabel("Start playing audio in an app to control it here.")
        self.empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_sub.setWordWrap(True)
        el.addWidget(self.empty_title)
        el.addWidget(self.empty_sub)
        self.apps_lay.addWidget(self.empty_card)
        self.apps_lay.addStretch(1)

        self.scroll.setWidget(self.apps_host)
        self._main_lay.addWidget(self.scroll, 1)

    def _build_footer(self) -> None:
        self.footer_div = QFrame()
        self.footer_div.setFixedHeight(1)
        self._main_lay.addWidget(self.footer_div)

        ftr = QHBoxLayout()
        ftr.setContentsMargins(2, 0, 2, 0)
        self.hints_lbl = QLabel("↑↓ Nav · ←→ Vol · M Mute · P Pin · B Boost · R Role")
        ftr.addWidget(self.hints_lbl)
        ftr.addStretch()
        self.profile_badge = QLabel("Default")
        ftr.addWidget(self.profile_badge)
        self._main_lay.addLayout(ftr)

    # ------------------------------------------------------------------
    # Theme & Layout Mode
    # ------------------------------------------------------------------
    def _read_layout_mode(self) -> str:
        with self.config_lock:
            return T.normalize_layout_key(self.config_ref.get("flyout_layout", "compact"))

    def _target_width(self) -> int:
        return self.WIDTH_STUDIO if T.get_theme().compact_row else self.WIDTH_STANDARD

    def set_layout_mode(self, mode: str, persist: bool = False) -> None:
        mode = T.normalize_layout_key(mode)
        self._layout_mode = mode
        self.layout_btn.set_icon("collapse" if mode == "drawer" else "expand")
        self.layout_btn.setToolTip(
            "Switch to Compact Card" if mode == "drawer" else "Expand to Side Drawer"
        )
        if persist:
            with self.config_lock:
                self.config_ref["flyout_layout"] = mode
            self.save_config_fn()
            if self.on_layout_changed_fn:
                try:
                    self.on_layout_changed_fn(mode)
                except Exception:
                    pass
        if self._visible:
            self._reposition_now(animate=True)

    def _toggle_layout_mode(self) -> None:
        self.set_layout_mode("compact" if self._layout_mode == "drawer" else "drawer", persist=True)

    def apply_theme(self) -> None:
        t = T.get_theme()
        self.setStyleSheet(
            T.build_qss(t) + " QWidget#flatRow { background: transparent; border: none; }"
        )
        self.shell.setStyleSheet(
            f"QFrame#flyoutShell {{ background-color: {t.bg_window}; "
            f"border: 1px solid {t.border_strong}; border-radius: {4 if t.dwm_corner == 3 else 8}px; }}"
        )
        pad = 10 if t.compact_row else 14
        self._main_lay.setContentsMargins(pad, 10 if t.compact_row else 12, pad, 8 if t.compact_row else 10)
        self._main_lay.setSpacing(6 if t.compact_row else 8)
        self.apps_lay.setSpacing(t.row_gap)

        self.accent_dot.setStyleSheet(f"background-color: {t.accent}; border-radius: 4px; border: none;")
        self.title_lbl.setFont(make_font(14 if t.compact_row else 15, QFont.Weight.Bold))
        self.title_lbl.setStyleSheet(f"color: {t.text_primary}; background: transparent;")

        self.layout_btn.set_icon("collapse" if self._layout_mode == "drawer" else "expand")
        self.layout_btn.set_state_style(show_border=False, fg=t.text_secondary)
        self.settings_btn.set_state_style(show_border=False, fg=t.text_secondary)
        self.close_btn.set_state_style(show_border=False, fg=t.text_secondary)

        self.duck_card.refresh_style()
        self.duck_badge.setFont(make_font(9, QFont.Weight.Bold))
        self.duck_badge.setStyleSheet(
            f"background-color: {t.status_duck_bg}; color: {t.status_duck}; "
            f"border-radius: {max(3, min(5, t.radius_pill // 2))}px; padding: 0px 6px; border: none;"
        )
        self.duck_title_lbl.setFont(make_font(12, QFont.Weight.DemiBold))
        self.duck_title_lbl.setStyleSheet(f"color: {t.text_primary}; background: transparent; border: none;")
        self.duck_pct_lbl.setFont(make_font(12, QFont.Weight.Bold, mono=True))
        self.duck_pct_lbl.setStyleSheet(f"color: {t.status_duck}; background: transparent; border: none;")
        self.duck_slider.set_accent_override(t.status_duck)
        self._sync_duck_ui()

        self.master_card.refresh_style()
        self.out_badge.setFont(make_font(9, QFont.Weight.Bold))
        self.out_badge.setStyleSheet(
            f"background-color: {t.accent_dim}; color: {t.accent}; "
            f"border-radius: {max(3, min(5, t.radius_pill // 2))}px; padding: 0px 6px; border: none;"
        )
        self.master_boost_lbl.setFont(make_font(9, QFont.Weight.Bold, mono=True))
        self.master_boost_lbl.setStyleSheet(
            f"background-color: {t.boost_bg}; color: {t.boost}; "
            f"border-radius: {max(3, min(5, t.radius_pill // 2))}px; padding: 0px 6px; border: none;"
        )
        self.master_name_lbl.setFont(make_font(12, QFont.Weight.DemiBold))
        self.master_name_lbl.setStyleSheet(f"color: {t.text_primary}; background: transparent; border: none;")
        self.master_pct_lbl.setFont(make_font(12, QFont.Weight.Bold, mono=True))
        self._style_master_ui()

        self.apps_hdr_lbl.setFont(make_font(10, QFont.Weight.Bold))
        self.apps_hdr_lbl.setStyleSheet(f"color: {t.text_muted}; background: transparent;")
        self.app_count_lbl.setFont(make_font(10, QFont.Weight.Normal))
        self.app_count_lbl.setStyleSheet(f"color: {t.text_muted}; background: transparent;")
        self._style_cap_unpinned_btn()
        self._sync_cap_unpinned_btn()

        self.empty_card.refresh_style()
        self.empty_title.setFont(make_font(12, QFont.Weight.DemiBold))
        self.empty_title.setStyleSheet(f"color: {t.text_secondary}; background: transparent; border: none;")
        self.empty_sub.setFont(make_font(10, QFont.Weight.Normal))
        self.empty_sub.setStyleSheet(f"color: {t.text_muted}; background: transparent; border: none;")

        self.footer_div.setStyleSheet(f"background-color: {t.border_subtle}; border: none;")
        self.hints_lbl.setFont(make_font(10, QFont.Weight.Normal))
        self.hints_lbl.setStyleSheet(f"color: {t.text_muted}; background: transparent;")
        self.profile_badge.setFont(make_font(10, QFont.Weight.DemiBold))
        self.profile_badge.setStyleSheet(f"color: {t.text_secondary}; background: transparent;")

        for row in self._rows.values():
            row.apply_theme()

        self.update_control_buttons(force=True)
        self._update_status_badge()
        self._update_selection_highlight()

        if self.isVisible():
            T.apply_dwm_style(int(self.winId()), t, set_border=False)
            self._reposition_now(animate=False)

    # ------------------------------------------------------------------
    # Geometry Calculation (Compact Auto-Fit vs Full-Height Side Drawer)
    # ------------------------------------------------------------------
    def _compute_geometry(self) -> QRect:
        area = get_logical_work_area(self)
        w = self._target_width()
        t = T.get_theme()

        if self._layout_mode == "drawer":
            h = max(320, area.height())
            x = area.right() - w + 1
            y = area.top()
            return QRect(x, y, w, h)

        # Compact auto-fit card above taskbar — compute from real widget hints so nothing clips
        margins = self._main_lay.contentsMargins()
        spacing = self._main_lay.spacing()
        chrome_h = margins.top() + margins.bottom() + spacing * 5 + 28 + 30 + 54 + 68 + 18 + 22 + 10
        n_apps = len(self._active_procs)
        if n_apps == 0:
            content_h = max(84, self.empty_card.sizeHint().height()) + 8
        else:
            sum_h = 0
            for proc in self._active_procs:
                row = self._rows.get(proc)
                if row is not None:
                    rh = row.sizeHint().height()
                    sum_h += max(50 if t.compact_row else 64, rh)
                else:
                    sum_h += 56 if t.compact_row else 70
            content_h = sum_h + max(0, n_apps - 1) * t.row_gap + 10

        max_h = min(self.COMPACT_MAX_H, max(self.COMPACT_MIN_H, area.height() - 28))
        h = max(self.COMPACT_MIN_H, min(max_h, chrome_h + content_h))
        margin = 12
        x = area.right() - w - margin + 1
        y = area.bottom() - h - margin + 1
        return QRect(x, y, w, h)

    def _reposition_now(self, animate: bool = False) -> None:
        target = self._compute_geometry()
        self.setFixedWidth(target.width())
        if not animate:
            self.setGeometry(target)
            return
        self.resize(target.size())
        self._pos_anim.stop()
        self._pos_anim.setStartValue(self.pos())
        self._pos_anim.setEndValue(target.topLeft())
        self._pos_anim.setDuration(150)
        self._pos_anim.start()

    # ------------------------------------------------------------------
    # Show / Hide / Toggle with 60fps Animations
    # ------------------------------------------------------------------
    def was_just_hidden(self, grace: float = 0.22) -> bool:
        return (time.monotonic() - self._last_hidden_at) < grace

    def is_flyout_visible(self) -> bool:
        return self._visible and not self._hiding

    def toggle(self) -> None:
        if self.is_flyout_visible():
            self.hide_flyout()
        else:
            self.show_flyout()

    def show_flyout(self) -> None:
        self._hiding = False
        self._hide_anim.stop()
        self._show_group.stop()
        self._visible = True

        # Frame 0: instant populate from cached snapshot (0ms, zero COM wait!)
        master_dict, sessions_list = self.worker.get_snapshot()
        self._sync_duck_ui()
        self._sync_status_and_controls(force=True)
        self._apply_snapshot(master_dict, sessions_list, allow_reorder=True)

        target = self._compute_geometry()
        offset = QPoint(18, 0) if self._layout_mode == "drawer" else QPoint(0, 14)
        start_pos = target.topLeft() + offset

        self.setFixedWidth(target.width())
        self.resize(target.size())
        self.move(start_pos)
        self.setWindowOpacity(0.0)
        self.show()
        T.apply_dwm_style(int(self.winId()), T.get_theme(), set_border=False)
        self.raise_()
        self.activateWindow()
        self.setFocus()

        self._pos_anim.setStartValue(start_pos)
        self._pos_anim.setEndValue(target.topLeft())
        self._opacity_anim.setStartValue(0.0)
        self._opacity_anim.setEndValue(1.0)
        self._show_group.start()

        # Activate live background polling (30Hz peaks + async full session sync)
        self.worker.set_active(True)
        self._last_ballistic_ts = time.monotonic()
        self._ballistics_timer.start()
        self._status_timer.start()

    def hide_flyout(self, immediate: bool = False) -> None:
        if not self._visible and not self.isVisible():
            return
        self._visible = False
        self._hiding = True
        self._last_hidden_at = time.monotonic()
        self._ballistics_timer.stop()
        self._status_timer.stop()
        self.scroll.stop_scroll_anim()
        self.worker.set_active(False)
        self._show_group.stop()

        if immediate:
            self._hide_anim.stop()
            self._finish_hide()
            return

        self._hide_anim.stop()
        self._hide_anim.setStartValue(self.windowOpacity())
        self._hide_anim.setEndValue(0.0)
        self._hide_anim.start()

    def _finish_hide(self) -> None:
        self._hiding = False
        self.hide()
        self.setWindowOpacity(1.0)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.ActivationChange and self._visible and not self._hiding:
            if not self.isActiveWindow():
                self.hide_flyout()
        super().changeEvent(event)

    # ------------------------------------------------------------------
    # Data & Worker Signal Handlers
    # ------------------------------------------------------------------
    def _on_sessions_ready(self, master_dict: dict, sessions_list: list) -> None:
        if not self._visible or self._hiding:
            return
        if self._any_dragging:
            self._pending_sessions_cache = (master_dict, sessions_list)
            return
        # Never reorder rows while the flyout is open so buttons don't jump under the cursor
        self._apply_snapshot(master_dict, sessions_list, allow_reorder=False)
        if self._layout_mode == "compact":
            target = self._compute_geometry()
            if abs(target.height() - self.height()) > 2:
                self.resize(target.size())
                self.move(target.topLeft())

    def _on_peaks_ready(self, peaks: dict, master_peak: float) -> None:
        if not self._visible or self._hiding:
            return
        self.master_slider.set_peak(0.0 if self._master_mute else master_peak)
        live_map = self.get_live_fn() if self.get_live_fn else {}
        for proc_name in self._active_procs:
            row = self._rows.get(proc_name)
            if not row:
                continue
            p = float(peaks.get(proc_name, 0.0))
            live_entry = live_map.get(proc_name)
            is_playing = bool(live_entry.get("is_playing", False)) if isinstance(live_entry, dict) else bool(live_entry)
            if p > self.audio_threshold:
                is_playing = True
            row.set_peak(p, is_playing)
        if not self._ballistics_timer.isActive():
            self._last_ballistic_ts = time.monotonic()
            self._ballistics_timer.start()

    def _tick_ballistics(self) -> None:
        if not self._visible or self._hiding:
            self._ballistics_timer.stop()
            return
        now = time.monotonic()
        dt = max(0.008, min(0.08, now - self._last_ballistic_ts))
        self._last_ballistic_ts = now
        any_active = self.master_slider.tick_ballistics(dt)
        for proc_name in self._active_procs:
            row = self._rows.get(proc_name)
            if row and row.slider.tick_ballistics(dt):
                any_active = True
        # Stop timer automatically when all audio is silent -> 0% CPU!
        if not any_active:
            self._ballistics_timer.stop()

    def _on_master_external(self, vol: float, muted: bool) -> None:
        if not self._visible or self.master_slider.is_dragging():
            return
        self._master_vol = vol
        self._master_mute = muted
        self._style_master_ui()

    def _on_app_external(self, proc_name: str, vol: float, muted: bool) -> None:
        if not self._visible:
            return
        row = self._rows.get(proc_name)
        if row:
            row.set_external_state(vol, muted)

    def _on_icon_ready(self, exe_path: str, qimg: QImage) -> None:
        for row in self._rows.values():
            row.set_icon_if_match(exe_path, qimg)

    def _on_boost_state_changed(self, active_gain: float, hw_master_vol: float) -> None:
        self._active_boost_gain = max(1.0, float(active_gain))
        self._master_hw_vol = max(0.0, min(1.0, float(hw_master_vol)))
        if self._visible:
            self._style_master_ui()
            for row in self._rows.values():
                if row._boost_cap > 1.005:
                    row._active_gain = self._active_boost_gain
                    row._style_boost()

    def _set_dragging(self, dragging: bool) -> None:
        self._any_dragging = dragging
        if not dragging and self._pending_sessions_cache is not None:
            m, s = self._pending_sessions_cache
            self._pending_sessions_cache = None
            self._apply_snapshot(m, s, allow_reorder=False)

    # ------------------------------------------------------------------
    # State Diff & Row Pooling
    # ------------------------------------------------------------------
    def _get_role_label(self, proc_name: str) -> str:
        with self.config_lock:
            curr_name = self.config_ref.get("current_profile", "Default")
            profile = self.config_ref.get("profiles", {}).get(curr_name, {})
            if proc_name == (profile.get("main_source") or "").lower():
                return "Main Source"
            role = profile.get("app_roles", {}).get(proc_name)
        if role == "pause":
            return "Pause Trigger"
        if role == "duck":
            return "Duck Trigger"
        if role == "ignore":
            return "Ignore"
        return "Default"

    def _sync_duck_ui(self) -> None:
        with self.config_lock:
            curr_name = self.config_ref.get("current_profile", "Default")
            profile = self.config_ref.get("profiles", {}).get(curr_name, {})
            main_src = (profile.get("main_source") or "").strip()
            duck_vol = float(profile.get("global_ducking_volume", 0.5))
            ind_on = bool(profile.get("individual_ducking", False))

        duck_vol = max(0.0, min(1.0, duck_vol))
        main_label = format_app_name(main_src) if main_src else "Main App"
        title = f"Duck · {main_label}"
        if len(title) > 28:
            title = title[:27] + "…"
        if self.duck_title_lbl.text() != title:
            self.duck_title_lbl.setText(title)
        if ind_on:
            self.duck_title_lbl.setToolTip(
                f"Global ducking level for {main_label} (0–100%). Individual per-app ducking is enabled in Settings."
            )
        else:
            self.duck_title_lbl.setToolTip(
                f"Live ducking volume for {main_label} (0–100%). Adjusts smoothly even while ducking!"
            )

        if not self.duck_slider.is_dragging():
            self._duck_vol = duck_vol
            self.duck_slider.set_value(duck_vol, emit=False)
            self.duck_pct_lbl.setText(f"{int(round(duck_vol * 100))}%")

    def _on_duck_slider(self, val: float) -> None:
        val = max(0.0, min(1.0, float(val)))
        self._duck_vol = val
        self.duck_pct_lbl.setText(f"{int(round(val * 100))}%")
        with self.config_lock:
            curr_name = self.config_ref.get("current_profile", "Default")
            profile = self.config_ref.setdefault("profiles", {}).setdefault(curr_name, {})
            profile["global_ducking_volume"] = round(val, 4)
        self.save_config_fn()
        if self.on_duck_volume_changed_fn:
            try:
                self.on_duck_volume_changed_fn(val)
            except Exception:
                pass

    def _apply_snapshot(self, master_dict: dict, sessions_list: list, allow_reorder: bool = True) -> None:
        self._sync_duck_ui()
        if not self._cap_feedback_timer.isActive():
            self._sync_cap_unpinned_btn()

        # Update master card
        if not self.master_slider.is_dragging():
            self._master_vol = float(master_dict.get("volume", self._master_vol))
            self._master_mute = bool(master_dict.get("muted", self._master_mute))
        self._master_hw_vol = float(master_dict.get("hw_volume", self._master_vol))
        self._active_boost_gain = max(1.0, float(master_dict.get("boost_gain", self._active_boost_gain)))
        self._master_name = master_dict.get("name") or "Master Output"
        self._style_master_ui()

        with self.config_lock:
            curr_name = self.config_ref.get("current_profile", "Default")
            profile = self.config_ref.get("profiles", {}).get(curr_name, {})
            main_source = (profile.get("main_source", "") or "").lower()
            app_roles = dict(profile.get("app_roles", {}))
            pinned_vols = dict(self.config_ref.get("pinned_start_volumes", {}))
            app_boosts = dict(self.config_ref.get("app_boosts", {}))
            hide_ignored = bool(self.config_ref.get("hide_ignored_in_flyout", False))
            hidden_procs = {str(p).strip().lower() for p in self.config_ref.get("ignored_processes", [])} if hide_ignored else set()

        live_map = self.get_live_fn() if self.get_live_fn else {}

        # Filter hidden processes (always keep main_source visible)
        filtered = [
            item for item in sessions_list
            if item["proc_name"] == main_source or item["proc_name"] not in hidden_procs
        ]

        # Smart sort: Main Source -> Playing -> Explicit Role -> Idle
        def _sort_key(item):
            proc = item["proc_name"]
            if proc == main_source:
                tier = 0
            else:
                live = live_map.get(proc)
                is_play = bool(live.get("is_playing", False)) if isinstance(live, dict) else bool(live)
                peak = float(live.get("peak", 0.0)) if isinstance(live, dict) else 0.0
                if is_play or peak > self.audio_threshold:
                    tier = 1
                elif proc in app_roles:
                    tier = 2
                else:
                    tier = 3
            return (tier, item["display_name"].lower())

        sorted_items = sorted(filtered, key=_sort_key)
        active_procs = {item["proc_name"] for item in sorted_items}
        self._active_procs = active_procs

        self.app_count_lbl.setText("1 app" if len(sorted_items) == 1 else f"{len(sorted_items)} apps")

        # Hide exited pooled rows without destroying them
        for proc, row in self._rows.items():
            if proc not in active_procs:
                row.hide()

        if not sorted_items:
            self.empty_card.show()
            self._row_order = ["__duck__", "__master__"]
            self._packed_order = []
            self._selected_idx = 0
            self._update_selection_highlight()
            return
        self.empty_card.hide()

        new_order = []
        for item in sorted_items:
            proc = item["proc_name"]
            new_order.append(proc)
            role_label = self._get_role_label(proc)
            live = live_map.get(proc)
            is_play = bool(live.get("is_playing", False)) if isinstance(live, dict) else bool(live)
            pin_val = pinned_vols.get(proc) if proc in pinned_vols else None
            boost_cap = max(1.0, float(app_boosts.get(proc, item.get("boost_cap", 1.0))))

            row = self._rows.get(proc)
            if row is None:
                row = _MixerAppRow(proc, item["display_name"], item.get("exe_path", ""), self.apps_host)
                row.volume_edited.connect(self._on_app_slider)
                row.mute_clicked.connect(self._toggle_app_mute)
                row.pin_clicked.connect(self._toggle_pin)
                row.boost_clicked.connect(self._cycle_boost)
                row.boost_reset_clicked.connect(self._reset_boost)
                row.role_clicked.connect(self._cycle_role)
                row.drag_state_changed.connect(self._set_dragging)
                self._rows[proc] = row
                self.apps_lay.insertWidget(self.apps_lay.count() - 1, row)
            row.update_data(
                exe_path=item.get("exe_path", ""),
                vol=float(item["volume"]),
                muted=bool(item["muted"]),
                is_playing=is_play,
                role_label=role_label,
                pin_val=pin_val,
                boost_cap=boost_cap,
                active_gain=self._active_boost_gain,
            )
            row.show()

        if allow_reorder:
            final_order = list(new_order)
            if final_order != self._packed_order:
                for idx, proc in enumerate(final_order):
                    self.apps_lay.insertWidget(idx, self._rows[proc])
                self._packed_order = final_order
        else:
            # Keep existing rows strictly locked in place; only drop exited & append brand-new apps
            kept = [p for p in self._packed_order if p in active_procs]
            kept_set = set(kept)
            appended = [p for p in new_order if p not in kept_set]
            final_order = kept + appended
            if appended:
                for proc in appended:
                    idx = final_order.index(proc)
                    self.apps_lay.insertWidget(idx, self._rows[proc])
            self._packed_order = final_order

        self._row_order = ["__duck__", "__master__"] + self._packed_order
        if self._selected_idx >= len(self._row_order):
            self._selected_idx = 0
        self._update_selection_highlight()

    def refresh_sessions(self) -> None:
        self.worker.request_refresh()

    def _style_master_ui(self) -> None:
        t = T.get_theme()
        name = self._master_name
        max_len = 24 if self._active_boost_gain > 1.005 else 33
        if len(name) > max_len:
            name = name[:max_len - 1] + "…"
        if self.master_name_lbl.text() != name:
            self.master_name_lbl.setText(name)
        if self._active_boost_gain > 1.005:
            hw_pct = int(round(self._master_hw_vol * 100))
            glbl = format_boost_label(self._active_boost_gain)
            self.master_boost_lbl.setText(f"{glbl} · HW {hw_pct}%")
            self.master_boost_lbl.setToolTip(
                f"Smart Headroom Boost active ({glbl}). Base output: {int(round(self._master_vol * 100))}% · "
                f"Actual Windows/device output: {hw_pct}%."
            )
            self.master_boost_lbl.show()
            self.master_name_lbl.setToolTip(
                f"{self._master_name}\nBase volume: {int(round(self._master_vol * 100))}% · Hardware output: {hw_pct}% ({glbl} boost)"
            )
        else:
            self.master_boost_lbl.hide()
            self.master_name_lbl.setToolTip(self._master_name)
        if not self.master_slider.is_dragging():
            self.master_slider.set_value(self._master_vol, emit=False)
        self.master_slider.set_muted(self._master_mute)
        self.master_pct_lbl.setText(f"{int(round(self._master_vol * 100))}%")
        self.master_pct_lbl.setStyleSheet(
            f"color: {t.danger if self._master_mute else t.accent}; background: transparent; border: none;"
        )
        self.master_mute_btn.set_icon("speaker_muted" if self._master_mute else "speaker")
        if self._master_mute:
            self.master_mute_btn.set_state_style(danger=True, fg=t.danger, bg=t.danger_dim, border=t.danger)
        else:
            self.master_mute_btn.set_state_style(show_border=True, fg=t.text_secondary, bg=t.bg_elevated, border=t.border_subtle)

    # ------------------------------------------------------------------
    # Status Pill & Quick Control Buttons
    # ------------------------------------------------------------------
    def _sync_status_and_controls(self, force: bool = False) -> None:
        self._update_status_badge()
        self.update_control_buttons(force=force)

    def _update_status_badge(self) -> None:
        raw = self.get_status_fn() if self.get_status_fn else "Idle"
        compact = raw
        low = (raw or "").lower()
        if low.startswith("ducking ") and " at " in low:
            # Shorten "Ducking dopamine at 20%" -> "Ducking · 20%" in compact pill
            pct = raw.rsplit(" at ", 1)[-1].strip()
            compact = f"Ducking · {pct}"
        elif low.startswith("paused "):
            compact = "Paused"
        self.status_pill.set_status(compact, max_len=20)
        self.status_pill.setToolTip(raw if raw != "Idle" else "Watching active audio sessions")
        with self.config_lock:
            prof = self.config_ref.get("current_profile", "Default")
        if self.profile_badge.text() != prof:
            self.profile_badge.setText(prof)

    def update_control_buttons(self, force: bool = False) -> None:
        paused = bool(self.is_watchdog_paused_fn()) if self.is_watchdog_paused_fn else False
        active_trigger, snoozed = ("", set())
        if self.get_snooze_state_fn:
            try:
                active_trigger, snoozed = self.get_snooze_state_fn()
            except Exception:
                pass
        sig = (paused, active_trigger, tuple(sorted(snoozed)), T.get_theme().key)
        if not force and sig == self._last_ctrl_sig:
            return
        self._last_ctrl_sig = sig

        if paused:
            self.pause_wd_btn.setText("Resume Watchdog")
            self.pause_wd_btn.setObjectName("warnActiveBtn")
        else:
            self.pause_wd_btn.setText("Pause Watchdog")
            self.pause_wd_btn.setObjectName("secondaryBtn")
        self.pause_wd_btn.style().unpolish(self.pause_wd_btn)
        self.pause_wd_btn.style().polish(self.pause_wd_btn)

        if active_trigger:
            sn = format_app_name(active_trigger)
            if len(sn) > 12:
                sn = sn[:11] + "…"
            self.snooze_btn.setText(f"Snooze {sn}")
            self.snooze_btn.setObjectName("accentActiveBtn")
        elif snoozed:
            self.snooze_btn.setText(f"Clear Snooze ({len(snoozed)})")
            self.snooze_btn.setObjectName("warnActiveBtn")
        else:
            self.snooze_btn.setText("Snooze Trigger")
            self.snooze_btn.setObjectName("secondaryBtn")
        self.snooze_btn.style().unpolish(self.snooze_btn)
        self.snooze_btn.style().polish(self.snooze_btn)

    def _on_click_pause_wd(self) -> None:
        if self.on_toggle_watchdog_pause_fn:
            try:
                self.on_toggle_watchdog_pause_fn("flyout")
            except Exception:
                pass
        self._sync_status_and_controls(force=True)

    def _on_click_snooze(self) -> None:
        if self.on_snooze_trigger_fn:
            try:
                self.on_snooze_trigger_fn("flyout")
            except Exception:
                pass
        self._sync_status_and_controls(force=True)

    def _open_settings(self) -> None:
        self.hide_flyout(immediate=True)
        if self.open_settings_fn:
            self.open_settings_fn()

    # ------------------------------------------------------------------
    # Audio Actions (instant optimistic UI + coalesced off-thread COM!)
    # ------------------------------------------------------------------
    def _on_master_slider(self, val: float) -> None:
        self._master_vol = val
        self.master_pct_lbl.setText(f"{int(round(val * 100))}%")
        if self._active_boost_gain > 1.005:
            hw_pct = int(round(self._master_hw_vol * 100))
            glbl = format_boost_label(self._active_boost_gain)
            self.master_boost_lbl.setText(f"{glbl} · HW {hw_pct}%")
        self.worker.set_master_volume(val)

    def _toggle_master_mute(self) -> None:
        self._master_mute = not self._master_mute
        self._style_master_ui()
        self.worker.set_master_mute(self._master_mute)

    def _on_app_slider(self, proc_name: str, val: float) -> None:
        self.worker.set_app_volume(proc_name, val)

    def _toggle_app_mute(self, proc_name: str) -> None:
        row = self._rows.get(proc_name)
        if not row:
            return
        new_mute = not row._muted
        row.set_external_state(row._vol, new_mute)
        self.worker.set_app_mute(proc_name, new_mute)

    def _cycle_boost(self, proc_name: str) -> None:
        row = self._rows.get(proc_name)
        if not row:
            return
        with self.config_lock:
            boosts = self.config_ref.setdefault("app_boosts", {})
            cur_cap = float(boosts.get(proc_name, 1.0))
            next_cap = next_boost_preset(cur_cap)
            if next_cap <= 1.005:
                boosts.pop(proc_name, None)
                target_vol = min(1.0, float(row.slider.value()))
            else:
                boosts[proc_name] = next_cap
                target_vol = next_cap
        self.save_config_fn()
        est_gain = max(1.0, min(target_vol, (1.0 / self._master_vol) if self._master_vol > 0.002 else MAX_BOOST_FACTOR))
        row.set_boost_state(next_cap, est_gain, new_vol=target_vol)
        self.worker.set_app_boost(proc_name, next_cap, target_volume=target_vol)
        if self.log_event_fn:
            try:
                if next_cap <= 1.005:
                    self.log_event_fn("BOOST", f"{proc_name}: boost disabled")
                else:
                    self.log_event_fn("BOOST", f"{proc_name}: boost set to {int(round(next_cap * 100))}%")
            except Exception:
                pass

    def _reset_boost(self, proc_name: str) -> None:
        row = self._rows.get(proc_name)
        if not row:
            return
        with self.config_lock:
            boosts = self.config_ref.setdefault("app_boosts", {})
            if proc_name not in boosts:
                return
            boosts.pop(proc_name, None)
        target_vol = min(1.0, float(row.slider.value()))
        self.save_config_fn()
        row.set_boost_state(1.0, self._active_boost_gain, new_vol=target_vol)
        self.worker.set_app_boost(proc_name, 1.0, target_volume=target_vol)
        if self.log_event_fn:
            try:
                self.log_event_fn("BOOST", f"{proc_name}: boost disabled")
            except Exception:
                pass

    def _style_cap_unpinned_btn(self, active: bool = False) -> None:
        t = T.get_theme()
        rad = max(3, min(5, t.radius_pill // 2))
        if active:
            self.cap_unpinned_btn.setStyleSheet(
                f"QPushButton {{ background-color: {t.accent_dim}; color: {t.accent}; "
                f"border: 1px solid {t.accent}; border-radius: {rad}px; "
                f"padding: 0px 8px; font-size: 9px; font-weight: 700; }}"
            )
        else:
            self.cap_unpinned_btn.setStyleSheet(
                f"QPushButton {{ background-color: {t.bg_elevated}; color: {t.text_secondary}; "
                f"border: 1px solid {t.border_subtle}; border-radius: {rad}px; "
                f"padding: 0px 8px; font-size: 9px; font-weight: 600; }}"
                f"QPushButton:hover {{ background-color: {t.bg_hover}; color: {t.text_primary}; border-color: {t.border_strong}; }}"
            )

    def _sync_cap_unpinned_btn(self) -> None:
        with self.config_lock:
            default_cap = max(0.0, min(1.0, float(self.config_ref.get("default_start_volume", 0.5))))
        pct = int(round(default_cap * 100))
        self._style_cap_unpinned_btn(active=False)
        self.cap_unpinned_btn.setText(f"Cap Unpinned · {pct}%")
        self.cap_unpinned_btn.setToolTip(
            f"Set all unpinned, non-ignored, non-boosted apps (excluding Main Source) "
            f"to the default cap ({pct}%)."
        )

    def _reset_unpinned_to_default_cap(self) -> None:
        with self.config_lock:
            curr_name = self.config_ref.get("current_profile", "Default")
            profile = self.config_ref.get("profiles", {}).get(curr_name, {})
            main_source = (profile.get("main_source", "") or "").lower()
            default_cap = max(0.0, min(1.0, float(self.config_ref.get("default_start_volume", 0.5))))
            pinned = {str(k).strip().lower() for k in self.config_ref.get("pinned_start_volumes", {})}
            ignored = {str(p).strip().lower() for p in self.config_ref.get("ignored_processes", [])}
            boosted = {
                str(k).strip().lower()
                for k, v in self.config_ref.get("app_boosts", {}).items()
                if float(v) > 1.005
            }

        changed = []
        for proc in list(self._active_procs):
            if proc == main_source or proc in pinned or proc in ignored or proc in boosted:
                continue
            row = self._rows.get(proc)
            if not row or abs(row._vol - default_cap) <= 0.005:
                continue
            row.set_external_state(default_cap, row._muted)
            self.worker.set_app_volume(proc, default_cap)
            changed.append(proc)

        pct = int(round(default_cap * 100))
        self._style_cap_unpinned_btn(active=True)
        if changed:
            label = "Capped 1 app" if len(changed) == 1 else f"Capped {len(changed)} apps"
            self.cap_unpinned_btn.setText(label)
            if self.log_event_fn:
                try:
                    self.log_event_fn(
                        "AUTO_CAP",
                        f"Reset {len(changed)} unpinned app(s) -> {pct}% (flyout): {', '.join(sorted(changed))}",
                    )
                except Exception:
                    pass
        else:
            self.cap_unpinned_btn.setText(f"All at {pct}%")
        self._cap_feedback_timer.start()

    def _toggle_pin(self, proc_name: str) -> None:
        row = self._rows.get(proc_name)
        if not row:
            return
        with self.config_lock:
            pinned = self.config_ref.setdefault("pinned_start_volumes", {})
            if proc_name in pinned:
                del pinned[proc_name]
                new_val = None
            else:
                new_val = round(float(row.slider.value()), 2)
                pinned[proc_name] = new_val
        row._pin_val = new_val
        row._style_pin()
        self.save_config_fn()

    def _cycle_role(self, proc_name: str) -> None:
        cycle = ("duck", "pause", "ignore")
        with self.config_lock:
            curr_name = self.config_ref.get("current_profile", "Default")
            profile = self.config_ref.get("profiles", {}).get(curr_name, {})
            if proc_name == (profile.get("main_source", "") or "").lower():
                return
            app_roles = profile.setdefault("app_roles", {})
            old_role = app_roles.get(proc_name)
            next_role = cycle[(cycle.index(old_role) + 1) % len(cycle)] if old_role in cycle else "duck"
            app_roles[proc_name] = next_role

        self.save_config_fn()
        row = self._rows.get(proc_name)
        if row:
            rl = self._get_role_label(proc_name)
            row._role_label = rl
            row.role_chip.set_role(rl)

        if self.log_event_fn:
            try:
                self.log_event_fn("ROLE_CHANGE", f"{proc_name}: {old_role or 'default'} -> {next_role} (flyout)")
            except Exception:
                pass
        if self.on_role_changed_fn:
            try:
                self.on_role_changed_fn()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Keyboard Navigation
    # ------------------------------------------------------------------
    def _update_selection_highlight(self) -> None:
        sel_key = self._row_order[self._selected_idx] if self._row_order else None
        self.duck_card.set_accent_border(sel_key == "__duck__")
        self.master_card.set_accent_border(sel_key == "__master__")
        for proc in self._active_procs:
            row = self._rows.get(proc)
            if row:
                row.set_selected(proc == sel_key)
                if proc == sel_key:
                    self.scroll.ensureWidgetVisible(row, 0, 12)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        fine = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        step = 0.01 if fine else self.SCROLL_STEP

        if key == Qt.Key.Key_Escape:
            self.hide_flyout()
        elif key == Qt.Key.Key_Up:
            if self._row_order:
                self._selected_idx = (self._selected_idx - 1) % len(self._row_order)
                self._update_selection_highlight()
        elif key == Qt.Key.Key_Down:
            if self._row_order:
                self._selected_idx = (self._selected_idx + 1) % len(self._row_order)
                self._update_selection_highlight()
        elif key == Qt.Key.Key_Home:
            self._selected_idx = 0
            self._update_selection_highlight()
        elif key == Qt.Key.Key_End and self._row_order:
            self._selected_idx = len(self._row_order) - 1
            self._update_selection_highlight()
        elif key == Qt.Key.Key_Left:
            self._adjust_selected_vol(-step)
        elif key == Qt.Key.Key_Right:
            self._adjust_selected_vol(step)
        elif key == Qt.Key.Key_M:
            self._mute_selected()
        elif key == Qt.Key.Key_P:
            self._pin_selected()
        elif key == Qt.Key.Key_B:
            self._boost_selected()
        elif key == Qt.Key.Key_R:
            self._role_selected()
        else:
            super().keyPressEvent(event)

    def _adjust_selected_vol(self, delta: float) -> None:
        if not self._row_order:
            return
        key = self._row_order[self._selected_idx]
        if key == "__duck__":
            nv = max(0.0, min(1.0, round(self.duck_slider.value() + delta, 2)))
            self.duck_slider.set_value(nv, emit=True)
        elif key == "__master__":
            nv = max(0.0, min(1.0, round(self.master_slider.value() + delta, 2)))
            self.master_slider.set_value(nv, emit=True)
        else:
            row = self._rows.get(key)
            if row:
                nv = max(0.0, min(row._boost_cap, round(row.slider.value() + delta, 2)))
                row.slider.set_value(nv, emit=True)

    def _mute_selected(self) -> None:
        if not self._row_order:
            return
        key = self._row_order[self._selected_idx]
        if key == "__master__":
            self._toggle_master_mute()
        elif key != "__duck__":
            self._toggle_app_mute(key)

    def _pin_selected(self) -> None:
        if not self._row_order:
            return
        key = self._row_order[self._selected_idx]
        if key not in ("__duck__", "__master__"):
            self._toggle_pin(key)

    def _boost_selected(self) -> None:
        if not self._row_order:
            return
        key = self._row_order[self._selected_idx]
        if key not in ("__duck__", "__master__"):
            self._cycle_boost(key)

    def _role_selected(self) -> None:
        if not self._row_order:
            return
        key = self._row_order[self._selected_idx]
        if key not in ("__duck__", "__master__"):
            self._cycle_role(key)
