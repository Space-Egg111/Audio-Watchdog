"""Modern resizable PySide6 Settings & Live Monitor window for Audio Watchdog."""

from __future__ import annotations

import threading
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import (
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFont,
    QKeyEvent,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import ui_theme as T
from audio_worker import format_app_name, get_cached_exe_qimage
from mixer_flyout import normalize_hotkey_string, parse_hotkey_string
from ui_widgets import (
    AppBadgeIcon,
    CardFrame,
    IconButton,
    MeterSlider,
    PeakBar,
    SegmentedControl,
    SmoothScrollArea,
    StatusPill,
    ThemedInputDialog,
    ToggleSwitch,
    draw_vector_icon,
    make_font,
)


# ---------------------------------------------------------------------------
# Sidebar Navigation Item
# ---------------------------------------------------------------------------
class _NavButton(QAbstractButton):
    def __init__(self, label: str, icon_name: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._label = label
        self._icon_name = icon_name
        self._active = False
        self._hover = False
        self.setFixedHeight(36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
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
        rect = QRectF(self.rect()).adjusted(0, 1, 0, -1)
        if self._active:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t.bg_elevated))
            p.drawRoundedRect(rect, t.radius_control, t.radius_control)
            # Crisp left accent indicator bar
            p.setBrush(QColor(t.accent))
            p.drawRoundedRect(QRectF(2, rect.center().y() - 9, 3, 18), 1.5, 1.5)
        elif self._hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t.bg_hover))
            p.drawRoundedRect(rect, t.radius_control, t.radius_control)

        fg = QColor(t.text_primary if self._active else (t.text_primary if self._hover else t.text_secondary))
        ic_rect = QRectF(14, (self.height() - 16) / 2.0, 16, 16)
        draw_vector_icon(p, self._icon_name, ic_rect, QColor(t.accent) if self._active else fg, stroke=1.6)

        p.setFont(make_font(12, QFont.Weight.DemiBold if self._active else QFont.Weight.Medium))
        p.setPen(fg)
        p.drawText(QRectF(39, 0, self.width() - 46, self.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._label)
        p.end()


# ---------------------------------------------------------------------------
# Visual Theme Preview Card
# ---------------------------------------------------------------------------
class _ThemePreviewCard(QAbstractButton):
    def __init__(self, theme_key: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.theme_key = theme_key
        self._selected = False
        self._hover = False
        self.setFixedHeight(148)
        self.setMinimumWidth(145)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_selected(self, sel: bool) -> None:
        if self._selected != sel:
            self._selected = sel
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
        cur = T.get_theme()
        pv = T.get_theme(self.theme_key)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        outer = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        border_col = QColor(cur.accent if self._selected else (cur.border_strong if self._hover else cur.border_subtle))
        p.setBrush(QColor(cur.bg_surface))
        p.setPen(QPen(border_col, 1.8 if self._selected else 1.0))
        p.drawRoundedRect(outer, cur.radius_card, cur.radius_card)

        # Mini live UI mockup
        mock = QRectF(outer.left() + 10, outer.top() + 10, outer.width() - 20, 82)
        p.setBrush(QColor(pv.bg_window))
        p.setPen(QPen(QColor(pv.border_strong), 1.0))
        p.drawRoundedRect(mock, min(8, pv.radius_window), min(8, pv.radius_window))

        # Mock header dot + status pill
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(pv.accent))
        p.drawEllipse(QRectF(mock.left() + 8, mock.top() + 8, 6, 6))
        p.setBrush(QColor(pv.text_primary))
        p.drawRoundedRect(QRectF(mock.left() + 18, mock.top() + 9, 34, 4), 2, 2)
        p.setBrush(QColor(pv.status_idle_bg))
        p.drawRoundedRect(QRectF(mock.right() - 32, mock.top() + 7, 24, 8), 4, 4)
        p.setBrush(QColor(pv.status_idle))
        p.drawEllipse(QRectF(mock.right() - 28, mock.top() + 9, 4, 4))

        # Mock cards + slider track
        for idx, ratio in enumerate((0.68, 0.42)):
            cy = mock.top() + 24 + idx * 26
            cr = QRectF(mock.left() + 8, cy, mock.width() - 16, 21)
            p.setBrush(QColor(pv.bg_surface))
            p.setPen(QPen(QColor(pv.border_subtle), 1.0))
            p.drawRoundedRect(cr, min(5, pv.radius_card), min(5, pv.radius_card))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(pv.meter_bg))
            tr = QRectF(cr.left() + 8, cr.bottom() - 8, cr.width() - 16, 4)
            p.drawRoundedRect(tr, 2, 2)
            p.setBrush(QColor(pv.accent if idx == 0 else pv.status_duck))
            p.drawRoundedRect(QRectF(tr.left(), tr.top(), tr.width() * ratio, tr.height()), 2, 2)

        # Label & active chip
        p.setFont(make_font(12, QFont.Weight.DemiBold))
        p.setPen(QColor(cur.text_primary))
        p.drawText(QRectF(outer.left() + 12, mock.bottom() + 8, outer.width() - 24, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, pv.name)

        p.setFont(make_font(10, QFont.Weight.Normal))
        p.setPen(QColor(cur.accent if self._selected else cur.text_muted))
        sub = "Active theme" if self._selected else "Click to apply"
        p.drawText(QRectF(outer.left() + 12, mock.bottom() + 26, outer.width() - 24, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, sub)
        p.end()


# ---------------------------------------------------------------------------
# Quick Mixer Layout Wireframe Card
# ---------------------------------------------------------------------------
class _LayoutPreviewCard(QAbstractButton):
    def __init__(self, mode_key: str, title: str, subtitle: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.mode_key = mode_key
        self._title = title
        self._subtitle = subtitle
        self._selected = False
        self._hover = False
        self.setFixedHeight(146)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_selected(self, sel: bool) -> None:
        if self._selected != sel:
            self._selected = sel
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
        outer = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        border = QColor(t.accent if self._selected else (t.border_strong if self._hover else t.border_subtle))
        p.setBrush(QColor(t.bg_surface))
        p.setPen(QPen(border, 1.8 if self._selected else 1.0))
        p.drawRoundedRect(outer, t.radius_card, t.radius_card)

        # Vertical layout: monitor wireframe on top, clean full-width text below (never clips!)
        scr_w = min(132, outer.width() - 28)
        scr = QRectF(outer.center().x() - scr_w / 2.0, outer.top() + 12, scr_w, 68)
        p.setBrush(QColor(t.bg_sunken))
        p.setPen(QPen(QColor(t.border_strong), 1.0))
        p.drawRoundedRect(scr, 5, 5)
        # Mini taskbar strip
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.bg_elevated))
        p.drawRect(QRectF(scr.left() + 1, scr.bottom() - 8, scr.width() - 2, 7))
        # Flyout silhouette
        p.setBrush(QColor(t.accent_dim))
        p.setPen(QPen(QColor(t.accent), 1.25))
        if self.mode_key == "compact":
            fly = QRectF(scr.right() - 38, scr.bottom() - 44, 33, 33)
        else:
            fly = QRectF(scr.right() - 32, scr.top() + 2, 30, scr.height() - 10)
        p.drawRoundedRect(fly, 3, 3)

        tx = outer.left() + 14
        tw = outer.width() - 28
        p.setFont(make_font(12, QFont.Weight.DemiBold))
        p.setPen(QColor(t.text_primary))
        p.drawText(QRectF(tx, scr.bottom() + 9, tw, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._title)

        p.setFont(make_font(10, QFont.Weight.Normal))
        p.setPen(QColor(t.text_secondary))
        p.drawText(QRectF(tx, scr.bottom() + 27, tw, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._subtitle)

        p.setFont(make_font(10, QFont.Weight.DemiBold))
        p.setPen(QColor(t.accent if self._selected else t.text_muted))
        p.drawText(QRectF(tx, outer.bottom() - 20, tw, 15), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "Selected" if self._selected else "Click to select")
        p.end()


# ---------------------------------------------------------------------------
# Main Settings Window
# ---------------------------------------------------------------------------
class SettingsWindow(QWidget):
    """Resizable, multi-theme PySide6 Settings & Live Audio Monitor."""

    theme_changed = Signal(str)
    layout_mode_changed = Signal(str)

    _HOTKEY_META = [
        ("toggle_flyout", "Open Quick Mixer", "Toggle the floating Quick Mixer flyout."),
        ("toggle_watchdog_pause", "Pause / Resume Watchdog", "Temporarily pause automatic ducking, pausing, and auto-capping."),
        ("snooze_active_trigger", "Snooze Active Trigger", "Ignore the active duck/pause trigger for this session without changing rules."),
        ("toggle_mic_guard", "Toggle Mic Guard", "Turn automatic microphone volume lock (100%) on or off."),
    ]

    _PAGES = [
        ("Behavior", "sliders"),
        ("Live Apps", "activity"),
        ("Pinned Volumes", "pin"),
        ("Hotkeys", "keyboard"),
        ("Appearance", "palette"),
        ("History", "history"),
    ]

    def __init__(
        self,
        config_ref: dict,
        config_lock: threading.RLock,
        default_profile: dict,
        default_hotkeys: dict,
        default_ignored: list,
        save_config_fn: Callable[[], None],
        save_config_immediate_fn: Callable[[], None],
        flush_pending_save_fn: Callable[[], None],
        set_startup_fn: Callable[[bool], None],
        get_status_fn: Callable[[], str],
        get_live_snapshot_fn: Callable[[], dict],
        get_event_log_fn: Callable[[], list],
        clear_event_log_fn: Callable[[], None],
        log_event_fn: Callable[[str, str], None],
        is_watchdog_paused_fn: Callable[[], bool],
        toggle_watchdog_paused_fn: Callable[[str], bool],
        is_mic_guard_enabled_fn: Callable[[], bool],
        toggle_mic_guard_fn: Callable[[str], bool],
        get_snooze_state_fn: Callable[[], tuple],
        snooze_or_clear_fn: Callable[[str], bool],
        get_hotkey_errors_fn: Callable[[], dict],
        reload_hotkeys_fn: Callable[[], None],
        toggle_flyout_fn: Callable[[], None],
        notify_flyout_refresh_fn: Callable[[], None],
    ):
        super().__init__(None)
        self.config_ref = config_ref
        self.config_lock = config_lock
        self.default_profile = default_profile
        self.default_hotkeys = default_hotkeys
        self.default_ignored = default_ignored
        self.save_config_fn = save_config_fn
        self.save_config_immediate_fn = save_config_immediate_fn
        self.flush_pending_save_fn = flush_pending_save_fn
        self.set_startup_fn = set_startup_fn
        self.get_status_fn = get_status_fn
        self.get_live_snapshot_fn = get_live_snapshot_fn
        self.get_event_log_fn = get_event_log_fn
        self.clear_event_log_fn = clear_event_log_fn
        self.log_event_fn = log_event_fn
        self.is_watchdog_paused_fn = is_watchdog_paused_fn
        self.toggle_watchdog_paused_fn = toggle_watchdog_paused_fn
        self.is_mic_guard_enabled_fn = is_mic_guard_enabled_fn
        self.toggle_mic_guard_fn = toggle_mic_guard_fn
        self.get_snooze_state_fn = get_snooze_state_fn
        self.snooze_or_clear_fn = snooze_or_clear_fn
        self.get_hotkey_errors_fn = get_hotkey_errors_fn
        self.reload_hotkeys_fn = reload_hotkeys_fn
        self.toggle_flyout_fn = toggle_flyout_fn
        self.notify_flyout_refresh_fn = notify_flyout_refresh_fn

        self.setWindowTitle("Audio Watchdog")
        self.resize(820, 700)
        self.setMinimumSize(720, 560)

        self._refreshing = False
        self._active_page = "Behavior"
        self._nav_buttons: Dict[str, _NavButton] = {}
        self._page_indices: Dict[str, int] = {}
        self._stream_widgets: Dict[str, dict] = {}
        self._stream_order: List[str] = []
        self._pinned_widgets: Dict[str, dict] = {}
        self._hotkey_rows: Dict[str, dict] = {}
        self._hotkey_local_errors: Dict[str, str] = {}
        self._capturing_slot: Optional[str] = None
        self._last_ignored_sig = None
        self._last_ctrl_sig = None
        self._history_filter = "All"
        self._last_history_sig = None
        self._theme_cards: Dict[str, _ThemePreviewCard] = {}
        self._layout_cards: Dict[str, _LayoutPreviewCard] = {}
        self._cards_all: List[CardFrame] = []

        self._build_shell()
        self._build_behavior_page()
        self._build_live_page()
        self._build_pinned_page()
        self._build_hotkeys_page()
        self._build_appearance_page()
        self._build_history_page()

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(450)
        self._status_timer.timeout.connect(self._poll_status)

        self._live_timer = QTimer(self)
        self._live_timer.setInterval(250)  # snappy live peaks while Live Apps is visible
        self._live_timer.timeout.connect(self._poll_live_apps)

        self.switch_page("Behavior")
        self.apply_theme()
        self.refresh_all()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _get_profile(self) -> dict:
        with self.config_lock:
            curr = self.config_ref.get("current_profile", "Default")
            profs = self.config_ref.setdefault("profiles", {})
            if curr not in profs:
                profs[curr] = dict(self.default_profile)
            return profs[curr]

    def _get_ignored_set(self) -> set[str]:
        with self.config_lock:
            raw = self.config_ref.get("ignored_processes")
            if not isinstance(raw, list):
                raw = self.default_ignored
            return {str(p).strip().lower() for p in raw if str(p).strip()}

    def _make_card(self, title: str, subtitle: str = "") -> tuple[CardFrame, QVBoxLayout]:
        card = CardFrame(elevated=False)
        self._cards_all.append(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hdr = QVBoxLayout()
        hdr.setSpacing(2)
        t_lbl = QLabel(title.upper())
        t_lbl.setProperty("role", "cardTitle")
        hdr.addWidget(t_lbl)
        if subtitle:
            s_lbl = QLabel(subtitle)
            s_lbl.setProperty("role", "cardSubtitle")
            s_lbl.setWordWrap(True)
            hdr.addWidget(s_lbl)
        lay.addLayout(hdr)
        return card, lay

    def _make_slider_row(
        self,
        title: str,
        hint: str,
        min_v: float,
        max_v: float,
        on_change: Callable[[float], None],
        wheel_step: float = 0.05,
        fine_step: float = 0.01,
    ) -> tuple[QWidget, MeterSlider, QLabel]:
        wrap = QWidget()
        wrap.setObjectName("flatRow")
        v = QVBoxLayout(wrap)
        v.setContentsMargins(0, 2, 0, 2)
        v.setSpacing(4)

        top = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(1)
        lbl = QLabel(title)
        lbl.setProperty("role", "rowTitle")
        col.addWidget(lbl)
        if hint:
            hl = QLabel(hint)
            hl.setProperty("role", "rowHint")
            hl.setWordWrap(True)
            col.addWidget(hl)
        top.addLayout(col, 1)

        pill = QLabel("--")
        pill.setProperty("role", "valuePill")
        pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pill.setFixedSize(64, 24)
        top.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        v.addLayout(top)

        slider = MeterSlider(min_v, max_v, min_v, wheel_step=wheel_step, fine_step=fine_step, show_meter=False)
        slider.value_changed.connect(on_change)
        v.addWidget(slider)
        return wrap, slider, pill

    def _make_switch_row(self, title: str, hint: str, on_toggle: Callable[[bool], None]) -> tuple[QWidget, ToggleSwitch]:
        w = QWidget()
        w.setObjectName("flatRow")
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 2, 0, 2)
        h.setSpacing(12)

        col = QVBoxLayout()
        col.setSpacing(1)
        lbl = QLabel(title)
        lbl.setProperty("role", "rowTitle")
        col.addWidget(lbl)
        if hint:
            hl = QLabel(hint)
            hl.setProperty("role", "rowHint")
            hl.setWordWrap(True)
            col.addWidget(hl)
        h.addLayout(col, 1)

        sw = ToggleSwitch(False)
        sw.toggled.connect(on_toggle)
        h.addWidget(sw, 0, Qt.AlignmentFlag.AlignVCenter)
        return w, sw

    def _make_divider(self) -> QFrame:
        div = QFrame()
        div.setFixedHeight(1)
        div.setProperty("role", "divider")
        return div

    # ------------------------------------------------------------------
    # Shell: Left Sidebar + Right Stacked Content Area
    # ------------------------------------------------------------------
    def _build_shell(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Left Navigation Sidebar
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(206)
        sb = QVBoxLayout(self.sidebar)
        sb.setContentsMargins(14, 18, 14, 16)
        sb.setSpacing(4)

        brand = QHBoxLayout()
        brand.setSpacing(8)
        self.brand_dot = QFrame()
        self.brand_dot.setFixedSize(10, 10)
        brand.addWidget(self.brand_dot)
        self.brand_lbl = QLabel("Audio Watchdog")
        brand.addWidget(self.brand_lbl)
        brand.addStretch()
        sb.addLayout(brand)

        self.status_pill = StatusPill()
        sb.addSpacing(4)
        sb.addWidget(self.status_pill, 0, Qt.AlignmentFlag.AlignLeft)
        sb.addSpacing(14)

        for name, icon_name in self._PAGES:
            btn = _NavButton(name, icon_name)
            btn.clicked.connect(lambda _=False, n=name: self.switch_page(n))
            self._nav_buttons[name] = btn
            sb.addWidget(btn)

        sb.addStretch(1)

        self.open_mixer_btn = QPushButton("Open Quick Mixer")
        self.open_mixer_btn.setObjectName("secondaryBtn")
        self.open_mixer_btn.setFixedHeight(32)
        self.open_mixer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_mixer_btn.clicked.connect(self.toggle_flyout_fn)
        sb.addWidget(self.open_mixer_btn)

        root.addWidget(self.sidebar)

        # Right Main Content Column
        right = QWidget()
        right.setObjectName("contentRoot")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(24, 18, 24, 16)
        rl.setSpacing(12)

        # Top header: page title + profile bar
        top = QHBoxLayout()
        top.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self.page_title_lbl = QLabel("Behavior")
        self.page_sub_lbl = QLabel("Automatic ducking, pausing & system defaults")
        title_col.addWidget(self.page_title_lbl)
        title_col.addWidget(self.page_sub_lbl)
        top.addLayout(title_col, 1)

        prof_wrap = QHBoxLayout()
        prof_wrap.setSpacing(6)
        self.prof_tag = QLabel("PROFILE")
        prof_wrap.addWidget(self.prof_tag)

        self.prof_combo = QComboBox()
        self.prof_combo.setMinimumWidth(145)
        self.prof_combo.setFixedHeight(30)
        self.prof_combo.currentTextChanged.connect(self._on_profile_changed)
        prof_wrap.addWidget(self.prof_combo)

        self.new_prof_btn = IconButton("plus", size=30, icon_size=15, tooltip="New Profile")
        self.new_prof_btn.clicked.connect(self._new_profile)
        prof_wrap.addWidget(self.new_prof_btn)

        self.del_prof_btn = IconButton("trash", size=30, icon_size=15, tooltip="Delete Profile")
        self.del_prof_btn.clicked.connect(self._delete_profile)
        prof_wrap.addWidget(self.del_prof_btn)
        top.addLayout(prof_wrap)
        rl.addLayout(top)

        self.stack = QStackedWidget()
        rl.addWidget(self.stack, 1)

        root.addWidget(right, 1)

    def _add_page(self, name: str, widget: QWidget) -> None:
        self._page_indices[name] = self.stack.addWidget(widget)

    def switch_page(self, name: str) -> None:
        if name != "Hotkeys":
            self._cancel_hotkey_capture()
        self._active_page = name
        for k, btn in self._nav_buttons.items():
            btn.set_active(k == name)
        idx = self._page_indices.get(name, 0)
        self.stack.setCurrentIndex(idx)

        subtitles = {
            "Behavior": "Automatic ducking, pausing & system defaults",
            "Live Apps": "Assign roles and per-app ducking levels in real time",
            "Pinned Volumes": "Remember launch volume caps for specific apps",
            "Hotkeys": "Global keyboard shortcuts that work in any app or game",
            "Appearance": "Choose your visual style and Quick Mixer layout",
            "History": "Recent state transitions, caps, and rule changes",
        }
        self.page_title_lbl.setText(name)
        self.page_sub_lbl.setText(subtitles.get(name, ""))

        if name == "Live Apps":
            self._poll_live_apps()
            if self.isVisible() and not self._live_timer.isActive():
                self._live_timer.start()
        else:
            self._live_timer.stop()

        if name == "Pinned Volumes":
            self.refresh_pinned_tab()
        elif name == "Hotkeys":
            self.refresh_hotkeys_tab()
        elif name == "Appearance":
            self.refresh_appearance_tab()
        elif name == "History":
            self.refresh_history_tab()

    # ------------------------------------------------------------------
    # Page 1: Behavior
    # ------------------------------------------------------------------
    def _build_behavior_page(self) -> None:
        scroll = SmoothScrollArea()
        host = QWidget()
        host.setObjectName("flatRow")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 2, 6, 12)
        lay.setSpacing(12)

        # Quick Controls
        qc_card, qc_lay = self._make_card(
            "Quick Controls",
            "Session-only overrides reachable without hotkeys.",
        )
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.pause_btn = QPushButton("Pause Watchdog")
        self.pause_btn.setObjectName("secondaryBtn")
        self.pause_btn.setFixedHeight(32)
        self.pause_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pause_btn.clicked.connect(lambda: self._on_click_pause_wd())
        btn_row.addWidget(self.pause_btn, 1)

        self.snooze_btn = QPushButton("Snooze Active Trigger")
        self.snooze_btn.setObjectName("secondaryBtn")
        self.snooze_btn.setFixedHeight(32)
        self.snooze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.snooze_btn.clicked.connect(lambda: self._on_click_snooze())
        btn_row.addWidget(self.snooze_btn, 1)

        self.mic_guard_btn = QPushButton("Mic Guard: On")
        self.mic_guard_btn.setObjectName("accentActiveBtn")
        self.mic_guard_btn.setFixedHeight(32)
        self.mic_guard_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_guard_btn.clicked.connect(self._on_click_mic_guard)
        btn_row.addWidget(self.mic_guard_btn, 1)
        qc_lay.addLayout(btn_row)

        self.qc_note_lbl = QLabel("")
        self.qc_note_lbl.setProperty("role", "rowHint")
        qc_lay.addWidget(self.qc_note_lbl)
        lay.addWidget(qc_card)

        # Target & Classification
        src_card, src_lay = self._make_card(
            "Target & Classification",
            "Choose the app being ducked or paused, and how unlisted apps behave.",
        )
        r1 = QHBoxLayout()
        r1.setSpacing(12)
        ms_lbl = QLabel("Main Source Process")
        ms_lbl.setProperty("role", "rowTitle")
        ms_lbl.setFixedWidth(165)
        r1.addWidget(ms_lbl)
        self.ms_entry = QLineEdit()
        self.ms_entry.setPlaceholderText("e.g. spotify.exe")
        self.ms_entry.textEdited.connect(lambda _t: self._save_general())
        r1.addWidget(self.ms_entry, 1)
        src_lay.addLayout(r1)

        r2 = QHBoxLayout()
        r2.setSpacing(12)
        dr_lbl = QLabel("Unclassified Apps")
        dr_lbl.setProperty("role", "rowTitle")
        dr_lbl.setFixedWidth(165)
        r2.addWidget(dr_lbl)
        self.dr_seg = SegmentedControl(["Duck Trigger", "Ignore"], value="Duck Trigger", height=32)
        self.dr_seg.changed.connect(lambda _v: self._save_general())
        r2.addWidget(self.dr_seg, 1)
        src_lay.addLayout(r2)
        lay.addWidget(src_card)

        # Ducking & Transitions
        dk_card, dk_lay = self._make_card(
            "Ducking & Transitions",
            "Fine-tune how deeply and smoothly your main audio fades.",
        )
        w1, self.vol_slider, self.vol_lbl = self._make_slider_row(
            "Global Ducking Level",
            "Target percentage of normal listening volume while ducking.",
            0.0, 1.0, self._on_duck_vol_slide, wheel_step=0.05, fine_step=0.01,
        )
        w2, self.gp_slider, self.gp_lbl = self._make_slider_row(
            "Grace Period",
            "Wait time after trigger audio stops before restoring or resuming.",
            0.0, 10.0, self._on_gp_slide, wheel_step=0.5, fine_step=0.1,
        )
        w3, self.fs_slider, self.fs_lbl = self._make_slider_row(
            "Fade Speed",
            "How quickly volume ramps down and back up.",
            0.0, 1.0, self._on_fs_slide, wheel_step=0.05, fine_step=0.01,
        )
        dk_lay.addWidget(w1)
        dk_lay.addWidget(w2)
        dk_lay.addWidget(w3)
        dk_lay.addWidget(self._make_divider())
        sw_ind_w, self.ind_duck_sw = self._make_switch_row(
            "Individual App Ducking Levels",
            "Override the global level per app inside the Live Apps tab.",
            lambda _c: self._save_general(),
        )
        dk_lay.addWidget(sw_ind_w)
        lay.addWidget(dk_card)

        # System & Auto-Cap
        sys_card, sys_lay = self._make_card(
            "System & Auto-Cap",
            "Startup behavior and default launch volume cap for newly detected apps.",
        )
        sw_st_w, self.startup_sw = self._make_switch_row(
            "Run on Windows Startup",
            "Launch quietly into the system tray when you sign in.",
            self._on_toggle_startup,
        )
        sys_lay.addWidget(sw_st_w)
        w_cap, self.cap_slider, self.cap_lbl = self._make_slider_row(
            "Default New App Start Cap",
            "Caps loud newly launched apps (never affects your Main Source).",
            0.0, 1.0, self._on_cap_slide, wheel_step=0.05, fine_step=0.01,
        )
        sys_lay.addWidget(w_cap)
        lay.addWidget(sys_card)

        # Ignored Processes
        ign_card, ign_lay = self._make_card(
            "Ignored Processes",
            "Processes skipped by auto-capping and default trigger rules.",
        )
        sw_hi_w, self.hide_ign_sw = self._make_switch_row(
            "Hide ignored apps in Quick Mixer",
            "Always keeps audiodg.exe, system, and idle hidden.",
            self._on_toggle_hide_ignored,
        )
        ign_lay.addWidget(sw_hi_w)

        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        self.ign_entry = QLineEdit()
        self.ign_entry.setPlaceholderText("Add process (e.g. obs64.exe)")
        self.ign_entry.returnPressed.connect(self._add_ignored_process)
        add_row.addWidget(self.ign_entry, 1)

        add_btn = QPushButton("Add")
        add_btn.setObjectName("primaryBtn")
        add_btn.setFixedHeight(32)
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.clicked.connect(self._add_ignored_process)
        add_row.addWidget(add_btn)

        self.ign_filter = QLineEdit()
        self.ign_filter.setPlaceholderText("Filter list…")
        self.ign_filter.setFixedWidth(145)
        self.ign_filter.textChanged.connect(lambda _t: self._rebuild_ignored_list(force=True))
        add_row.addWidget(self.ign_filter)
        ign_lay.addLayout(add_row)

        self.ign_list_box = QFrame()
        self.ign_list_box.setProperty("role", "sunkenBox")
        self.ign_list_lay = QVBoxLayout(self.ign_list_box)
        self.ign_list_lay.setContentsMargins(10, 8, 10, 8)
        self.ign_list_lay.setSpacing(4)
        ign_lay.addWidget(self.ign_list_box)
        lay.addWidget(ign_card)

        lay.addStretch(1)
        scroll.setWidget(host)
        self._add_page("Behavior", scroll)

    # ------------------------------------------------------------------
    # Page 2: Live Apps
    # ------------------------------------------------------------------
    def _build_live_page(self) -> None:
        page = QWidget()
        page.setObjectName("flatRow")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        bar = QHBoxLayout()
        self.live_count_lbl = QLabel("0 detected")
        self.live_count_lbl.setProperty("role", "cardTitle")
        bar.addWidget(self.live_count_lbl)
        bar.addStretch()

        self.live_filter = QLineEdit()
        self.live_filter.setPlaceholderText("Search apps…")
        self.live_filter.setFixedWidth(200)
        self.live_filter.textChanged.connect(lambda _t: self._poll_live_apps())
        bar.addWidget(self.live_filter)
        lay.addLayout(bar)

        scroll = SmoothScrollArea()
        self.live_host = QWidget()
        self.live_host.setObjectName("flatRow")
        self.live_lay = QVBoxLayout(self.live_host)
        self.live_lay.setContentsMargins(0, 0, 6, 8)
        self.live_lay.setSpacing(8)

        self.live_empty, el = self._make_card(
            "No Live Audio Sessions",
            "Active audio apps appear here automatically so you can assign Main Source, Pause Trigger, Duck Trigger, or Ignore.",
        )
        self.live_lay.addWidget(self.live_empty)
        self.live_lay.addStretch(1)
        scroll.setWidget(self.live_host)
        lay.addWidget(scroll, 1)
        self._add_page("Live Apps", page)

    # ------------------------------------------------------------------
    # Page 3: Pinned Volumes
    # ------------------------------------------------------------------
    def _build_pinned_page(self) -> None:
        page = QWidget()
        page.setObjectName("flatRow")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        bar = QHBoxLayout()
        self.pinned_count_lbl = QLabel("0 pinned")
        self.pinned_count_lbl.setProperty("role", "cardTitle")
        bar.addWidget(self.pinned_count_lbl)
        bar.addStretch()
        lay.addLayout(bar)

        scroll = SmoothScrollArea()
        self.pinned_host = QWidget()
        self.pinned_host.setObjectName("flatRow")
        self.pinned_lay = QVBoxLayout(self.pinned_host)
        self.pinned_lay.setContentsMargins(0, 0, 6, 8)
        self.pinned_lay.setSpacing(8)

        self.pinned_empty, _ = self._make_card(
            "No Pinned Apps Yet",
            "Open Quick Mixer and click Pin on any app to remember its launch volume every time it starts.",
        )
        self.pinned_lay.addWidget(self.pinned_empty)
        self.pinned_lay.addStretch(1)
        scroll.setWidget(self.pinned_host)
        lay.addWidget(scroll, 1)
        self._add_page("Pinned Volumes", page)

    # ------------------------------------------------------------------
    # Page 4: Hotkeys
    # ------------------------------------------------------------------
    def _build_hotkeys_page(self) -> None:
        scroll = SmoothScrollArea()
        host = QWidget()
        host.setObjectName("flatRow")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 2, 6, 12)
        lay.setSpacing(12)

        card, cl = self._make_card(
            "Global Hotkeys",
            "Click Set and press a modifier + key combo (or F1–F24). Esc cancels. Changes apply immediately.",
        )
        for idx, (slot, label, desc) in enumerate(self._HOTKEY_META):
            if idx > 0:
                cl.addWidget(self._make_divider())

            wrap = QWidget()
            wrap.setObjectName("flatRow")
            vl = QVBoxLayout(wrap)
            vl.setContentsMargins(0, 4, 0, 4)
            vl.setSpacing(4)

            row = QHBoxLayout()
            row.setSpacing(8)
            tc = QVBoxLayout()
            tc.setSpacing(1)
            tl = QLabel(label)
            tl.setProperty("role", "rowTitle")
            dl = QLabel(desc)
            dl.setProperty("role", "rowHint")
            dl.setWordWrap(True)
            tc.addWidget(tl)
            tc.addWidget(dl)
            row.addLayout(tc, 1)

            badge = QLabel("None")
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setFixedSize(134, 30)
            badge.setFont(make_font(11, QFont.Weight.DemiBold, mono=True))
            row.addWidget(badge)

            set_btn = QPushButton("Set")
            set_btn.setObjectName("primaryBtn")
            set_btn.setFixedSize(64, 30)
            set_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            set_btn.clicked.connect(lambda _=False, s=slot: self._begin_hotkey_capture(s))
            row.addWidget(set_btn)

            clear_btn = QPushButton("Clear")
            clear_btn.setObjectName("secondaryBtn")
            clear_btn.setFixedSize(60, 30)
            clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            clear_btn.clicked.connect(lambda _=False, s=slot: self._clear_hotkey_slot(s))
            row.addWidget(clear_btn)

            vl.addLayout(row)

            err_lbl = QLabel("")
            err_lbl.setProperty("role", "warnText")
            err_lbl.setVisible(False)
            vl.addWidget(err_lbl)
            cl.addWidget(wrap)

            self._hotkey_rows[slot] = {
                "badge": badge,
                "set_btn": set_btn,
                "clear_btn": clear_btn,
                "err_lbl": err_lbl,
            }

        lay.addWidget(card)
        lay.addStretch(1)
        scroll.setWidget(host)
        self._add_page("Hotkeys", scroll)

    # ------------------------------------------------------------------
    # Page 5: Appearance (All 3 Themes + Both Flyout Layouts)
    # ------------------------------------------------------------------
    def _build_appearance_page(self) -> None:
        scroll = SmoothScrollArea()
        host = QWidget()
        host.setObjectName("flatRow")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 2, 6, 12)
        lay.setSpacing(12)

        th_card, th_lay = self._make_card(
            "Visual Style",
            "Instantly switches palette, corner geometry, row density, and window chrome across the whole app.",
        )
        grid = QHBoxLayout()
        grid.setSpacing(10)
        for key in T.THEME_ORDER:
            card = _ThemePreviewCard(key)
            card.clicked.connect(lambda _=False, k=key: self._select_theme(k))
            self._theme_cards[key] = card
            grid.addWidget(card, 1)
        th_lay.addLayout(grid)
        lay.addWidget(th_card)

        lo_card, lo_lay = self._make_card(
            "Quick Mixer Layout",
            "Choose how the floating Quick Mixer opens above your taskbar. You can also toggle it directly from the flyout header.",
        )
        lrow = QHBoxLayout()
        lrow.setSpacing(10)
        c_card = _LayoutPreviewCard(
            "compact",
            "Compact Auto-Fit Card",
            "Hugs active apps neatly above the taskbar.",
        )
        c_card.clicked.connect(lambda: self._select_layout("compact"))
        d_card = _LayoutPreviewCard(
            "drawer",
            "Full-Height Side Drawer",
            "Spans the full right edge for many apps.",
        )
        d_card.clicked.connect(lambda: self._select_layout("drawer"))
        self._layout_cards["compact"] = c_card
        self._layout_cards["drawer"] = d_card
        lrow.addWidget(c_card, 1)
        lrow.addWidget(d_card, 1)
        lo_lay.addLayout(lrow)
        lay.addWidget(lo_card)

        lay.addStretch(1)
        scroll.setWidget(host)
        self._add_page("Appearance", scroll)

    # ------------------------------------------------------------------
    # Page 6: History
    # ------------------------------------------------------------------
    def _build_history_page(self) -> None:
        page = QWidget()
        page.setObjectName("flatRow")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.hist_count_lbl = QLabel("0 events")
        self.hist_count_lbl.setProperty("role", "cardTitle")
        bar.addWidget(self.hist_count_lbl)

        self.hist_seg = SegmentedControl(["All", "Duck & Pause", "System"], value="All", height=28)
        self.hist_seg.setFixedWidth(250)
        self.hist_seg.changed.connect(self._on_history_filter)
        bar.addWidget(self.hist_seg)

        bar.addStretch()
        self.hist_search = QLineEdit()
        self.hist_search.setPlaceholderText("Filter events…")
        self.hist_search.setFixedWidth(155)
        self.hist_search.textChanged.connect(lambda _t: self.refresh_history_tab(force=True))
        bar.addWidget(self.hist_search)

        ref_btn = IconButton("refresh", size=28, icon_size=14, tooltip="Refresh Log")
        ref_btn.clicked.connect(lambda: self.refresh_history_tab(force=True))
        bar.addWidget(ref_btn)

        clr_btn = QPushButton("Clear")
        clr_btn.setObjectName("dangerBtn")
        clr_btn.setFixedHeight(28)
        clr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clr_btn.clicked.connect(self._clear_history)
        bar.addWidget(clr_btn)
        lay.addLayout(bar)

        self.hist_scroll = SmoothScrollArea()
        self.hist_host = QWidget()
        self.hist_host.setObjectName("histHost")
        self.hist_lay = QVBoxLayout(self.hist_host)
        self.hist_lay.setContentsMargins(10, 10, 10, 10)
        self.hist_lay.setSpacing(4)
        self.hist_lay.addStretch(1)
        self.hist_scroll.setWidget(self.hist_host)
        lay.addWidget(self.hist_scroll, 1)
        self._add_page("History", page)

    # ------------------------------------------------------------------
    # Theme Application
    # ------------------------------------------------------------------
    def apply_theme(self) -> None:
        t = T.get_theme()
        role_styles = f"""
        QWidget#contentRoot {{
            background-color: {t.bg_window};
        }}
        QWidget#flatRow {{
            background: transparent;
            border: none;
        }}
        QWidget#histHost {{
            background-color: {t.bg_sunken};
            border: 1px solid {t.border_subtle};
            border-radius: {t.radius_card}px;
        }}
        QFrame#sidebar {{
            background-color: {t.bg_surface_alt};
            border-right: 1px solid {t.border_subtle};
        }}
        QLabel[role="cardTitle"] {{
            color: {t.text_muted};
            font-size: 10px;
            font-weight: 700;
            letter-spacing: 0.6px;
            background: transparent;
            border: none;
        }}
        QLabel[role="cardSubtitle"] {{
            color: {t.text_secondary};
            font-size: 11px;
            background: transparent;
            border: none;
        }}
        QLabel[role="rowTitle"] {{
            color: {t.text_primary};
            font-size: 12px;
            font-weight: 600;
            background: transparent;
            border: none;
        }}
        QLabel[role="rowHint"] {{
            color: {t.text_muted};
            font-size: 11px;
            background: transparent;
            border: none;
        }}
        QLabel[role="valuePill"] {{
            background-color: {t.accent_dim};
            color: {t.accent};
            border-radius: {max(4, t.radius_pill - 3)}px;
            font-family: "{t.mono_family}", "Consolas", monospace;
            font-size: 11px;
            font-weight: 700;
            border: none;
        }}
        QLabel[role="warnText"] {{
            color: {t.status_duck};
            font-size: 11px;
            background: transparent;
            border: none;
        }}
        QFrame[role="divider"] {{
            background-color: {t.border_subtle};
            border: none;
        }}
        QFrame[role="sunkenBox"] {{
            background-color: {t.bg_sunken};
            border: 1px solid {t.border_subtle};
            border-radius: {t.radius_card}px;
        }}
        """
        self.setStyleSheet(f"SettingsWindow {{ background-color: {t.bg_window}; }}" + T.build_qss(t) + role_styles)

        self.brand_dot.setStyleSheet(f"background-color: {t.accent}; border-radius: 5px; border: none;")
        self.brand_lbl.setFont(make_font(15, QFont.Weight.Bold))
        self.brand_lbl.setStyleSheet(f"color: {t.text_primary}; background: transparent;")
        self.page_title_lbl.setFont(make_font(20, QFont.Weight.Bold))
        self.page_title_lbl.setStyleSheet(f"color: {t.text_primary}; background: transparent;")
        self.page_sub_lbl.setFont(make_font(11, QFont.Weight.Normal))
        self.page_sub_lbl.setStyleSheet(f"color: {t.text_muted}; background: transparent;")
        self.prof_tag.setFont(make_font(10, QFont.Weight.Bold))
        self.prof_tag.setStyleSheet(f"color: {t.text_muted}; background: transparent;")

        self.new_prof_btn.set_state_style(show_border=True, fg=t.accent, bg=t.accent_dim, border=t.accent)
        self._update_del_btn_state()

        for c in list(self._cards_all):
            try:
                c.refresh_style()
            except RuntimeError:
                self._cards_all.remove(c)
        for w in self._stream_widgets.values():
            w["frame"].refresh_style()
            self._style_live_dropdown(w["dropdown"], self._determine_role(w["proc"]))
        for w in self._pinned_widgets.values():
            w["frame"].refresh_style()

        self.update_control_buttons(force=True)
        self.refresh_appearance_tab()
        self.refresh_hotkeys_tab()
        self.refresh_history_tab(force=True)
        self._rebuild_ignored_list(force=True)
        if self.isVisible():
            T.apply_dwm_style(int(self.winId()), t)
        self.update()

    # ------------------------------------------------------------------
    # Show / Hide / Lifecycle
    # ------------------------------------------------------------------
    def show_window(self) -> None:
        self.refresh_all()
        self.show()
        T.apply_dwm_style(int(self.winId()), T.get_theme())
        self.raise_()
        self.activateWindow()
        if not self._status_timer.isActive():
            self._status_timer.start()
        if self._active_page == "Live Apps":
            self._poll_live_apps()
            if not self._live_timer.isActive():
                self._live_timer.start()

    def hide_window(self) -> None:
        self._cancel_hotkey_capture()
        self._status_timer.stop()
        self._live_timer.stop()
        self.flush_pending_save_fn()
        self.hide()

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()
        self.hide_window()

    # ------------------------------------------------------------------
    # Appearance Actions
    # ------------------------------------------------------------------
    def _select_theme(self, key: str) -> None:
        key = T.normalize_theme_key(key)
        with self.config_lock:
            self.config_ref["ui_theme"] = key
        T.set_active_theme(key)
        self.save_config_fn()
        self.apply_theme()
        self.theme_changed.emit(key)

    def _select_layout(self, mode: str) -> None:
        mode = T.normalize_layout_key(mode)
        with self.config_lock:
            self.config_ref["flyout_layout"] = mode
        self.save_config_fn()
        self.refresh_appearance_tab()
        self.layout_mode_changed.emit(mode)

    def refresh_appearance_tab(self) -> None:
        cur_t = T.get_theme().key
        for k, card in self._theme_cards.items():
            card.set_selected(k == cur_t)
        with self.config_lock:
            cur_l = T.normalize_layout_key(self.config_ref.get("flyout_layout", "compact"))
        for k, card in self._layout_cards.items():
            card.set_selected(k == cur_l)

    # ------------------------------------------------------------------
    # Profile Actions
    # ------------------------------------------------------------------
    def _update_del_btn_state(self) -> None:
        t = T.get_theme()
        is_def = self.prof_combo.currentText() == "Default"
        self.del_prof_btn.setEnabled(not is_def)
        if is_def:
            self.del_prof_btn.set_state_style(show_border=True, fg=t.text_muted, bg=t.bg_elevated, border=t.border_subtle)
        else:
            self.del_prof_btn.set_state_style(danger=True, fg=t.danger, bg=t.danger_dim, border=t.danger)

    def _on_profile_changed(self, name: str) -> None:
        if self._refreshing or not name:
            return
        with self.config_lock:
            if name not in self.config_ref.get("profiles", {}):
                return
            self.config_ref["current_profile"] = name
        self.save_config_fn()
        self.refresh_all()

    def _new_profile(self) -> None:
        dlg = ThemedInputDialog("New Profile", "Enter a name for the new profile:", "e.g. Gaming", self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        name = dlg.result_text
        if not name:
            return
        with self.config_lock:
            if name in self.config_ref.get("profiles", {}):
                return
            self.config_ref["profiles"][name] = dict(self.default_profile)
            self.config_ref["current_profile"] = name
        self.save_config_immediate_fn()
        self.refresh_all()

    def _delete_profile(self) -> None:
        name = self.prof_combo.currentText()
        if name == "Default":
            return
        with self.config_lock:
            if name not in self.config_ref.get("profiles", {}):
                return
            del self.config_ref["profiles"][name]
            self.config_ref["current_profile"] = "Default"
        self.save_config_immediate_fn()
        self.refresh_all()

    # ------------------------------------------------------------------
    # Behavior Callbacks
    # ------------------------------------------------------------------
    def _on_click_pause_wd(self) -> None:
        self.toggle_watchdog_paused_fn("settings")
        self.update_control_buttons(force=True)

    def _on_click_snooze(self) -> None:
        self.snooze_or_clear_fn("settings")
        self.update_control_buttons(force=True)

    def _on_click_mic_guard(self) -> None:
        self.toggle_mic_guard_fn("settings")
        self.update_control_buttons(force=True)

    def _on_duck_vol_slide(self, val: float) -> None:
        self.vol_lbl.setText(f"{int(round(val * 100))}%")
        self._save_general()

    def _on_gp_slide(self, val: float) -> None:
        self.gp_lbl.setText(f"{val:.1f}s")
        self._save_general()

    def _on_fs_slide(self, val: float) -> None:
        if val > 0.95:
            spd = "Instant"
        elif val >= 0.7:
            spd = "Fast"
        elif val >= 0.3:
            spd = "Medium"
        else:
            spd = "Slow"
        self.fs_lbl.setText(spd)
        self._save_general()

    def _on_cap_slide(self, val: float) -> None:
        self.cap_lbl.setText(f"{int(round(val * 100))}%")
        if self._refreshing:
            return
        with self.config_lock:
            self.config_ref["default_start_volume"] = round(val, 2)
        self.save_config_fn()

    def _on_toggle_startup(self, checked: bool) -> None:
        if self._refreshing:
            return
        with self.config_lock:
            self.config_ref["run_on_startup"] = bool(checked)
        self.set_startup_fn(bool(checked))
        self.save_config_fn()

    def _on_toggle_hide_ignored(self, checked: bool) -> None:
        if self._refreshing:
            return
        with self.config_lock:
            self.config_ref["hide_ignored_in_flyout"] = bool(checked)
        self.save_config_fn()
        self.notify_flyout_refresh_fn()

    def _save_general(self) -> None:
        if self._refreshing:
            return
        with self.config_lock:
            prof = self._get_profile()
            prof["main_source"] = self.ms_entry.text().strip().lower()
            prof["default_role"] = "duck" if self.dr_seg.value() == "Duck Trigger" else "ignore"
            prof["grace_period"] = float(self.gp_slider.value())
            prof["fade_speed"] = float(self.fs_slider.value())
            prof["global_ducking_volume"] = float(self.vol_slider.value())
            ind_was = bool(prof.get("individual_ducking", False))
            ind_now = bool(self.ind_duck_sw.isChecked())
            prof["individual_ducking"] = ind_now
        self.save_config_fn()
        if ind_was != ind_now:
            self._refresh_live_dropdowns()

    def _add_ignored_process(self) -> None:
        raw = self.ign_entry.text().strip().lower()
        if not raw:
            return
        changed = False
        with self.config_lock:
            cur = [str(p).strip().lower() for p in self.config_ref.get("ignored_processes", self.default_ignored) if str(p).strip()]
            if raw not in cur:
                cur.append(raw)
                self.config_ref["ignored_processes"] = cur
                changed = True
        self.ign_entry.clear()
        if changed:
            self.save_config_fn()
            self._rebuild_ignored_list(force=True)
            self._refresh_live_dropdowns()
            self.notify_flyout_refresh_fn()

    def _remove_ignored_process(self, proc_name: str) -> None:
        changed = False
        with self.config_lock:
            cur = [str(p).strip().lower() for p in self.config_ref.get("ignored_processes", self.default_ignored) if str(p).strip()]
            if proc_name in cur:
                cur.remove(proc_name)
                self.config_ref["ignored_processes"] = cur
                changed = True
        if changed:
            self.save_config_fn()
            self._rebuild_ignored_list(force=True)
            self._refresh_live_dropdowns()
            self.notify_flyout_refresh_fn()

    def _rebuild_ignored_list(self, force: bool = False) -> None:
        query = self.ign_filter.text().strip().lower() if hasattr(self, "ign_filter") else ""
        with self.config_lock:
            items = list(self.config_ref.get("ignored_processes", self.default_ignored))
        filtered = [p for p in items if not query or query in p.lower()]
        sig = (tuple(filtered), T.get_theme().key)
        if not force and sig == self._last_ignored_sig:
            return
        self._last_ignored_sig = sig

        while self.ign_list_lay.count():
            it = self.ign_list_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        t = T.get_theme()
        if not filtered:
            lbl = QLabel("No matching ignored processes." if query else "No ignored processes configured.")
            lbl.setStyleSheet(f"color: {t.text_muted}; font-size: 11px; background: transparent; border: none;")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.ign_list_lay.addWidget(lbl)
            return

        for proc in filtered:
            row = QWidget()
            row.setObjectName("flatRow")
            hl = QHBoxLayout(row)
            hl.setContentsMargins(4, 2, 2, 2)
            lbl = QLabel(proc)
            lbl.setFont(make_font(11, QFont.Weight.Normal, mono=True))
            lbl.setStyleSheet(f"color: {t.text_secondary}; background: transparent; border: none;")
            hl.addWidget(lbl, 1)
            rm = QPushButton("Remove")
            rm.setObjectName("secondaryBtn")
            rm.setFixedHeight(22)
            rm.setCursor(Qt.CursorShape.PointingHandCursor)
            rm.clicked.connect(lambda _=False, p=proc: self._remove_ignored_process(p))
            hl.addWidget(rm)
            self.ign_list_lay.addWidget(row)

    # ------------------------------------------------------------------
    # Live Apps Rows
    # ------------------------------------------------------------------
    def _determine_role(self, proc_name: str) -> str:
        with self.config_lock:
            prof = self._get_profile()
            if proc_name == (prof.get("main_source") or "").lower():
                return "Main Source"
            roles = prof.get("app_roles", {})
            if proc_name in roles:
                r = roles[proc_name]
                if r == "pause":
                    return "Pause Trigger"
                if r == "duck":
                    return "Duck Trigger"
                if r == "ignore":
                    return "Ignore"
        if proc_name in self._get_ignored_set():
            return "Ignore"
        return "Default"

    def _style_live_dropdown(self, combo: QComboBox, role: str) -> None:
        t = T.get_theme()
        meta = T.role_style(role)
        combo.setStyleSheet(
            f"QComboBox {{ background-color: {meta['bg']}; color: {meta['fg']}; "
            f"border: 1px solid {t.border_subtle}; border-radius: {t.radius_control}px; "
            f"padding: 3px 24px 3px 10px; font-size: 11px; font-weight: 700; }}"
            f"QComboBox:hover {{ border-color: {t.border_strong}; }}"
        )

    def _poll_live_apps(self) -> None:
        if not self.isVisible() or self._active_page != "Live Apps":
            return
        snap = self.get_live_snapshot_fn()
        query = self.live_filter.text().strip().lower()
        filtered = {k: v for k, v in snap.items() if not query or query in k.lower()}
        self.live_count_lbl.setText(f"{len(filtered)} detected")

        active_set = set(filtered.keys())
        for proc, w in self._stream_widgets.items():
            if proc not in active_set:
                w["frame"].hide()

        if not filtered:
            self.live_empty.show()
            self._stream_order = []
            return
        self.live_empty.hide()

        new_order = sorted(filtered.keys())
        t = T.get_theme()
        for proc in new_order:
            entry = filtered[proc]
            is_play = bool(entry.get("is_playing", False)) if isinstance(entry, dict) else bool(entry)
            peak = float(entry.get("peak", 0.0)) if isinstance(entry, dict) else 0.0
            exe_path = entry.get("exe_path", "") if isinstance(entry, dict) else ""

            if proc not in self._stream_widgets:
                self._create_stream_row(proc, exe_path)

            w = self._stream_widgets[proc]
            w["peak_bar"].set_peak(peak)
            if exe_path:
                img = get_cached_exe_qimage(exe_path, size=48)
                if img is not None and not w["has_icon"]:
                    w["icon"].set_qimage(img)
                    w["has_icon"] = True
            if w["is_active"] != is_play:
                w["is_active"] = is_play
                if is_play:
                    w["pill"].setText("Playing")
                    w["pill"].setStyleSheet(
                        f"background-color: {t.status_idle_bg}; color: {t.status_idle}; "
                        f"border-radius: 9px; padding: 2px 9px; font-size: 10px; font-weight: 700; border: none;"
                    )
                else:
                    w["pill"].setText("Silent")
                    w["pill"].setStyleSheet(
                        f"background-color: {t.bg_elevated}; color: {t.text_muted}; "
                        f"border-radius: 9px; padding: 2px 9px; font-size: 10px; font-weight: 600; border: none;"
                    )
            w["frame"].show()

        if new_order != self._stream_order:
            for idx, proc in enumerate(new_order):
                self.live_lay.insertWidget(idx, self._stream_widgets[proc]["frame"])
            self._stream_order = new_order

    def _create_stream_row(self, proc_name: str, exe_path: str) -> None:
        t = T.get_theme()
        card = CardFrame(elevated=False)
        self._cards_all.append(card)
        vl = QVBoxLayout(card)
        vl.setContentsMargins(14, 10, 14, 10)
        vl.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        icon = AppBadgeIcon(format_app_name(proc_name), size=24)
        qimg = get_cached_exe_qimage(exe_path, size=48)
        has_icon = qimg is not None
        if has_icon:
            icon.set_qimage(qimg)
        top.addWidget(icon)

        ncol = QVBoxLayout()
        ncol.setSpacing(0)
        nl = QLabel(format_app_name(proc_name))
        nl.setProperty("role", "rowTitle")
        pl = QLabel(proc_name)
        pl.setProperty("role", "rowHint")
        ncol.addWidget(nl)
        ncol.addWidget(pl)
        top.addLayout(ncol, 1)

        peak_bar = PeakBar()
        peak_bar.setFixedWidth(74)
        top.addWidget(peak_bar)

        pill = QLabel("Silent")
        pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pill.setFixedSize(64, 21)
        pill.setStyleSheet(
            f"background-color: {t.bg_elevated}; color: {t.text_muted}; "
            f"border-radius: 9px; padding: 2px 8px; font-size: 10px; font-weight: 600; border: none;"
        )
        top.addWidget(pill)

        combo = QComboBox()
        combo.addItems(["Main Source", "Pause Trigger", "Duck Trigger", "Ignore", "Default"])
        combo.setFixedWidth(134)
        combo.setFixedHeight(28)
        role = self._determine_role(proc_name)
        combo.setCurrentText(role)
        self._style_live_dropdown(combo, role)
        combo.currentTextChanged.connect(lambda v, p=proc_name: self._on_role_change(p, v))
        top.addWidget(combo)
        vl.addLayout(top)

        # Collapsible per-app duck bar
        duck_wrap = QFrame()
        duck_wrap.setProperty("role", "sunkenBox")
        dl = QHBoxLayout(duck_wrap)
        dl.setContentsMargins(10, 6, 10, 6)
        dl.setSpacing(10)
        dt = QLabel("DUCK TO")
        dt.setProperty("role", "cardTitle")
        dl.addWidget(dt)
        with self.config_lock:
            prof = self._get_profile()
            cur_v = float(prof.get("app_duck_volumes", {}).get(proc_name, prof.get("global_ducking_volume", 0.5)))
        ds = MeterSlider(0.0, 1.0, cur_v, show_meter=False, accent_override=t.status_duck)
        dv = QLabel(f"{int(round(cur_v * 100))}%")
        dv.setFixedWidth(40)
        dv.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        dv.setFont(make_font(11, QFont.Weight.Bold, mono=True))
        dv.setStyleSheet(f"color: {t.status_duck}; background: transparent; border: none;")
        ds.value_changed.connect(lambda v, p=proc_name, l=dv: self._on_ind_vol_change(p, v, l))
        dl.addWidget(ds, 1)
        dl.addWidget(dv)
        vl.addWidget(duck_wrap)

        self._stream_widgets[proc_name] = {
            "proc": proc_name,
            "frame": card,
            "icon": icon,
            "has_icon": has_icon,
            "peak_bar": peak_bar,
            "pill": pill,
            "dropdown": combo,
            "duck_wrap": duck_wrap,
            "duck_slider": ds,
            "duck_lbl": dv,
            "is_active": None,
        }
        self._update_stream_duck_visibility(proc_name)
        self.live_lay.insertWidget(self.live_lay.count() - 1, card)

    def _on_role_change(self, proc_name: str, new_role: str) -> None:
        if self._refreshing:
            return
        with self.config_lock:
            prof = self._get_profile()
            if new_role == "Main Source":
                prof["main_source"] = proc_name
                prof.get("app_roles", {}).pop(proc_name, None)
            elif new_role == "Pause Trigger":
                prof.setdefault("app_roles", {})[proc_name] = "pause"
            elif new_role == "Duck Trigger":
                prof.setdefault("app_roles", {})[proc_name] = "duck"
            elif new_role == "Ignore":
                prof.setdefault("app_roles", {})[proc_name] = "ignore"
            else:
                prof.get("app_roles", {}).pop(proc_name, None)
        if new_role == "Main Source":
            self.ms_entry.setText(proc_name)
        self.log_event_fn("ROLE_CHANGE", f"{proc_name}: -> {new_role} (settings)")
        self.save_config_fn()
        self._refresh_live_dropdowns()
        self.notify_flyout_refresh_fn()

    def _on_ind_vol_change(self, proc_name: str, val: float, lbl: QLabel) -> None:
        lbl.setText(f"{int(round(val * 100))}%")
        with self.config_lock:
            self._get_profile().setdefault("app_duck_volumes", {})[proc_name] = float(val)
        self.save_config_fn()

    def _update_stream_duck_visibility(self, proc_name: str) -> None:
        w = self._stream_widgets.get(proc_name)
        if not w:
            return
        with self.config_lock:
            prof = self._get_profile()
            ind = bool(prof.get("individual_ducking", False))
            vol = float(prof.get("app_duck_volumes", {}).get(proc_name, prof.get("global_ducking_volume", 0.5)))
        role = self._determine_role(proc_name)
        self._style_live_dropdown(w["dropdown"], role)
        show = ind and role == "Duck Trigger"
        w["duck_wrap"].setVisible(show)
        if show and not w["duck_slider"].is_dragging():
            w["duck_slider"].set_value(vol, emit=False)
            w["duck_lbl"].setText(f"{int(round(vol * 100))}%")

    def _refresh_live_dropdowns(self) -> None:
        for proc, w in self._stream_widgets.items():
            role = self._determine_role(proc)
            w["dropdown"].blockSignals(True)
            w["dropdown"].setCurrentText(role)
            w["dropdown"].blockSignals(False)
            self._update_stream_duck_visibility(proc)

    # ------------------------------------------------------------------
    # Pinned Volumes
    # ------------------------------------------------------------------
    def refresh_pinned_tab(self) -> None:
        with self.config_lock:
            pinned = dict(self.config_ref.get("pinned_start_volumes", {}))
        self.pinned_count_lbl.setText(f"{len(pinned)} pinned")

        for proc in list(self._pinned_widgets.keys()):
            if proc not in pinned:
                w = self._pinned_widgets.pop(proc)
                if w["frame"] in self._cards_all:
                    self._cards_all.remove(w["frame"])
                w["frame"].deleteLater()

        if not pinned:
            self.pinned_empty.show()
            return
        self.pinned_empty.hide()

        for proc, vol in sorted(pinned.items()):
            vol = float(vol)
            if proc in self._pinned_widgets:
                w = self._pinned_widgets[proc]
                if not w["slider"].is_dragging():
                    w["slider"].set_value(vol, emit=False)
                    w["lbl"].setText(f"{int(round(vol * 100))}%")
                continue

            card = CardFrame(elevated=False)
            self._cards_all.append(card)
            vl = QVBoxLayout(card)
            vl.setContentsMargins(14, 10, 14, 10)
            vl.setSpacing(6)

            top = QHBoxLayout()
            top.setSpacing(8)
            icon = AppBadgeIcon(format_app_name(proc), size=20)
            live_entry = self.get_live_snapshot_fn().get(proc)
            if isinstance(live_entry, dict) and live_entry.get("exe_path"):
                qimg = get_cached_exe_qimage(live_entry["exe_path"], size=48)
                if qimg is not None:
                    icon.set_qimage(qimg)
            top.addWidget(icon)
            nl = QLabel(format_app_name(proc))
            nl.setProperty("role", "rowTitle")
            top.addWidget(nl)
            pl = QLabel(proc)
            pl.setProperty("role", "rowHint")
            top.addWidget(pl)
            top.addStretch()

            rm = QPushButton("Remove")
            rm.setObjectName("dangerBtn")
            rm.setFixedHeight(24)
            rm.setCursor(Qt.CursorShape.PointingHandCursor)
            rm.clicked.connect(lambda _=False, p=proc: self._remove_pin(p))
            top.addWidget(rm)
            vl.addLayout(top)

            bot = QHBoxLayout()
            bot.setSpacing(10)
            val_lbl = QLabel(f"{int(round(vol * 100))}%")
            val_lbl.setProperty("role", "valuePill")
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            val_lbl.setFixedSize(50, 22)
            bot.addWidget(val_lbl)

            slider = MeterSlider(0.0, 1.0, vol, show_meter=False)
            slider.value_changed.connect(lambda v, p=proc, l=val_lbl: self._on_pin_slide(p, v, l))
            bot.addWidget(slider, 1)
            vl.addLayout(bot)

            self._pinned_widgets[proc] = {"frame": card, "icon": icon, "slider": slider, "lbl": val_lbl, "exe_path": (live_entry.get("exe_path", "") if isinstance(live_entry, dict) else "")}
            self.pinned_lay.insertWidget(self.pinned_lay.count() - 1, card)

    def on_icon_ready(self, exe_path: str, qimg) -> None:
        if not exe_path or qimg is None:
            return
        low = exe_path.lower()
        snap = self.get_live_snapshot_fn()
        for proc, w in self._stream_widgets.items():
            entry = snap.get(proc)
            ep = entry.get("exe_path", "") if isinstance(entry, dict) else ""
            if ep and ep.lower() == low:
                w["icon"].set_qimage(qimg)
                w["has_icon"] = True
        for proc, w in self._pinned_widgets.items():
            ep = w.get("exe_path", "")
            if not ep:
                entry = snap.get(proc)
                ep = entry.get("exe_path", "") if isinstance(entry, dict) else ""
            if ep and ep.lower() == low:
                w["icon"].set_qimage(qimg)

    def _on_pin_slide(self, proc: str, val: float, lbl: QLabel) -> None:
        lbl.setText(f"{int(round(val * 100))}%")
        with self.config_lock:
            self.config_ref.setdefault("pinned_start_volumes", {})[proc] = round(val, 2)
        self.save_config_fn()

    def _remove_pin(self, proc: str) -> None:
        with self.config_lock:
            removed = self.config_ref.get("pinned_start_volumes", {}).pop(proc, None) is not None
        if removed:
            self.save_config_fn()
            self.refresh_pinned_tab()
            self.notify_flyout_refresh_fn()

    # ------------------------------------------------------------------
    # Hotkeys Capture & Sync
    # ------------------------------------------------------------------
    def refresh_hotkeys_tab(self) -> None:
        if not self._hotkey_rows:
            return
        t = T.get_theme()
        with self.config_lock:
            hk = dict(self.config_ref.get("hotkeys", self.default_hotkeys))
        reg_errors = self.get_hotkey_errors_fn()

        counts: Dict[str, int] = {}
        for slot, _lbl, _desc in self._HOTKEY_META:
            norm = normalize_hotkey_string(hk.get(slot, ""))
            if norm:
                counts[norm] = counts.get(norm, 0) + 1

        for slot, _lbl, _desc in self._HOTKEY_META:
            row = self._hotkey_rows[slot]
            val = (hk.get(slot) or "").strip()
            if self._capturing_slot == slot:
                row["badge"].setText("Press keys…")
                row["badge"].setStyleSheet(
                    f"background-color: {t.accent_dim}; color: {t.accent}; "
                    f"border: 1px solid {t.accent}; border-radius: {t.radius_control}px;"
                )
                row["set_btn"].setText("Cancel")
                row["set_btn"].setObjectName("secondaryBtn")
            else:
                row["badge"].setText(val if val else "None")
                row["badge"].setStyleSheet(
                    f"background-color: {t.bg_sunken}; color: {t.accent if val else t.text_muted}; "
                    f"border: 1px solid {t.border_subtle}; border-radius: {t.radius_control}px;"
                )
                row["set_btn"].setText("Set")
                row["set_btn"].setObjectName("primaryBtn")
            row["set_btn"].style().unpolish(row["set_btn"])
            row["set_btn"].style().polish(row["set_btn"])

            norm = normalize_hotkey_string(val)
            msg = self._hotkey_local_errors.get(slot, "")
            if not msg and slot in reg_errors:
                msg = reg_errors[slot]
            elif not msg and norm and counts.get(norm, 0) > 1:
                msg = f"Duplicate shortcut ({norm}) — pick a unique key combination."

            row["err_lbl"].setText(msg)
            row["err_lbl"].setVisible(bool(msg))

    def _begin_hotkey_capture(self, slot: str) -> None:
        if self._capturing_slot == slot:
            self._cancel_hotkey_capture()
            return
        self._hotkey_local_errors.pop(slot, None)
        self._capturing_slot = slot
        self.setFocus()
        self.grabKeyboard()
        self.refresh_hotkeys_tab()

    def _cancel_hotkey_capture(self) -> None:
        if self._capturing_slot is not None:
            try:
                self.releaseKeyboard()
            except Exception:
                pass
            self._capturing_slot = None
            self.refresh_hotkeys_tab()

    def _clear_hotkey_slot(self, slot: str) -> None:
        self._cancel_hotkey_capture()
        self._hotkey_local_errors.pop(slot, None)
        with self.config_lock:
            hk = self.config_ref.setdefault("hotkeys", dict(self.default_hotkeys))
            old_val = hk.get(slot, "")
            hk[slot] = ""
        if old_val:
            self.log_event_fn("HOTKEY", f"Cleared {slot} (was {old_val})")
        self.save_config_fn()
        self.reload_hotkeys_fn()
        self.refresh_hotkeys_tab()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        slot = self._capturing_slot
        if not slot:
            super().keyPressEvent(event)
            return

        key = event.key()
        if key in (
            Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt,
            Qt.Key.Key_Meta, Qt.Key.Key_Super_L, Qt.Key.Key_Super_R,
            Qt.Key.Key_CapsLock, Qt.Key.Key_NumLock, Qt.Key.Key_ScrollLock,
        ):
            event.accept()
            return

        if key == Qt.Key.Key_Escape:
            self._cancel_hotkey_capture()
            event.accept()
            return

        mods = event.modifiers()
        parts: List[str] = []
        if mods & Qt.KeyboardModifier.ControlModifier:
            parts.append("Ctrl")
        if mods & Qt.KeyboardModifier.ShiftModifier:
            parts.append("Shift")
        if mods & Qt.KeyboardModifier.AltModifier:
            parts.append("Alt")
        if mods & Qt.KeyboardModifier.MetaModifier:
            parts.append("Win")

        key_name = ""
        if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            key_name = chr(key)
        elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
            key_name = chr(key)
        elif Qt.Key.Key_F1 <= key <= Qt.Key.Key_F24:
            key_name = f"F{key - Qt.Key.Key_F1 + 1}"
        else:
            special = {
                Qt.Key.Key_Space: "Space",
                Qt.Key.Key_Return: "Enter",
                Qt.Key.Key_Enter: "Enter",
                Qt.Key.Key_Backspace: "Backspace",
                Qt.Key.Key_Delete: "Delete",
                Qt.Key.Key_Insert: "Insert",
                Qt.Key.Key_Home: "Home",
                Qt.Key.Key_End: "End",
                Qt.Key.Key_PageUp: "PageUp",
                Qt.Key.Key_PageDown: "PageDown",
                Qt.Key.Key_Tab: "Tab",
                Qt.Key.Key_Up: "Up",
                Qt.Key.Key_Down: "Down",
                Qt.Key.Key_Left: "Left",
                Qt.Key.Key_Right: "Right",
                Qt.Key.Key_Minus: "Minus",
                Qt.Key.Key_Equal: "Equals",
                Qt.Key.Key_Plus: "Plus",
                Qt.Key.Key_Comma: "Comma",
                Qt.Key.Key_Period: "Period",
                Qt.Key.Key_Slash: "Slash",
                Qt.Key.Key_Backslash: "Backslash",
                Qt.Key.Key_Semicolon: "Semicolon",
                Qt.Key.Key_Apostrophe: "Quote",
                Qt.Key.Key_QuoteLeft: "Grave",
                Qt.Key.Key_BracketLeft: "BracketLeft",
                Qt.Key.Key_BracketRight: "BracketRight",
            }
            key_name = special.get(key, "")

        if not key_name:
            self._hotkey_local_errors[slot] = "Unsupported key — try a modifier + letter, number, or F1–F24."
            self._cancel_hotkey_capture()
            event.accept()
            return

        parts.append(key_name)
        combo = "+".join(parts)
        if parse_hotkey_string(combo) is None:
            self._hotkey_local_errors[slot] = f"Use a modifier (Ctrl/Shift/Alt/Win) + key, or F1–F24 (got {combo})."
            self._cancel_hotkey_capture()
            event.accept()
            return

        norm = normalize_hotkey_string(combo)
        with self.config_lock:
            hk = self.config_ref.setdefault("hotkeys", dict(self.default_hotkeys))
            dup = next((s for s, v in hk.items() if s != slot and normalize_hotkey_string(v) == norm), None)
            if dup:
                self._hotkey_local_errors[slot] = f"Duplicate shortcut ({norm}) — already assigned to {dup}."
                self._cancel_hotkey_capture()
                event.accept()
                return
            hk[slot] = norm

        self._hotkey_local_errors.pop(slot, None)
        self.log_event_fn("HOTKEY", f"Bound {slot} -> {norm}")
        self.save_config_fn()
        self.reload_hotkeys_fn()
        self._cancel_hotkey_capture()
        event.accept()

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------
    def _on_history_filter(self, val: str) -> None:
        self._history_filter = val
        self.refresh_history_tab(force=True)

    def refresh_history_tab(self, force: bool = False) -> None:
        entries = self.get_event_log_fn()
        q = self.hist_search.text().strip().lower()
        filt = self._history_filter

        def _keep(ev: str, msg: str) -> bool:
            if filt == "Duck & Pause" and not (ev.startswith("DUCK") or ev.startswith("PAUSE") or ev == "SNOOZE" or ev == "UNSNOOZE"):
                return False
            if filt == "System" and (ev.startswith("DUCK") or ev.startswith("PAUSE")):
                return False
            if q and q not in ev.lower() and q not in msg.lower():
                return False
            return True

        shown = [(ts, ev, msg) for ts, ev, msg in entries if _keep(ev, msg)]
        self.hist_count_lbl.setText("1 event" if len(shown) == 1 else f"{len(shown)} events")

        sig = (tuple(shown), T.get_theme().key)
        if not force and sig == self._last_history_sig:
            return
        self._last_history_sig = sig

        while self.hist_lay.count() > 1:
            it = self.hist_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        t = T.get_theme()
        if not shown:
            lbl = QLabel("No matching events recorded yet.")
            lbl.setStyleSheet(f"color: {t.text_muted}; font-size: 11px; background: transparent; border: none;")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.hist_lay.insertWidget(0, lbl)
            return

        for idx, (ts, ev, msg) in enumerate(shown):
            row = QWidget()
            row.setObjectName("flatRow")
            hl = QHBoxLayout(row)
            hl.setContentsMargins(4, 2, 4, 2)
            hl.setSpacing(8)

            ts_lbl = QLabel(ts)
            ts_lbl.setFont(make_font(10, QFont.Weight.Normal, mono=True))
            ts_lbl.setStyleSheet(f"color: {t.text_muted}; background: transparent; border: none;")
            ts_lbl.setFixedWidth(58)
            hl.addWidget(ts_lbl)

            fg, bg = T.event_color(ev, t)
            tag = QLabel(ev)
            tag.setFont(make_font(9, QFont.Weight.Bold, mono=True))
            tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tag.setFixedWidth(106)
            tag.setStyleSheet(
                f"background-color: {bg}; color: {fg}; border-radius: 4px; padding: 2px 6px; border: none;"
            )
            hl.addWidget(tag)

            ml = QLabel(msg)
            ml.setFont(make_font(11, QFont.Weight.Normal))
            ml.setStyleSheet(f"color: {t.text_secondary}; background: transparent; border: none;")
            ml.setWordWrap(True)
            hl.addWidget(ml, 1)
            self.hist_lay.insertWidget(idx, row)

    def _clear_history(self) -> None:
        self.clear_event_log_fn()
        self.refresh_history_tab(force=True)

    # ------------------------------------------------------------------
    # Sync & Quick Controls
    # ------------------------------------------------------------------
    def _poll_status(self) -> None:
        if not self.isVisible():
            return
        self.status_pill.set_status(self.get_status_fn(), max_len=24)
        self.update_control_buttons()
        if self._active_page == "History":
            self.refresh_history_tab()

    def update_control_buttons(self, force: bool = False) -> None:
        paused = self.is_watchdog_paused_fn()
        active_trigger, snoozed = self.get_snooze_state_fn()
        mg = self.is_mic_guard_enabled_fn()
        sig = (paused, active_trigger, tuple(sorted(snoozed)), mg, T.get_theme().key)
        if not force and sig == self._last_ctrl_sig:
            return
        self._last_ctrl_sig = sig

        self.pause_btn.setText("Resume Watchdog" if paused else "Pause Watchdog")
        self.pause_btn.setObjectName("warnActiveBtn" if paused else "secondaryBtn")
        self.pause_btn.style().unpolish(self.pause_btn)
        self.pause_btn.style().polish(self.pause_btn)

        if active_trigger:
            self.snooze_btn.setText(f"Snooze {format_app_name(active_trigger)}")
            self.snooze_btn.setObjectName("accentActiveBtn")
        elif snoozed:
            self.snooze_btn.setText(f"Clear Snooze ({len(snoozed)})")
            self.snooze_btn.setObjectName("warnActiveBtn")
        else:
            self.snooze_btn.setText("Snooze Active Trigger")
            self.snooze_btn.setObjectName("secondaryBtn")
        self.snooze_btn.style().unpolish(self.snooze_btn)
        self.snooze_btn.style().polish(self.snooze_btn)

        self.mic_guard_btn.setText("Mic Guard: On" if mg else "Mic Guard: Off")
        self.mic_guard_btn.setObjectName("accentActiveBtn" if mg else "secondaryBtn")
        self.mic_guard_btn.style().unpolish(self.mic_guard_btn)
        self.mic_guard_btn.style().polish(self.mic_guard_btn)

        notes = []
        if paused:
            notes.append("Automation paused")
        if snoozed:
            notes.append(f"Snoozed this session: {', '.join(sorted(snoozed))}")
        if not mg:
            notes.append("Mic Guard disabled")
        self.qc_note_lbl.setText("  ·  ".join(notes))

    def sync_duck_volume(self, val: float) -> None:
        if self.vol_slider.is_dragging():
            return
        self._refreshing = True
        try:
            v = max(0.0, min(1.0, float(val)))
            self.vol_slider.set_value(v, emit=False)
            self.vol_lbl.setText(f"{int(round(v * 100))}%")
        finally:
            self._refreshing = False

    def refresh_all(self) -> None:
        self._refreshing = True
        try:
            with self.config_lock:
                curr = self.config_ref.get("current_profile", "Default")
                profiles = list(self.config_ref.get("profiles", {}).keys())
                startup = bool(self.config_ref.get("run_on_startup", False))
                default_cap = float(self.config_ref.get("default_start_volume", 0.5))
                hide_ign = bool(self.config_ref.get("hide_ignored_in_flyout", False))
                prof = dict(self._get_profile())

            self.prof_combo.blockSignals(True)
            self.prof_combo.clear()
            self.prof_combo.addItems(profiles)
            self.prof_combo.setCurrentText(curr)
            self.prof_combo.blockSignals(False)
            self._update_del_btn_state()

            self.ms_entry.setText(prof.get("main_source", "spotify.exe"))
            dr = "Duck Trigger" if prof.get("default_role", "duck") == "duck" else "Ignore"
            self.dr_seg.set_value(dr, animate=False)

            vol = float(prof.get("global_ducking_volume", 0.5))
            self.vol_slider.set_value(vol, emit=False)
            self.vol_lbl.setText(f"{int(round(vol * 100))}%")

            gp = float(prof.get("grace_period", 1.0))
            self.gp_slider.set_value(gp, emit=False)
            self.gp_lbl.setText(f"{gp:.1f}s")

            fs = float(prof.get("fade_speed", 0.5))
            self.fs_slider.set_value(fs, emit=False)
            self._on_fs_slide(fs)

            self.ind_duck_sw.set_checked_instant(bool(prof.get("individual_ducking", False)))
            self.startup_sw.set_checked_instant(startup)
            self.hide_ign_sw.set_checked_instant(hide_ign)

            self.cap_slider.set_value(default_cap, emit=False)
            self.cap_lbl.setText(f"{int(round(default_cap * 100))}%")

            self._rebuild_ignored_list(force=True)
            self._refresh_live_dropdowns()
            self.update_control_buttons(force=True)
            self.status_pill.set_status(self.get_status_fn(), max_len=24)
            self.refresh_appearance_tab()
            if self._active_page == "Pinned Volumes":
                self.refresh_pinned_tab()
            elif self._active_page == "Hotkeys":
                self.refresh_hotkeys_tab()
            elif self._active_page == "History":
                self.refresh_history_tab(force=True)
        finally:
            self._refreshing = False
