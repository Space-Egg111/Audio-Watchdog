"""Shared design tokens, multi-theme system, DWM styling, and icon rendering for Audio Watchdog."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from typing import Dict, Tuple

from PIL import Image, ImageDraw


@dataclass(frozen=True)
class Theme:
    key: str
    name: str
    description: str

    # Surfaces
    bg_window: str
    bg_surface: str
    bg_surface_alt: str
    bg_elevated: str
    bg_hover: str
    bg_pressed: str
    bg_sunken: str
    bg_input: str

    # Borders
    border_subtle: str
    border_strong: str
    border_focus: str

    # Text
    text_primary: str
    text_secondary: str
    text_muted: str

    # Accent
    accent: str
    accent_hover: str
    accent_dim: str
    accent_text: str

    # Semantic status
    status_idle: str
    status_idle_bg: str
    status_duck: str
    status_duck_bg: str
    status_pause: str
    status_pause_bg: str
    status_ignore: str
    status_ignore_bg: str

    # Danger
    danger: str
    danger_hover: str
    danger_dim: str

    # Boost (>100% Smart Headroom Boost)
    boost: str
    boost_bg: str

    # Meters
    meter_bg: str
    meter_low: str
    meter_mid: str
    meter_peak: str
    meter_muted: str
    meter_hold: str

    # Metrics & feel
    radius_window: int
    radius_card: int
    radius_control: int
    radius_pill: int
    row_pad_v: int
    row_pad_h: int
    row_gap: int
    card_pad: int
    slider_height: int
    slider_track_h: int
    dwm_corner: int  # 2 = ROUND, 3 = ROUNDSMALL
    compact_row: bool
    font_family: str
    mono_family: str


THEMES: Dict[str, Theme] = {
    "obsidian": Theme(
        key="obsidian",
        name="Obsidian Studio",
        description="Refined dark studio palette with sky-cyan accents and crisp layered depth.",
        bg_window="#0D0F14",
        bg_surface="#151922",
        bg_surface_alt="#11141C",
        bg_elevated="#1D2330",
        bg_hover="#262E3E",
        bg_pressed="#1A202B",
        bg_sunken="#090B0F",
        bg_input="#0C0E13",
        border_subtle="#232A38",
        border_strong="#354056",
        border_focus="#38BDF8",
        text_primary="#F3F6FA",
        text_secondary="#9EA8BC",
        text_muted="#667085",
        accent="#38BDF8",
        accent_hover="#0EA5E9",
        accent_dim="#112A3C",
        accent_text="#07131C",
        status_idle="#22C55E",
        status_idle_bg="#10271B",
        status_duck="#F59E0B",
        status_duck_bg="#2B1F0E",
        status_pause="#F43F5E",
        status_pause_bg="#2D121A",
        status_ignore="#64748B",
        status_ignore_bg="#191F28",
        danger="#EF4444",
        danger_hover="#DC2626",
        danger_dim="#2E1418",
        boost="#A78BFA",
        boost_bg="#22193B",
        meter_bg="#0A0D12",
        meter_low="#38BDF8",
        meter_mid="#22C55E",
        meter_peak="#F59E0B",
        meter_muted="#475569",
        meter_hold="#E2E8F0",
        radius_window=14,
        radius_card=11,
        radius_control=8,
        radius_pill=10,
        row_pad_v=8,
        row_pad_h=11,
        row_gap=6,
        card_pad=14,
        slider_height=20,
        slider_track_h=7,
        dwm_corner=2,
        compact_row=False,
        font_family="Segoe UI Variable Text",
        mono_family="Cascadia Mono",
    ),
    "fluent": Theme(
        key="fluent",
        name="Windows 11 Fluent",
        description="Matches native Windows 11 Quick Settings and Volume Mixer dark surfaces.",
        bg_window="#202020",
        bg_surface="#2B2B2B",
        bg_surface_alt="#262626",
        bg_elevated="#333333",
        bg_hover="#3D3D3D",
        bg_pressed="#2F2F2F",
        bg_sunken="#191919",
        bg_input="#1C1C1C",
        border_subtle="#373737",
        border_strong="#4A4A4A",
        border_focus="#60CDFF",
        text_primary="#FFFFFF",
        text_secondary="#C5C5C5",
        text_muted="#8A8A8A",
        accent="#60CDFF",
        accent_hover="#4CC2FF",
        accent_dim="#1C3947",
        accent_text="#0A0A0A",
        status_idle="#6CCB5F",
        status_idle_bg="#1F311D",
        status_duck="#FCE100",
        status_duck_bg="#363114",
        status_pause="#FF99A4",
        status_pause_bg="#3B1E23",
        status_ignore="#9A9A9A",
        status_ignore_bg="#303030",
        danger="#FF7A85",
        danger_hover="#E85864",
        danger_dim="#3D2024",
        boost="#B69CFF",
        boost_bg="#2E2644",
        meter_bg="#1A1A1A",
        meter_low="#60CDFF",
        meter_mid="#6CCB5F",
        meter_peak="#FCE100",
        meter_muted="#5C5C5C",
        meter_hold="#FFFFFF",
        radius_window=10,
        radius_card=8,
        radius_control=6,
        radius_pill=8,
        row_pad_v=8,
        row_pad_h=12,
        row_gap=6,
        card_pad=14,
        slider_height=20,
        slider_track_h=7,
        dwm_corner=2,
        compact_row=False,
        font_family="Segoe UI Variable Text",
        mono_family="Cascadia Mono",
    ),
    "studio": Theme(
        key="studio",
        name="Compact Studio",
        description="Dense flat pro-audio console with color reserved strictly for status and meters.",
        bg_window="#090A0D",
        bg_surface="#111317",
        bg_surface_alt="#0D0F12",
        bg_elevated="#1A1E24",
        bg_hover="#232830",
        bg_pressed="#16191E",
        bg_sunken="#050608",
        bg_input="#0B0C0F",
        border_subtle="#1F242C",
        border_strong="#303744",
        border_focus="#D4DCE8",
        text_primary="#ECEFF4",
        text_secondary="#9AA3B2",
        text_muted="#5C6573",
        accent="#E2E8F0",
        accent_hover="#FFFFFF",
        accent_dim="#20252E",
        accent_text="#090A0D",
        status_idle="#10B981",
        status_idle_bg="#0B221A",
        status_duck="#F59E0B",
        status_duck_bg="#261B0A",
        status_pause="#F43F5E",
        status_pause_bg="#291017",
        status_ignore="#64748B",
        status_ignore_bg="#171A20",
        danger="#EF4444",
        danger_hover="#DC2626",
        danger_dim="#2A1215",
        boost="#A78BFA",
        boost_bg="#1E1830",
        meter_bg="#050608",
        meter_low="#10B981",
        meter_mid="#F59E0B",
        meter_peak="#F43F5E",
        meter_muted="#3F4754",
        meter_hold="#F8FAFC",
        radius_window=6,
        radius_card=5,
        radius_control=4,
        radius_pill=4,
        row_pad_v=5,
        row_pad_h=9,
        row_gap=3,
        card_pad=10,
        slider_height=16,
        slider_track_h=6,
        dwm_corner=3,
        compact_row=True,
        font_family="Segoe UI Variable Text",
        mono_family="Cascadia Mono",
    ),
}

THEME_ORDER = ("obsidian", "fluent", "studio")
DEFAULT_THEME_KEY = "obsidian"

_ACTIVE_THEME: Theme = THEMES[DEFAULT_THEME_KEY]


def get_theme(key: str | None = None) -> Theme:
    if key is None:
        return _ACTIVE_THEME
    return THEMES.get(str(key).strip().lower(), THEMES[DEFAULT_THEME_KEY])


def set_active_theme(key: str) -> Theme:
    global _ACTIVE_THEME
    _ACTIVE_THEME = get_theme(key)
    return _ACTIVE_THEME


def normalize_theme_key(key: str | None) -> str:
    k = (key or "").strip().lower()
    return k if k in THEMES else DEFAULT_THEME_KEY


def normalize_layout_key(key: str | None) -> str:
    k = (key or "").strip().lower()
    return k if k in ("compact", "drawer") else "compact"


# ---------------------------------------------------------------------------
# Role & Status Helpers
# ---------------------------------------------------------------------------
def role_style(role_label: str, theme: Theme | None = None) -> dict:
    t = theme or _ACTIVE_THEME
    mapping = {
        "Main Source": {"short": "MAIN", "fg": t.accent if t.key != "studio" else "#38BDF8", "bg": t.accent_dim if t.key != "studio" else "#0E2433"},
        "Pause Trigger": {"short": "PAUSE", "fg": t.status_pause, "bg": t.status_pause_bg},
        "Duck Trigger": {"short": "DUCK", "fg": t.status_duck, "bg": t.status_duck_bg},
        "Ignore": {"short": "IGN", "fg": t.status_ignore, "bg": t.status_ignore_bg},
        "Default": {"short": "AUTO", "fg": t.text_secondary, "bg": t.bg_elevated},
    }
    return mapping.get(role_label, mapping["Default"])


def status_style(status_text: str, theme: Theme | None = None) -> Tuple[str, str, str]:
    """Return (dot_color, bg_color, display_label) for a watchdog status string."""
    t = theme or _ACTIVE_THEME
    low = (status_text or "").lower()
    if low.startswith("watchdog paused"):
        return t.status_ignore, t.status_ignore_bg, "Watchdog Paused"
    if low.startswith("paused"):
        return t.status_pause, t.status_pause_bg, status_text
    if low.startswith("ducking"):
        return t.status_duck, t.status_duck_bg, status_text
    return t.status_idle, t.status_idle_bg, "Watching"


def status_key(status_text: str) -> str:
    low = (status_text or "").lower()
    if low.startswith("watchdog paused"):
        return "watchdog_paused"
    if low.startswith("paused"):
        return "pause"
    if low.startswith("ducking"):
        return "duck"
    return "idle"


def event_color(event_type: str, theme: Theme | None = None) -> Tuple[str, str]:
    """Return (fg, bg) colors for an event log badge."""
    t = theme or _ACTIVE_THEME
    ev = (event_type or "").upper()
    if ev.startswith("PAUSE"):
        return t.status_pause, t.status_pause_bg
    if ev.startswith("DUCK"):
        return t.status_duck, t.status_duck_bg
    if ev == "AUTO_CAP":
        return (t.accent if t.key != "studio" else "#38BDF8"), (t.accent_dim if t.key != "studio" else "#0E2433")
    if ev == "BOOST":
        return t.boost, t.boost_bg
    if ev in ("WATCHDOG_PAUSE", "SNOOZE"):
        return t.status_duck, t.status_duck_bg
    if ev in ("WATCHDOG_RESUME", "UNSNOOZE", "MIC_GUARD"):
        return t.status_idle, t.status_idle_bg
    if ev.startswith("HOTKEY_ERR"):
        return t.danger, t.danger_dim
    if ev in ("ROLE_CHANGE", "HOTKEY"):
        return t.text_primary, t.bg_elevated
    return t.text_secondary, t.bg_elevated


# ---------------------------------------------------------------------------
# Color Utilities
# ---------------------------------------------------------------------------
def hex_to_colorref(hex_color: str) -> int:
    """Convert '#RRGGBB' to Win32 COLORREF (0x00BBGGRR)."""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return 0x00202020
    r = int(h[0:2], 16)
    g = int(h[2:4], 16)
    b = int(h[4:6], 16)
    return (b << 16) | (g << 8) | r


def hex_to_rgba(hex_color: str, alpha: int = 255) -> Tuple[int, int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return (255, 255, 255, alpha)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def apply_dwm_style(hwnd: int, theme: Theme | None = None, set_border: bool = True) -> None:
    """Apply Windows 11 dark mode, rounded corners, border color, and no slow backdrop."""
    if not hwnd:
        return
    t = theme or _ACTIVE_THEME
    try:
        dwmapi = ctypes.windll.dwmapi
        dark_mode = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_mode), ctypes.sizeof(dark_mode))

        # Disable Mica/Acrylic backdrop for crisp flat color accuracy and zero frame stutter
        backdrop_none = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(backdrop_none), ctypes.sizeof(backdrop_none))

        # Corner rounding: 2 = DWMWCP_ROUND, 3 = DWMWCP_ROUNDSMALL
        corner_pref = ctypes.c_int(int(t.dwm_corner))
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref))

        if set_border:
            border_col = ctypes.c_int(hex_to_colorref(t.border_strong))
            dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_col), ctypes.sizeof(border_col))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Dynamic Qt Stylesheet Builder
# ---------------------------------------------------------------------------
def build_qss(theme: Theme | None = None) -> str:
    t = theme or _ACTIVE_THEME
    return f"""
QWidget {{
    font-family: "{t.font_family}", "Segoe UI", sans-serif;
    color: {t.text_primary};
}}

QToolTip {{
    background-color: {t.bg_elevated};
    color: {t.text_primary};
    border: 1px solid {t.border_strong};
    border-radius: {max(4, t.radius_control - 2)}px;
    padding: 4px 8px;
    font-size: 11px;
}}

QLineEdit {{
    background-color: {t.bg_input};
    color: {t.text_primary};
    border: 1px solid {t.border_subtle};
    border-radius: {t.radius_control}px;
    padding: 6px 10px;
    selection-background-color: {t.accent};
    selection-color: {t.accent_text};
    font-size: 12px;
}}
QLineEdit:hover {{
    border-color: {t.border_strong};
}}
QLineEdit:focus {{
    border-color: {t.border_focus};
}}

QComboBox {{
    background-color: {t.bg_elevated};
    color: {t.text_primary};
    border: 1px solid {t.border_subtle};
    border-radius: {t.radius_control}px;
    padding: 4px 26px 4px 10px;
    font-size: 12px;
    font-weight: 600;
    min-height: 20px;
}}
QComboBox:hover {{
    background-color: {t.bg_hover};
    border-color: {t.border_strong};
}}
QComboBox:focus {{
    border-color: {t.border_focus};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 22px;
    border: none;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: none;
    width: 0px;
    height: 0px;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 4px solid {t.text_secondary};
    margin-right: 8px;
}}
QComboBox QAbstractItemView {{
    background-color: {t.bg_elevated};
    color: {t.text_primary};
    border: 1px solid {t.border_strong};
    border-radius: {t.radius_control}px;
    padding: 4px;
    outline: 0;
    selection-background-color: {t.bg_hover};
    selection-color: {t.text_primary};
}}
QComboBox QAbstractItemView::item {{
    padding: 6px 10px;
    border-radius: {max(3, t.radius_control - 3)}px;
    min-height: 20px;
}}
QComboBox QAbstractItemView::item:hover {{
    background-color: {t.bg_hover};
}}
QComboBox QAbstractItemView::item:selected {{
    background-color: {t.accent_dim};
    color: {t.accent};
}}

QMenu {{
    background-color: {t.bg_elevated};
    color: {t.text_primary};
    border: 1px solid {t.border_strong};
    border-radius: {t.radius_control}px;
    padding: 5px;
    font-size: 12px;
}}
QMenu::item {{
    padding: 6px 26px 6px 14px;
    border-radius: {max(3, t.radius_control - 3)}px;
    margin: 1px 0px;
}}
QMenu::item:selected {{
    background-color: {t.bg_hover};
    color: {t.text_primary};
}}
QMenu::item:disabled {{
    color: {t.text_muted};
    background-color: transparent;
}}
QMenu::separator {{
    height: 1px;
    background-color: {t.border_subtle};
    margin: 5px 8px;
}}
QMenu::indicator {{
    width: 14px;
    height: 14px;
    margin-left: 6px;
}}

QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 6px;
    margin: 2px 1px 2px 0px;
}}
QScrollBar::handle:vertical {{
    background: {t.border_strong};
    min-height: 28px;
    border-radius: 3px;
}}
QScrollBar::handle:vertical:hover {{
    background: {t.text_muted};
}}
QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {{
    background: transparent;
    height: 0px;
}}
QScrollBar:horizontal {{
    height: 0px;
    background: transparent;
}}

QPushButton#primaryBtn {{
    background-color: {t.accent};
    color: {t.accent_text};
    border: none;
    border-radius: {t.radius_control}px;
    padding: 6px 14px;
    font-size: 12px;
    font-weight: 700;
}}
QPushButton#primaryBtn:hover {{
    background-color: {t.accent_hover};
}}
QPushButton#primaryBtn:disabled {{
    background-color: {t.bg_elevated};
    color: {t.text_muted};
}}

QPushButton#secondaryBtn {{
    background-color: {t.bg_elevated};
    color: {t.text_primary};
    border: 1px solid {t.border_subtle};
    border-radius: {t.radius_control}px;
    padding: 5px 12px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#secondaryBtn:hover {{
    background-color: {t.bg_hover};
    border-color: {t.border_strong};
}}
QPushButton#secondaryBtn:disabled {{
    color: {t.text_muted};
    background-color: {t.bg_surface_alt};
    border-color: {t.border_subtle};
}}

QPushButton#dangerBtn {{
    background-color: {t.danger_dim};
    color: {t.danger};
    border: 1px solid {t.danger};
    border-radius: {t.radius_control}px;
    padding: 5px 12px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#dangerBtn:hover {{
    background-color: {t.danger};
    color: #FFFFFF;
}}
QPushButton#dangerBtn:disabled {{
    background-color: {t.bg_elevated};
    color: {t.text_muted};
    border-color: {t.border_subtle};
}}

QPushButton#warnActiveBtn {{
    background-color: {t.status_duck_bg};
    color: {t.status_duck};
    border: 1px solid {t.status_duck};
    border-radius: {t.radius_control}px;
    padding: 5px 12px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#warnActiveBtn:hover {{
    background-color: {t.bg_hover};
}}

QPushButton#accentActiveBtn {{
    background-color: {t.accent_dim};
    color: {t.accent};
    border: 1px solid {t.accent};
    border-radius: {t.radius_control}px;
    padding: 5px 12px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#accentActiveBtn:hover {{
    background-color: {t.bg_hover};
}}

QPlainTextEdit {{
    background-color: {t.bg_sunken};
    color: {t.text_secondary};
    border: 1px solid {t.border_subtle};
    border-radius: {t.radius_card}px;
    padding: 8px;
    font-family: "{t.mono_family}", "Consolas", monospace;
    font-size: 11px;
}}
"""


# ---------------------------------------------------------------------------
# High-DPI Anti-Aliased Tray Icon
# ---------------------------------------------------------------------------
def draw_tray_icon(state: str = "idle", size: int = 64) -> Image.Image:
    """Render a crisp anti-aliased equalizer/audio icon with a state indicator dot."""
    scale = 4
    canvas_size = size * scale
    img = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    dc = ImageDraw.Draw(img)

    pad = 2 * scale
    dc.rounded_rectangle(
        [pad, pad, canvas_size - pad, canvas_size - pad],
        radius=15 * scale,
        fill=(18, 22, 30, 255),
        outline=(52, 62, 82, 255),
        width=2 * scale,
    )

    if state == "watchdog_paused":
        bar_color = (100, 116, 139, 255)
        dot_color = (148, 163, 184, 255)
    elif state == "duck":
        bar_color = (245, 158, 11, 255)
        dot_color = (245, 158, 11, 255)
    elif state == "pause":
        bar_color = (244, 63, 94, 255)
        dot_color = (244, 63, 94, 255)
    else:
        bar_color = (56, 189, 248, 255)
        dot_color = (34, 197, 94, 255)

    bars = [
        (16, 26, 23, 46),
        (28.5, 16, 35.5, 46),
        (41, 22, 48, 46),
    ]
    for x0, y0, x1, y1 in bars:
        dc.rounded_rectangle(
            [int(x0 * scale), int(y0 * scale), int(x1 * scale), int(y1 * scale)],
            radius=int(3.5 * scale),
            fill=bar_color,
        )

    dot_r = 6 * scale
    cx, cy = canvas_size - 13 * scale, 13 * scale
    dc.ellipse(
        [cx - dot_r - 2 * scale, cy - dot_r - 2 * scale, cx + dot_r + 2 * scale, cy + dot_r + 2 * scale],
        fill=(18, 22, 30, 255),
    )
    dc.ellipse(
        [cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r],
        fill=dot_color,
    )

    return img.resize((size, size), Image.LANCZOS)


def build_tray_qicon(state: str = "idle"):
    """Return a crisp multi-resolution QIcon for QSystemTrayIcon."""
    from PySide6.QtGui import QIcon, QImage, QPixmap

    icon = QIcon()
    base = draw_tray_icon(state=state, size=64)
    for px in (16, 20, 24, 32, 48, 64):
        resized = base if px == 64 else base.resize((px, px), Image.LANCZOS)
        raw = resized.tobytes("raw", "RGBA")
        qimg = QImage(raw, px, px, px * 4, QImage.Format.Format_RGBA8888).copy()
        icon.addPixmap(QPixmap.fromImage(qimg))
    return icon
