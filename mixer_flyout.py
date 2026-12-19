import ctypes
from ctypes import wintypes
import threading
import time
import customtkinter as ctk
import comtypes
from PIL import Image
from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
from pycaw.constants import AudioSessionState, EDataFlow, ERole

import ui_theme as T


# Win32 constants
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_APP_RELOAD_HOTKEYS = 0x8001
SPI_GETWORKAREA = 0x0030
VK_Z = 0x5A
SHGFI_ICON = 0x000000100
SHGFI_LARGEICON = 0x000000000
BI_RGB = 0
DIB_RGB_COLORS = 0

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
                return None  # multiple non-modifier keys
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


class SHFILEINFOW(ctypes.Structure):
    _fields_ = [
        ("hIcon", wintypes.HICON),
        ("iIcon", ctypes.c_int),
        ("dwAttributes", wintypes.DWORD),
        ("szDisplayName", wintypes.WCHAR * 260),
        ("szTypeName", wintypes.WCHAR * 80),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", wintypes.LONG),
        ("bmWidth", wintypes.LONG),
        ("bmHeight", wintypes.LONG),
        ("bmWidthBytes", wintypes.LONG),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", ctypes.c_void_p),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


_ICON_CACHE = {}  # key (exe_path or proc_name) -> ctk.CTkImage or None


def _extract_exe_icon(exe_path: str, size: int = 20):
    """Extract an executable's icon via Win32 SHGetFileInfoW and return a PIL RGBA Image."""
    if not exe_path:
        return None
    try:
        shfi = SHFILEINFOW()
        res = ctypes.windll.shell32.SHGetFileInfoW(
            exe_path,
            0,
            ctypes.byref(shfi),
            ctypes.sizeof(shfi),
            SHGFI_ICON | SHGFI_LARGEICON,
        )
        if not res or not shfi.hIcon:
            return None

        hicon = shfi.hIcon
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        ii = ICONINFO()
        if not user32.GetIconInfo(hicon, ctypes.byref(ii)):
            user32.DestroyIcon(hicon)
            return None

        try:
            if not ii.hbmColor:
                return None
            bm = BITMAP()
            gdi32.GetObjectW(ii.hbmColor, ctypes.sizeof(bm), ctypes.byref(bm))
            w, h = bm.bmWidth, bm.bmHeight
            if w <= 0 or h <= 0:
                return None

            bmi = BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(bmi)
            bmi.biWidth = w
            bmi.biHeight = -h  # top-down DIB
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = BI_RGB

            buf = ctypes.create_string_buffer(w * h * 4)
            hdc = user32.GetDC(None)
            gdi32.GetDIBits(hdc, ii.hbmColor, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
            user32.ReleaseDC(None, hdc)

            img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).copy()

            # Legacy icons without an alpha channel have alpha=0 everywhere; make opaque using mask fallback
            if img.getextrema()[3][1] == 0:
                r, g, b, _ = img.split()
                mask_buf = ctypes.create_string_buffer(w * h * 4)
                hdc = user32.GetDC(None)
                gdi32.GetDIBits(hdc, ii.hbmMask, 0, h, mask_buf, ctypes.byref(bmi), DIB_RGB_COLORS)
                user32.ReleaseDC(None, hdc)
                mask_img = Image.frombuffer("RGBA", (w, h), mask_buf, "raw", "BGRA", 0, 1).copy()
                alpha = mask_img.convert("L").point(lambda v: 0 if v > 127 else 255)
                img = Image.merge("RGBA", (r, g, b, alpha))

            if img.size != (size, size):
                img = img.resize((size, size), Image.LANCZOS)
            return img
        finally:
            if ii.hbmColor:
                gdi32.DeleteObject(ii.hbmColor)
            if ii.hbmMask:
                gdi32.DeleteObject(ii.hbmMask)
            user32.DestroyIcon(hicon)
    except Exception:
        return None


def get_app_icon(proc_name: str, exe_path: str = "", size: int = 20):
    """Return cached ctk.CTkImage for the given process/exe path, or None."""
    proc_key = f"proc:{proc_name}:{size}".lower() if proc_name else ""
    exe_key = f"exe:{exe_path}:{size}".lower() if exe_path else ""
    if exe_key and exe_key in _ICON_CACHE:
        return _ICON_CACHE[exe_key]
    if not exe_key and proc_key in _ICON_CACHE:
        return _ICON_CACHE[proc_key]
    if not exe_path:
        # Don't poison cache with None when exe_path isn't known yet
        return None
    pil_img = _extract_exe_icon(exe_path, size=size)
    if pil_img is not None:
        ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(size, size))
        _ICON_CACHE[exe_key] = ctk_img
        if proc_key:
            _ICON_CACHE[proc_key] = ctk_img
        return ctk_img
    _ICON_CACHE[exe_key] = None
    return None


# Backwards-compatible alias
_get_app_icon = get_app_icon


def get_work_area():
    rect = RECT()
    ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
    return rect.left, rect.top, rect.right, rect.bottom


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
            except Exception as e:
                print(f"Hotkey reload post error: {e}")

    def _register_all(self, user32):
        # Unregister all previously registered hotkeys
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
                print(f"Warning: Could not register global hotkey {norm} for {slot}")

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

        # Ensure this thread has a Win32 message queue before storing thread ID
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
                        except Exception as e:
                            print(f"Hotkey callback error ({slot}): {e}")
        finally:
            for hk_id in list(self._registered_ids):
                try:
                    user32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
            self._registered_ids.clear()


def start_global_hotkey_listener(on_trigger, modifiers=MOD_CONTROL | MOD_SHIFT, vk=VK_Z):
    """Backwards-compatible single-hotkey listener wrapper."""
    mgr = GlobalHotkeyManager(
        callbacks={"toggle_flyout": on_trigger},
        initial_hotkeys={"toggle_flyout": "Ctrl+Shift+Z"},
    )
    return mgr.start()


def format_app_name(proc_name: str) -> str:
    base = proc_name.rsplit(".", 1)[0]
    if not base:
        return proc_name
    return base[0].upper() + base[1:]


_format_app_name = format_app_name


def disable_window_backdrop(window):
    """Ask Windows DWM to use dark title bar text and disable Mica/Acrylic backdrop."""
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()
        dwmapi = ctypes.windll.dwmapi
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 -> 1
        dark_mode = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_mode), ctypes.sizeof(dark_mode))
        # DWMWA_SYSTEMBACKDROP_TYPE = 38 -> 1 (DWMSBT_NONE)
        backdrop_none = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(backdrop_none), ctypes.sizeof(backdrop_none))
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33 -> 2 (DWMWCP_ROUND)
        round_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(round_pref), ctypes.sizeof(round_pref))
    except Exception:
        pass


def _get_default_playback_id(enumerator=None):
    """Return the endpoint ID string for the current default playback device, or None."""
    try:
        enum = enumerator if enumerator is not None else AudioUtilities.GetDeviceEnumerator()
        dev = enum.GetDefaultAudioEndpoint(
            EDataFlow.eRender.value,
            ERole.eMultimedia.value,
        )
        return dev.GetId() if dev else None
    except Exception:
        return None


def _get_master_endpoint():
    """Return (volume_interface, device_name, device_id) for the default playback device."""
    try:
        speakers = AudioUtilities.GetSpeakers()
        if not speakers:
            return None, "Master Volume", None

        name = getattr(speakers, "FriendlyName", None) or "Master Volume"
        dev_id = getattr(speakers, "id", None)

        vol_iface = getattr(speakers, "EndpointVolume", None)
        if vol_iface is not None:
            return vol_iface, name, dev_id

        dev = getattr(speakers, "_dev", speakers)
        interface = dev.Activate(
            IAudioEndpointVolume._iid_,
            comtypes.CLSCTX_INPROC_SERVER,
            None,
        )
        vol_iface = interface.QueryInterface(IAudioEndpointVolume)
        return vol_iface, name, dev_id
    except Exception as e:
        print(f"Error getting master endpoint: {e}")
        return None, "Master Volume", None


def _get_grouped_render_sessions(
    main_source: str = "",
    app_roles=None,
    live_map=None,
    audio_threshold: float = 0.01,
    hidden_processes=None,
):
    """Return smart-sorted list of dicts: {proc_name, exe_path, display_name, volume, muted, ctrls}.

    Priority order:
      1. Current main_source process
      2. Actively playing / audio-peaking apps (is_playing or peak > audio_threshold)
      3. Apps with an explicit entry in app_roles
      4. All other idle/ignored apps
    Within each tier, sorted alphabetically by display_name.lower().
    """
    ms_low = (main_source or "").lower()
    always_hidden = {"audiodg.exe", "system", "idle"}
    extra_hidden = {str(p).strip().lower() for p in (hidden_processes or ()) if str(p).strip()}
    grouped = {}
    try:
        sessions = AudioUtilities.GetAllSessions()
        for session in sessions:
            try:
                if not session.Process:
                    continue
                state = getattr(session, "State", None)
                if state is None and hasattr(session, "_ctl"):
                    state = session._ctl.GetState()
                if state == AudioSessionState.Expired.value or state == AudioSessionState.Expired:
                    continue
                if not session.SimpleAudioVolume:
                    continue

                proc_name = session.Process.name().lower()
                if proc_name in always_hidden:
                    continue
                if proc_name in extra_hidden and proc_name != ms_low:
                    continue

                ctrl = session.SimpleAudioVolume
                if proc_name not in grouped:
                    try:
                        exe_path = session.Process.exe()
                    except Exception:
                        exe_path = ""
                    grouped[proc_name] = {
                        "proc_name": proc_name,
                        "exe_path": exe_path,
                        "display_name": format_app_name(proc_name),
                        "volume": float(ctrl.GetMasterVolume()),
                        "muted": bool(ctrl.GetMute()),
                        "ctrls": [ctrl],
                    }
                else:
                    grouped[proc_name]["ctrls"].append(ctrl)
            except Exception:
                continue
    except Exception:
        pass

    ms_low = (main_source or "").lower()
    roles = app_roles or {}
    lmap = live_map or {}

    def _sort_key(item):
        proc = item["proc_name"]
        if proc == ms_low:
            tier = 0
        else:
            live = lmap.get(proc)
            if isinstance(live, dict):
                is_playing = bool(live.get("is_playing", False))
                peak = float(live.get("peak", 0.0))
            else:
                is_playing = bool(live)
                peak = 0.0
            if is_playing or peak > audio_threshold:
                tier = 1
            elif proc in roles:
                tier = 2
            else:
                tier = 3
        return (tier, item["display_name"].lower())

    return sorted(grouped.values(), key=_sort_key)


class QuickMixerFlyout(ctk.CTkToplevel):
    """Modern floating quick volume mixer anchored above the system tray."""

    WIDTH = 396
    SCROLL_STEP = 0.05  # 5% per arrow key

    def __init__(
        self,
        master,
        config_ref,
        save_config_fn,
        open_settings_fn,
        get_status_fn=None,
        get_live_fn=None,
        config_lock=None,
        log_event_fn=None,
        on_role_changed_fn=None,
        on_manual_main_adjust_fn=None,
        audio_threshold: float = 0.01,
        is_watchdog_paused_fn=None,
        on_toggle_watchdog_pause_fn=None,
        get_snooze_state_fn=None,
        on_snooze_trigger_fn=None,
    ):
        super().__init__(master)
        self.config_ref = config_ref
        self.save_config_fn = save_config_fn
        self.open_settings_fn = open_settings_fn
        self.get_status_fn = get_status_fn
        self.get_live_fn = get_live_fn
        self.config_lock = config_lock or threading.RLock()
        self.log_event_fn = log_event_fn
        self.on_role_changed_fn = on_role_changed_fn
        self.on_manual_main_adjust_fn = on_manual_main_adjust_fn
        self.audio_threshold = audio_threshold
        self.is_watchdog_paused_fn = is_watchdog_paused_fn
        self.on_toggle_watchdog_pause_fn = on_toggle_watchdog_pause_fn
        self.get_snooze_state_fn = get_snooze_state_fn
        self.on_snooze_trigger_fn = on_snooze_trigger_fn

        self._visible = False
        self._focus_out_job = None
        self._meter_poll_job = None
        self._post_show_refresh_job = None
        self._master_ctrl = None
        self._master_vol = 1.0
        self._master_mute = False
        self._master_dev_name = "Master Output"
        self._master_dev_id = None
        self._device_enumerator = None
        self._last_device_check = 0.0
        self._session_ctrls = {}  # proc_name -> list[SimpleAudioVolume]
        self._session_vols = {}   # proc_name -> (vol, muted)
        self._session_exes = {}   # proc_name -> exe_path
        self._com_cache_initialized = False
        self._app_rows = {}       # proc_name -> dict of widgets & ctrls (pooled & reused)
        self._active_procs = set()
        self._row_order = []      # ["__master__", proc_name_1, ...]
        self._packed_order = []   # last visual pack order of app proc_names
        self._selected_idx = 0
        self._empty_frame = None
        self._last_master_name = None
        self._geometry_set = None
        self._last_status_raw = None
        self._last_ctrl_sig = None

        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(fg_color=T.BG_WINDOW)
        disable_window_backdrop(self)

        # Outer shell card
        self.container = ctk.CTkFrame(
            self,
            fg_color=T.BG_WINDOW,
            border_width=1,
            border_color=T.BORDER_STRONG,
            corner_radius=14,
        )
        self.container.pack(fill="both", expand=True)

        self._build_header()
        self._build_master_card()
        self._build_apps_section()
        self._build_footer()

        self.bind("<Escape>", lambda e: self.hide())
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Up>", lambda e: self._move_selection(-1))
        self.bind("<Down>", lambda e: self._move_selection(1))
        self.bind("<Left>", lambda e: self._adjust_selected_volume(-self.SCROLL_STEP))
        self.bind("<Right>", lambda e: self._adjust_selected_volume(self.SCROLL_STEP))
        self.bind("<m>", lambda e: self._mute_selected())
        self.bind("<M>", lambda e: self._mute_selected())
        self.bind("<p>", lambda e: self._pin_selected())
        self.bind("<P>", lambda e: self._pin_selected())
        self.bind("<r>", lambda e: self._cycle_selected_role())
        self.bind("<R>", lambda e: self._cycle_selected_role())

        self.withdraw()

    def _build_header(self):
        header = ctk.CTkFrame(self.container, fg_color="transparent")
        header.pack(fill="x", padx=14, pady=(12, 6))

        left = ctk.CTkFrame(header, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)

        # Accent indicator dot + title
        title_row = ctk.CTkFrame(left, fg_color="transparent")
        title_row.pack(anchor="w")

        ctk.CTkFrame(
            title_row,
            width=8,
            height=8,
            corner_radius=4,
            fg_color=T.ACCENT,
        ).pack(side="left", padx=(0, 7))

        ctk.CTkLabel(
            title_row,
            text="Quick Mixer",
            font=T.font(15, "bold"),
            text_color=T.TEXT_PRIMARY,
        ).pack(side="left")

        # Live status pill
        self.status_pill = ctk.CTkFrame(
            header,
            fg_color=T.STATUS_IDLE_BG,
            corner_radius=10,
            height=22,
        )
        self.status_pill.pack(side="left", padx=(0, 6))

        self.status_dot = ctk.CTkFrame(
            self.status_pill,
            width=6,
            height=6,
            corner_radius=3,
            fg_color=T.STATUS_IDLE,
        )
        self.status_dot.pack(side="left", padx=(8, 4), pady=7)

        self.status_lbl = ctk.CTkLabel(
            self.status_pill,
            text="Watching",
            font=T.font(10, "bold"),
            text_color=T.STATUS_IDLE,
        )
        self.status_lbl.pack(side="left", padx=(0, 8))

        # Action buttons
        ctk.CTkButton(
            header,
            text="×",
            width=28,
            height=28,
            corner_radius=8,
            fg_color="transparent",
            hover_color=T.BG_HOVER,
            text_color=T.TEXT_SECONDARY,
            font=T.font(16, "bold"),
            command=self.hide,
        ).pack(side="right")

        ctk.CTkButton(
            header,
            text="Settings",
            width=64,
            height=28,
            corner_radius=8,
            fg_color=T.BG_ELEVATED,
            hover_color=T.BG_HOVER,
            text_color=T.TEXT_PRIMARY,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            font=T.font(11, "bold"),
            command=self._open_settings,
        ).pack(side="right", padx=(0, 6))

        # Compact watchdog quick-controls bar (Pause Watchdog + Session Snooze)
        ctrl_bar = ctk.CTkFrame(self.container, fg_color="transparent")
        ctrl_bar.pack(fill="x", padx=14, pady=(0, 6))

        self.pause_wd_btn = ctk.CTkButton(
            ctrl_bar,
            text="Pause Watchdog",
            height=26,
            corner_radius=7,
            fg_color=T.BG_ELEVATED,
            hover_color=T.BG_HOVER,
            text_color=T.TEXT_SECONDARY,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            font=T.font(10, "bold"),
            command=self._on_click_pause_watchdog,
        )
        self.pause_wd_btn.pack(side="left", fill="x", expand=True, padx=(0, 5))

        self.snooze_btn = ctk.CTkButton(
            ctrl_bar,
            text="Snooze Trigger",
            height=26,
            corner_radius=7,
            fg_color=T.BG_ELEVATED,
            hover_color=T.BG_HOVER,
            text_color=T.TEXT_MUTED,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            font=T.font(10, "bold"),
            command=self._on_click_snooze,
        )
        self.snooze_btn.pack(side="left", fill="x", expand=True, padx=(5, 0))

    def _on_click_pause_watchdog(self):
        if self.on_toggle_watchdog_pause_fn:
            try:
                self.on_toggle_watchdog_pause_fn("flyout")
            except Exception:
                pass
        self.update_control_buttons(force=True)
        self._update_status_badge()

    def _on_click_snooze(self):
        if self.on_snooze_trigger_fn:
            try:
                self.on_snooze_trigger_fn("flyout")
            except Exception:
                pass
        self.update_control_buttons(force=True)
        self._update_status_badge()

    def update_control_buttons(self, force: bool = False):
        if not hasattr(self, "pause_wd_btn") or not hasattr(self, "snooze_btn"):
            return
        paused = bool(self.is_watchdog_paused_fn()) if self.is_watchdog_paused_fn else False
        active_trigger = ""
        snoozed = set()
        if self.get_snooze_state_fn:
            try:
                active_trigger, snoozed = self.get_snooze_state_fn()
            except Exception:
                pass
        sig = (paused, active_trigger, tuple(sorted(snoozed)))
        if not force and sig == self._last_ctrl_sig:
            return
        self._last_ctrl_sig = sig

        if paused:
            self.pause_wd_btn.configure(
                text="Resume Watchdog",
                fg_color=T.STATUS_DUCK_BG,
                hover_color="#3D2D12",
                text_color=T.STATUS_DUCK,
                border_color=T.STATUS_DUCK,
            )
        else:
            self.pause_wd_btn.configure(
                text="Pause Watchdog",
                fg_color=T.BG_ELEVATED,
                hover_color=T.BG_HOVER,
                text_color=T.TEXT_SECONDARY,
                border_color=T.BORDER_SUBTLE,
            )

        if active_trigger:
            short_name = format_app_name(active_trigger)
            if len(short_name) > 12:
                short_name = short_name[:11] + "…"
            self.snooze_btn.configure(
                text=f"Snooze {short_name}",
                fg_color=T.ACCENT_DIM,
                hover_color="#1D4058",
                text_color=T.ACCENT,
                border_color=T.ACCENT,
            )
        elif snoozed:
            cnt = len(snoozed)
            self.snooze_btn.configure(
                text=f"Clear Snooze ({cnt})",
                fg_color=T.STATUS_DUCK_BG,
                hover_color="#3D2D12",
                text_color=T.STATUS_DUCK,
                border_color=T.STATUS_DUCK,
            )
        else:
            self.snooze_btn.configure(
                text="Snooze Trigger",
                fg_color=T.BG_ELEVATED,
                hover_color=T.BG_HOVER,
                text_color=T.TEXT_MUTED,
                border_color=T.BORDER_SUBTLE,
            )

    def _build_master_card(self):
        self.master_frame = ctk.CTkFrame(
            self.container,
            fg_color=T.BG_SURFACE,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            corner_radius=11,
        )
        self.master_frame.pack(fill="x", padx=14, pady=(2, 8))

        top = ctk.CTkFrame(self.master_frame, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(10, 4))

        badge = ctk.CTkFrame(
            top,
            fg_color=T.ACCENT_DIM,
            corner_radius=6,
            height=20,
        )
        badge.pack(side="left", padx=(0, 8))
        ctk.CTkLabel(
            badge,
            text="OUT",
            font=T.font(9, "bold"),
            text_color=T.ACCENT,
        ).pack(padx=6, pady=1)

        self.master_name_lbl = ctk.CTkLabel(
            top,
            text="Master Output",
            font=T.font(12, "bold"),
            text_color=T.TEXT_PRIMARY,
            anchor="w",
        )
        self.master_name_lbl.pack(side="left", fill="x", expand=True)

        self.master_pct_lbl = ctk.CTkLabel(
            top,
            text="100%",
            font=("Consolas", 12, "bold"),
            text_color=T.ACCENT,
            width=44,
            anchor="e",
        )
        self.master_pct_lbl.pack(side="right")

        ctrl_row = ctk.CTkFrame(self.master_frame, fg_color="transparent")
        ctrl_row.pack(fill="x", padx=12, pady=(0, 10))

        self.master_mute_btn = ctk.CTkButton(
            ctrl_row,
            text="Mute",
            width=54,
            height=24,
            corner_radius=6,
            font=T.font(10, "bold"),
            fg_color=T.BG_ELEVATED,
            hover_color=T.BG_HOVER,
            text_color=T.TEXT_SECONDARY,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            command=self._toggle_master_mute,
        )
        self.master_mute_btn.pack(side="left", padx=(0, 10))

        self.master_slider = ctk.CTkSlider(
            ctrl_row,
            from_=0.0,
            to=1.0,
            number_of_steps=100,
            height=16,
            fg_color=T.BG_SUNKEN,
            progress_color=T.ACCENT,
            button_color=T.TEXT_PRIMARY,
            button_hover_color=T.ACCENT,
            button_length=14,
            command=self._on_master_slider,
        )
        self.master_slider.pack(side="left", fill="x", expand=True)
        self._bind_wheel_zone(self.master_slider, "__master__")
        self._bind_wheel_zone(self.master_pct_lbl, "__master__")

    def _build_apps_section(self):
        sec_row = ctk.CTkFrame(self.container, fg_color="transparent")
        sec_row.pack(fill="x", padx=16, pady=(2, 4))

        ctk.CTkLabel(
            sec_row,
            text="APPLICATIONS",
            font=T.font(10, "bold"),
            text_color=T.TEXT_MUTED,
        ).pack(side="left")

        self.app_count_lbl = ctk.CTkLabel(
            sec_row,
            text="0 active",
            font=T.font(10),
            text_color=T.TEXT_MUTED,
        )
        self.app_count_lbl.pack(side="right")

        self.apps_scroll = ctk.CTkScrollableFrame(
            self.container,
            fg_color="transparent",
            scrollbar_button_color=T.BG_HOVER,
            scrollbar_button_hover_color=T.BORDER_STRONG,
            height=200,
        )
        self.apps_scroll.pack(fill="both", expand=True, padx=10, pady=(0, 4))

    def _build_footer(self):
        divider = ctk.CTkFrame(self.container, height=1, fg_color=T.BORDER_SUBTLE)
        divider.pack(fill="x", padx=14, pady=(2, 0))

        footer = ctk.CTkFrame(self.container, fg_color="transparent")
        footer.pack(fill="x", padx=14, pady=(6, 10))

        ctk.CTkLabel(
            footer,
            text="↑↓ Nav  ·  ←→ Vol  ·  M Mute  ·  P Pin  ·  R Role  ·  Esc",
            font=T.font(10),
            text_color=T.TEXT_MUTED,
        ).pack(side="left")

        self.profile_badge = ctk.CTkLabel(
            footer,
            text="Default",
            font=T.font(10, "bold"),
            text_color=T.TEXT_SECONDARY,
        )
        self.profile_badge.pack(side="right")

    def _get_role_label(self, proc_name: str) -> str:
        with self.config_lock:
            curr_name = self.config_ref.get("current_profile", "Default")
            profile = self.config_ref.get("profiles", {}).get(curr_name, {})
            if proc_name == profile.get("main_source"):
                return "Main Source"
            role = profile.get("app_roles", {}).get(proc_name)
        if role == "pause":
            return "Pause Trigger"
        if role == "duck":
            return "Duck Trigger"
        if role == "ignore":
            return "Ignore"
        return "Default"

    def _update_status_badge(self):
        raw = self.get_status_fn() if self.get_status_fn is not None else "Idle"
        if raw != self._last_status_raw:
            self._last_status_raw = raw
            dot_color, bg_color, label = T.status_style(raw)
            if len(label) > 18:
                label = label[:16] + "…"
            self.status_pill.configure(fg_color=bg_color)
            self.status_dot.configure(fg_color=dot_color)
            self.status_lbl.configure(text=label, text_color=dot_color)

        with self.config_lock:
            prof_name = self.config_ref.get("current_profile", "Default")
        if self.profile_badge.cget("text") != prof_name:
            self.profile_badge.configure(text=prof_name)
        self.update_control_buttons()

    def _ensure_full_height_geometry(self):
        _, work_top, work_right, work_bottom = get_work_area()
        height = max(240, work_bottom - work_top)
        x = work_right - self.WIDTH
        y = work_top
        geom = f"{self.WIDTH}x{height}+{x}+{y}"
        if self._geometry_set != geom:
            self.geometry(geom)
            self._geometry_set = geom

    def _open_settings(self):
        self.hide()
        if self.open_settings_fn:
            self.open_settings_fn()

    def _on_focus_out(self, event=None):
        if not self._visible:
            return
        if self._focus_out_job is not None:
            self.after_cancel(self._focus_out_job)
        self._focus_out_job = self.after(140, self._check_hide_on_blur)

    def _check_hide_on_blur(self):
        self._focus_out_job = None
        if not self._visible:
            return
        try:
            focused = self.focus_get()
            if focused is None:
                self.hide()
        except Exception:
            self.hide()

    def toggle(self):
        if self._visible:
            self.hide()
        else:
            self.show()

    def show(self):
        self._ensure_full_height_geometry()
        self._visible = True
        # Reveal atomically so rows never paint in one-by-one.
        # Populate immediately from cached LIVE_SESSIONS_CACHE & COM handles
        # without blocking the UI thread on GetAllSessions() / GetSpeakers().
        try:
            self.attributes("-alpha", 0.0)
        except Exception:
            pass
        self.deiconify()
        self.refresh_sessions(use_cache_only=True)
        self.update_idletasks()
        try:
            self.attributes("-alpha", 1.0)
        except Exception:
            pass
        self.lift()
        self.focus_force()
        self._schedule_meter_poll()
        # Sync all non-expired Windows sessions (including inactive/silent apps)
        # shortly after reveal so Frame 0 stays instant while matching Windows Volume Mixer.
        if self._post_show_refresh_job is not None:
            try:
                self.after_cancel(self._post_show_refresh_job)
            except Exception:
                pass
        self._post_show_refresh_job = self.after(15, self._post_show_refresh)

    def _post_show_refresh(self):
        self._post_show_refresh_job = None
        if self._visible:
            self.refresh_sessions(use_cache_only=False)

    def hide(self):
        self._visible = False
        if self._focus_out_job is not None:
            self.after_cancel(self._focus_out_job)
            self._focus_out_job = None
        if self._meter_poll_job is not None:
            self.after_cancel(self._meter_poll_job)
            self._meter_poll_job = None
        if self._post_show_refresh_job is not None:
            self.after_cancel(self._post_show_refresh_job)
            self._post_show_refresh_job = None
        self.withdraw()

    def _schedule_meter_poll(self):
        if self._meter_poll_job is not None:
            try:
                self.after_cancel(self._meter_poll_job)
            except Exception:
                pass
            self._meter_poll_job = None
        if self._visible:
            self._meter_poll_job = self.after(120, self._poll_meters)

    def _poll_meters(self):
        self._meter_poll_job = None
        if not self._visible or not self.winfo_viewable():
            return
        try:
            self._update_status_badge()
            now = time.monotonic()
            if (now - self._last_device_check) >= 1.0:
                self._last_device_check = now
                cur_id = self._get_current_playback_id()
                if cur_id is not None and cur_id != self._master_dev_id:
                    self.refresh_sessions()
                    self._schedule_meter_poll()
                    return
            live_map = self.get_live_fn() if self.get_live_fn else {}
            for proc_name in list(self._active_procs):
                row_data = self._app_rows.get(proc_name)
                if not row_data:
                    continue
                live = live_map.get(proc_name)
                if isinstance(live, dict):
                    is_playing = bool(live.get("is_playing", False))
                    peak = float(live.get("peak", 0.0))
                else:
                    is_playing = bool(live)
                    peak = 0.0
                if row_data["playing"] != is_playing:
                    row_data["playing"] = is_playing
                    row_data["live_dot"].configure(
                        text_color=T.STATUS_IDLE if is_playing else T.BORDER_STRONG
                    )
                self._draw_peak_meter(row_data, peak)
        except Exception:
            pass
        self._schedule_meter_poll()

    def _draw_peak_meter(self, row_data: dict, peak: float, force: bool = False):
        if not self._visible or (not force and not self.winfo_viewable()):
            return
        peak = max(0.0, min(1.0, float(peak)))
        cached = row_data.get("peak", 0.0)
        if not force:
            if peak == 0.0 and cached == 0.0:
                return
            if peak != 0.0 and abs(peak - cached) <= 0.02:
                return
        row_data["peak"] = peak
        canvas = row_data.get("meter_canvas")
        if canvas is None:
            return
        try:
            w = canvas.winfo_width()
            if w <= 1:
                w = 240
            h = 3
            bar_id = row_data.get("meter_bar_id")
            if peak <= 0.01:
                color = T.METER_IDLE
                fill_w = 0
            elif peak >= 0.70:
                color = T.METER_PEAK
                fill_w = max(2, int(round(w * peak)))
            else:
                color = T.METER_LOW
                fill_w = max(2, int(round(w * peak)))
            if bar_id is None:
                row_data["meter_bar_id"] = canvas.create_rectangle(0, 0, fill_w, h, fill=color, outline="")
            else:
                canvas.coords(bar_id, 0, 0, fill_w, h)
                canvas.itemconfigure(bar_id, fill=color)
        except Exception:
            pass

    def _get_current_playback_id(self):
        if self._device_enumerator is None:
            try:
                self._device_enumerator = AudioUtilities.GetDeviceEnumerator()
            except Exception:
                self._device_enumerator = None
                return None
        dev_id = _get_default_playback_id(self._device_enumerator)
        if dev_id is None:
            # Enumerator handle may be stale; retry once with a fresh enumerator
            try:
                self._device_enumerator = AudioUtilities.GetDeviceEnumerator()
                dev_id = _get_default_playback_id(self._device_enumerator)
            except Exception:
                self._device_enumerator = None
        return dev_id

    def _ensure_master_ctrl(self, force_refresh: bool = False):
        cur_id = self._get_current_playback_id()
        device_changed = cur_id is not None and cur_id != self._master_dev_id
        if self._master_ctrl is None or force_refresh or device_changed:
            vol_iface, dev_name, dev_id = _get_master_endpoint()
            self._master_ctrl = vol_iface
            self._master_dev_name = dev_name
            self._master_dev_id = dev_id if dev_id is not None else cur_id
            if vol_iface:
                try:
                    self._master_vol = float(vol_iface.GetMasterVolumeLevelScalar())
                    self._master_mute = bool(vol_iface.GetMute())
                except Exception:
                    pass
            self._apply_master_ui(self._master_dev_name, self._master_vol, self._master_mute)
        return self._master_ctrl

    def _ensure_session_ctrls(self, proc_name: str, force_refresh: bool = False):
        ctrls = self._session_ctrls.get(proc_name)
        if ctrls and not force_refresh:
            return ctrls
        # Re-enumerate once to refresh expired/missing handles
        fresh = _get_grouped_render_sessions()
        self._session_ctrls = {item["proc_name"]: item["ctrls"] for item in fresh}
        self._session_vols = {item["proc_name"]: (item["volume"], item["muted"]) for item in fresh}
        for item in fresh:
            r = self._app_rows.get(item["proc_name"])
            if r is not None:
                r["ctrls"] = item["ctrls"]
        return self._session_ctrls.get(proc_name, [])

    def _build_sessions_from_live_cache(
        self,
        live_map: dict,
        main_source: str,
        app_roles: dict,
        hidden_processes=None,
    ):
        """Build smart-sorted session items from LIVE_SESSIONS_CACHE and cached sessions without COM enumeration."""
        ms_low = (main_source or "").lower()
        always_hidden = {"audiodg.exe", "system", "idle"}
        extra_hidden = {str(p).strip().lower() for p in (hidden_processes or ()) if str(p).strip()}
        seen_procs = set()
        items = []

        # Include both actively tracked live sessions and previously cached non-expired
        # (e.g. inactive/silent) sessions so idle apps don't disappear on Frame 0.
        all_candidates = list(live_map.keys()) + list(self._session_ctrls.keys())
        for proc_name in all_candidates:
            proc_low = (proc_name or "").lower()
            if not proc_low or proc_low in seen_procs or proc_low in always_hidden:
                continue
            seen_procs.add(proc_low)
            if proc_low in extra_hidden and proc_low != ms_low:
                continue
            live_entry = live_map.get(proc_name) or live_map.get(proc_low)
            exe_path = live_entry.get("exe_path", "") if isinstance(live_entry, dict) else ""
            if not exe_path:
                exe_path = self._session_exes.get(proc_low, "")
            cached_vol, cached_mute = self._session_vols.get(proc_low, (1.0, False))
            items.append({
                "proc_name": proc_low,
                "exe_path": exe_path,
                "display_name": format_app_name(proc_low),
                "volume": float(cached_vol),
                "muted": bool(cached_mute),
                "ctrls": self._session_ctrls.get(proc_low, []),
            })

        def _sort_key(item):
            proc = item["proc_name"]
            if proc == ms_low:
                tier = 0
            else:
                live = live_map.get(proc)
                if isinstance(live, dict):
                    is_playing = bool(live.get("is_playing", False))
                    peak = float(live.get("peak", 0.0))
                else:
                    is_playing = bool(live)
                    peak = 0.0
                if is_playing or peak > self.audio_threshold:
                    tier = 1
                elif proc in app_roles:
                    tier = 2
                else:
                    tier = 3
            return (tier, item["display_name"].lower())

        return sorted(items, key=_sort_key)

    def _apply_master_ui(self, dev_name: str, m_vol: float, m_mute: bool):
        short_name = dev_name if len(dev_name) <= 28 else dev_name[:26] + "…"
        if short_name != self._last_master_name:
            self.master_name_lbl.configure(text=short_name)
            self._last_master_name = short_name
        if abs(self.master_slider.get() - m_vol) > 0.005:
            self.master_slider.set(m_vol)
        m_pct = f"{int(round(m_vol * 100))}%"
        if self.master_pct_lbl.cget("text") != m_pct:
            self.master_pct_lbl.configure(text=m_pct)
        m_color = T.DANGER if m_mute else T.ACCENT
        if self.master_pct_lbl.cget("text_color") != m_color:
            self.master_pct_lbl.configure(text_color=m_color)
        self._style_mute_btn(self.master_mute_btn, m_mute)

    def refresh_sessions(self, use_cache_only: bool = False):
        # Update status header
        self._update_status_badge()

        # Master device: reuse cached handle/values only if default playback device hasn't changed
        self._last_device_check = time.monotonic()
        if use_cache_only and self._com_cache_initialized:
            cur_id = self._get_current_playback_id()
            if cur_id is not None and cur_id != self._master_dev_id:
                use_cache_only = False
                self._master_ctrl = None
                self._session_ctrls.clear()

        if use_cache_only and self._com_cache_initialized:
            if self._master_ctrl:
                try:
                    self._master_vol = float(self._master_ctrl.GetMasterVolumeLevelScalar())
                    self._master_mute = bool(self._master_ctrl.GetMute())
                except Exception:
                    self._master_ctrl = None
            self._apply_master_ui(self._master_dev_name, self._master_vol, self._master_mute)
        else:
            vol_iface, dev_name, dev_id = _get_master_endpoint()
            self._master_ctrl = vol_iface
            self._master_dev_name = dev_name
            self._master_dev_id = dev_id
            if vol_iface:
                try:
                    self._master_vol = float(vol_iface.GetMasterVolumeLevelScalar())
                    self._master_mute = bool(vol_iface.GetMute())
                except Exception:
                    pass
            self._apply_master_ui(self._master_dev_name, self._master_vol, self._master_mute)

        # Diff/update app rows in place with smart sorting
        with self.config_lock:
            curr_name = self.config_ref.get("current_profile", "Default")
            profile = self.config_ref.get("profiles", {}).get(curr_name, {})
            main_source = (profile.get("main_source", "") or "").lower()
            app_roles = dict(profile.get("app_roles", {}))
            pinned_vols = dict(self.config_ref.get("pinned_start_volumes", {}))
            hide_ignored = bool(self.config_ref.get("hide_ignored_in_flyout", False))
            hidden_procs = (
                list(self.config_ref.get("ignored_processes", []))
                if hide_ignored
                else None
            )

        live_map = self.get_live_fn() if self.get_live_fn else {}
        if use_cache_only and self._com_cache_initialized:
            sessions = self._build_sessions_from_live_cache(
                live_map=live_map,
                main_source=main_source,
                app_roles=app_roles,
                hidden_processes=hidden_procs,
            )
            # Refresh cached volume/mute values from already-held COM handles if present
            for item in sessions:
                ctrls = item["ctrls"]
                if ctrls:
                    try:
                        vol = float(ctrls[0].GetMasterVolume())
                        muted = bool(ctrls[0].GetMute())
                        item["volume"] = vol
                        item["muted"] = muted
                        self._session_vols[item["proc_name"]] = (vol, muted)
                    except Exception:
                        item["ctrls"] = []
                        self._session_ctrls.pop(item["proc_name"], None)
        else:
            sessions = _get_grouped_render_sessions(
                main_source=main_source,
                app_roles=app_roles,
                live_map=live_map,
                audio_threshold=self.audio_threshold,
                hidden_processes=hidden_procs,
            )
            self._session_ctrls = {item["proc_name"]: item["ctrls"] for item in sessions}
            self._session_vols = {item["proc_name"]: (item["volume"], item["muted"]) for item in sessions}
            self._session_exes = {item["proc_name"]: item.get("exe_path", "") for item in sessions}
            self._com_cache_initialized = True

        active_procs = {item["proc_name"] for item in sessions}
        self._active_procs = active_procs

        count_text = f"{len(sessions)} app" if len(sessions) == 1 else f"{len(sessions)} apps"
        if self.app_count_lbl.cget("text") != count_text:
            self.app_count_lbl.configure(text=count_text)

        # Hide (do not destroy) pooled rows for apps that exited so they can be reused instantly
        for proc_name, row_data in self._app_rows.items():
            if proc_name not in active_procs:
                try:
                    row_data["frame"].pack_forget()
                except Exception:
                    pass

        if not sessions:
            if self._empty_frame is None:
                self._empty_frame = ctk.CTkFrame(
                    self.apps_scroll,
                    fg_color=T.BG_SURFACE,
                    border_width=1,
                    border_color=T.BORDER_SUBTLE,
                    corner_radius=10,
                )
                self._empty_frame.pack(fill="x", padx=4, pady=12)
                ctk.CTkLabel(
                    self._empty_frame,
                    text="No active audio apps",
                    font=T.font(12, "bold"),
                    text_color=T.TEXT_SECONDARY,
                ).pack(pady=(16, 2))
                ctk.CTkLabel(
                    self._empty_frame,
                    text="Start playing audio in an app to control it here.",
                    font=T.font(10),
                    text_color=T.TEXT_MUTED,
                ).pack(pady=(0, 16))
            self._row_order = ["__master__"]
            self._packed_order = []
            self._selected_idx = 0
            self._update_selection_highlight()
            return
        elif self._empty_frame is not None:
            try:
                self._empty_frame.destroy()
            except Exception:
                pass
            self._empty_frame = None

        self._row_order = ["__master__"]
        new_proc_order = []

        for item in sessions:
            proc_name = item["proc_name"]
            self._row_order.append(proc_name)
            new_proc_order.append(proc_name)
            role_label = self._get_role_label(proc_name)
            r_meta = T.role_style(role_label)
            live_entry = live_map.get(proc_name)
            if isinstance(live_entry, dict):
                is_playing = bool(live_entry.get("is_playing", False))
                peak = float(live_entry.get("peak", 0.0))
            else:
                is_playing = bool(live_entry)
                peak = 0.0

            if proc_name in self._app_rows:
                row_data = self._app_rows[proc_name]
                row_data["ctrls"] = item["ctrls"]
                vol = item["volume"]
                muted = item["muted"]
                pin_val = pinned_vols.get(proc_name) if proc_name in pinned_vols else None

                if abs(row_data["vol"] - vol) > 0.005:
                    row_data["vol"] = vol
                    row_data["slider"].set(vol)
                pct_text = f"{int(round(vol * 100))}%"
                if row_data["pct_text"] != pct_text:
                    row_data["pct_text"] = pct_text
                    row_data["pct_lbl"].configure(text=pct_text)
                if row_data["muted"] != muted:
                    row_data["muted"] = muted
                    row_data["pct_lbl"].configure(
                        text_color=T.DANGER if muted else T.TEXT_PRIMARY
                    )
                    row_data["slider"].configure(
                        progress_color=T.STATUS_IGNORE if muted else T.ACCENT
                    )
                    self._style_mute_btn(row_data["mute_btn"], muted)
                if row_data["playing"] != is_playing:
                    row_data["playing"] = is_playing
                    row_data["live_dot"].configure(
                        text_color=T.STATUS_IDLE if is_playing else T.BORDER_STRONG
                    )
                if row_data["role_short"] != r_meta["short"]:
                    row_data["role_short"] = r_meta["short"]
                    row_data["role_lbl"].configure(
                        text=r_meta["short"],
                        text_color=r_meta["fg"],
                        cursor="arrow" if role_label == "Main Source" else "hand2",
                    )
                if row_data["pin_val"] != pin_val:
                    row_data["pin_val"] = pin_val
                    self._style_pin_btn(row_data["pin_btn"], pin_val is not None, pin_val)
                self._draw_peak_meter(row_data, peak)
                continue

            # Lightweight single-frame grid row (far fewer CTk canvases -> instant draw)
            row = ctk.CTkFrame(
                self.apps_scroll,
                fg_color=T.BG_SURFACE,
                border_width=0,
                corner_radius=10,
            )
            row.pack(fill="x", pady=3, padx=2)
            row.grid_columnconfigure(2, weight=1)

            live_dot = ctk.CTkLabel(
                row,
                text="●",
                font=T.font(8),
                text_color=T.STATUS_IDLE if is_playing else T.BORDER_STRONG,
                width=12,
            )
            live_dot.grid(row=0, column=0, padx=(10, 2), pady=(8, 2), sticky="w")

            app_icon = get_app_icon(proc_name, item.get("exe_path", ""), size=18)
            if app_icon is not None:
                ctk.CTkLabel(row, text="", image=app_icon, width=20).grid(
                    row=0, column=1, padx=(0, 6), pady=(8, 2), sticky="w"
                )

            name_text = item["display_name"]
            if len(name_text) > 16:
                name_text = name_text[:15] + "…"
            ctk.CTkLabel(
                row,
                text=name_text,
                font=T.font(12, "bold"),
                text_color=T.TEXT_PRIMARY,
                anchor="w",
            ).grid(row=0, column=2, pady=(8, 2), sticky="w")

            role_lbl = ctk.CTkLabel(
                row,
                text=r_meta["short"],
                font=T.font(8, "bold"),
                text_color=r_meta["fg"],
                cursor="arrow" if role_label == "Main Source" else "hand2",
            )
            role_lbl.grid(row=0, column=3, padx=(6, 4), pady=(8, 2), sticky="e")
            role_lbl.bind("<Button-1>", lambda e, p=proc_name: self._cycle_role(p))

            pin_val = pinned_vols.get(proc_name) if proc_name in pinned_vols else None
            pin_btn = ctk.CTkButton(
                row,
                text="",
                width=62,
                height=20,
                corner_radius=5,
                font=T.font(9, "bold"),
                command=lambda p=proc_name: self._toggle_pin(p),
            )
            pin_btn.grid(row=0, column=4, padx=(2, 6), pady=(8, 2), sticky="e")

            pct_text = f"{int(round(item['volume'] * 100))}%"
            pct_lbl = ctk.CTkLabel(
                row,
                text=pct_text,
                font=("Consolas", 11, "bold"),
                text_color=T.DANGER if item["muted"] else T.TEXT_PRIMARY,
                width=38,
                anchor="e",
            )
            pct_lbl.grid(row=0, column=5, padx=(0, 10), pady=(8, 2), sticky="e")

            mute_btn = ctk.CTkButton(
                row,
                text="",
                width=50,
                height=22,
                corner_radius=6,
                font=T.font(10, "bold"),
                command=lambda p=proc_name: self._toggle_app_mute(p),
            )
            mute_btn.grid(row=1, column=0, columnspan=2, rowspan=2, padx=(10, 8), pady=(2, 8), sticky="w")
            self._style_mute_btn(mute_btn, item["muted"])

            slider = ctk.CTkSlider(
                row,
                from_=0.0,
                to=1.0,
                number_of_steps=100,
                height=15,
                fg_color=T.BG_SUNKEN,
                progress_color=T.ACCENT if not item["muted"] else T.STATUS_IGNORE,
                button_color=T.TEXT_PRIMARY,
                button_hover_color=T.ACCENT,
                button_length=13,
                command=lambda val, p=proc_name: self._on_app_slider(p, val),
            )
            slider.set(item["volume"])
            slider.grid(row=1, column=2, columnspan=4, padx=(0, 10), pady=(2, 2), sticky="ew")

            meter_canvas = ctk.CTkCanvas(
                row,
                height=3,
                bg=T.METER_BG,
                highlightthickness=0,
                bd=0,
            )
            meter_canvas.grid(row=2, column=2, columnspan=4, padx=(4, 14), pady=(0, 7), sticky="ew")

            self._bind_wheel_zone(slider, proc_name)
            self._bind_wheel_zone(pct_lbl, proc_name)

            row_data = {
                "frame": row,
                "ctrls": item["ctrls"],
                "slider": slider,
                "meter_canvas": meter_canvas,
                "meter_bar_id": None,
                "peak": -1.0,
                "pct_lbl": pct_lbl,
                "mute_btn": mute_btn,
                "pin_btn": pin_btn,
                "live_dot": live_dot,
                "role_lbl": role_lbl,
                "muted": item["muted"],
                "vol": item["volume"],
                "pct_text": pct_text,
                "playing": is_playing,
                "role_short": r_meta["short"],
                "pin_val": pin_val,
            }
            self._app_rows[proc_name] = row_data
            meter_canvas.bind("<Configure>", lambda e, rd=row_data: self._draw_peak_meter(rd, max(0.0, rd.get("peak", 0.0)), force=True))
            self._style_pin_btn(pin_btn, pin_val is not None, pin_val)
            self._draw_peak_meter(row_data, peak, force=True)

        # Re-pack row frames if smart-sort order changed
        if new_proc_order != self._packed_order:
            for proc_name in new_proc_order:
                row_data = self._app_rows.get(proc_name)
                if row_data:
                    row_data["frame"].pack_forget()
            for proc_name in new_proc_order:
                row_data = self._app_rows.get(proc_name)
                if row_data:
                    row_data["frame"].pack(fill="x", pady=3, padx=2)
            self._packed_order = list(new_proc_order)

        if self._selected_idx >= len(self._row_order):
            self._selected_idx = 0
        self._update_selection_highlight()

    def _update_selection_highlight(self):
        selected_key = self._row_order[self._selected_idx] if self._row_order else None
        if selected_key == "__master__":
            if self.master_frame.cget("border_color") != T.ACCENT:
                self.master_frame.configure(border_width=1, border_color=T.ACCENT)
        else:
            if self.master_frame.cget("border_color") != T.BORDER_SUBTLE:
                self.master_frame.configure(border_width=1, border_color=T.BORDER_SUBTLE)
        for proc_name in self._active_procs:
            row = self._app_rows.get(proc_name)
            if not row:
                continue
            if proc_name == selected_key:
                if row["frame"].cget("border_width") != 1:
                    row["frame"].configure(border_width=1, border_color=T.ACCENT)
            else:
                if row["frame"].cget("border_width") != 0:
                    row["frame"].configure(border_width=0)

    def _move_selection(self, delta: int):
        if not self._row_order:
            return
        self._selected_idx = (self._selected_idx + delta) % len(self._row_order)
        self._update_selection_highlight()

    def _adjust_selected_volume(self, delta: float):
        if not self._row_order:
            return
        key = self._row_order[self._selected_idx]
        if key == "__master__":
            if not self._master_ctrl:
                return
            new_val = max(0.0, min(1.0, round(self.master_slider.get() + delta, 2)))
            self.master_slider.set(new_val)
            self._on_master_slider(new_val)
        else:
            row = self._app_rows.get(key)
            if not row:
                return
            new_val = max(0.0, min(1.0, round(row["slider"].get() + delta, 2)))
            row["slider"].set(new_val)
            self._on_app_slider(key, new_val)

    def _mute_selected(self):
        if not self._row_order:
            return
        key = self._row_order[self._selected_idx]
        if key == "__master__":
            self._toggle_master_mute()
        else:
            self._toggle_app_mute(key)

    def _pin_selected(self):
        if not self._row_order:
            return
        key = self._row_order[self._selected_idx]
        if key != "__master__":
            self._toggle_pin(key)

    def _cycle_selected_role(self):
        if not self._row_order:
            return
        key = self._row_order[self._selected_idx]
        if key != "__master__":
            self._cycle_role(key)

    def _cycle_role(self, proc_name: str):
        """Cycle role: duck -> pause -> ignore -> duck (skips main_source)."""
        cycle = ("duck", "pause", "ignore")
        with self.config_lock:
            curr_name = self.config_ref.get("current_profile", "Default")
            profile = self.config_ref.get("profiles", {}).get(curr_name, {})
            if proc_name == (profile.get("main_source", "") or "").lower():
                return
            app_roles = profile.setdefault("app_roles", {})
            old_role = app_roles.get(proc_name)
            if old_role in cycle:
                next_role = cycle[(cycle.index(old_role) + 1) % len(cycle)]
            else:
                next_role = "duck"
            app_roles[proc_name] = next_role

        self.save_config_fn()

        role_label = self._get_role_label(proc_name)
        r_meta = T.role_style(role_label)
        row = self._app_rows.get(proc_name)
        if row:
            row["role_short"] = r_meta["short"]
            row["role_lbl"].configure(
                text=r_meta["short"],
                text_color=r_meta["fg"],
                cursor="hand2",
            )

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

    def _style_mute_btn(self, btn, muted: bool):
        if muted:
            btn.configure(
                text="Muted",
                fg_color=T.DANGER_DIM,
                hover_color=T.DANGER,
                text_color=T.DANGER,
                border_width=1,
                border_color=T.DANGER,
            )
        else:
            btn.configure(
                text="Mute",
                fg_color=T.BG_ELEVATED,
                hover_color=T.BG_HOVER,
                text_color=T.TEXT_SECONDARY,
                border_width=1,
                border_color=T.BORDER_SUBTLE,
            )

    def _style_pin_btn(self, btn, is_pinned: bool, pinned_val=None):
        if is_pinned and pinned_val is not None:
            btn.configure(
                text=f"PIN {int(round(pinned_val * 100))}%",
                fg_color=T.ACCENT_DIM,
                hover_color="#1D4058",
                text_color=T.ACCENT,
                border_width=1,
                border_color=T.ACCENT,
            )
        else:
            btn.configure(
                text="Pin",
                fg_color=T.BG_ELEVATED,
                hover_color=T.BG_HOVER,
                text_color=T.TEXT_MUTED,
                border_width=1,
                border_color=T.BORDER_SUBTLE,
            )

    def _on_master_slider(self, val):
        val = max(0.0, min(1.0, float(val)))
        self._master_vol = val
        self.master_pct_lbl.configure(text=f"{int(round(val * 100))}%")
        ctrl = self._ensure_master_ctrl()
        if ctrl:
            try:
                ctrl.SetMasterVolumeLevelScalar(val, None)
            except Exception:
                ctrl = self._ensure_master_ctrl(force_refresh=True)
                if ctrl:
                    try:
                        ctrl.SetMasterVolumeLevelScalar(val, None)
                    except Exception:
                        pass

    def _toggle_master_mute(self):
        ctrl = self._ensure_master_ctrl()
        if not ctrl:
            return
        try:
            new_mute = not bool(ctrl.GetMute())
            ctrl.SetMute(int(new_mute), None)
        except Exception:
            ctrl = self._ensure_master_ctrl(force_refresh=True)
            if not ctrl:
                return
            try:
                new_mute = not bool(ctrl.GetMute())
                ctrl.SetMute(int(new_mute), None)
            except Exception:
                return
        self._master_mute = new_mute
        self._style_mute_btn(self.master_mute_btn, new_mute)
        self.master_pct_lbl.configure(
            text_color=T.DANGER if new_mute else T.ACCENT
        )

    def _bind_wheel_zone(self, widget, target_key: str):
        """Bind <MouseWheel> exclusively to a slider or percentage label zone."""
        handler = lambda e, k=target_key: self._on_zone_mousewheel(e, k)
        targets = [widget]
        inner_canvas = getattr(widget, "_canvas", None)
        if inner_canvas is not None:
            targets.append(inner_canvas)
        inner_label = getattr(widget, "_label", None)
        if inner_label is not None:
            targets.append(inner_label)
        for t in targets:
            try:
                t.bind("<MouseWheel>", handler)
            except Exception:
                pass

    def _on_zone_mousewheel(self, event, target_key: str):
        """Adjust volume on mouse-wheel scroll over slider/% label without scrolling the app list."""
        delta = getattr(event, "delta", 0)
        if not delta:
            return "break"
        fine = bool(getattr(event, "state", 0) & 0x0001)  # Shift held
        step = 0.01 if fine else self.SCROLL_STEP
        direction = 1 if delta > 0 else -1
        delta_vol = direction * step

        if target_key == "__master__":
            if not self._master_ctrl:
                return "break"
            new_val = max(0.0, min(1.0, round(self.master_slider.get() + delta_vol, 2)))
            self.master_slider.set(new_val)
            self._on_master_slider(new_val)
        else:
            row = self._app_rows.get(target_key)
            if not row:
                return "break"
            new_val = max(0.0, min(1.0, round(row["slider"].get() + delta_vol, 2)))
            row["slider"].set(new_val)
            self._on_app_slider(target_key, new_val)
        return "break"

    def _on_app_slider(self, proc_name: str, val):
        row = self._app_rows.get(proc_name)
        if not row:
            return
        val = max(0.0, min(1.0, float(val)))
        pct_text = f"{int(round(val * 100))}%"
        row["vol"] = val
        row["pct_text"] = pct_text
        row["pct_lbl"].configure(text=pct_text)
        self._session_vols[proc_name] = (val, row["muted"])
        ctrls = row.get("ctrls") or self._ensure_session_ctrls(proc_name)
        had_error = False
        for ctrl in ctrls:
            try:
                ctrl.SetMasterVolume(val, None)
            except Exception:
                had_error = True
        if had_error:
            fresh_ctrls = self._ensure_session_ctrls(proc_name, force_refresh=True)
            row["ctrls"] = fresh_ctrls
            for ctrl in fresh_ctrls:
                try:
                    ctrl.SetMasterVolume(val, None)
                except Exception:
                    pass
        if self.on_manual_main_adjust_fn:
            with self.config_lock:
                curr_name = self.config_ref.get("current_profile", "Default")
                main_source = (
                    self.config_ref.get("profiles", {})
                    .get(curr_name, {})
                    .get("main_source", "")
                    or ""
                ).lower()
            if proc_name == main_source:
                try:
                    self.on_manual_main_adjust_fn()
                except Exception:
                    pass

    def _toggle_app_mute(self, proc_name: str):
        row = self._app_rows.get(proc_name)
        if not row:
            return
        new_mute = not row["muted"]
        row["muted"] = new_mute
        self._session_vols[proc_name] = (row["vol"], new_mute)
        self._style_mute_btn(row["mute_btn"], new_mute)
        row["pct_lbl"].configure(text_color=T.DANGER if new_mute else T.TEXT_PRIMARY)
        row["slider"].configure(progress_color=T.STATUS_IGNORE if new_mute else T.ACCENT)
        ctrls = row.get("ctrls") or self._ensure_session_ctrls(proc_name)
        had_error = False
        for ctrl in ctrls:
            try:
                ctrl.SetMute(int(new_mute), None)
            except Exception:
                had_error = True
        if had_error:
            fresh_ctrls = self._ensure_session_ctrls(proc_name, force_refresh=True)
            row["ctrls"] = fresh_ctrls
            for ctrl in fresh_ctrls:
                try:
                    ctrl.SetMute(int(new_mute), None)
                except Exception:
                    pass

    def _toggle_pin(self, proc_name: str):
        row = self._app_rows.get(proc_name)
        if not row:
            return
        with self.config_lock:
            pinned_vols = self.config_ref.setdefault("pinned_start_volumes", {})
            if proc_name in pinned_vols:
                del pinned_vols[proc_name]
                row["pin_val"] = None
                is_pinned = False
                new_val = None
            else:
                current_val = round(float(row["slider"].get()), 2)
                pinned_vols[proc_name] = current_val
                row["pin_val"] = current_val
                is_pinned = True
                new_val = current_val
        self._style_pin_btn(row["pin_btn"], is_pinned, new_val)
        self.save_config_fn()
