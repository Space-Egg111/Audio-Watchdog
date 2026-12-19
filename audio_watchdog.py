import time
import collections
import asyncio
import threading
import json
import os
import sys
import ctypes
import winreg
from PIL import Image, ImageDraw
import pystray
import customtkinter as ctk
import comtypes
from pycaw.pycaw import AudioUtilities, IAudioMeterInformation, IAudioEndpointVolume
from pycaw.constants import AudioSessionState, EDataFlow, DEVICE_STATE
from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
from mixer_flyout import (
    QuickMixerFlyout,
    GlobalHotkeyManager,
    HOTKEY_SLOT_IDS,
    normalize_hotkey_string,
    parse_hotkey_string,
    start_global_hotkey_listener,
    disable_window_backdrop,
    get_app_icon,
    format_app_name,
)
import ui_theme as T

# Constants & Defaults
AUDIO_THRESHOLD = 0.01 

DEFAULT_IGNORED_PROCESSES = [
    "audiodg.exe", "system", "idle", 
    "rainmeter.exe", "wallpaper32.exe", "wallpaper64.exe",
    "razerappengine.exe", "razerwdl.exe", "razer_elevation_service.exe",
    "rzappmanager.exe", "rzbtlemanager.exe", "rzchromaconnectmanager.exe",
    "rzchromaconnectserver.exe", "rzchromastreamserver.exe", "rzdevicemanager.exe",
    "rzdevicemanagerex.exe", "rzdiagnosticservice.exe", "rzenginemon.exe",
    "rziotdevicemanager.exe", "rzsdkserver.exe", "rzsdkservice.exe",
    "rzsmartlightingdevicemanager.exe", "rzwdldevicemanager.exe",
    "obs64.exe"
]
IGNORED_PROCESSES = DEFAULT_IGNORED_PROCESSES

MANUAL_MAIN_GRACE_SECONDS = 1.5
_MANUAL_ADJUST_LOCK = threading.Lock()
last_manual_main_adjust_time = 0.0


def notify_manual_main_adjust():
    """Record a manual adjustment to main_source so the fade loop pauses briefly."""
    global last_manual_main_adjust_time
    with _MANUAL_ADJUST_LOCK:
        last_manual_main_adjust_time = time.monotonic()


def _get_last_manual_main_adjust_time() -> float:
    with _MANUAL_ADJUST_LOCK:
        return last_manual_main_adjust_time

SEEN_PROCESSES = set()
LIVE_SESSIONS_CACHE = {}
LIVE_CACHE_LOCK = threading.Lock()

CONFIG_LOCK = threading.RLock()
_SAVE_TIMER_LOCK = threading.Lock()

EVENT_LOG = collections.deque(maxlen=100)
EVENT_LOG_LOCK = threading.Lock()


def log_event(event_type: str, summary: str):
    """Append a discrete state-transition event to the in-memory ring buffer."""
    ts = time.strftime("%H:%M:%S")
    with EVENT_LOG_LOCK:
        EVENT_LOG.append((ts, event_type, summary))


def get_event_log_entries():
    """Return a newest-first snapshot of logged events."""
    with EVENT_LOG_LOCK:
        return list(reversed(EVENT_LOG))


def clear_event_log():
    with EVENT_LOG_LOCK:
        EVENT_LOG.clear()


# Runtime-only toggles (never written to app_roles in settings.json)
RUNTIME_STATE_LOCK = threading.Lock()
watchdog_paused: bool = False
mic_guard_enabled: bool = True
snoozed_processes: set[str] = set()
_active_pause_trigger_global: str = ""
_active_duck_trigger_global: str = ""

_HOTKEY_ERR_LOCK = threading.Lock()
_hotkey_errors: dict[str, str] = {}
hotkey_manager = None


def is_watchdog_paused() -> bool:
    with RUNTIME_STATE_LOCK:
        return watchdog_paused


def set_watchdog_paused(paused: bool, source: str = "ui") -> bool:
    global watchdog_paused
    with RUNTIME_STATE_LOCK:
        changed = (watchdog_paused != bool(paused))
        watchdog_paused = bool(paused)
        state = watchdog_paused
    if changed:
        if state:
            log_event("WATCHDOG_PAUSE", f"Automatic ducking/pausing paused ({source})")
            update_tray_status("Watchdog Paused")
        else:
            log_event("WATCHDOG_RESUME", f"Automatic ducking/pausing resumed ({source})")
            update_tray_status("Idle")
        rebuild_tray_menu()
        _notify_flyout_controls()
        _notify_settings_controls()
    return state


def toggle_watchdog_paused(source: str = "ui") -> bool:
    return set_watchdog_paused(not is_watchdog_paused(), source=source)


def is_mic_guard_enabled() -> bool:
    with RUNTIME_STATE_LOCK:
        return mic_guard_enabled


def toggle_mic_guard(source: str = "hotkey") -> bool:
    global mic_guard_enabled
    with RUNTIME_STATE_LOCK:
        mic_guard_enabled = not mic_guard_enabled
        state = mic_guard_enabled
    log_event(
        "MIC_GUARD",
        f"Mic guard {'enabled' if state else 'disabled'} ({source})",
    )
    _notify_settings_controls()
    return state


def get_snoozed_processes() -> set[str]:
    with RUNTIME_STATE_LOCK:
        return set(snoozed_processes)


def _set_active_triggers(pause_proc: str, duck_proc: str):
    global _active_pause_trigger_global, _active_duck_trigger_global
    with RUNTIME_STATE_LOCK:
        _active_pause_trigger_global = pause_proc or ""
        _active_duck_trigger_global = duck_proc or ""


def get_active_triggers() -> tuple[str, str]:
    with RUNTIME_STATE_LOCK:
        return _active_pause_trigger_global, _active_duck_trigger_global


def get_active_primary_trigger() -> str:
    pause_proc, duck_proc = get_active_triggers()
    snoozed = get_snoozed_processes()
    if pause_proc and pause_proc not in snoozed:
        return pause_proc
    if duck_proc and duck_proc not in snoozed:
        return duck_proc
    return ""


def get_snooze_state() -> tuple[str, set[str]]:
    pause_proc, duck_proc = get_active_triggers()
    with RUNTIME_STATE_LOCK:
        snoozed = set(snoozed_processes)
    active = ""
    if pause_proc and pause_proc not in snoozed:
        active = pause_proc
    elif duck_proc and duck_proc not in snoozed:
        active = duck_proc
    return active, snoozed


def snooze_or_clear_active_trigger(source: str = "ui") -> bool:
    """Snooze currently active trigger(s) for this session, or clear snoozes if none are active."""
    global snoozed_processes
    with RUNTIME_STATE_LOCK:
        targets = []
        if _active_pause_trigger_global and _active_pause_trigger_global not in snoozed_processes:
            targets.append(_active_pause_trigger_global)
        if _active_duck_trigger_global and _active_duck_trigger_global not in snoozed_processes:
            if _active_duck_trigger_global not in targets:
                targets.append(_active_duck_trigger_global)

        if targets:
            for proc in targets:
                snoozed_processes.add(proc)
            action = ("SNOOZE", f"Snoozed {', '.join(targets)} for this session ({source})")
        elif snoozed_processes:
            cleared = sorted(snoozed_processes)
            snoozed_processes.clear()
            action = ("UNSNOOZE", f"Cleared snooze for {', '.join(cleared)} ({source})")
        else:
            return False

    log_event(action[0], action[1])
    rebuild_tray_menu()
    _notify_flyout_controls()
    _notify_settings_controls()
    return True


def get_hotkey_errors() -> dict[str, str]:
    with _HOTKEY_ERR_LOCK:
        return dict(_hotkey_errors)


def _on_hotkey_status_change(errors: dict):
    global _hotkey_errors
    with _HOTKEY_ERR_LOCK:
        _hotkey_errors = dict(errors or {})
    for slot, msg in (errors or {}).items():
        log_event("HOTKEY_ERR", f"{slot}: {msg}")
    if ui_root is not None and settings_window is not None:
        def _refresh_hk():
            if settings_window is not None:
                try:
                    settings_window.refresh_hotkeys_tab()
                except Exception:
                    pass
        try:
            ui_root.after(0, _refresh_hk)
        except Exception:
            pass


def reload_global_hotkeys():
    if hotkey_manager is None:
        return
    with CONFIG_LOCK:
        hk = dict(CONFIG.get("hotkeys", DEFAULT_HOTKEYS))
    hotkey_manager.reload_hotkeys(hk)
    rebuild_tray_menu()


# Settings Management
_APP_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
SETTINGS_FILE = os.path.join(_APP_DIR, "settings.json")

DEFAULT_HOTKEYS = {
    "toggle_flyout": "Ctrl+Shift+Z",
    "toggle_watchdog_pause": "",
    "snooze_active_trigger": "",
    "toggle_mic_guard": "",
}

DEFAULT_PROFILE = {
    "main_source": "spotify.exe",
    "default_role": "duck",
    "grace_period": 1.0,
    "fade_speed": 0.5,
    "global_ducking_volume": 0.5,
    "individual_ducking": False,
    "app_roles": {"firefox.exe": "pause"},
    "app_duck_volumes": {},
    "saved_main_volume": 1.0
}

CONFIG = {
    "run_on_startup": False,
    "current_profile": "Default",
    "default_start_volume": 0.5,
    "pinned_start_volumes": {},
    "ignored_processes": list(DEFAULT_IGNORED_PROCESSES),
    "hide_ignored_in_flyout": False,
    "hotkeys": dict(DEFAULT_HOTKEYS),
    "profiles": {
        "Default": dict(DEFAULT_PROFILE)
    }
}


def _normalize_ignored_list(items) -> list[str]:
    seen = set()
    normalized = []
    for raw in items:
        name = str(raw).strip().lower()
        if name and name not in seen:
            seen.add(name)
            normalized.append(name)
    return normalized


def get_ignored_processes() -> set[str]:
    """Return the active ignored process names as a lowercase set under CONFIG_LOCK."""
    with CONFIG_LOCK:
        raw = CONFIG.get("ignored_processes")
        if not isinstance(raw, list):
            raw = DEFAULT_IGNORED_PROCESSES
        return {str(p).strip().lower() for p in raw if str(p).strip()}

def get_profile():
    with CONFIG_LOCK:
        curr = CONFIG.get("current_profile", "Default")
        if curr not in CONFIG.get("profiles", {}):
            CONFIG.setdefault("profiles", {})[curr] = dict(DEFAULT_PROFILE)
        return CONFIG["profiles"][curr]

def load_config():
    global CONFIG
    needs_seed_save = False
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    with CONFIG_LOCK:
                        if "profiles" not in data:
                            # Legacy Migration
                            CONFIG["run_on_startup"] = False
                            CONFIG["current_profile"] = "Default"
                            profile = dict(DEFAULT_PROFILE)
                            profile["global_ducking_volume"] = float(data.get("ducking_volume", 0.5))
                            profile["main_source"] = data.get("main_source", "spotify.exe").lower()
                            profile["default_role"] = data.get("default_role", "duck")
                            profile["app_roles"] = data.get("app_roles", {"firefox.exe": "pause"})
                            profile["saved_main_volume"] = float(data.get("saved_main_volume", 1.0))
                            CONFIG["profiles"] = {"Default": profile}
                            needs_seed_save = True
                        else:
                            CONFIG.update(data)
                        if not isinstance(CONFIG.get("ignored_processes"), list):
                            CONFIG["ignored_processes"] = list(DEFAULT_IGNORED_PROCESSES)
                        else:
                            CONFIG["ignored_processes"] = _normalize_ignored_list(CONFIG["ignored_processes"])
                        CONFIG["hide_ignored_in_flyout"] = bool(CONFIG.get("hide_ignored_in_flyout", False))
                        raw_hk = data.get("hotkeys")
                        merged_hk = dict(DEFAULT_HOTKEYS)
                        if isinstance(raw_hk, dict):
                            for k in DEFAULT_HOTKEYS:
                                if k in raw_hk and raw_hk[k] is not None:
                                    merged_hk[k] = str(raw_hk[k]).strip()
                                else:
                                    needs_seed_save = True
                        else:
                            needs_seed_save = True
                        CONFIG["hotkeys"] = merged_hk
                        get_profile()
        except Exception as e:
            print(f"Error loading config: {e}")
    else:
        needs_seed_save = True

    if needs_seed_save:
        save_config()

def save_config():
    tmp_path = SETTINGS_FILE + ".tmp"
    try:
        with CONFIG_LOCK:
            payload = json.dumps(CONFIG, indent=4)
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, SETTINGS_FILE)
        rebuild_tray_menu()
    except Exception as e:
        print(f"Error saving config: {e}")


def save_config_debounced():
    """Call this from the GUI instead of save_config() to get debounced saves."""
    _debounced_save()

def set_run_on_startup(enable):
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                executable_path = sys.executable if getattr(sys, 'frozen', False) else os.path.abspath(__file__)
                if not getattr(sys, 'frozen', False):
                    executable_path = f'"{sys.executable}" "{executable_path}"'
                else:
                    executable_path = f'"{executable_path}"'
                winreg.SetValueEx(key, "AudioWatchdog", 0, winreg.REG_SZ, executable_path)
            else:
                try:
                    winreg.DeleteValue(key, "AudioWatchdog")
                except FileNotFoundError:
                    pass
    except Exception as e:
        print(f"Failed to toggle startup: {e}")

# Settings GUI
class SettingsWindow(ctk.CTkToplevel):
    """Overhauled Obsidian Studio settings & live monitor window."""

    def __init__(self, master=None, start_hidden=False):
        super().__init__(master)
        self.title("Audio Watchdog")
        self.geometry("680x760")
        self.minsize(640, 640)
        self.resizable(False, False)
        self.configure(fg_color=T.BG_WINDOW)
        if start_hidden:
            self.withdraw()

        x = (self.winfo_screenwidth() // 2) - (680 // 2)
        y = (self.winfo_screenheight() // 2) - (760 // 2)
        self.geometry(f"680x760+{x}+{y}")
        disable_window_backdrop(self)

        self.stream_widgets = {}
        self.pinned_widgets = {}
        self._active_stream_procs = set()
        self._stream_pack_order = []
        self._refreshing = False
        self._active_tab = "Behavior"
        self._empty_live_frame = None
        self._empty_pinned_frame = None
        self._last_status_raw = None
        self._last_ignored_list = None
        self._last_ctrl_sig = None
        self._capturing_slot = None
        self._capture_bind_id = None
        self._hotkey_rows = {}
        self._hotkey_local_errors = {}
        self._visible = not start_hidden
        self._poll_status_job = None
        self._live_poll_job = None

        self._build_top_bar()
        self._build_profile_bar()
        self._build_tab_bar()

        # Tab content container
        self.content_area = ctk.CTkFrame(self, fg_color="transparent")
        self.content_area.pack(fill="both", expand=True, padx=20, pady=(8, 16))

        self.page_behavior = ctk.CTkScrollableFrame(
            self.content_area,
            fg_color="transparent",
            scrollbar_button_color=T.BG_HOVER,
            scrollbar_button_hover_color=T.BORDER_STRONG,
        )
        self.page_live = ctk.CTkFrame(self.content_area, fg_color="transparent")
        self.page_pinned = ctk.CTkFrame(self.content_area, fg_color="transparent")
        self.page_hotkeys = ctk.CTkScrollableFrame(
            self.content_area,
            fg_color="transparent",
            scrollbar_button_color=T.BG_HOVER,
            scrollbar_button_hover_color=T.BORDER_STRONG,
        )
        self.page_history = ctk.CTkFrame(self.content_area, fg_color="transparent")

        self.build_behavior_tab()
        self.build_live_tab()
        self.build_pinned_tab()
        self.build_hotkeys_tab()
        self.build_history_tab()
        self._switch_tab("Behavior")

        self.refresh_all()
        if not start_hidden:
            self._schedule_polls()

    def _schedule_polls(self):
        if not self._visible or not self.winfo_exists():
            return
        if self._poll_status_job is None:
            self._poll_status_job = self.after(600, self._poll_status)
        if self._live_poll_job is None:
            self._live_poll_job = self.after(900, self.refresh_live_streams)

    def _cancel_polls(self):
        if self._poll_status_job is not None:
            try:
                self.after_cancel(self._poll_status_job)
            except Exception:
                pass
            self._poll_status_job = None
        if self._live_poll_job is not None:
            try:
                self.after_cancel(self._live_poll_job)
            except Exception:
                pass
            self._live_poll_job = None

    def show(self):
        self._visible = True
        try:
            self.attributes("-alpha", 0.0)
        except Exception:
            pass
        self.deiconify()
        self.refresh_all()
        if self._active_tab == "Live Apps":
            self.refresh_live_streams(reschedule=False)
        self.update_idletasks()
        try:
            self.attributes("-alpha", 1.0)
        except Exception:
            pass
        self.lift()
        self.focus_force()
        self._schedule_polls()

    def hide(self):
        self._cancel_hotkey_capture()
        self._visible = False
        self._cancel_polls()
        flush_pending_save()
        self.withdraw()

    # ------------------------------------------------------------------
    # Chrome: Top Header, Profile Bar, Segmented Tab Switcher
    # ------------------------------------------------------------------
    def _build_top_bar(self):
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=20, pady=(18, 8))

        left = ctk.CTkFrame(bar, fg_color="transparent")
        left.pack(side="left")

        title_row = ctk.CTkFrame(left, fg_color="transparent")
        title_row.pack(anchor="w")

        ctk.CTkFrame(
            title_row,
            width=10,
            height=10,
            corner_radius=5,
            fg_color=T.ACCENT,
        ).pack(side="left", padx=(0, 9))

        ctk.CTkLabel(
            title_row,
            text="Audio Watchdog",
            font=T.font(20, "bold"),
            text_color=T.TEXT_PRIMARY,
        ).pack(side="left")

        ctk.CTkLabel(
            left,
            text="Automatic ducking, pausing & quick volume control",
            font=T.font(11),
            text_color=T.TEXT_MUTED,
        ).pack(anchor="w", padx=(19, 0))

        right = ctk.CTkFrame(bar, fg_color="transparent")
        right.pack(side="right", anchor="center")

        self.status_pill = ctk.CTkFrame(
            right,
            fg_color=T.STATUS_IDLE_BG,
            corner_radius=12,
            height=26,
        )
        self.status_pill.pack(side="left", padx=(0, 8))

        self.status_dot = ctk.CTkFrame(
            self.status_pill,
            width=7,
            height=7,
            corner_radius=4,
            fg_color=T.STATUS_IDLE,
        )
        self.status_dot.pack(side="left", padx=(10, 5), pady=9)

        self.status_lbl = ctk.CTkLabel(
            self.status_pill,
            text="Watching",
            font=T.font(11, "bold"),
            text_color=T.STATUS_IDLE,
        )
        self.status_lbl.pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            right,
            text="Quick Mixer",
            width=96,
            height=30,
            corner_radius=8,
            fg_color=T.BG_ELEVATED,
            hover_color=T.BG_HOVER,
            text_color=T.TEXT_PRIMARY,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            font=T.font(11, "bold"),
            command=toggle_mixer_flyout,
        ).pack(side="left")

    def _build_profile_bar(self):
        card = ctk.CTkFrame(
            self,
            fg_color=T.BG_SURFACE,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            corner_radius=11,
        )
        card.pack(fill="x", padx=20, pady=(4, 10))

        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", padx=14, pady=10)

        ctk.CTkLabel(
            inner,
            text="PROFILE",
            font=T.font(10, "bold"),
            text_color=T.TEXT_MUTED,
        ).pack(side="left", padx=(0, 10))

        self.prof_var = ctk.StringVar(value=CONFIG.get("current_profile", "Default"))
        self.prof_dropdown = ctk.CTkOptionMenu(
            inner,
            values=list(CONFIG["profiles"].keys()),
            variable=self.prof_var,
            width=190,
            height=30,
            corner_radius=7,
            fg_color=T.BG_ELEVATED,
            button_color=T.BG_HOVER,
            button_hover_color=T.BORDER_STRONG,
            dropdown_fg_color=T.BG_ELEVATED,
            dropdown_hover_color=T.BG_HOVER,
            dropdown_text_color=T.TEXT_PRIMARY,
            text_color=T.TEXT_PRIMARY,
            font=T.font(12, "bold"),
            command=self.on_profile_change,
        )
        self.prof_dropdown.pack(side="left")

        self.del_prof_btn = ctk.CTkButton(
            inner,
            text="Delete",
            width=72,
            height=30,
            corner_radius=7,
            fg_color=T.DANGER_DIM,
            hover_color=T.DANGER,
            text_color=T.DANGER,
            border_width=1,
            border_color=T.DANGER,
            font=T.font(11, "bold"),
            command=self.del_profile,
        )
        self.del_prof_btn.pack(side="right")

        ctk.CTkButton(
            inner,
            text="+ New Profile",
            width=102,
            height=30,
            corner_radius=7,
            fg_color=T.ACCENT,
            hover_color=T.ACCENT_HOVER,
            text_color=T.ACCENT_TEXT,
            font=T.font(11, "bold"),
            command=self.new_profile,
        ).pack(side="right", padx=(0, 8))

    def _build_tab_bar(self):
        self.tab_switcher = ctk.CTkSegmentedButton(
            self,
            values=["Behavior", "Live Apps", "Pinned Volumes", "Hotkeys", "History"],
            height=34,
            corner_radius=9,
            fg_color=T.BG_SURFACE,
            selected_color=T.BG_ELEVATED,
            selected_hover_color=T.BG_HOVER,
            unselected_color=T.BG_SURFACE,
            unselected_hover_color=T.BG_ELEVATED,
            text_color=T.TEXT_PRIMARY,
            font=T.font(12, "bold"),
            command=self._switch_tab,
        )
        self.tab_switcher.pack(fill="x", padx=20, pady=(0, 2))
        self.tab_switcher.set("Behavior")

    def _switch_tab(self, name):
        if name != "Hotkeys":
            self._cancel_hotkey_capture()
        self._active_tab = name
        self.page_behavior.pack_forget()
        self.page_live.pack_forget()
        self.page_pinned.pack_forget()
        self.page_hotkeys.pack_forget()
        self.page_history.pack_forget()
        if name == "Behavior":
            self.page_behavior.pack(fill="both", expand=True)
        elif name == "Live Apps":
            self.page_live.pack(fill="both", expand=True)
        elif name == "Pinned Volumes":
            self.refresh_pinned_tab()
            self.page_pinned.pack(fill="both", expand=True)
        elif name == "Hotkeys":
            self.refresh_hotkeys_tab()
            self.page_hotkeys.pack(fill="both", expand=True)
        else:
            self.refresh_history_tab()
            self.page_history.pack(fill="both", expand=True)

    # ------------------------------------------------------------------
    # Profile Actions
    # ------------------------------------------------------------------
    def _update_del_btn_state(self):
        is_default = self.prof_var.get() == "Default"
        if is_default:
            self.del_prof_btn.configure(
                state="disabled",
                fg_color=T.BG_ELEVATED,
                text_color=T.TEXT_MUTED,
                border_color=T.BORDER_SUBTLE,
            )
        else:
            self.del_prof_btn.configure(
                state="normal",
                fg_color=T.DANGER_DIM,
                text_color=T.DANGER,
                border_color=T.DANGER,
            )

    def new_profile(self):
        dialog = ctk.CTkInputDialog(
            text="Enter a name for the new profile:",
            title="New Profile",
        )
        name = dialog.get_input()
        if name:
            name = name.strip()
        if not name:
            return
        with CONFIG_LOCK:
            if name in CONFIG["profiles"]:
                return
            CONFIG["profiles"][name] = dict(DEFAULT_PROFILE)
            CONFIG["current_profile"] = name
            profiles = list(CONFIG["profiles"].keys())
        save_config()
        self.prof_dropdown.configure(values=profiles)
        self.prof_var.set(name)
        self.refresh_all()

    def del_profile(self):
        name = self.prof_var.get()
        if name == "Default":
            return
        with CONFIG_LOCK:
            if name not in CONFIG["profiles"]:
                return
            del CONFIG["profiles"][name]
            CONFIG["current_profile"] = "Default"
            profiles = list(CONFIG["profiles"].keys())
        save_config()
        self.prof_dropdown.configure(values=profiles)
        self.prof_var.set("Default")
        self.refresh_all()

    def on_profile_change(self, name):
        with CONFIG_LOCK:
            CONFIG["current_profile"] = name
        save_config_debounced()
        self.refresh_all()

    # ------------------------------------------------------------------
    # Helper Builders
    # ------------------------------------------------------------------
    def _make_card(self, parent, title: str, subtitle: str = ""):
        card = ctk.CTkFrame(
            parent,
            fg_color=T.BG_SURFACE,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            corner_radius=11,
        )
        card.pack(fill="x", pady=(0, 10), padx=2)
        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.pack(fill="x", padx=16, pady=(12, 6))
        ctk.CTkLabel(
            hdr,
            text=title.upper(),
            font=T.font(10, "bold"),
            text_color=T.TEXT_MUTED,
            anchor="w",
        ).pack(anchor="w")
        if subtitle:
            ctk.CTkLabel(
                hdr,
                text=subtitle,
                font=T.font(11),
                text_color=T.TEXT_SECONDARY,
                anchor="w",
            ).pack(anchor="w", pady=(1, 0))
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=16, pady=(0, 14))
        return body

    def _make_slider_row(self, parent, label: str, hint: str, from_, to, command, steps=None):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=(8, 4))

        top = ctk.CTkFrame(row, fg_color="transparent")
        top.pack(fill="x", pady=(0, 4))

        lbl_col = ctk.CTkFrame(top, fg_color="transparent")
        lbl_col.pack(side="left", fill="x", expand=True)

        ctk.CTkLabel(
            lbl_col,
            text=label,
            font=T.font(12, "bold"),
            text_color=T.TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")
        if hint:
            ctk.CTkLabel(
                lbl_col,
                text=hint,
                font=T.font(10),
                text_color=T.TEXT_MUTED,
                anchor="w",
            ).pack(anchor="w")

        pill = ctk.CTkFrame(
            top,
            fg_color=T.ACCENT_DIM,
            corner_radius=7,
            height=24,
        )
        pill.pack(side="right", anchor="center")
        val_lbl = ctk.CTkLabel(
            pill,
            text="--",
            font=("Consolas", 11, "bold"),
            text_color=T.ACCENT,
            width=58,
        )
        val_lbl.pack(padx=6, pady=2)

        slider_kwargs = dict(
            from_=from_,
            to=to,
            height=16,
            fg_color=T.BG_SUNKEN,
            progress_color=T.ACCENT,
            button_color=T.TEXT_PRIMARY,
            button_hover_color=T.ACCENT,
            button_length=14,
            command=command,
        )
        if steps is not None:
            slider_kwargs["number_of_steps"] = steps
        slider = ctk.CTkSlider(row, **slider_kwargs)
        slider.pack(fill="x", pady=(2, 2))
        return slider, val_lbl

    # ------------------------------------------------------------------
    # Tab 1: Behavior
    # ------------------------------------------------------------------
    def build_behavior_tab(self):
        # Quick Runtime Controls (reachable without hotkeys)
        qc_body = self._make_card(
            self.page_behavior,
            "Quick Controls",
            "Pause automation or snooze the active trigger for this session only.",
        )
        qc_row = ctk.CTkFrame(qc_body, fg_color="transparent")
        qc_row.pack(fill="x", pady=(2, 2))

        self.settings_pause_btn = ctk.CTkButton(
            qc_row,
            text="Pause Watchdog",
            height=32,
            corner_radius=8,
            fg_color=T.BG_ELEVATED,
            hover_color=T.BG_HOVER,
            text_color=T.TEXT_PRIMARY,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            font=T.font(11, "bold"),
            command=lambda: self._on_click_pause_watchdog(),
        )
        self.settings_pause_btn.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.settings_snooze_btn = ctk.CTkButton(
            qc_row,
            text="Snooze Active Trigger",
            height=32,
            corner_radius=8,
            fg_color=T.BG_ELEVATED,
            hover_color=T.BG_HOVER,
            text_color=T.TEXT_MUTED,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            font=T.font(11, "bold"),
            command=lambda: self._on_click_snooze(),
        )
        self.settings_snooze_btn.pack(side="left", fill="x", expand=True, padx=(6, 0))

        self.settings_qc_status = ctk.CTkLabel(
            qc_body,
            text="",
            font=T.font(10),
            text_color=T.TEXT_MUTED,
            anchor="w",
        )
        self.settings_qc_status.pack(fill="x", pady=(6, 0))

        # Card 1: Audio Source & Default Role
        src_body = self._make_card(
            self.page_behavior,
            "Target & Classification",
            "Choose the app being ducked/paused and how unlisted apps behave.",
        )

        row_src = ctk.CTkFrame(src_body, fg_color="transparent")
        row_src.pack(fill="x", pady=(2, 10))
        ctk.CTkLabel(
            row_src,
            text="Main Source Process",
            font=T.font(12, "bold"),
            text_color=T.TEXT_PRIMARY,
            width=180,
            anchor="w",
        ).pack(side="left")
        self.ms_entry = ctk.CTkEntry(
            row_src,
            height=32,
            corner_radius=7,
            fg_color=T.BG_SUNKEN,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            text_color=T.TEXT_PRIMARY,
            placeholder_text="e.g. spotify.exe",
            font=T.font(12),
        )
        self.ms_entry.pack(side="left", fill="x", expand=True)
        self.ms_entry.bind("<KeyRelease>", lambda e: self.save_general_settings())

        row_dr = ctk.CTkFrame(src_body, fg_color="transparent")
        row_dr.pack(fill="x", pady=(2, 2))
        ctk.CTkLabel(
            row_dr,
            text="Unclassified Apps",
            font=T.font(12, "bold"),
            text_color=T.TEXT_PRIMARY,
            width=180,
            anchor="w",
        ).pack(side="left")
        self.dr_var = ctk.StringVar(value="Duck Trigger")
        self.dr_seg = ctk.CTkSegmentedButton(
            row_dr,
            values=["Duck Trigger", "Ignore"],
            variable=self.dr_var,
            height=30,
            corner_radius=7,
            fg_color=T.BG_SUNKEN,
            selected_color=T.ACCENT,
            selected_hover_color=T.ACCENT_HOVER,
            unselected_color=T.BG_SUNKEN,
            unselected_hover_color=T.BG_ELEVATED,
            text_color=T.TEXT_PRIMARY,
            font=T.font(11, "bold"),
            command=self.save_general_settings,
        )
        self.dr_seg.pack(side="left", fill="x", expand=True)

        # Card 2: Ducking & Transitions
        duck_body = self._make_card(
            self.page_behavior,
            "Ducking & Transitions",
            "Fine-tune how deeply and smoothly your main audio fades.",
        )

        self.volume_slider, self.volume_val_lbl = self._make_slider_row(
            duck_body,
            "Global Ducking Level",
            "Target percentage of your normal listening volume while ducking.",
            0.0,
            1.0,
            self.update_volume_label,
        )
        self.gp_slider, self.gp_val_lbl = self._make_slider_row(
            duck_body,
            "Grace Period",
            "Wait time after trigger audio stops before restoring or resuming.",
            0.0,
            10.0,
            self.update_gp_label,
            steps=100,
        )
        self.fs_slider, self.fs_val_lbl = self._make_slider_row(
            duck_body,
            "Fade Speed",
            "How quickly volume ramps down and back up.",
            0.0,
            1.0,
            self.update_fs_label,
        )

        div = ctk.CTkFrame(duck_body, height=1, fg_color=T.BORDER_SUBTLE)
        div.pack(fill="x", pady=(10, 10))

        self.ind_duck_var = ctk.BooleanVar()
        sw_row = ctk.CTkFrame(duck_body, fg_color="transparent")
        sw_row.pack(fill="x")
        lbl_col = ctk.CTkFrame(sw_row, fg_color="transparent")
        lbl_col.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            lbl_col,
            text="Individual App Ducking Levels",
            font=T.font(12, "bold"),
            text_color=T.TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            lbl_col,
            text="Override the global level per app in the Live Apps tab.",
            font=T.font(10),
            text_color=T.TEXT_MUTED,
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkSwitch(
            sw_row,
            text="",
            width=44,
            progress_color=T.ACCENT,
            fg_color=T.BG_SUNKEN,
            button_color=T.TEXT_PRIMARY,
            button_hover_color=T.ACCENT,
            variable=self.ind_duck_var,
            command=self.save_general_settings,
        ).pack(side="right")

        # Card 3: System & Auto-Cap
        sys_body = self._make_card(
            self.page_behavior,
            "System & Auto-Cap",
            "Startup behavior and default volume cap for newly detected apps.",
        )

        self.startup_var = ctk.BooleanVar()
        st_row = ctk.CTkFrame(sys_body, fg_color="transparent")
        st_row.pack(fill="x", pady=(2, 8))
        st_lbl_col = ctk.CTkFrame(st_row, fg_color="transparent")
        st_lbl_col.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            st_lbl_col,
            text="Run on Windows Startup",
            font=T.font(12, "bold"),
            text_color=T.TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            st_lbl_col,
            text="Launch quietly into the system tray when you sign in.",
            font=T.font(10),
            text_color=T.TEXT_MUTED,
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkSwitch(
            st_row,
            text="",
            width=44,
            progress_color=T.ACCENT,
            fg_color=T.BG_SUNKEN,
            button_color=T.TEXT_PRIMARY,
            button_hover_color=T.ACCENT,
            variable=self.startup_var,
            command=self.save_startup_setting,
        ).pack(side="right")

        self.cap_slider, self.cap_val_lbl = self._make_slider_row(
            sys_body,
            "Default New App Start Cap",
            "Caps loud newly launched apps (never affects your Main Source).",
            0.0,
            1.0,
            self.update_cap_label,
            steps=100,
        )

        # Card 4: Ignored Processes
        ign_body = self._make_card(
            self.page_behavior,
            "Ignored Processes",
            "Processes skipped by auto-capping and default trigger rules (editable in settings.json).",
        )

        self.hide_ignored_var = ctk.BooleanVar()
        hi_row = ctk.CTkFrame(ign_body, fg_color="transparent")
        hi_row.pack(fill="x", pady=(2, 10))
        hi_lbl_col = ctk.CTkFrame(hi_row, fg_color="transparent")
        hi_lbl_col.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            hi_lbl_col,
            text="Hide ignored apps in Quick Mixer",
            font=T.font(12, "bold"),
            text_color=T.TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            hi_lbl_col,
            text="Always keeps audiodg.exe, system, and idle hidden.",
            font=T.font(10),
            text_color=T.TEXT_MUTED,
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkSwitch(
            hi_row,
            text="",
            width=44,
            progress_color=T.ACCENT,
            fg_color=T.BG_SUNKEN,
            button_color=T.TEXT_PRIMARY,
            button_hover_color=T.ACCENT,
            variable=self.hide_ignored_var,
            command=self._on_toggle_hide_ignored,
        ).pack(side="right")

        add_row = ctk.CTkFrame(ign_body, fg_color="transparent")
        add_row.pack(fill="x", pady=(0, 8))
        self.ign_entry = ctk.CTkEntry(
            add_row,
            height=30,
            corner_radius=7,
            fg_color=T.BG_SUNKEN,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            text_color=T.TEXT_PRIMARY,
            placeholder_text="e.g. obs64.exe",
            font=T.font(11),
        )
        self.ign_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.ign_entry.bind("<Return>", lambda e: self._add_ignored_process())
        ctk.CTkButton(
            add_row,
            text="Add",
            width=64,
            height=30,
            corner_radius=7,
            fg_color=T.ACCENT,
            hover_color=T.ACCENT_HOVER,
            text_color=T.ACCENT_TEXT,
            font=T.font(11, "bold"),
            command=self._add_ignored_process,
        ).pack(side="right")

        self.ign_list_frame = ctk.CTkFrame(ign_body, fg_color=T.BG_SUNKEN, corner_radius=8)
        self.ign_list_frame.pack(fill="x", pady=(2, 2))

    def _on_toggle_hide_ignored(self):
        if self._refreshing:
            return
        with CONFIG_LOCK:
            CONFIG["hide_ignored_in_flyout"] = bool(self.hide_ignored_var.get())
        save_config_debounced()
        _notify_flyout_refresh()

    def _add_ignored_process(self):
        raw = self.ign_entry.get().strip().lower()
        if not raw:
            return
        changed = False
        with CONFIG_LOCK:
            current = _normalize_ignored_list(CONFIG.get("ignored_processes", DEFAULT_IGNORED_PROCESSES))
            if raw not in current:
                current.append(raw)
                CONFIG["ignored_processes"] = current
                changed = True
        self.ign_entry.delete(0, "end")
        if changed:
            save_config_debounced()
            self._rebuild_ignored_list_ui()
            self.refresh_dropdown_states()
            _notify_flyout_refresh()

    def _remove_ignored_process(self, proc_name: str):
        target = proc_name.strip().lower()
        changed = False
        with CONFIG_LOCK:
            current = _normalize_ignored_list(CONFIG.get("ignored_processes", DEFAULT_IGNORED_PROCESSES))
            if target in current:
                current.remove(target)
                CONFIG["ignored_processes"] = current
                changed = True
        if changed:
            save_config_debounced()
            self._rebuild_ignored_list_ui()
            self.refresh_dropdown_states()
            _notify_flyout_refresh()

    def _rebuild_ignored_list_ui(self):
        if not hasattr(self, "ign_list_frame"):
            return
        with CONFIG_LOCK:
            items = list(CONFIG.get("ignored_processes", DEFAULT_IGNORED_PROCESSES))
        if items == self._last_ignored_list:
            return
        self._last_ignored_list = list(items)
        for child in self.ign_list_frame.winfo_children():
            child.destroy()
        if not items:
            ctk.CTkLabel(
                self.ign_list_frame,
                text="No ignored processes configured.",
                font=T.font(10),
                text_color=T.TEXT_MUTED,
            ).pack(pady=10)
            return
        for proc in items:
            r = ctk.CTkFrame(self.ign_list_frame, fg_color="transparent")
            r.pack(fill="x", padx=10, pady=2)
            ctk.CTkLabel(
                r,
                text=proc,
                font=("Consolas", 11),
                text_color=T.TEXT_SECONDARY,
                anchor="w",
            ).pack(side="left", fill="x", expand=True)
            ctk.CTkButton(
                r,
                text="Remove",
                width=60,
                height=22,
                corner_radius=5,
                fg_color=T.BG_ELEVATED,
                hover_color=T.DANGER_DIM,
                text_color=T.TEXT_MUTED,
                font=T.font(10, "bold"),
                command=lambda p=proc: self._remove_ignored_process(p),
            ).pack(side="right")

    # ------------------------------------------------------------------
    # Tab 2: Live Apps
    # ------------------------------------------------------------------
    def build_live_tab(self):
        info_bar = ctk.CTkFrame(self.page_live, fg_color="transparent")
        info_bar.pack(fill="x", padx=4, pady=(2, 6))

        ctk.CTkLabel(
            info_bar,
            text="ACTIVE AUDIO STREAMS",
            font=T.font(10, "bold"),
            text_color=T.TEXT_MUTED,
        ).pack(side="left")

        self.live_count_lbl = ctk.CTkLabel(
            info_bar,
            text="0 detected",
            font=T.font(10),
            text_color=T.TEXT_SECONDARY,
        )
        self.live_count_lbl.pack(side="right")

        self.scrollable_frame = ctk.CTkScrollableFrame(
            self.page_live,
            fg_color="transparent",
            scrollbar_button_color=T.BG_HOVER,
            scrollbar_button_hover_color=T.BORDER_STRONG,
        )
        self.scrollable_frame.pack(fill="both", expand=True)

    # ------------------------------------------------------------------
    # Tab 3: Pinned Volumes
    # ------------------------------------------------------------------
    def build_pinned_tab(self):
        info_bar = ctk.CTkFrame(self.page_pinned, fg_color="transparent")
        info_bar.pack(fill="x", padx=4, pady=(2, 6))

        ctk.CTkLabel(
            info_bar,
            text="PINNED START VOLUMES",
            font=T.font(10, "bold"),
            text_color=T.TEXT_MUTED,
        ).pack(side="left")

        self.pinned_count_lbl = ctk.CTkLabel(
            info_bar,
            text="0 pinned",
            font=T.font(10),
            text_color=T.TEXT_SECONDARY,
        )
        self.pinned_count_lbl.pack(side="right")

        self.pinned_scroll = ctk.CTkScrollableFrame(
            self.page_pinned,
            fg_color="transparent",
            scrollbar_button_color=T.BG_HOVER,
            scrollbar_button_hover_color=T.BORDER_STRONG,
        )
        self.pinned_scroll.pack(fill="both", expand=True)

    def refresh_pinned_tab(self):
        pinned = CONFIG.get("pinned_start_volumes", {})
        self.pinned_count_lbl.configure(
            text=f"{len(pinned)} pinned"
        )

        # Clear removed entries
        for proc in list(self.pinned_widgets.keys()):
            if proc not in pinned:
                try:
                    self.pinned_widgets[proc]["frame"].destroy()
                except Exception:
                    pass
                del self.pinned_widgets[proc]

        if not pinned:
            if self._empty_pinned_frame is None:
                self._empty_pinned_frame = ctk.CTkFrame(
                    self.pinned_scroll,
                    fg_color=T.BG_SURFACE,
                    border_width=1,
                    border_color=T.BORDER_SUBTLE,
                    corner_radius=11,
                )
                self._empty_pinned_frame.pack(fill="x", padx=2, pady=12)
                ctk.CTkLabel(
                    self._empty_pinned_frame,
                    text="No pinned apps yet",
                    font=T.font(13, "bold"),
                    text_color=T.TEXT_SECONDARY,
                ).pack(pady=(22, 4))
                ctk.CTkLabel(
                    self._empty_pinned_frame,
                    text="Open Quick Mixer (Ctrl+Shift+Z) and click Pin on any app\nto remember its launch volume every time it starts.",
                    font=T.font(11),
                    text_color=T.TEXT_MUTED,
                    justify="center",
                ).pack(pady=(0, 22))
            return
        elif self._empty_pinned_frame is not None:
            try:
                self._empty_pinned_frame.destroy()
            except Exception:
                pass
            self._empty_pinned_frame = None

        for proc_name, vol in sorted(pinned.items()):
            if proc_name in self.pinned_widgets:
                w = self.pinned_widgets[proc_name]
                w["slider"].set(float(vol))
                w["val_lbl"].configure(text=f"{int(round(float(vol) * 100))}%")
                continue

            row = ctk.CTkFrame(
                self.pinned_scroll,
                fg_color=T.BG_SURFACE,
                border_width=1,
                border_color=T.BORDER_SUBTLE,
                corner_radius=10,
            )
            row.pack(fill="x", pady=3, padx=2)

            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x", padx=12, pady=(10, 4))

            ctk.CTkLabel(
                top,
                text=format_app_name(proc_name),
                font=T.font(12, "bold"),
                text_color=T.TEXT_PRIMARY,
                anchor="w",
            ).pack(side="left")

            ctk.CTkLabel(
                top,
                text=proc_name,
                font=T.font(10),
                text_color=T.TEXT_MUTED,
                anchor="w",
            ).pack(side="left", padx=(8, 0))

            ctk.CTkButton(
                top,
                text="Remove",
                width=66,
                height=24,
                corner_radius=6,
                fg_color=T.DANGER_DIM,
                hover_color=T.DANGER,
                text_color=T.DANGER,
                border_width=1,
                border_color=T.DANGER,
                font=T.font(10, "bold"),
                command=lambda p=proc_name: self._remove_pin(p),
            ).pack(side="right")

            bottom = ctk.CTkFrame(row, fg_color="transparent")
            bottom.pack(fill="x", padx=12, pady=(0, 10))

            val_lbl = ctk.CTkLabel(
                bottom,
                text=f"{int(round(float(vol) * 100))}%",
                font=("Consolas", 11, "bold"),
                text_color=T.ACCENT,
                width=42,
                anchor="w",
            )
            val_lbl.pack(side="left")

            def _on_pin_slide(v, p=proc_name, lbl=val_lbl):
                v = max(0.0, min(1.0, float(v)))
                lbl.configure(text=f"{int(round(v * 100))}%")
                with CONFIG_LOCK:
                    CONFIG.setdefault("pinned_start_volumes", {})[p] = round(v, 2)
                save_config_debounced()

            slider = ctk.CTkSlider(
                bottom,
                from_=0.0,
                to=1.0,
                number_of_steps=100,
                height=15,
                fg_color=T.BG_SUNKEN,
                progress_color=T.ACCENT,
                button_color=T.TEXT_PRIMARY,
                button_hover_color=T.ACCENT,
                button_length=13,
                command=_on_pin_slide,
            )
            slider.set(float(vol))
            slider.pack(side="left", fill="x", expand=True, padx=(4, 0))

            self.pinned_widgets[proc_name] = {
                "frame": row,
                "slider": slider,
                "val_lbl": val_lbl,
            }

    def _remove_pin(self, proc_name):
        with CONFIG_LOCK:
            pinned = CONFIG.get("pinned_start_volumes", {})
            removed = proc_name in pinned
            if removed:
                del pinned[proc_name]
        if removed:
            save_config_debounced()
            self.refresh_pinned_tab()

    # ------------------------------------------------------------------
    # Runtime Quick Controls Actions
    # ------------------------------------------------------------------
    def _on_click_pause_watchdog(self):
        toggle_watchdog_paused(source="settings")
        self.update_control_buttons(force=True)

    def _on_click_snooze(self):
        snooze_or_clear_active_trigger(source="settings")
        self.update_control_buttons(force=True)

    def update_control_buttons(self, force: bool = False):
        if not hasattr(self, "settings_pause_btn") or not hasattr(self, "settings_snooze_btn"):
            return
        paused = is_watchdog_paused()
        active_trigger, snoozed = get_snooze_state()
        mg_enabled = is_mic_guard_enabled()
        sig = (paused, active_trigger, tuple(sorted(snoozed)), mg_enabled)
        if not force and sig == self._last_ctrl_sig:
            return
        self._last_ctrl_sig = sig

        if paused:
            self.settings_pause_btn.configure(
                text="Resume Watchdog",
                fg_color=T.STATUS_DUCK_BG,
                hover_color="#3D2D12",
                text_color=T.STATUS_DUCK,
                border_color=T.STATUS_DUCK,
            )
        else:
            self.settings_pause_btn.configure(
                text="Pause Watchdog",
                fg_color=T.BG_ELEVATED,
                hover_color=T.BG_HOVER,
                text_color=T.TEXT_PRIMARY,
                border_color=T.BORDER_SUBTLE,
            )

        if active_trigger:
            self.settings_snooze_btn.configure(
                text=f"Snooze {format_app_name(active_trigger)}",
                fg_color=T.ACCENT_DIM,
                hover_color="#1D4058",
                text_color=T.ACCENT,
                border_color=T.ACCENT,
            )
        elif snoozed:
            cnt = len(snoozed)
            self.settings_snooze_btn.configure(
                text=f"Clear Snooze ({cnt})",
                fg_color=T.STATUS_DUCK_BG,
                hover_color="#3D2D12",
                text_color=T.STATUS_DUCK,
                border_color=T.STATUS_DUCK,
            )
        else:
            self.settings_snooze_btn.configure(
                text="Snooze Active Trigger",
                fg_color=T.BG_ELEVATED,
                hover_color=T.BG_HOVER,
                text_color=T.TEXT_MUTED,
                border_color=T.BORDER_SUBTLE,
            )

        notes = []
        if paused:
            notes.append("Automation paused")
        if snoozed:
            notes.append(f"Snoozed this session: {', '.join(sorted(snoozed))}")
        if not mg_enabled:
            notes.append("Mic Guard disabled")
        self.settings_qc_status.configure(text="  ·  ".join(notes))

    # ------------------------------------------------------------------
    # Tab 4: Hotkeys
    # ------------------------------------------------------------------
    _HOTKEY_META = [
        (
            "toggle_flyout",
            "Open Quick Mixer",
            "Toggle the floating Quick Mixer flyout above the system tray.",
        ),
        (
            "toggle_watchdog_pause",
            "Pause / Resume Watchdog",
            "Temporarily pause automatic ducking, pausing, and auto-capping.",
        ),
        (
            "snooze_active_trigger",
            "Snooze Active Trigger",
            "Ignore the active duck/pause trigger for this session without editing rules.",
        ),
        (
            "toggle_mic_guard",
            "Toggle Mic Guard",
            "Turn automatic microphone volume lock (100%) on or off.",
        ),
    ]

    def build_hotkeys_tab(self):
        body = self._make_card(
            self.page_hotkeys,
            "Global Hotkeys",
            "Click Set and press a modifier + key combination (Esc cancels). Changes apply immediately.",
        )

        self._hotkey_rows = {}
        for idx, (slot, label, desc) in enumerate(self._HOTKEY_META):
            if idx > 0:
                ctk.CTkFrame(body, height=1, fg_color=T.BORDER_SUBTLE).pack(fill="x", pady=8)

            row = ctk.CTkFrame(body, fg_color="transparent")
            row.pack(fill="x", pady=(2, 2))

            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x")

            text_col = ctk.CTkFrame(top, fg_color="transparent")
            text_col.pack(side="left", fill="x", expand=True, padx=(0, 10))

            ctk.CTkLabel(
                text_col,
                text=label,
                font=T.font(12, "bold"),
                text_color=T.TEXT_PRIMARY,
                anchor="w",
            ).pack(anchor="w")
            ctk.CTkLabel(
                text_col,
                text=desc,
                font=T.font(10),
                text_color=T.TEXT_MUTED,
                anchor="w",
            ).pack(anchor="w", pady=(1, 0))

            ctrl_col = ctk.CTkFrame(top, fg_color="transparent")
            ctrl_col.pack(side="right", anchor="center")

            badge = ctk.CTkLabel(
                ctrl_col,
                text="None",
                width=128,
                height=30,
                corner_radius=7,
                fg_color=T.BG_SUNKEN,
                text_color=T.TEXT_SECONDARY,
                font=("Consolas", 11, "bold"),
            )
            badge.pack(side="left", padx=(0, 6))

            set_btn = ctk.CTkButton(
                ctrl_col,
                text="Set",
                width=56,
                height=30,
                corner_radius=7,
                fg_color=T.ACCENT,
                hover_color=T.ACCENT_HOVER,
                text_color=T.ACCENT_TEXT,
                font=T.font(11, "bold"),
                command=lambda s=slot: self._begin_hotkey_capture(s),
            )
            set_btn.pack(side="left", padx=(0, 6))

            clear_btn = ctk.CTkButton(
                ctrl_col,
                text="Clear",
                width=56,
                height=30,
                corner_radius=7,
                fg_color=T.BG_ELEVATED,
                hover_color=T.DANGER_DIM,
                text_color=T.TEXT_SECONDARY,
                border_width=1,
                border_color=T.BORDER_SUBTLE,
                font=T.font(11, "bold"),
                command=lambda s=slot: self._clear_hotkey_slot(s),
            )
            clear_btn.pack(side="left")

            err_lbl = ctk.CTkLabel(
                row,
                text="",
                font=T.font(10),
                text_color=T.STATUS_DUCK,
                anchor="w",
            )
            err_lbl.pack(fill="x", pady=(4, 0))

            self._hotkey_rows[slot] = {
                "badge": badge,
                "set_btn": set_btn,
                "clear_btn": clear_btn,
                "err_lbl": err_lbl,
            }

        self.hotkey_hint_lbl = ctk.CTkLabel(
            body,
            text="Tip: Ctrl+Shift+Z is bound by default. Leave slots empty to control Pause & Snooze solely from Quick Mixer, Settings, or the tray menu.",
            font=T.font(10),
            text_color=T.TEXT_MUTED,
            justify="left",
            wraplength=580,
            anchor="w",
        )
        self.hotkey_hint_lbl.pack(fill="x", pady=(12, 2))

    def refresh_hotkeys_tab(self):
        if not self._hotkey_rows or not self.winfo_exists():
            return
        with CONFIG_LOCK:
            hk = dict(CONFIG.get("hotkeys", DEFAULT_HOTKEYS))
        reg_errors = get_hotkey_errors()

        # Detect duplicate non-empty combos locally too
        counts = {}
        for slot, _lbl, _desc in self._HOTKEY_META:
            val = normalize_hotkey_string(hk.get(slot, ""))
            if val:
                counts[val] = counts.get(val, 0) + 1

        for slot, _lbl, _desc in self._HOTKEY_META:
            row = self._hotkey_rows.get(slot)
            if not row:
                continue
            val = (hk.get(slot) or "").strip()
            if self._capturing_slot == slot:
                row["badge"].configure(
                    text="Press keys…",
                    fg_color=T.ACCENT_DIM,
                    text_color=T.ACCENT,
                )
                row["set_btn"].configure(
                    text="Cancel",
                    fg_color=T.BG_ELEVATED,
                    hover_color=T.BG_HOVER,
                    text_color=T.TEXT_PRIMARY,
                )
            else:
                row["badge"].configure(
                    text=val if val else "None",
                    fg_color=T.BG_SUNKEN,
                    text_color=T.ACCENT if val else T.TEXT_MUTED,
                )
                row["set_btn"].configure(
                    text="Set",
                    fg_color=T.ACCENT,
                    hover_color=T.ACCENT_HOVER,
                    text_color=T.ACCENT_TEXT,
                )

            norm = normalize_hotkey_string(val)
            msg = self._hotkey_local_errors.get(slot, "")
            if not msg and slot in reg_errors:
                msg = reg_errors[slot]
            elif not msg and norm and counts.get(norm, 0) > 1:
                msg = f"Duplicate shortcut ({norm}) — pick a unique key combination."

            if msg:
                row["err_lbl"].configure(text=msg, text_color=T.STATUS_DUCK)
            else:
                row["err_lbl"].configure(text="")

    def _begin_hotkey_capture(self, slot: str):
        if self._capturing_slot == slot:
            self._cancel_hotkey_capture()
            return
        self._cancel_hotkey_capture()
        self._hotkey_local_errors.pop(slot, None)
        self._capturing_slot = slot
        self._capture_bind_id = self.bind("<KeyPress>", self._on_hotkey_capture_keypress)
        self.focus_set()
        self.refresh_hotkeys_tab()

    def _cancel_hotkey_capture(self):
        if self._capture_bind_id is not None:
            try:
                self.unbind("<KeyPress>", self._capture_bind_id)
            except Exception:
                pass
            self._capture_bind_id = None
        self._capturing_slot = None
        if self._hotkey_rows:
            self.refresh_hotkeys_tab()

    def _clear_hotkey_slot(self, slot: str):
        self._cancel_hotkey_capture()
        self._hotkey_local_errors.pop(slot, None)
        with CONFIG_LOCK:
            hk = CONFIG.setdefault("hotkeys", dict(DEFAULT_HOTKEYS))
            old_val = hk.get(slot, "")
            hk[slot] = ""
        if old_val:
            log_event("HOTKEY", f"Cleared {slot} (was {old_val})")
        save_config_debounced()
        reload_global_hotkeys()
        self.refresh_hotkeys_tab()

    def _on_hotkey_capture_keypress(self, event):
        slot = self._capturing_slot
        if not slot:
            return
        keysym = getattr(event, "keysym", "") or ""
        if keysym in (
            "Control_L", "Control_R",
            "Shift_L", "Shift_R",
            "Alt_L", "Alt_R",
            "Super_L", "Super_R",
            "Meta_L", "Meta_R",
            "Win_L", "Win_R",
            "Caps_Lock", "Num_Lock", "Scroll_Lock",
        ):
            return "break"

        if keysym == "Escape":
            self._cancel_hotkey_capture()
            return "break"

        state = int(getattr(event, "state", 0))
        parts = []
        if state & 0x0004:
            parts.append("Ctrl")
        if state & 0x0001:
            parts.append("Shift")
        if (state & 0x20000) or (state & 0x0008):
            parts.append("Alt")
        if state & 0x0040:
            parts.append("Win")

        key_map = {
            "space": "Space",
            "Return": "Enter",
            "BackSpace": "Backspace",
            "Delete": "Delete",
            "Insert": "Insert",
            "Prior": "PageUp",
            "Next": "PageDown",
            "minus": "Minus",
            "equal": "Equals",
            "plus": "Plus",
            "comma": "Comma",
            "period": "Period",
            "slash": "Slash",
            "backslash": "Backslash",
            "semicolon": "Semicolon",
            "apostrophe": "Quote",
            "grave": "Grave",
            "bracketleft": "BracketLeft",
            "bracketright": "BracketRight",
        }
        if keysym in key_map:
            key_name = key_map[keysym]
        elif len(keysym) == 1 and keysym.isalnum():
            key_name = keysym.upper()
        elif keysym.upper().startswith("F") and keysym[1:].isdigit():
            key_name = keysym.upper()
        else:
            key_name = keysym

        parts.append(key_name)
        combo = "+".join(parts)

        if parse_hotkey_string(combo) is None:
            self._hotkey_local_errors[slot] = f"Use a modifier (Ctrl/Shift/Alt/Win) + key, or F1-F24 (got {combo})."
            self._cancel_hotkey_capture()
            return "break"

        norm = normalize_hotkey_string(combo)
        with CONFIG_LOCK:
            hk = CONFIG.setdefault("hotkeys", dict(DEFAULT_HOTKEYS))
            dup_slot = None
            for other_slot, other_val in hk.items():
                if other_slot != slot and normalize_hotkey_string(other_val) == norm:
                    dup_slot = other_slot
                    break
            if dup_slot:
                self._hotkey_local_errors[slot] = f"Duplicate shortcut ({norm}) — already assigned to {dup_slot}."
                self._cancel_hotkey_capture()
                return "break"
            hk[slot] = norm

        self._hotkey_local_errors.pop(slot, None)
        log_event("HOTKEY", f"Bound {slot} -> {norm}")
        save_config_debounced()
        reload_global_hotkeys()
        self._cancel_hotkey_capture()
        return "break"

    # ------------------------------------------------------------------
    # Tab 5: History
    # ------------------------------------------------------------------
    def build_history_tab(self):
        info_bar = ctk.CTkFrame(self.page_history, fg_color="transparent")
        info_bar.pack(fill="x", padx=4, pady=(2, 8))

        ctk.CTkLabel(
            info_bar,
            text="EVENT HISTORY",
            font=T.font(10, "bold"),
            text_color=T.TEXT_MUTED,
        ).pack(side="left")

        self.history_count_lbl = ctk.CTkLabel(
            info_bar,
            text="0 events",
            font=T.font(10),
            text_color=T.TEXT_SECONDARY,
        )
        self.history_count_lbl.pack(side="left", padx=(10, 0))

        ctk.CTkButton(
            info_bar,
            text="Clear",
            width=62,
            height=26,
            corner_radius=6,
            fg_color=T.DANGER_DIM,
            hover_color=T.DANGER,
            text_color=T.DANGER,
            border_width=1,
            border_color=T.DANGER,
            font=T.font(10, "bold"),
            command=self._clear_history,
        ).pack(side="right")

        ctk.CTkButton(
            info_bar,
            text="Refresh",
            width=68,
            height=26,
            corner_radius=6,
            fg_color=T.BG_ELEVATED,
            hover_color=T.BG_HOVER,
            text_color=T.TEXT_PRIMARY,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            font=T.font(10, "bold"),
            command=self.refresh_history_tab,
        ).pack(side="right", padx=(0, 6))

        self.history_box = ctk.CTkTextbox(
            self.page_history,
            fg_color=T.BG_SUNKEN,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            corner_radius=10,
            text_color=T.TEXT_SECONDARY,
            font=("Consolas", 11),
            wrap="word",
            activate_scrollbars=True,
        )
        self.history_box.pack(fill="both", expand=True)
        self.history_box.configure(state="disabled")

    def refresh_history_tab(self):
        if not self.winfo_exists() or not self.winfo_viewable():
            return
        entries = get_event_log_entries()
        self.history_count_lbl.configure(
            text=f"{len(entries)} event" if len(entries) == 1 else f"{len(entries)} events"
        )
        self.history_box.configure(state="normal")
        self.history_box.delete("1.0", "end")
        if not entries:
            self.history_box.insert("end", "No events recorded yet.\n")
        else:
            lines = [f"[{ts}]  {ev:<12}  {msg}" for ts, ev, msg in entries]
            self.history_box.insert("end", "\n".join(lines) + "\n")
        self.history_box.configure(state="disabled")

    def _clear_history(self):
        clear_event_log()
        self.refresh_history_tab()

    # ------------------------------------------------------------------
    # State Sync & Callbacks
    # ------------------------------------------------------------------
    def _poll_status(self):
        self._poll_status_job = None
        if not self._visible or not self.winfo_exists():
            return
        try:
            if self.winfo_viewable():
                raw = get_tray_status_text()
                if raw != self._last_status_raw:
                    self._last_status_raw = raw
                    dot_color, bg_color, label = T.status_style(raw)
                    self.status_pill.configure(fg_color=bg_color)
                    self.status_dot.configure(fg_color=dot_color)
                    self.status_lbl.configure(text=label, text_color=dot_color)
                self.update_control_buttons()
        except Exception:
            pass
        self._poll_status_job = self.after(600, self._poll_status)

    def _style_seg_text(self):
        selected = self.dr_var.get()
        # Keep contrast crisp on dark & accent segments
        self.dr_seg.configure(text_color=T.TEXT_PRIMARY)
        if selected:
            self.dr_seg.set(selected)

    def refresh_all(self):
        self._refreshing = True
        try:
            with CONFIG_LOCK:
                curr_prof = CONFIG.get("current_profile", "Default")
                startup = CONFIG.get("run_on_startup", False)
                default_cap = float(CONFIG.get("default_start_volume", 0.5))
                hide_ignored = bool(CONFIG.get("hide_ignored_in_flyout", False))
                profile = dict(get_profile())

            self.prof_var.set(curr_prof)
            self._update_del_btn_state()
            self.startup_var.set(startup)
            if hasattr(self, "hide_ignored_var"):
                self.hide_ignored_var.set(hide_ignored)
            self._rebuild_ignored_list_ui()

            self.ms_entry.delete(0, "end")
            self.ms_entry.insert(0, profile.get("main_source", "spotify.exe"))

            dr_label = "Duck Trigger" if profile.get("default_role") == "duck" else "Ignore"
            self.dr_var.set(dr_label)
            self.dr_seg.set(dr_label)

            gp = float(profile.get("grace_period", 1.0))
            self.gp_slider.set(gp)
            self.gp_val_lbl.configure(text=f"{gp:.1f}s")

            fs = float(profile.get("fade_speed", 0.5))
            self.fs_slider.set(fs)
            self.update_fs_label(fs)

            vol = float(profile.get("global_ducking_volume", 0.5))
            self.volume_slider.set(vol)
            self.volume_val_lbl.configure(text=f"{int(round(vol * 100))}%")

            self.cap_slider.set(default_cap)
            self.cap_val_lbl.configure(text=f"{int(round(default_cap * 100))}%")

            self.ind_duck_var.set(profile.get("individual_ducking", False))

            self.refresh_dropdown_states()
            self.update_control_buttons(force=True)
            if self._active_tab == "Pinned Volumes":
                self.refresh_pinned_tab()
            elif self._active_tab == "Hotkeys":
                self.refresh_hotkeys_tab()
            elif self._active_tab == "History":
                self.refresh_history_tab()
        finally:
            self._refreshing = False

    def update_gp_label(self, val):
        self.gp_val_lbl.configure(text=f"{float(val):.1f}s")
        self.save_general_settings()

    def update_fs_label(self, val):
        v = float(val)
        speed = "Slow" if v < 0.3 else "Medium" if v < 0.7 else "Fast"
        if v > 0.95:
            speed = "Instant"
        self.fs_val_lbl.configure(text=speed)
        self.save_general_settings()

    def update_volume_label(self, val):
        self.volume_val_lbl.configure(text=f"{int(round(float(val) * 100))}%")
        self.save_general_settings()

    def update_cap_label(self, val):
        val = float(val)
        self.cap_val_lbl.configure(text=f"{int(round(val * 100))}%")
        if self._refreshing:
            return
        with CONFIG_LOCK:
            CONFIG["default_start_volume"] = round(val, 2)
        save_config_debounced()

    def save_startup_setting(self):
        if self._refreshing:
            return
        with CONFIG_LOCK:
            CONFIG["run_on_startup"] = self.startup_var.get()
            enabled = CONFIG["run_on_startup"]
        set_run_on_startup(enabled)
        save_config_debounced()

    def save_general_settings(self, *args):
        if self._refreshing:
            return
        with CONFIG_LOCK:
            profile = get_profile()
            profile["main_source"] = self.ms_entry.get().strip().lower()
            profile["default_role"] = "duck" if self.dr_var.get() == "Duck Trigger" else "ignore"
            profile["grace_period"] = float(self.gp_slider.get())
            profile["fade_speed"] = float(self.fs_slider.get())
            profile["global_ducking_volume"] = float(self.volume_slider.get())

            ind_was = profile.get("individual_ducking", False)
            ind_now = self.ind_duck_var.get()
            profile["individual_ducking"] = ind_now

        save_config_debounced()
        if ind_was != ind_now:
            self.refresh_dropdown_states()

    # ------------------------------------------------------------------
    # Live Streams Rows
    # ------------------------------------------------------------------
    def refresh_live_streams(self, reschedule=True):
        if reschedule:
            self._live_poll_job = None
        if not self._visible or not self.winfo_exists():
            return
        if not self.winfo_viewable():
            if reschedule:
                self._live_poll_job = self.after(900, self.refresh_live_streams)
            return
        try:
            with LIVE_CACHE_LOCK:
                cached_streams = dict(LIVE_SESSIONS_CACHE)

            active_processes = set(cached_streams.keys())
            self._active_stream_procs = active_processes
            count_text = f"{len(active_processes)} detected"
            if self.live_count_lbl.cget("text") != count_text:
                self.live_count_lbl.configure(text=count_text)

            # Pool & reuse rows: hide exited apps instead of destroying widgets
            for proc, w in self.stream_widgets.items():
                if proc not in active_processes:
                    try:
                        w["frame"].pack_forget()
                    except Exception:
                        pass

            if not cached_streams:
                if self._empty_live_frame is None:
                    self._empty_live_frame = ctk.CTkFrame(
                        self.scrollable_frame,
                        fg_color=T.BG_SURFACE,
                        border_width=1,
                        border_color=T.BORDER_SUBTLE,
                        corner_radius=11,
                    )
                    self._empty_live_frame.pack(fill="x", padx=2, pady=12)
                    ctk.CTkLabel(
                        self._empty_live_frame,
                        text="No live audio sessions",
                        font=T.font(13, "bold"),
                        text_color=T.TEXT_SECONDARY,
                    ).pack(pady=(22, 4))
                    ctk.CTkLabel(
                        self._empty_live_frame,
                        text="Active audio apps will appear here automatically so you can\nassign them as Main Source, Pause Trigger, Duck Trigger, or Ignore.",
                        font=T.font(11),
                        text_color=T.TEXT_MUTED,
                        justify="center",
                    ).pack(pady=(0, 22))
                self._stream_pack_order = []
            else:
                if self._empty_live_frame is not None:
                    self._empty_live_frame.destroy()
                    self._empty_live_frame = None

                new_order = sorted(cached_streams.keys())
                for proc_name in new_order:
                    entry = cached_streams[proc_name]
                    if isinstance(entry, dict):
                        is_active = bool(entry.get("is_playing", False))
                        exe_path = entry.get("exe_path", "")
                    else:
                        is_active = bool(entry)
                        exe_path = ""

                    if proc_name not in self.stream_widgets:
                        self.create_stream_row(proc_name, exe_path=exe_path)

                    w = self.stream_widgets[proc_name]
                    if w.get("is_active") != is_active:
                        w["is_active"] = is_active
                        if is_active:
                            w["status_pill"].configure(fg_color=T.STATUS_IDLE_BG)
                            w["status_dot"].configure(fg_color=T.STATUS_IDLE)
                            w["status_lbl"].configure(text="Playing", text_color=T.STATUS_IDLE)
                        else:
                            w["status_pill"].configure(fg_color=T.BG_ELEVATED)
                            w["status_dot"].configure(fg_color=T.TEXT_MUTED)
                            w["status_lbl"].configure(text="Silent", text_color=T.TEXT_MUTED)

                if new_order != self._stream_pack_order:
                    for proc_name in new_order:
                        w = self.stream_widgets.get(proc_name)
                        if w:
                            w["frame"].pack_forget()
                    for proc_name in new_order:
                        w = self.stream_widgets.get(proc_name)
                        if w:
                            w["frame"].pack(fill="x", pady=3, padx=2)
                    self._stream_pack_order = new_order
        except Exception:
            pass
        if reschedule:
            self._live_poll_job = self.after(900, self.refresh_live_streams)

    def create_stream_row(self, proc_name, exe_path=""):
        row_frame = ctk.CTkFrame(
            self.scrollable_frame,
            fg_color=T.BG_SURFACE,
            border_width=1,
            border_color=T.BORDER_SUBTLE,
            corner_radius=10,
        )
        row_frame.pack(fill="x", pady=3, padx=2)

        top = ctk.CTkFrame(row_frame, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(10, 8))

        if not exe_path:
            with LIVE_CACHE_LOCK:
                cached = LIVE_SESSIONS_CACHE.get(proc_name)
                if isinstance(cached, dict):
                    exe_path = cached.get("exe_path", "")

        app_icon = get_app_icon(proc_name, exe_path, size=20)
        if app_icon is not None:
            ctk.CTkLabel(top, text="", image=app_icon, width=22).pack(side="left", padx=(0, 8))

        name_col = ctk.CTkFrame(top, fg_color="transparent")
        name_col.pack(side="left", fill="x", expand=True)

        display_name = format_app_name(proc_name)
        if len(display_name) > 22:
            display_name = display_name[:21] + "…"
        ctk.CTkLabel(
            name_col,
            text=display_name,
            font=T.font(12, "bold"),
            text_color=T.TEXT_PRIMARY,
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            name_col,
            text=proc_name,
            font=T.font(10),
            text_color=T.TEXT_MUTED,
            anchor="w",
        ).pack(anchor="w")

        # Live activity pill
        status_pill = ctk.CTkFrame(top, fg_color=T.BG_ELEVATED, corner_radius=9, height=22)
        status_pill.pack(side="left", padx=(6, 10))
        status_dot = ctk.CTkFrame(status_pill, width=6, height=6, corner_radius=3, fg_color=T.TEXT_MUTED)
        status_dot.pack(side="left", padx=(8, 4), pady=7)
        status_lbl = ctk.CTkLabel(
            status_pill,
            text="Silent",
            font=T.font(10, "bold"),
            text_color=T.TEXT_MUTED,
            width=42,
            anchor="w",
        )
        status_lbl.pack(side="left", padx=(0, 6))

        current_role = self.determine_role(proc_name)
        role_var = ctk.StringVar(value=current_role)
        r_meta = T.role_style(current_role)
        dropdown = ctk.CTkOptionMenu(
            top,
            values=["Main Source", "Pause Trigger", "Duck Trigger", "Ignore", "Default"],
            variable=role_var,
            width=128,
            height=28,
            corner_radius=7,
            fg_color=r_meta["bg"],
            button_color=T.BG_HOVER,
            button_hover_color=T.BORDER_STRONG,
            dropdown_fg_color=T.BG_ELEVATED,
            dropdown_hover_color=T.BG_HOVER,
            dropdown_text_color=T.TEXT_PRIMARY,
            text_color=r_meta["fg"],
            font=T.font(11, "bold"),
            command=lambda v, p=proc_name: self.on_role_change(p, v),
        )
        dropdown.pack(side="right")

        # Optional per-app duck volume bar (shown when Individual Ducking + Duck Trigger)
        profile = get_profile()
        vol = float(profile.get("app_duck_volumes", {}).get(proc_name, profile.get("global_ducking_volume", 0.5)))

        vol_frame = ctk.CTkFrame(row_frame, fg_color=T.BG_SUNKEN, corner_radius=7)
        ctk.CTkLabel(
            vol_frame,
            text="DUCK TO",
            font=T.font(9, "bold"),
            text_color=T.TEXT_MUTED,
        ).pack(side="left", padx=(10, 8), pady=6)

        vol_slider = ctk.CTkSlider(
            vol_frame,
            from_=0.0,
            to=1.0,
            height=14,
            fg_color=T.BG_ELEVATED,
            progress_color=T.STATUS_DUCK,
            button_color=T.TEXT_PRIMARY,
            button_hover_color=T.STATUS_DUCK,
            button_length=12,
        )
        vol_slider.set(vol)
        vol_slider.pack(side="left", fill="x", expand=True, padx=(0, 8), pady=6)

        vol_lbl = ctk.CTkLabel(
            vol_frame,
            text=f"{int(round(vol * 100))}%",
            font=("Consolas", 11, "bold"),
            text_color=T.STATUS_DUCK,
            width=40,
            anchor="e",
        )
        vol_lbl.pack(side="right", padx=(0, 10), pady=6)

        def on_slide(v, p=proc_name, lbl=vol_lbl):
            lbl.configure(text=f"{int(round(float(v) * 100))}%")
            self.on_ind_vol_change(p, v)

        vol_slider.configure(command=on_slide)

        self.stream_widgets[proc_name] = {
            "frame": row_frame,
            "status_pill": status_pill,
            "status_dot": status_dot,
            "status_lbl": status_lbl,
            "dropdown": dropdown,
            "vol_frame": vol_frame,
            "slider": vol_slider,
            "vol_lbl": vol_lbl,
        }
        self.update_row_visibility(proc_name)

    def determine_role(self, proc_name):
        profile = get_profile()
        if proc_name == profile.get("main_source"):
            return "Main Source"
        elif proc_name in profile.get("app_roles", {}):
            role = profile["app_roles"][proc_name]
            if role == "pause":
                return "Pause Trigger"
            if role == "duck":
                return "Duck Trigger"
            if role == "ignore":
                return "Ignore"
        else:
            if proc_name in get_ignored_processes():
                return "Ignore"
        return "Default"

    def on_role_change(self, proc_name, new_role):
        old_role = self.determine_role(proc_name)
        with CONFIG_LOCK:
            profile = get_profile()
            if new_role == "Main Source":
                profile["main_source"] = proc_name
                if proc_name in profile.get("app_roles", {}):
                    del profile["app_roles"][proc_name]
            else:
                if new_role == "Pause Trigger":
                    profile.setdefault("app_roles", {})[proc_name] = "pause"
                elif new_role == "Duck Trigger":
                    profile.setdefault("app_roles", {})[proc_name] = "duck"
                elif new_role == "Ignore":
                    profile.setdefault("app_roles", {})[proc_name] = "ignore"
                elif new_role == "Default":
                    if proc_name in profile.get("app_roles", {}):
                        del profile["app_roles"][proc_name]
        if new_role == "Main Source":
            self.ms_entry.delete(0, "end")
            self.ms_entry.insert(0, proc_name)
        if old_role != new_role:
            log_event("ROLE_CHANGE", f"{proc_name}: {old_role} -> {new_role} (settings)")
        save_config_debounced()
        self.refresh_dropdown_states()

    def on_ind_vol_change(self, proc_name, val):
        with CONFIG_LOCK:
            profile = get_profile()
            profile.setdefault("app_duck_volumes", {})[proc_name] = float(val)
        save_config_debounced()

    def update_row_visibility(self, proc_name):
        if proc_name not in self.stream_widgets:
            return
        w = self.stream_widgets[proc_name]
        profile = get_profile()
        role = self.determine_role(proc_name)
        r_meta = T.role_style(role)
        w["dropdown"].configure(fg_color=r_meta["bg"], text_color=r_meta["fg"])

        if profile.get("individual_ducking", False) and role == "Duck Trigger":
            w["vol_frame"].pack(fill="x", padx=12, pady=(0, 10))
            vol = float(profile.get("app_duck_volumes", {}).get(proc_name, profile.get("global_ducking_volume", 0.5)))
            w["slider"].set(vol)
            w["vol_lbl"].configure(text=f"{int(round(vol * 100))}%")
        else:
            w["vol_frame"].pack_forget()

    def refresh_dropdown_states(self):
        for proc_name, widgets in self.stream_widgets.items():
            widgets["dropdown"].set(self.determine_role(proc_name))
            self.update_row_visibility(proc_name)


ui_root = None
mixer_flyout = None
settings_window = None


def _prewarm_settings_window():
    global settings_window
    if settings_window is not None or ui_root is None:
        return
    try:
        app = SettingsWindow(master=ui_root, start_hidden=True)
        app.protocol("WM_DELETE_WINDOW", app.hide)
        settings_window = app
    except Exception:
        pass


def _ensure_settings_window():
    global settings_window
    if settings_window is not None:
        try:
            settings_window.show()
            return
        except Exception:
            settings_window = None

    app = SettingsWindow(master=ui_root, start_hidden=True)
    app.protocol("WM_DELETE_WINDOW", app.hide)
    settings_window = app
    app.show()


def open_settings_gui(icon=None, item=None):
    if ui_root is not None:
        ui_root.after(0, _ensure_settings_window)


def toggle_mixer_flyout(icon=None, item=None):
    if ui_root is not None and mixer_flyout is not None:
        ui_root.after(0, mixer_flyout.toggle)


def _notify_settings_refresh():
    if ui_root is not None and settings_window is not None:
        def _do():
            if settings_window is not None:
                try:
                    settings_window.refresh_all()
                except Exception:
                    pass
        try:
            ui_root.after(0, _do)
        except Exception:
            pass


def _notify_flyout_refresh():
    if ui_root is not None and mixer_flyout is not None:
        def _do():
            if mixer_flyout is not None:
                try:
                    mixer_flyout.refresh_sessions()
                except Exception:
                    pass
        try:
            ui_root.after(0, _do)
        except Exception:
            pass


def _notify_flyout_controls():
    if ui_root is not None and mixer_flyout is not None:
        def _do():
            if mixer_flyout is not None:
                try:
                    mixer_flyout.update_control_buttons(force=True)
                    mixer_flyout._update_status_badge()
                except Exception:
                    pass
        try:
            ui_root.after(0, _do)
        except Exception:
            pass


def _notify_settings_controls():
    if ui_root is not None and settings_window is not None:
        def _do():
            if settings_window is not None:
                try:
                    settings_window.update_control_buttons(force=True)
                except Exception:
                    pass
        try:
            ui_root.after(0, _do)
        except Exception:
            pass


def start_ui_thread():
    ready = threading.Event()

    def _ui_loop():
        global ui_root, mixer_flyout
        comtypes.CoInitialize()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        root = ctk.CTk()
        root.withdraw()
        ui_root = root
        mixer_flyout = QuickMixerFlyout(
            master=root,
            config_ref=CONFIG,
            save_config_fn=save_config_debounced,
            open_settings_fn=open_settings_gui,
            get_status_fn=get_tray_status_text,
            get_live_fn=_get_live_snapshot,
            config_lock=CONFIG_LOCK,
            log_event_fn=log_event,
            on_role_changed_fn=_notify_settings_refresh,
            on_manual_main_adjust_fn=notify_manual_main_adjust,
            audio_threshold=AUDIO_THRESHOLD,
            is_watchdog_paused_fn=is_watchdog_paused,
            on_toggle_watchdog_pause_fn=toggle_watchdog_paused,
            get_snooze_state_fn=get_snooze_state,
            on_snooze_trigger_fn=snooze_or_clear_active_trigger,
        )
        # Pre-populate mixer rows and pre-warm Settings window shortly after startup
        root.after(200, mixer_flyout.refresh_sessions)
        root.after(450, _prewarm_settings_window)
        ready.set()
        try:
            root.mainloop()
        finally:
            comtypes.CoUninitialize()

    t = threading.Thread(target=_ui_loop, daemon=True)
    t.start()
    ready.wait(timeout=5.0)


running = True
tray_icon = None

# Debounce timer for settings saves
_config_save_timer = None

# Tray tooltip & icon state
_tray_status_text = "Idle"
_tray_icon_state = "idle"
_last_tray_tooltip_text = None
_tray_icon_cache = {}
_tray_status_lock = threading.Lock()


def _get_live_snapshot():
    with LIVE_CACHE_LOCK:
        return {
            k: dict(v) if isinstance(v, dict) else {"is_playing": bool(v), "peak": 0.0, "exe_path": ""}
            for k, v in LIVE_SESSIONS_CACHE.items()
        }


def get_tray_status_text():
    with _tray_status_lock:
        return _tray_status_text


def update_tray_status(text):
    global _tray_status_text, _tray_icon_state, _last_tray_tooltip_text
    new_state = T.status_key(text)
    with _tray_status_lock:
        _tray_status_text = text
        tooltip_changed = text != _last_tray_tooltip_text
        state_changed = new_state != _tray_icon_state
        if tray_icon:
            if tooltip_changed:
                _last_tray_tooltip_text = text
            if state_changed:
                _tray_icon_state = new_state
    if tray_icon:
        if tooltip_changed:
            try:
                tray_icon.title = f"Audio Watchdog — {text}"
            except Exception:
                pass
        if state_changed:
            try:
                tray_icon.icon = create_tray_image(new_state)
            except Exception:
                pass


def flush_pending_save():
    """If a debounced save is pending, run it immediately."""
    global _config_save_timer
    with _SAVE_TIMER_LOCK:
        timer = _config_save_timer
        _config_save_timer = None
    if timer is not None:
        timer.cancel()
        save_config()


def _debounced_save():
    """Cancel any pending save and schedule a new one after 0.3s of inactivity."""
    global _config_save_timer
    with _SAVE_TIMER_LOCK:
        if _config_save_timer is not None:
            _config_save_timer.cancel()
        _config_save_timer = threading.Timer(0.3, _run_debounced_save)
        _config_save_timer.start()


def _run_debounced_save():
    global _config_save_timer
    with _SAVE_TIMER_LOCK:
        _config_save_timer = None
    save_config()


def _update_tray_tooltip_thread():
    """Background thread that periodically refreshes the tray tooltip."""
    while running:
        time.sleep(0.5)
        update_tray_status(get_tray_status_text())


def start_tray_tooltip_thread():
    t = threading.Thread(target=_update_tray_tooltip_thread, daemon=True)
    t.start()

def create_tray_image(state="idle"):
    if state not in _tray_icon_cache:
        _tray_icon_cache[state] = T.draw_tray_icon(state=state, size=64)
    return _tray_icon_cache[state]

def on_exit(icon, item):
    global running, settings_window, ui_root
    running = False
    flush_pending_save()
    icon.stop()
    if ui_root is not None:
        def _shutdown():
            global settings_window
            if settings_window is not None:
                try:
                    settings_window.destroy()
                except Exception:
                    pass
                settings_window = None
            ui_root.quit()
        try:
            ui_root.after(0, _shutdown)
        except Exception:
            pass

def rebuild_tray_menu():
    global tray_icon
    if not tray_icon:
        return

    with CONFIG_LOCK:
        profiles = list(CONFIG.get("profiles", {}).keys())
        flyout_hk = (CONFIG.get("hotkeys", {}).get("toggle_flyout") or "").strip()

    def set_profile(icon, item):
        with CONFIG_LOCK:
            CONFIG["current_profile"] = item.text
        save_config()
        if ui_root is not None:
            def _refresh_ui():
                if settings_window is not None:
                    try:
                        settings_window.refresh_all()
                    except Exception:
                        pass
            try:
                ui_root.after(0, _refresh_ui)
            except Exception:
                pass

    def _is_checked(item):
        with CONFIG_LOCK:
            return CONFIG.get("current_profile") == item.text

    def make_menu_item(prof_name):
        return pystray.MenuItem(
            prof_name,
            set_profile,
            radio=True,
            checked=_is_checked
        )

    def _on_tray_toggle_pause(icon, item):
        toggle_watchdog_paused(source="tray")

    def _on_tray_snooze(icon, item):
        snooze_or_clear_active_trigger(source="tray")

    def _snooze_menu_label(item):
        active_trigger, snoozed = get_snooze_state()
        if active_trigger:
            return f"Snooze {format_app_name(active_trigger)}"
        if snoozed:
            return f"Clear Snooze ({len(snoozed)})"
        return "Snooze Active Trigger"

    def _snooze_menu_enabled(item):
        active_trigger, snoozed = get_snooze_state()
        return bool(active_trigger or snoozed)

    mixer_label = f"Quick Mixer ({flyout_hk})" if flyout_hk else "Quick Mixer"
    profile_items = [make_menu_item(p) for p in profiles]
    
    menu = pystray.Menu(
        pystray.MenuItem(mixer_label, toggle_mixer_flyout, default=True),
        pystray.MenuItem("Settings", open_settings_gui),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(
            "Pause Watchdog",
            _on_tray_toggle_pause,
            checked=lambda item: is_watchdog_paused(),
        ),
        pystray.MenuItem(
            _snooze_menu_label,
            _on_tray_snooze,
            enabled=_snooze_menu_enabled,
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Profiles", pystray.Menu(*profile_items)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Exit", on_exit)
    )
    tray_icon.menu = menu

def run_tray():
    global tray_icon
    image = create_tray_image()
    tray_icon = pystray.Icon("audio_watchdog", image, "Idle")
    rebuild_tray_menu()
    
    def setup(icon):
        icon.visible = True
        
    tray_icon.run(setup=setup)


SMTC_POLL_INTERVAL = 0.6
MIC_GUARD_INTERVAL = 1.5
MIC_ENDPOINT_REFRESH_INTERVAL = 10.0

_smtc_manager = None
_mic_volume_cache = []
_mic_cache_time = 0.0


async def _get_smtc_manager(force_refresh: bool = False):
    global _smtc_manager
    if _smtc_manager is None or force_refresh:
        _smtc_manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
    return _smtc_manager


async def get_smtc_playing_apps():
    global _smtc_manager
    playing_apps = set()
    try:
        manager = await _get_smtc_manager()
        sessions = manager.get_sessions()
        for session in sessions:
            app_id = session.source_app_user_model_id
            if app_id:
                info = session.get_playback_info()
                if info and info.playback_status == 4: # PLAYING
                    playing_apps.add(app_id.lower())
    except Exception:
        # Clear stale/dropped manager reference so the next call re-acquires cleanly
        _smtc_manager = None
        try:
            manager = await _get_smtc_manager(force_refresh=True)
            sessions = manager.get_sessions()
            for session in sessions:
                app_id = session.source_app_user_model_id
                if app_id:
                    info = session.get_playback_info()
                    if info and info.playback_status == 4: # PLAYING
                        playing_apps.add(app_id.lower())
        except Exception:
            _smtc_manager = None
    return playing_apps


async def _try_send_media_command(manager, command, target_app):
    sessions = manager.get_sessions()

    # 1. Match by target app string in UserModelId
    for session in sessions:
        app_id = session.source_app_user_model_id
        if app_id and (target_app in app_id.lower() or app_id.lower() in target_app):
            if command == "play":
                res = await session.try_play_async()
                if not res:
                    await asyncio.sleep(0.05)
                    res = await session.try_play_async()
            elif command == "pause":
                res = await session.try_pause_async()
                if not res:
                    await asyncio.sleep(0.05)
                    res = await session.try_pause_async()
            else:
                res = False
            return bool(res)

    # 2. Try current active SMTC session if its app_id matches target_app
    current_session = manager.get_current_session()
    if current_session:
        app_id = current_session.source_app_user_model_id
        if app_id and (target_app in app_id.lower() or app_id.lower() in target_app):
            if command == "play":
                res = await current_session.try_play_async()
            elif command == "pause":
                res = await current_session.try_pause_async()
            else:
                res = False
            return bool(res)

    # 3. Fallback only if there is exactly 1 session running in the entire system
    if len(sessions) == 1:
        session = sessions[0]
        if command == "play":
            res = await session.try_play_async()
        elif command == "pause":
            res = await session.try_pause_async()
        else:
            res = False
        return bool(res)
    return None


async def send_media_command(command, target_app_exe):
    global _smtc_manager
    target_app = (target_app_exe or "spotify.exe").lower().replace(".exe", "")
    for attempt in range(2):
        try:
            manager = await _get_smtc_manager(force_refresh=(attempt == 1))
            result = await _try_send_media_command(manager, command, target_app)
            if result is not None:
                return result
            if attempt == 0:
                _smtc_manager = None
        except Exception as e:
            _smtc_manager = None
            if attempt == 1:
                print(f"Error in send_media_command: {e}")
    return False


def _refresh_mic_volume_cache():
    global _mic_volume_cache, _mic_cache_time
    handles = []
    try:
        device_enumerator = AudioUtilities.GetDeviceEnumerator()
        capture_devices = device_enumerator.EnumAudioEndpoints(
            EDataFlow.eCapture.value,
            DEVICE_STATE.ACTIVE.value,
        )
        count = capture_devices.GetCount()
        for i in range(count):
            try:
                device = capture_devices.Item(i)
                interface = device.Activate(
                    IAudioEndpointVolume._iid_,
                    comtypes.CLSCTX_INPROC_SERVER,
                    None,
                )
                volume = interface.QueryInterface(IAudioEndpointVolume)
                handles.append(volume)
            except Exception:
                pass
    except Exception:
        handles = []
    _mic_volume_cache = handles
    _mic_cache_time = time.monotonic()


def check_and_restore_mic_volumes(force_refresh: bool = False):
    global _mic_volume_cache
    now = time.monotonic()
    if (
        force_refresh
        or not _mic_volume_cache
        or (now - _mic_cache_time) >= MIC_ENDPOINT_REFRESH_INTERVAL
    ):
        _refresh_mic_volume_cache()

    had_error = False
    for volume in _mic_volume_cache:
        try:
            current_vol = volume.GetMasterVolumeLevelScalar()
            if current_vol < 0.999:
                volume.SetMasterVolumeLevelScalar(1.0, None)
                log_event("MIC_GUARD", f"Restored capture endpoint from {int(round(current_vol * 100))}% -> 100%")
        except Exception:
            had_error = True

    if had_error:
        # Device likely unplugged/switched; rebuild cache and retry once
        _mic_volume_cache = []
        _refresh_mic_volume_cache()
        for volume in _mic_volume_cache:
            try:
                current_vol = volume.GetMasterVolumeLevelScalar()
                if current_vol < 0.999:
                    volume.SetMasterVolumeLevelScalar(1.0, None)
                    log_event("MIC_GUARD", f"Restored capture endpoint from {int(round(current_vol * 100))}% -> 100%")
            except Exception:
                pass

def get_audio_state(smtc_playing_apps):
    global SEEN_PROCESSES, LIVE_SESSIONS_CACHE
    sessions = AudioUtilities.GetAllSessions()

    pause_active = False
    duck_active = False
    pause_trigger_proc = ""
    duck_trigger_proc = ""
    duck_trigger_peak = 0.0
    target_lowest_vol = 1.0
    target_volume_ctrls = []
    target_is_playing = False
    target_proc_name = ""
    current_live_cache = {}
    current_procs_this_frame = set()

    with LIVE_CACHE_LOCK:
        prev_cache = LIVE_SESSIONS_CACHE

    with CONFIG_LOCK:
        profile = get_profile()
        main_source = profile.get("main_source", "spotify.exe").lower()
        app_roles = dict(profile.get("app_roles", {}))
        default_role = profile.get("default_role", "duck")
        ind_ducking = profile.get("individual_ducking", False)
        app_vols = dict(profile.get("app_duck_volumes", {}))
        global_vol = profile.get("global_ducking_volume", 0.5)
        pinned_vols = dict(CONFIG.get("pinned_start_volumes", {}))
        default_cap = float(CONFIG.get("default_start_volume", 0.5))
        ignored_procs = get_ignored_processes()

    snoozed_now = get_snoozed_processes()
    paused_now = is_watchdog_paused()

    # Collect main source sessions with their peak values for per-session targeting
    main_source_candidates = []

    for session in sessions:
        try:
            if not session.Process:
                continue

            proc_name = session.Process.name().lower()
            current_procs_this_frame.add(proc_name)

            state = getattr(session, 'State', None)
            if state is None and hasattr(session, '_ctl'):
                state = session._ctl.GetState()

            # Skip expired/terminated sessions
            if state == AudioSessionState.Expired.value or state == AudioSessionState.Expired:
                continue

            # For trigger apps, only consider active sessions.
            # For the main source app, retain active and inactive sessions so volume & pause/resume remain controllable.
            if proc_name != main_source:
                if state != AudioSessionState.Active.value and state != AudioSessionState.Active:
                    continue

            # Auto-Cap / Pinned Start Volume: applied on VERY FIRST detection of this process instance.
            # Never auto-cap the user's main source app or while watchdog is paused!
            if (not paused_now) and proc_name != main_source and proc_name not in SEEN_PROCESSES:
                try:
                    if session.SimpleAudioVolume:
                        old_vol = float(session.SimpleAudioVolume.GetMasterVolume())
                        if proc_name in pinned_vols:
                            target_start = max(0.0, min(1.0, float(pinned_vols[proc_name])))
                            session.SimpleAudioVolume.SetMasterVolume(target_start, None)
                            if abs(old_vol - target_start) > 0.01:
                                log_event(
                                    "AUTO_CAP",
                                    f"{proc_name}: {int(round(old_vol * 100))}% -> {int(round(target_start * 100))}% (pinned)",
                                )
                        elif proc_name not in ignored_procs:
                            if old_vol > default_cap:
                                session.SimpleAudioVolume.SetMasterVolume(default_cap, None)
                                log_event(
                                    "AUTO_CAP",
                                    f"{proc_name}: {int(round(old_vol * 100))}% -> {int(round(default_cap * 100))}% (default cap)",
                                )
                except Exception:
                    pass
                SEEN_PROCESSES.add(proc_name)

            # Single COM peak query per session
            meter = session._ctl.QueryInterface(IAudioMeterInformation)
            peak = 0.0
            try:
                peak = max(0.0, min(1.0, float(meter.GetPeakValue())))
            except Exception:
                peak = 0.0

            is_playing = False
            proc_no_exe = proc_name.replace(".exe", "")
            for smtc_app in smtc_playing_apps:
                if proc_no_exe in smtc_app:
                    is_playing = True
                    break

            if not is_playing:
                is_playing = peak > AUDIO_THRESHOLD

            # Cache exe_path without repeated Process.exe() calls every tick
            existing = current_live_cache.get(proc_name)
            if existing is None:
                prev_entry = prev_cache.get(proc_name)
                exe_path = prev_entry.get("exe_path", "") if isinstance(prev_entry, dict) else ""
                if not exe_path:
                    try:
                        exe_path = session.Process.exe()
                    except Exception:
                        exe_path = ""
                current_live_cache[proc_name] = {
                    "is_playing": is_playing,
                    "peak": peak,
                    "exe_path": exe_path,
                }
            else:
                if is_playing:
                    existing["is_playing"] = True
                if peak > existing["peak"]:
                    existing["peak"] = peak

            if proc_name == main_source:
                main_source_candidates.append((session, peak, is_playing))
            else:
                if proc_name in snoozed_now:
                    role = "ignore"
                elif proc_name in app_roles:
                    role = app_roles[proc_name]
                elif proc_name not in ignored_procs:
                    role = default_role
                else:
                    role = "ignore"

                if is_playing:
                    if role == "pause":
                        pause_active = True
                        if not pause_trigger_proc:
                            pause_trigger_proc = proc_name
                    elif role == "duck":
                        duck_active = True
                        if peak >= duck_trigger_peak or not duck_trigger_proc:
                            duck_trigger_proc = proc_name
                            duck_trigger_peak = peak
                        if ind_ducking:
                            vol = app_vols.get(proc_name, global_vol)
                            if vol < target_lowest_vol:
                                target_lowest_vol = vol
                        else:
                            target_lowest_vol = global_vol
        except Exception:
            pass

    # Per-session targeting: pick the main-source session with the highest peak value
    if main_source_candidates:
        playing_candidates = [c for c in main_source_candidates if c[1] > 0.0 or c[2]]
        if playing_candidates:
            best_session, best_peak, best_playing = max(
                playing_candidates, key=lambda x: x[1]
            )
            if best_session.SimpleAudioVolume:
                target_volume_ctrls.append(best_session.SimpleAudioVolume)
            if best_playing:
                target_is_playing = True
        else:
            for sess, peak, playing in main_source_candidates:
                if sess.SimpleAudioVolume and sess.SimpleAudioVolume not in target_volume_ctrls:
                    target_volume_ctrls.append(sess.SimpleAudioVolume)
        target_proc_name = main_source

    # Prune closed processes from SEEN_PROCESSES so if an app closes & reopens, it gets auto-capped again on launch
    SEEN_PROCESSES = SEEN_PROCESSES.intersection(current_procs_this_frame)

    with LIVE_CACHE_LOCK:
        LIVE_SESSIONS_CACHE = current_live_cache

    return (
        pause_active,
        duck_active,
        target_lowest_vol,
        target_volume_ctrls,
        target_is_playing,
        target_proc_name,
        pause_trigger_proc,
        duck_trigger_proc,
        duck_trigger_peak,
    )


def watchdog_loop():
    comtypes.CoInitialize()
    
    with CONFIG_LOCK:
        profile = get_profile()
        user_normal_volume = float(profile.get("saved_main_volume", 1.0))
    was_playing_before_pause = False
    is_paused = False
    is_ducking = False
    last_pause_audio_time = 0.0
    last_duck_audio_time = 0.0
    active_pause_trigger = ""
    active_duck_trigger = ""

    # Initialize volume memory from saved profile or default 1.0
    active_base_volume = user_normal_volume
    current_volume = user_normal_volume
    last_applied_volume = None
    
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    smtc_apps = set()
    last_smtc_poll = 0.0
    last_mic_check = 0.0

    try:
        while running:
            try:
                now = time.monotonic()

                # 1. Throttled Mic Guard check (1.5-2.0s)
                if is_mic_guard_enabled() and (now - last_mic_check) >= MIC_GUARD_INTERVAL:
                    check_and_restore_mic_volumes()
                    last_mic_check = now

                # 2. Throttled SMTC polling (0.6s); audio peaks & ducking stay at 10 Hz
                if (now - last_smtc_poll) >= SMTC_POLL_INTERVAL:
                    smtc_apps = loop.run_until_complete(get_smtc_playing_apps())
                    last_smtc_poll = now

                (
                    pause_active_now,
                    duck_active_now,
                    target_duck_vol,
                    target_volume_ctrls,
                    target_is_playing,
                    target_proc_name,
                    pause_trigger_proc,
                    duck_trigger_proc,
                    duck_trigger_peak,
                ) = get_audio_state(smtc_apps)

                with CONFIG_LOCK:
                    profile = get_profile()
                    main_source_name = profile.get("main_source", "spotify.exe").lower()
                    grace_period = profile.get("grace_period", 1.0)
                    fade_speed = profile.get("fade_speed", 0.5)
                main_no_exe = main_source_name.replace(".exe", "")
                main_smtc_playing = any(main_no_exe in app for app in smtc_apps)
                main_is_actually_playing = target_is_playing or main_smtc_playing
                in_manual_grace = (now - _get_last_manual_main_adjust_time()) < MANUAL_MAIN_GRACE_SECONDS

                wd_paused_mode = is_watchdog_paused()
                snoozed_now = get_snoozed_processes()

                # When watchdog is paused: skip automatic ducking/pausing/capping,
                # gently restore main source if currently ducked/paused, and keep live cache fresh.
                if wd_paused_mode:
                    _set_active_triggers("", "")
                    if is_paused:
                        sent_resume = False
                        if was_playing_before_pause:
                            loop.run_until_complete(send_media_command("play", main_source_name))
                            sent_resume = True
                            was_playing_before_pause = False
                        is_paused = False
                        last_pause_audio_time = 0.0
                        log_event(
                            "PAUSE_END",
                            f"Watchdog paused -> released {main_source_name} (resume sent: {'yes' if sent_resume else 'no'})",
                        )
                        active_pause_trigger = ""

                    if is_ducking:
                        factor = 0.05 + (fade_speed * 0.95)
                        if abs(current_volume - active_base_volume) > 0.01:
                            current_volume += (active_base_volume - current_volume) * factor
                        else:
                            current_volume = active_base_volume
                        if target_volume_ctrls:
                            for ctrl in target_volume_ctrls:
                                try:
                                    ctrl.SetMasterVolume(current_volume, None)
                                except Exception:
                                    pass
                            last_applied_volume = current_volume
                        if abs(current_volume - active_base_volume) <= 0.01:
                            is_ducking = False
                            last_duck_audio_time = 0.0
                            current_volume = active_base_volume
                            log_event(
                                "DUCK_END",
                                f"Watchdog paused -> restored {main_source_name} to {int(round(active_base_volume * 100))}%",
                            )
                            active_duck_trigger = ""

                    update_tray_status("Watchdog Paused")
                    time.sleep(0.1)
                    continue

                # If active trigger was just snoozed for this session, release grace immediately
                if active_pause_trigger and active_pause_trigger in snoozed_now:
                    last_pause_audio_time = 0.0
                    active_pause_trigger = ""
                if active_duck_trigger and active_duck_trigger in snoozed_now:
                    last_duck_audio_time = 0.0
                    active_duck_trigger = ""

                # Monotonic Timestamp Grace Period for Pause
                if pause_active_now:
                    last_pause_audio_time = now
                    current_pause_state = True
                    if pause_trigger_proc:
                        active_pause_trigger = pause_trigger_proc
                else:
                    time_since_pause_audio = now - last_pause_audio_time
                    current_pause_state = time_since_pause_audio < grace_period

                # Monotonic Timestamp Grace Period for Duck
                if duck_active_now:
                    last_duck_audio_time = now
                    current_duck_state = True
                    if duck_trigger_proc:
                        active_duck_trigger = duck_trigger_proc
                else:
                    time_since_duck_audio = now - last_duck_audio_time
                    current_duck_state = time_since_duck_audio < grace_period

                # 3. Normal (Idle) State volume tracking
                if not current_duck_state and not current_pause_state and not is_paused and not is_ducking:
                    if target_volume_ctrls:
                        try:
                            actual_vol = target_volume_ctrls[0].GetMasterVolume()
                            # If volume is a valid non-zero listening level, remember it!
                            if actual_vol > 0.01:
                                if abs(actual_vol - user_normal_volume) > 0.01:
                                    user_normal_volume = actual_vol
                                    with CONFIG_LOCK:
                                        get_profile()["saved_main_volume"] = actual_vol
                                    save_config_debounced()
                                active_base_volume = user_normal_volume
                                current_volume = actual_vol
                                last_applied_volume = actual_vol
                        except Exception:
                            pass

                # 4. PAUSE / RESUME LOGIC (independent of target_volume_ctrls)
                if current_pause_state and not is_paused:
                    # An app triggered pause. Check if main app was actually playing
                    if main_is_actually_playing:
                        was_playing_before_pause = True
                        loop.run_until_complete(send_media_command("pause", main_source_name))
                    else:
                        was_playing_before_pause = False
                    is_paused = True
                    log_event(
                        "PAUSE_START",
                        f"Trigger: {active_pause_trigger or 'unknown'} (pause sent: {'yes' if was_playing_before_pause else 'no'})",
                    )

                elif not current_pause_state and is_paused:
                    # Pause trigger cleared. Resume if it was playing before
                    sent_resume = False
                    if was_playing_before_pause:
                        loop.run_until_complete(send_media_command("play", main_source_name))
                        sent_resume = True
                        was_playing_before_pause = False
                    is_paused = False
                    log_event(
                        "PAUSE_END",
                        f"Trigger: {active_pause_trigger or 'unknown'} cleared (resume sent: {'yes' if sent_resume else 'no'})",
                    )
                    active_pause_trigger = ""

                # 5. DUCKING & VOLUME TRANSITION LOGIC
                # When entering ducking from idle, lock active_base_volume to the user's normal volume
                if current_duck_state and not is_ducking:
                    is_ducking = True
                    active_base_volume = user_normal_volume
                    current_volume = active_base_volume
                    last_applied_volume = active_base_volume
                    log_event(
                        "DUCK_START",
                        f"Trigger: {active_duck_trigger or 'unknown'} (peak {duck_trigger_peak:.2f}) -> target {int(round(target_duck_vol * 100))}%",
                    )

                # Slider-drag / manual-nudge grace lock: pause fade writes and adopt the user's level immediately
                if in_manual_grace:
                    if target_volume_ctrls:
                        try:
                            actual_vol = float(target_volume_ctrls[0].GetMasterVolume())
                            if is_ducking or current_duck_state:
                                new_base = min(1.0, actual_vol / target_duck_vol) if target_duck_vol > 0.05 else actual_vol
                                active_base_volume = new_base
                                user_normal_volume = new_base
                                with CONFIG_LOCK:
                                    get_profile()["saved_main_volume"] = new_base
                                save_config_debounced()
                            elif actual_vol > 0.01:
                                user_normal_volume = actual_vol
                                active_base_volume = actual_vol
                                with CONFIG_LOCK:
                                    get_profile()["saved_main_volume"] = actual_vol
                                save_config_debounced()
                            current_volume = actual_vol
                            last_applied_volume = actual_vol
                        except Exception:
                            pass
                else:
                    # Detect manual volume adjustments during ducking
                    if target_volume_ctrls and (is_ducking or current_duck_state):
                        if last_applied_volume is not None:
                            try:
                                actual_vol = target_volume_ctrls[0].GetMasterVolume()
                                if abs(actual_vol - last_applied_volume) > 0.04:
                                    # User manually moved the volume slider while ducked!
                                    if target_duck_vol > 0.05:
                                        new_base = min(1.0, actual_vol / target_duck_vol)
                                    else:
                                        new_base = actual_vol
                                    active_base_volume = new_base
                                    user_normal_volume = new_base
                                    with CONFIG_LOCK:
                                        get_profile()["saved_main_volume"] = new_base
                                    save_config_debounced()
                                    current_volume = actual_vol
                                    last_applied_volume = actual_vol
                            except Exception:
                                pass

                    # Compute target volume
                    if current_duck_state:
                        target_vol = active_base_volume * target_duck_vol
                    else:
                        target_vol = active_base_volume

                    # Fade current_volume towards target_vol
                    factor = 0.05 + (fade_speed * 0.95)
                    if abs(current_volume - target_vol) > 0.01:
                        current_volume += (target_vol - current_volume) * factor
                    else:
                        current_volume = target_vol

                    # Apply volume to target controls if ducking or restoring
                    if target_volume_ctrls:
                        if is_ducking or current_duck_state:
                            for ctrl in target_volume_ctrls:
                                try:
                                    ctrl.SetMasterVolume(current_volume, None)
                                except Exception:
                                    pass
                            last_applied_volume = current_volume

                            # Ducking ended and fully restored back to base volume
                            if not current_duck_state and abs(current_volume - active_base_volume) <= 0.01:
                                is_ducking = False
                                current_volume = active_base_volume
                                for ctrl in target_volume_ctrls:
                                    try:
                                        ctrl.SetMasterVolume(active_base_volume, None)
                                    except Exception:
                                        pass
                                last_applied_volume = active_base_volume
                                log_event(
                                    "DUCK_END",
                                    f"Trigger: {active_duck_trigger or 'unknown'} cleared -> restored {main_source_name} to {int(round(active_base_volume * 100))}%",
                                )
                                active_duck_trigger = ""

                # 6. Publish active triggers & update tray tooltip with live status
                _set_active_triggers(
                    active_pause_trigger if current_pause_state else "",
                    active_duck_trigger if current_duck_state else "",
                )
                main_display = main_no_exe
                if current_pause_state:
                    update_tray_status(f"Paused {main_display}")
                elif current_duck_state:
                    update_tray_status(f"Ducking {main_display} at {int(target_duck_vol*100)}%")
                else:
                    update_tray_status("Idle")

            except Exception:
                pass
            time.sleep(0.1)
    finally:
        loop.close()
        comtypes.CoUninitialize()



def main():
    global hotkey_manager
    print("Starting Perfected Audio Watchdog with Advanced Features...")
    load_config()
    set_run_on_startup(CONFIG.get("run_on_startup", False))
    
    start_ui_thread()

    with CONFIG_LOCK:
        initial_hotkeys = dict(CONFIG.get("hotkeys", DEFAULT_HOTKEYS))

    hotkey_manager = GlobalHotkeyManager(
        callbacks={
            "toggle_flyout": lambda: toggle_mixer_flyout(),
            "toggle_watchdog_pause": lambda: toggle_watchdog_paused(source="hotkey"),
            "snooze_active_trigger": lambda: snooze_or_clear_active_trigger(source="hotkey"),
            "toggle_mic_guard": lambda: toggle_mic_guard(source="hotkey"),
        },
        initial_hotkeys=initial_hotkeys,
        on_status_change=_on_hotkey_status_change,
    )
    hotkey_manager.start()

    t_watchdog = threading.Thread(target=watchdog_loop, daemon=True)
    t_watchdog.start()
    
    start_tray_tooltip_thread()
    run_tray()

if __name__ == "__main__":
    main()