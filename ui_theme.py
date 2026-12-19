"""Shared design tokens, styling helpers, and high-DPI icon rendering for Audio Watchdog."""

from PIL import Image, ImageDraw

# ---------------------------------------------------------------------------
# Color Palette — "Obsidian Studio"
# ---------------------------------------------------------------------------
BG_WINDOW = "#0F1115"
BG_SURFACE = "#161920"
BG_ELEVATED = "#1E222C"
BG_HOVER = "#262C39"
BG_SUNKEN = "#0B0D11"

BORDER_SUBTLE = "#252A36"
BORDER_STRONG = "#343C4E"

TEXT_PRIMARY = "#F2F4F8"
TEXT_SECONDARY = "#9BA3B4"
TEXT_MUTED = "#636C80"

ACCENT = "#38BDF8"
ACCENT_HOVER = "#0EA5E9"
ACCENT_DIM = "#132B3C"
ACCENT_TEXT = "#0A1117"

STATUS_IDLE = "#22C55E"
STATUS_IDLE_BG = "#12291C"

STATUS_DUCK = "#F59E0B"
STATUS_DUCK_BG = "#2D210F"

STATUS_PAUSE = "#F43F5E"
STATUS_PAUSE_BG = "#2E131B"

STATUS_IGNORE = "#64748B"
STATUS_IGNORE_BG = "#1B2029"

DANGER = "#EF4444"
DANGER_HOVER = "#DC2626"
DANGER_DIM = "#2E1518"

METER_BG = BG_SUNKEN
METER_IDLE = BORDER_SUBTLE
METER_LOW = ACCENT
METER_PEAK = STATUS_DUCK

# ---------------------------------------------------------------------------
# Typography
# ---------------------------------------------------------------------------
FONT_FAMILY = "Segoe UI"


def font(size: int = 12, weight: str = "normal") -> tuple:
    return (FONT_FAMILY, size, weight)


# ---------------------------------------------------------------------------
# Role & Status Helpers
# ---------------------------------------------------------------------------
ROLE_META = {
    "Main Source": {"short": "MAIN", "fg": ACCENT, "bg": ACCENT_DIM},
    "Pause Trigger": {"short": "PAUSE", "fg": STATUS_PAUSE, "bg": STATUS_PAUSE_BG},
    "Duck Trigger": {"short": "DUCK", "fg": STATUS_DUCK, "bg": STATUS_DUCK_BG},
    "Ignore": {"short": "IGN", "fg": STATUS_IGNORE, "bg": STATUS_IGNORE_BG},
    "Default": {"short": "AUTO", "fg": TEXT_SECONDARY, "bg": BG_ELEVATED},
}


def role_style(role_label: str) -> dict:
    return ROLE_META.get(role_label, ROLE_META["Default"])


def status_style(status_text: str) -> tuple[str, str, str]:
    """Return (dot_color, bg_color, display_label) for a watchdog status string."""
    low = (status_text or "").lower()
    if low.startswith("watchdog paused"):
        return STATUS_IGNORE, STATUS_IGNORE_BG, "Watchdog Paused"
    if low.startswith("paused"):
        return STATUS_PAUSE, STATUS_PAUSE_BG, status_text
    if low.startswith("ducking"):
        return STATUS_DUCK, STATUS_DUCK_BG, status_text
    return STATUS_IDLE, STATUS_IDLE_BG, "Watching"


def status_key(status_text: str) -> str:
    low = (status_text or "").lower()
    if low.startswith("watchdog paused"):
        return "watchdog_paused"
    if low.startswith("paused"):
        return "pause"
    if low.startswith("ducking"):
        return "duck"
    return "idle"


# ---------------------------------------------------------------------------
# High-DPI Anti-Aliased Tray Icon
# ---------------------------------------------------------------------------
def draw_tray_icon(state: str = "idle", size: int = 64) -> Image.Image:
    """Render a crisp anti-aliased equalizer/audio icon with a state indicator dot."""
    scale = 4
    canvas_size = size * scale
    img = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    dc = ImageDraw.Draw(img)

    # Rounded dark studio badge background
    pad = 2 * scale
    dc.rounded_rectangle(
        [pad, pad, canvas_size - pad, canvas_size - pad],
        radius=15 * scale,
        fill=(18, 22, 30, 255),
        outline=(44, 52, 68, 255),
        width=2 * scale,
    )

    # Primary color shifts gently with state
    if state == "watchdog_paused":
        bar_color = (100, 116, 139, 255)  # muted slate
        dot_color = (148, 163, 184, 255)
    elif state == "duck":
        bar_color = (245, 158, 11, 255)   # amber
        dot_color = (245, 158, 11, 255)
    elif state == "pause":
        bar_color = (244, 63, 94, 255)    # rose
        dot_color = (244, 63, 94, 255)
    else:
        bar_color = (56, 189, 248, 255)   # sky cyan
        dot_color = (34, 197, 94, 255)    # emerald

    # 3 stylized rounded equalizer bars
    bars = [
        (16, 26, 23, 46),  # left
        (28.5, 16, 35.5, 46),  # center tall
        (41, 22, 48, 46),  # right
    ]
    for x0, y0, x1, y1 in bars:
        dc.rounded_rectangle(
            [int(x0 * scale), int(y0 * scale), int(x1 * scale), int(y1 * scale)],
            radius=int(3.5 * scale),
            fill=bar_color,
        )

    # Subtle status dot in top-right corner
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
